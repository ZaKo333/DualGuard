"""比较两套上游模型套件的实际差异（按文件哈希），只看关键大件与代码差异。"""
import hashlib
from pathlib import Path

# 本脚本在 素材与源码\tools\ 下，模型套件在项目根目录，所以往上三级
ROOT = Path(__file__).resolve().parents[2]
A_DIR = ROOT / "鉴真模型" / "RealHuman-Detection-Suite-v2.0" / "RealHuman-Detection-Suite"
B_DIR = ROOT / "鉴真模型2" / "RealHuman-Detection-Suite-v2.1" / "RealHuman-Detection-Suite"


def index(root: Path) -> dict:
    out = {}
    for p in root.rglob("*"):
        if p.is_file():
            out[p.relative_to(root).as_posix()] = (p.stat().st_size, p)
    return out


def sha16(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:16]


def main() -> None:
    A, B = index(A_DIR), index(B_DIR)
    only_a = sorted(set(A) - set(B))
    only_b = sorted(set(B) - set(A))
    print(f"v2.0 文件 {len(A)} 个，v2.1 文件 {len(B)} 个")
    print(f"只在 v2.0：{len(only_a)} 个；只在 v2.1：{len(only_b)} 个")

    print("\n=== 大文件（>5MB）逐字节比对 ===")
    for k, (sz, p) in sorted(A.items(), key=lambda kv: -kv[1][0]):
        if sz <= 5 * 1024 * 1024:
            continue
        if k in B:
            other = B[k][1]
            same_size = B[k][0] == sz
            same = same_size and sha16(p) == sha16(other)
            print(f"{k:58s} {sz/1e6:8.1f}MB  同大小={same_size}  同内容={same}")
        else:
            print(f"{k:58s} {sz/1e6:8.1f}MB  只在 v2.0")

    print("\n=== 只在 v2.1 有（排除 __pycache__）===")
    for k in only_b:
        if "__pycache__" in k:
            continue
        print("  ", k)

    print("\n=== 只在 v2.0 有（排除 __pycache__）===")
    for k in only_a:
        if "__pycache__" in k or k.endswith(".env"):
            continue
        print("  ", k)

    print("\n=== 同名但内容不同（排除 __pycache__ 与大件）===")
    for k in sorted(set(A) & set(B)):
        if "__pycache__" in k:
            continue
        if A[k][0] > 5 * 1024 * 1024:
            continue
        if sha16(A[k][1]) != sha16(B[k][1]):
            print(f"  {k}  ({A[k][0]} → {B[k][0]} 字节)")


if __name__ == "__main__":
    main()
