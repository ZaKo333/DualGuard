"""读 Windows 默认播放设备（纯 ctypes，不依赖 soundcard / numpy / comtypes）。

为什么单独一个文件、还不用 soundcard
------------------------------------
`--check` 要在**打包后的 DualGuard.exe 里**跑。那个 exe 是 onefile + 排掉 numpy 的，
而 `soundcard` 一 import 就要 numpy —— 为了读一个设备名把 numpy 塞进 8MB 的启动器里不值得。
这里只用到 Win32 Core Audio 的三个接口，ctypes 直接调，零第三方依赖。

桌宠为什么关心这台设备
----------------------
`server/core/mic_vad.py::_pick_loopback()` 抓的是"默认播放设备"的系统回环。
默认停在虚拟声卡/串流设备上时，回环里永远是静音，桌宠会一直判「不在会议」。
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import uuid

_ole32 = ctypes.windll.ole32

# 显式声明签名：x64 下不声明 argtypes，ctypes 会把指针当 32 位 int 传，指针被截断。
_ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
_ole32.CoInitializeEx.restype = ctypes.c_long
_ole32.CoCreateInstance.argtypes = [
    ctypes.POINTER(ctypes.c_byte),   # rclsid（GUID 的指针，用 c_byte 指针绕开前向引用）
    ctypes.c_void_p,                 # pUnkOuter
    ctypes.c_ulong,                  # dwClsContext
    ctypes.POINTER(ctypes.c_byte),   # riid
    ctypes.POINTER(ctypes.c_void_p), # ppv
]
_ole32.CoCreateInstance.restype = ctypes.c_long

_COINIT_APARTMENTTHREADED = 0x2
_COINIT_MULTITHREADED = 0x0
_com_ready = False


def _ensure_com() -> None:
    """COM 必须先初始化，否则 CoCreateInstance 直接返回 CO_E_NOTINITIALIZED(0x800401F0)。"""
    global _com_ready
    if _com_ready:
        return
    hr = _ole32.CoInitializeEx(None, _COINIT_MULTITHREADED)
    # S_FALSE(1) 表示本线程已经初始化过，同样可用；RPC_E_CHANGED_MODE 换成 STA 再试
    if hr == -2147417850:  # 0x80010106
        hr = _ole32.CoInitializeEx(None, _COINIT_APARTMENTTHREADED)
    if hr < 0:
        raise OSError(f"CoInitializeEx 失败，hr=0x{hr & 0xFFFFFFFF:08X}")
    _com_ready = True


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_ulong),
        ("Data2", ctypes.c_ushort),
        ("Data3", ctypes.c_ushort),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def parse(cls, text: str) -> "GUID":
        u = uuid.UUID(text)
        g = cls()
        g.Data1 = u.time_low
        g.Data2 = u.time_mid
        g.Data3 = u.time_hi_version
        for i, b in enumerate(u.bytes[8:]):
            g.Data4[i] = b
        return g


class PROPERTYKEY(ctypes.Structure):
    _fields_ = [("fmtid", GUID), ("pid", wt.DWORD)]


class PROPVARIANT(ctypes.Structure):
    # x64 下 PROPVARIANT 是 24 字节：8 字节头 + 16 字节联合体
    _fields_ = [
        ("vt", ctypes.c_ushort),
        ("r1", ctypes.c_ushort),
        ("r2", ctypes.c_ushort),
        ("r3", ctypes.c_ushort),
        ("pwszVal", ctypes.c_void_p),
        ("pad", ctypes.c_void_p),
    ]


CLSID_MMDeviceEnumerator = GUID.parse("BCDE0395-E52F-467C-8E3D-C4579291692E")
IID_IMMDeviceEnumerator = GUID.parse("A95664D2-9614-4F35-A746-DE8DB63617E6")
IID_IAudioMeterInformation = GUID.parse("C02216F6-8C67-4B5B-9D00-D008E73E0064")
PKEY_Device_FriendlyName = PROPERTYKEY(
    fmtid=GUID.parse("a45c254e-df1c-4efd-8020-67d146a850e0"), pid=14
)

eRender = 0
eConsole = 0
DEVICE_STATE_ACTIVE = 1
CLSCTX_ALL = 23
VT_LPWSTR = 31

_VT = ctypes.c_void_p


def _call(ptr: ctypes.c_void_p, index: int, restype, *argtypes):
    """按 vtable 序号调一个 COM 方法。ptr 是接口指针（不是 vtable 指针）。"""
    vtbl = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(_VT))).contents
    proto = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)
    return proto(vtbl[index])


def _release(ptr) -> None:
    try:
        _call(ptr, 2, ctypes.c_ulong)(ptr)
    except Exception:  # noqa: BLE001
        pass


def _create_enumerator():
    _ensure_com()
    p = ctypes.c_void_p()
    iid = IID_IMMDeviceEnumerator
    hr = _ole32.CoCreateInstance(
        ctypes.cast(ctypes.byref(CLSID_MMDeviceEnumerator), ctypes.POINTER(ctypes.c_byte)),
        None,
        CLSCTX_ALL,
        ctypes.cast(ctypes.byref(iid), ctypes.POINTER(ctypes.c_byte)),
        ctypes.byref(p),
    )
    if hr != 0 or not p:
        raise OSError(f"CoCreateInstance(MMDeviceEnumerator) 失败，hr=0x{hr & 0xFFFFFFFF:08X}")
    return p


def _default_device(en, role: int = eConsole):
    dev = ctypes.c_void_p()
    hr = _call(en, 4, ctypes.HRESULT, ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p))(
        en, eRender, role, ctypes.byref(dev)
    )
    if hr != 0 or not dev:
        raise OSError(f"GetDefaultAudioEndpoint 失败，hr=0x{hr & 0xFFFFFFFF:08X}")
    return dev


def _friendly_name(dev) -> str:
    store = ctypes.c_void_p()
    hr = _call(dev, 4, ctypes.HRESULT, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p))(
        dev, 0, ctypes.byref(store)
    )
    if hr != 0 or not store:
        raise OSError(f"OpenPropertyStore 失败，hr=0x{hr & 0xFFFFFFFF:08X}")
    try:
        pv = PROPVARIANT()
        key = PKEY_Device_FriendlyName
        hr = _call(
            store,
            5,
            ctypes.HRESULT,
            ctypes.POINTER(PROPERTYKEY),
            ctypes.POINTER(PROPVARIANT),
        )(store, ctypes.byref(key), ctypes.byref(pv))
        if hr != 0:
            raise OSError(f"GetValue 失败，hr=0x{hr & 0xFFFFFFFF:08X}")
        if pv.vt != VT_LPWSTR or not pv.pwszVal:
            return ""
        return ctypes.wstring_at(pv.pwszVal)
    finally:
        _release(store)


def default_playback_name(role: str = "console") -> str:
    """默认播放设备名。role: console / multimedia / communications。

    读不到时抛 OSError，由调用方决定怎么提示。
    """
    roles = {"console": 0, "multimedia": 1, "communications": 2}
    en = _create_enumerator()
    try:
        dev = _default_device(en, roles.get(role, 0))
        try:
            return _friendly_name(dev)
        finally:
            _release(dev)
    finally:
        _release(en)


def default_playback_peak() -> float:
    """默认播放设备当前的峰值（0.0~1.0）。没声音时是 0，用来判断"真的在响没有"。"""
    en = _create_enumerator()
    try:
        dev = _default_device(en, eConsole)
        try:
            meter = ctypes.c_void_p()
            iid = IID_IAudioMeterInformation
            hr = _call(
                dev,
                3,
                ctypes.HRESULT,
                ctypes.POINTER(GUID),
                ctypes.c_int,
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_void_p),
            )(dev, ctypes.byref(iid), CLSCTX_ALL, None, ctypes.byref(meter))
            if hr != 0 or not meter:
                raise OSError(f"Activate(IAudioMeterInformation) 失败，hr=0x{hr & 0xFFFFFFFF:08X}")
            try:
                peak = ctypes.c_float(0.0)
                hr = _call(meter, 3, ctypes.HRESULT, ctypes.POINTER(ctypes.c_float))(
                    meter, ctypes.byref(peak)
                )
                if hr != 0:
                    raise OSError(f"GetPeakValue 失败，hr=0x{hr & 0xFFFFFFFF:08X}")
                return float(peak.value)
            finally:
                _release(meter)
        finally:
            _release(dev)
    finally:
        _release(en)


def list_playback() -> list[tuple[str, float]]:
    """所有 ACTIVE 播放设备 + 当前峰值。诊断用。"""
    en = _create_enumerator()
    out: list[tuple[str, float]] = []
    try:
        col = ctypes.c_void_p()
        hr = _call(
            en,
            3,
            ctypes.HRESULT,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.POINTER(ctypes.c_void_p),
        )(en, eRender, DEVICE_STATE_ACTIVE, ctypes.byref(col))
        if hr != 0 or not col:
            raise OSError(f"EnumAudioEndpoints 失败，hr=0x{hr & 0xFFFFFFFF:08X}")
        try:
            count = ctypes.c_uint(0)
            _call(col, 3, ctypes.HRESULT, ctypes.POINTER(ctypes.c_uint))(col, ctypes.byref(count))
            for i in range(count.value):
                dev = ctypes.c_void_p()
                hr = _call(
                    col,
                    4,
                    ctypes.HRESULT,
                    ctypes.c_uint,
                    ctypes.POINTER(ctypes.c_void_p),
                )(col, i, ctypes.byref(dev))
                if hr != 0 or not dev:
                    continue
                try:
                    name = _friendly_name(dev)
                except OSError:
                    name = ""
                out.append((name, -1.0))
                _release(dev)
        finally:
            _release(col)
    finally:
        _release(en)
    return out


if __name__ == "__main__":
    for role in ("console", "multimedia", "communications"):
        try:
            print(f"{role:16s}: {default_playback_name(role)}")
        except OSError as exc:
            print(f"{role:16s}: 读不到（{exc}）")
    try:
        print(f"峰值             : {default_playback_peak():.4f}")
    except OSError as exc:
        print(f"峰值             : 读不到（{exc}）")
