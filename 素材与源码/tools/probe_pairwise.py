"""用隔壁交付的 clip_feats.npz 跑 pairwise 线性探针（闭式岭回归版）。

为什么用闭式解而不是梯度下降：第一版用 400 步全批梯度下降，AUC 得 0.11——
低于随机，说明优化根本没收敛（1024 维、l2 弱、固定步长会来回振荡），
那个数不能当作"特征里没有痕迹"的证据。改成
    w = (XᵀX + λI)⁻¹ Xᵀy
一次算完，数值稳定，结果可复现。

两类评估：
1. 按人留一（LOOCV）——同一身份不进测试集；
2. 跨工具（train 两工具 / test 第三工具）——这才是"能不能迁移"的关键实验。

用法：python tools/probe_pairwise.py [--l2 1.0]
"""
from __future__ import annotations

import argparse
import collections
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
NPZ = ROOT.parent / "鉴真基线测试" / "结果" / "验收" / "clip_feats.npz"


def auc(scores: np.ndarray, labels: np.ndarray) -> float:
    pos, neg = scores[labels == 1], scores[labels == 0]
    if len(pos) == 0 or len(neg) == 0:
        return float("nan")
    gt = (pos[:, None] > neg[None, :]).sum()
    eq = (pos[:, None] == neg[None, :]).sum()
    return float((gt + 0.5 * eq) / (len(pos) * len(neg)))


def ridge_fit(x: np.ndarray, y: np.ndarray, l2: float) -> np.ndarray:
    """闭式岭回归：返回 [w, b]。"""
    xb = np.hstack([x, np.ones((len(x), 1))])
    reg = l2 * np.eye(xb.shape[1])
    reg[-1, -1] = 0.0                       # 偏置不惩罚
    return np.linalg.solve(xb.T @ xb + reg, xb.T @ y)


def standardize(x: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    mu, sd = x.mean(axis=0), x.std(axis=0) + 1e-6
    return (x - mu) / sd, mu, sd


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--l2", type=float, default=30.0)
    args = ap.parse_args()

    with np.load(NPZ, allow_pickle=True) as z:
        feat = z["feat"].astype(np.float64)
        role = np.array([str(v) for v in z["role"]])
        pair = np.array([str(v) for v in z["pair_key"]])
        person = np.array([str(v) for v in z["person"]])
        tool = np.array([str(v) for v in z["tool"]])

    by_pair: dict[str, dict[str, int]] = collections.defaultdict(dict)
    for i, (pk, r) in enumerate(zip(pair, role)):
        by_pair[pk][r] = i
    keys = [pk for pk, d in by_pair.items() if {"fake", "real"} <= set(d)]
    print(f"[载入] {len(feat)} 行 / {len(keys)} 对 / {len(set(person))} 人 / {len(set(tool))} 工具，"
          f"工具分布 {collections.Counter(tool).most_common()}")

    i_f = np.array([by_pair[k]["fake"] for k in keys])
    i_r = np.array([by_pair[k]["real"] for k in keys])
    person_of = person[i_f]
    tool_of = tool[i_f]

    pos = feat[i_f] - feat[i_r]                     # 真配对差分
    rng = np.random.default_rng(20261202)
    perm = rng.permutation(len(i_r))
    neg = feat[i_f] - feat[i_r[perm]]               # 错配差分（负例）
    # 错配时避免撞上自己那一对
    for j in range(len(neg)):
        tries = 0
        while perm[j] == j and tries < 20:
            perm[j] = rng.integers(0, len(i_r))
            neg[j] = feat[i_f[j]] - feat[i_r[perm[j]]]
            tries += 1

    x = np.vstack([pos, neg])
    y = np.r_[np.ones(len(pos)), np.zeros(len(neg))]
    grp = np.r_[person_of, person_of]               # 负例跟随正例的人

    print(f"[规模] 正例 {len(pos)} / 负例 {len(neg)} / 维度 {x.shape[1]}")

    # ---- 评估 1：按人 LOOCV ----
    xs, mu, sd = standardize(x)
    sc = np.full(len(x), np.nan)
    for held in sorted(set(grp)):
        te = grp == held
        tr = ~te
        if tr.sum() < 40 or te.sum() < 4:
            continue
        w = ridge_fit(xs[tr], y[tr], args.l2)
        sc[te] = np.hstack([xs[te], np.ones((te.sum(), 1))]) @ w
    ok = ~np.isnan(sc)
    print(f"[LOOCV 按人] AUC = {auc(sc[ok], y[ok]):.4f}  "
          f"准确率(阈值 0) = {float(((sc[ok] > 0) == (y[ok] > 0.5)).mean()):.3f}  n={int(ok.sum())}")

    # ---- 评估 2：跨工具（train 两工具 / test 第三工具）----
    tools = sorted(set(tool_of))
    print(f"[跨工具] 工具 = {tools}（训练 2 工具 / 测试剩下的 1 工具）")
    for held_tool in tools:
        te_t = tool_of == held_tool
        tr_t = ~te_t
        if tr_t.sum() < 60 or te_t.sum() < 10:
            print(f"  {held_tool}: 样本太少，跳过（train {tr_t.sum()} / test {te_t.sum()}）")
            continue
        tr_idx = np.r_[np.where(tr_t)[0], np.where(tr_t)[0] + len(pos)]
        te_idx = np.r_[np.where(te_t)[0], np.where(te_t)[0] + len(pos)]
        xs_tr, mu_t, sd_t = standardize(x[tr_idx])
        w = ridge_fit(xs_tr, y[tr_idx], args.l2)
        xs_te = (x[te_idx] - mu_t) / sd_t
        s = np.hstack([xs_te, np.ones((len(te_idx), 1))]) @ w
        print(f"  {held_tool:>6s}: AUC = {auc(s, y[te_idx]):.4f}  n={len(te_idx)}")

    # ---- 对照：不训练，只看差分模长 ----
    mag = np.r_[np.linalg.norm(pos, axis=1), np.linalg.norm(neg, axis=1)]
    print(f"[对照·模长] 真配对中位 {np.median(np.linalg.norm(pos, axis=1)):.4f} / "
          f"错配中位 {np.median(np.linalg.norm(neg, axis=1)):.4f}；"
          f"按「越小越像一对」的 AUC = {auc(-mag, y):.4f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
