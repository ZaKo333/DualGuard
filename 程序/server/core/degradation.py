"""退化等级估计：在送检前判断「这张脸还剩多少可用于鉴伪的细节」。

## 为什么需要它

会议里对方可能开着美颜和视频降噪，这两者本质都是低通滤波，抹掉的正是
"高频伪影/噪声残差"这类证据。已有实测（Concas 等 2025, arXiv:2509.14120）：
美颜会让部分检测器把**真人**判成假的（BPCER 22.4% → 57.0%），同时让另一部分
漏掉带美颜的假脸。也就是说，同一张过平滑的脸，"假"和"真"的解释都成立，
模型这时候给出的分数不可信——不是模型差，是证据被抹了。

我们无法消除对端的美颜（处理发生在对方客户端），能做的只有：
**估出退化有多重 → 把分数往中性拉 → 界面明说"这一帧证据不足"**。

## 度量选择

| 特征 | 含义 | 为什么用它 |
|---|---|---|
| `hf_ratio` | 高频能量占比（径向 FFT，>0.25 cycles/px） | 磨皮/降噪/JPEG 都直接压这个 |
| `blur` | 拉普拉斯方差（归一化） | 边缘还剩多锐 |
| `edge_density` | Canny 边缘像素占比 | 纹理细节量 |
| `blockiness` | 8x8 块边界 vs 块内梯度比（Wang-Bovik 无参考指标） | 区分"JPEG 造成的平滑"和"美颜造成的平滑" |

**关键点：只看 `hf_ratio` 会把我们自己的 JPEG q75 当成美颜**。所以用
`hf_ratio / (blockiness + eps)` 这种"过压缩归一化"的量来判断额外平滑。
块效应强说明高频是被编码器压掉的（我们已知、可接受）；块效应弱而高频低，
说明画面在进编码器之前就已经被磨平了——那才是美颜/降噪。

## 这不是一个学习出来的模型

阈值是拿合成退化扫出来的（见 `tools/calibrate_degradation.py`），
在真实会议样本上应当重新标定。档位只用于**降权与提示**，不参与判定真伪，
所以它出错的上限是"提示不准"，不会直接制造误报。
"""

from __future__ import annotations

import cv2
import numpy as np

GRADES = (0, 1, 2)
GRADE_NAMES = {
    0: "清晰",
    1: "轻微平滑",
    2: "明显磨皮/降噪",
}

# 各档位分数下调系数：等级 d 的帧，人脸分数按 p' = 0.5 + (p-0.5)*factor 收缩。
# 只做收缩不做翻转：证据被抹时，我们既不该说"像假"，也不该说"像真"。
#
# 2 档从 0.50 提到 0.60（2026-11-29，权重改成 0.7/0.3 之后发现的洞）：
# 原来 0.50 时，双路都 0.95、人脸被重度磨皮，融合值是
#   0.7 * (0.5 + 0.45*0.5) + 0.3 * 0.95 = 0.7925  → 永远够不到 0.80，
# 等于"磨皮即免责"：越糊越安全，这是反向激励。0.60 下同一个例子是 0.824，
# 仍然要靠 enter_hits+1 多命中一帧才报，既没放水也留住了证据被判弱的语义。
#
# 2026-12-01 再放宽到 2 档 0.85 / 1 档 0.95（用户拍板："糊≠假，清晰度权重调低，
# 以特征检测为主"）。起因是真人在会议链路里被一路报到 0.88~0.91，而画面同时被判
# "重度平滑"（edge 0.041 vs 阈值 0.0645）——进一步查发现模型把"糊"读成了"合成"：
# 同一批帧做轻度 USM 后 p 从 0.690 掉到 0.233，而假视频几乎不动（0.958→0.927）。
# 既然糊本身会被误当成证据，就不该再因为它把真实证据按 0.6 折掉：现在 2 档只收
# 0.85（0.9 → 0.84），退化从"主要减分项"降级为"提示项"。
# 2026-12-03 用户/2 号拍板：**折扣整体废弃**，三档都置 1.00。
# 理由三条（2 号 在信箱 13:15 给的原话，我这边数据同向）：
#   ① grade 估计器在真假上无信息量——10 条回灌源里真人 p04 判 2 档、p03/p07 判 1 档，
#      假样本 4 条 2 档、1 条 1 档，档位与真假没有对应关系；
#   ② 与"输入端按尺寸锐化"功能重复（`client/capture.py` 的 sharpen 闸门已经修过糊）；
#   ③ 折扣会把弱假压到门限下（0.71 按 0.85 折成 0.605，永远够不到 enter_p 0.70）。
# grade 现在是**纯信息字段**：喂 UI 提示（"画面偏软"）与 `degraded_ratio` 统计，
# 不再参与判定。**不要以为它只是暂时关掉** —— 要恢复折扣，先推翻上面三条。
GRADE_FACTOR = {0: 1.00, 1: 1.00, 2: 1.00}


