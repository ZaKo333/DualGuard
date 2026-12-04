"""给 gend.onnx 追加一个中间层输出：/head/Div_output_0（CLIP ViT-L/14 pooled，1024 维）。

用途：GenD 的判定头只在 FF++ 换脸上训过，对整脸生成没信号。但它的输入特征里可能还留着
可用信息——把 1024 维特征导出来，就能用我们自己的 300+300 训一个线性探针，检验
"信号在特征里、只是头没训过"这个假设（UFD 本身就是 CLIP 特征 + 线性头）。

输出 _对话与产物/模型/gend_feat.onnx（约 1.1 GB，不入 git）。
"""
from __future__ import annotations

import pathlib
import sys

import onnx

WS = pathlib.Path(__file__).resolve().parents[2]
SRC = WS / "鉴真模型2" / "RealHuman-Detection-Suite-v2.1" / "RealHuman-Detection-Suite" / "rh-ai-detector" / "models" / "vision" / "gend.onnx"
DST = WS / "_对话与产物" / "模型" / "gend_feat.onnx"
FEAT = "/head/Div_output_0"


def main() -> int:
    if not SRC.exists():
        print(f"[!] 找不到 {SRC}")
        return 1
    if DST.exists() and "--force" not in sys.argv:
        print(f"[=] 已存在 {DST.name}（{DST.stat().st_size/2**20:.0f} MB），要重做加 --force")
        return 0

    print(f"载入 {SRC.name} …")
    m = onnx.load(str(SRC))
    g = m.graph

    if FEAT not in [o.name for o in g.output]:
        # 特征张量必须是图里已有的中间结果，否则说明模型结构变了
        produced = {o for n in g.node for o in n.output}
        if FEAT not in produced:
            print(f"[!] 图里没有 {FEAT}，头部结构可能变了")
            return 2
        g.output.append(onnx.ValueInfoProto(
            name=FEAT,
            type=onnx.helper.make_tensor_type_proto(
                onnx.TensorProto.FLOAT, ["n", 1024])))

    onnx.checker.check_model(m, full_check=False)
    print(f"写出 {DST} …")
    onnx.save(m, str(DST))
    print(f"[OK] {DST.name}  {DST.stat().st_size/2**20:.0f} MB  输出 = {[o.name for o in g.output]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
