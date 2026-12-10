"""客户端包：采集（capture）、链路（wsclient）、界面（ui）。"""

from shared.runtime_boot import pin_native_deps

# 必须在任何会 import ssl/_ssl 的模块之前执行（websockets 在 wsclient 顶层导入）。
# 详见 shared/runtime_boot.py 里关于「无法定位程序输入点 X509_STORE_get1_objects」的说明。
pin_native_deps()