def _band_ratios(gray: np.ndarray) -> tuple[float, float, float]:
    """>0.25 / 0.075–0.25 / <0.075 cycles/px 的能量占比（低/中/高三段）。

    为什么要分段：美颜磨皮会同时压中频和高频，而"磨皮后锐化回补"会把高频
    重新拉起来——只看高频会把这路假货判成清晰。中频纹理抹了就抹了，
    锐化补不回来，所以判断"有没有被磨"要看中频。
    """
    h, w = gray.shape[:2]
    if min(h, w) < 32:
        return (0.0, 0.0, 0.0)
    size = 128
    g = cv2.resize(gray, (size, size), interpolation=cv2.INTER_AREA).astype(np.float32)
    g -= g.mean()
    win = np.outer(np.hanning(size), np.hanning(size)).astype(np.float32)
    spec = np.abs(np.fft.fftshift(np.fft.fft2(g * win))) ** 2
    yy, xx = np.mgrid[0:size, 0:size]
    cy = cx = size / 2.0
    r = np.sqrt((yy - cy) ** 2 + (xx - cx) ** 2) / (size / 2.0)  # 0..1（1 = 奈奎斯特）
    total = float(spec.sum())
    if total <= 1e-9:
        return (0.0, 0.0, 0.0)
    low = float(spec[r <= 0.15].sum() / total)
    mid = float(spec[(r > 0.15) & (r <= 0.5)].sum() / total)
    high = float(spec[r > 0.5].sum() / total)
    return (low, mid, high)


def _high_freq_ratio(gray: np.ndarray) -> float:
    """>0.25 cycles/px 的能量占总能量比例（Hanning 窗，去直流）。"""
    return _band_ratios(gray)[2]


def _blockiness(gray: np.ndarray) -> float:
    """8x8 块边界梯度 / 块内梯度。JPEG 越狠越大；纯平滑不产生块效应。"""
    g = gray.astype(np.float32)
    h, w = g.shape[:2]
    if h < 16 or w < 16:
        return 0.0
    dh = np.abs(np.diff(g, axis=1))  # 水平相邻差
    dv = np.abs(np.diff(g, axis=0))
    cols_block = dh[:, 7::8]
    cols_in = np.delete(dh, np.s_[7::8], axis=1)
    rows_block = dv[7::8, :]
    rows_in = np.delete(dv, np.s_[7::8], axis=0)
    b = float(cols_block.mean() + rows_block.mean()) if cols_block.size and rows_block.size else 0.0
    i = float(cols_in.mean() + rows_in.mean()) if cols_in.size and rows_in.size else 0.0
    if i <= 1e-6:
        return 0.0
    return b / i


def features(face_bgr: np.ndarray) -> dict:
    """提取退化特征。入参必须是「人脸区域」，整帧会把背景也算进去。"""
    empty = {"hf_ratio": 0.0, "mid_ratio": 0.0, "blur": 0.0, "edge_density": 0.0, "blockiness": 0.0}
    if face_bgr is None or face_bgr.size == 0:
        return empty
    gray = cv2.cvtColor(face_bgr, cv2.COLOR_BGR2GRAY) if face_bgr.ndim == 3 else face_bgr
    if min(gray.shape[:2]) < 16:
        return empty

    low, mid, high = _band_ratios(gray)
    lap = cv2.Laplacian(gray, cv2.CV_32F, ksize=3)
    blur = float(lap.var() / 1000.0)  # 除以 1000 只是让数字好看，阈值按这个标定
    edges = cv2.Canny(gray, 50, 120)
    edge_density = float((edges > 0).mean())
    return {
        "hf_ratio": round(high, 4),
        "mid_ratio": round(mid, 4),
        "blur": round(blur, 3),
        "edge_density": round(edge_density, 4),
        "blockiness": round(_blockiness(gray), 3),
    }


