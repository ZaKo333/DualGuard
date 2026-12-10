"""Windows 上的 `resource` 替身，只服务于本地联调。

对方的两个服务（rh-ai-detector / h5-realhuman）里只用到一个 POSIX 接口：
    resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024   # 取进程峰值内存 MB
Windows 没有 `resource` 模块，直接 `import resource` 会让 `app.py` 在第一行就崩掉，
所以这里补一个最小实现：用 psapi.GetProcessMemoryInfo 取 PeakWorkingSetSize，
再换算成 KB 返回——与 Linux 上 ru_maxrss 的单位（KB）保持一致，
调用方那句 `/ 1024` 不用改。

用法（不改对方任何文件）：
    set PYTHONPATH=<本目录>
    python app.py
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes

RUSAGE_SELF = 0
RUSAGE_CHILDREN = -1


class _Usage:
    __slots__ = ("ru_maxrss",)

    def __init__(self, ru_maxrss: int) -> None:
        self.ru_maxrss = ru_maxrss


class _PROCESS_MEMORY_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("PageFaultCount", wintypes.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


def getrusage(who: int = RUSAGE_SELF) -> _Usage:
    try:
        psapi = ctypes.WinDLL("psapi")
        kernel32 = ctypes.WinDLL("kernel32")
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        # 必须声明 argtypes：不声明时 HANDLE 会被当成 32 位 int 传进去，
        # 64 位进程上句柄被截断，GetProcessMemoryInfo 静默失败返回 0。
        psapi.GetProcessMemoryInfo.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(_PROCESS_MEMORY_COUNTERS),
            wintypes.DWORD,
        ]
        psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
        counters = _PROCESS_MEMORY_COUNTERS()
        counters.cb = ctypes.sizeof(counters)
        ok = psapi.GetProcessMemoryInfo(
            kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.cb
        )
        if not ok:
            return _Usage(0)
        return _Usage(int(counters.PeakWorkingSetSize) // 1024)
    except Exception:  # 取不到就报 0，不要把健康检查弄崩
        return _Usage(0)