def _thresholds(face_px: int | None) -> tuple[float, float]:
    """按人脸短边像素返回 (T_clear, T_mild)。

    为什么分层：`edge_density` 与分辨率强相关。同一张脸缩到 96px 时，*清晰原图*
    的读数（0.163）比 320px 的*清晰原图*（0.129）还高——用一套阈值就会把
    "小而清晰"误判成"被磨皮"（我们自己的靶子被这么坑过）。
    数值来自 `tools/calibrate_degradation_real.py`（真实会议帧）：每档取
    "清晰值 × 0.92"作 T_clear、"磨皮3%值 × 0.95"作 T_mild。
    早先用本地干净 PNG 标定（`tools/calibrate_degradation_size.py`）时阈值偏高，
    真实会议里即使对方关了美颜也会被判"轻微平滑"——那是在量会议编码的低通，
    不是对方的磨皮。**改阈值务必用真实会议帧重标**。
    """
    if not face_px:
        return (_T_EDGE_CLEAR, _T_EDGE_MILD)   # 不知道尺寸就用中庸值
    for upper, t_clear, t_mild in _SIZE_BANDS:
        if upper is None or face_px < upper:
            return (t_clear, t_mild)
    return (_T_EDGE_CLEAR, _T_EDGE_MILD)


def grade_of(feat: dict, face_px: int | None = None) -> int:
    """把特征映射到 0/1/2。阈值随人脸尺寸分层（见 `_thresholds`）。"""
    edge = float(feat.get("edge_density", 0.0))
    hf = float(feat.get("hf_ratio", 0.0))
    t_clear, t_mild = _thresholds(face_px)
    if hf < _T_HF_HEAVY:  # 频谱几乎空掉，不管边缘还剩多少都算重度
        return 2
    if edge >= t_clear:
        return 0
    if edge >= t_mild:
        return 1
    return 2


# 阈值（标定于 out/face_ref.png 的合成退化扫描；换成真实会议样本需重跑标定）
_T_EDGE_CLEAR = 0.130   # 未分层时的中庸值（也是 128~192px 档的近似）
_T_EDGE_MILD = 0.090
_T_HF_HEAVY = 0.0030    # 重高斯降噪实测 0.0001，清晰图 0.0089

# (短边上限, T_clear, T_mild)
# 2026-11-29 用**真实会议画面**重标（`tools/calibrate_degradation_real.py`）：
# 旧值来自本地干净 PNG，对面把美颜关到 0 之后仍被判"轻微平滑"（`grades {1:213, 2:68}`）
# ——量到的其实是会议软件 H.264 + 我们 384/q75 管线的低通，不是对方的磨皮。
# 真实画面在 96~128 档 clear=0.1382、320 档 clear=0.0826，整体比实验室值低一档。
_SIZE_BANDS = (
    (128, 0.1031, 0.0845),
    (192, 0.0839, 0.0645),
    (288, 0.0619, 0.0472),
    (None, 0.0638, 0.0480),
)


def estimate(face_bgr: np.ndarray, face_px: int | None = None) -> dict:
    """返回 `{grade, name, factor, ...features}`。`factor` 为人脸分数收缩系数。

    `face_px` 传人脸短边像素（服务端从客户端 meta 里拿到），用来选对应的阈值带。
    """
    feat = features(face_bgr)
    g = grade_of(feat, face_px)
    return {
        "grade": g,
        "name": GRADE_NAMES[g],
        "factor": GRADE_FACTOR[g],
        "face_px": int(face_px) if face_px else None,
        **feat,
    }


def shrink(p_fake: float | None, grade: int) -> float | None:
    """把分数往 0.5 拉：证据不足时，"像假"和"像真"都不该给高分。"""
    if p_fake is None:
        return None
    f = GRADE_FACTOR.get(int(grade), 1.0)
    return float(0.5 + (float(p_fake) - 0.5) * f)
