# DualGuard 悬浮球（桌宠）· 定版包

> 定版时间：2026-12-07 20:30
> 对应成品：`03_成品/DualGuard.exe`（31.6MB）
> 适用项目：`D:\项目\前端整合V3`

---

## 1. 包里有什么

```
悬浮球_定版/
├─ 01_源码/
│  ├─ ball_ui.py          悬浮球 UI、菜单、拖动、实时渲染 worker、风险/来源状态
│  ├─ glass.py            玻璃渲染、状态色/脉冲、GDI 抓屏、菜单/Toast 绘制
│  ├─ layered.py          Win32 分层窗口、WDA、原子 UpdateLayeredWindow、DPI
│  ├─ desktop_app.py      已接入悬浮球的 UiHost（最小化联动、页面桥、来源切换）
│  └─ monitor.html         已加 window.DGBall 桥的监控页（IIFE 内）
├─ 02_构建/
│  ├─ DualGuard.spec      PyInstaller 配置（含 PIL/numpy、ball_ui/glass/layered）
│  ├─ build_exe.ps1       一键打包脚本（UTF-8 BOM）
│  ├─ version_info.txt    版本信息
│  └─ app.ico             图标
├─ 03_成品/
│  └─ DualGuard.exe       最终定版（可直接替换原 exe）
├─ 04_文档/
│  ├─ 桌宠功能与技术实现.md   完整技术文档
│  └─ 悬浮球接入说明.md      使用/联动说明
├─ 05_资源/
│  └─ ball_risk_states.png   状态色样张（峰值/低谷）
└─ SHA256SUMS.txt        全文件校验和
```

> 这不是完整的 DualGuard 源码工程。定版包只包含“悬浮球相关源码 + 接入后的 app/页面 + 构建配置 + 成品 + 文档”。
> 重新编译仍需要原项目里的 backend、webview2、上游模型、`.venv` 等依赖。

---

## 2. 直接使用（推荐）

1. 关闭正在运行的 `DualGuard.exe`（单实例锁，旧实例不关会激活旧窗口）；
2. 把 `03_成品\DualGuard.exe` 覆盖到 `D:\项目\前端整合V3\DualGuard.exe`；
3. 双击桌面快捷方式启动；
4. 主窗口最小化 → 悬浮球出现；
5. 单击球 → 菜单：
   - 开始 / 停止监测
   - 检测来源：屏幕共享 / 摄像头
   - 打开监控台
   - 隐藏悬浮球
6. 默认来源是**屏幕共享**；开始后选择要共享的屏幕，检测启动后主窗口会自动最小化回球；
7. 球色实时显示：灰=未监测、绿=正常、黄=中风险、红=疑似 AI。

原 exe 备份仍在项目根目录：`DualGuard_20261204.exe`。

---

## 3. 部署到原项目并重新编译

先备份原项目中的对应文件，然后：

```
01_源码\ball_ui.py      -> D:\项目\前端整合V3\ball_ui.py
01_源码\glass.py        -> D:\项目\前端整合V3\glass.py
01_源码\layered.py      -> D:\项目\前端整合V3\layered.py
01_源码\desktop_app.py  -> D:\项目\前端整合V3\desktop_app.py
01_源码\monitor.html    -> D:\项目\前端整合V3\web\monitor.html
02_构建\DualGuard.spec  -> D:\项目\前端整合V3\build_tools\DualGuard.spec
02_构建\build_exe.ps1   -> D:\项目\前端整合V3\build_tools\build_exe.ps1
02_构建\version_info.txt-> D:\项目\前端整合V3\build_tools\version_info.txt
02_构建\app.ico         -> D:\项目\前端整合V3\app.ico
```

编译：

```powershell
cd D:\项目\前端整合V3
.venv\Scripts\python.exe -m PyInstaller --noconfirm --distpath dist --workpath build build_tools\DualGuard.spec
Copy-Item dist\DualGuard.exe .\DualGuard.exe -Force
```

或：

```powershell
powershell -ExecutionPolicy Bypass -File build_tools\build_exe.ps1
```

要求：项目的 `.venv` 已安装 PyInstaller、Pillow、numpy、pythonnet；`build_tools\webview2`、`web`、`backend` 等原目录保持不动。

---

## 4. 关键行为

### 出现 / 隐藏

- 主窗口最小化 → 球出现
- 恢复 / 最大化 → 球隐藏
- 关闭程序 → 球销毁
- 单实例：更新/启动前先关闭旧 `DualGuard.exe`

### 检测来源

- **默认屏幕共享**：开始 → 恢复主窗口 → 系统共享选择器 → 选屏共享 → 检测启动 → 自动最小化回球
- **摄像头**：菜单切到“检测来源：摄像头” → 开始 → 完全后台开启，不弹选择器
- 切换来源会先停止当前检测/画面，球回灰；下次开始按新来源

### 状态灯

| 颜色 | 含义 | 页面 level |
| --- | --- | --- |
| 灰 | 未监测 | — |
| 亮绿 (0,150,64) | 正常 | low |
| 亮琥珀 (210,135,0) | 中风险 | grey |
| 亮红 (232,36,36) | 疑似 AI | high / gated |

- 中心核色更深：绿 (0,120,50) / 琥珀 (170,100,0) / 红 (255,64,52)
- 红色额外高亮核心 (255,120,105)
- 色晕半径 0.72S，峰值几乎覆盖整颗球；绿/琥珀慢脉冲，红色 2× 快脉冲
- 球体保持透明玻璃，不做整球填充

### 配置

- 球位置：`%LOCALAPPDATA%\DualGuard\ball_pos.json`
- 检测来源：`%LOCALAPPDATA%\DualGuard\ball_source.json`
- 日志：`D:\项目\前端整合V3\logs\desktop.log`（含“悬浮球状态”）

---

## 5. 已验证

- 最小化出球 / 恢复隐藏 ✅
- 菜单“打开监控台”恢复窗口并跳转 ✅
- 摄像头后台启动（`live/det=true`）✅
- 屏幕共享选择器正常弹出；检测启动后自动最小化 ✅
- 风险 low/grey/high 切换，球绿/黄/红 ✅
- 状态色、脉冲、扩散、来源切换、位置记忆 ✅

---

## 6. 排障

| 现象 | 处理 |
| --- | --- |
| 改了没效果 | 旧实例没关；先关闭 DualGuard 再启动 |
| 两个球 | 同时运行了预览 `启动预览.cmd`，关掉预览 |
| 屏幕共享没反应 | 需要在系统选择器里选屏并点“共享”；取消则不会有检测 |
| 摄像头打不开 | 被占用/权限问题；看监控台提示 |
| 球位置跑出屏幕 | 删除 `ball_pos.json` 后重启 |
| 球色不变 | 看 `logs\desktop.log` 的“悬浮球状态”，确认页面在检测且有 live 帧 |

---

## 7. 版本/校验

- 成品构建：2026-12-07 20:30
- PyInstaller 单文件，无控制台；exe 约 31.6MB（PIL+numpy）
- 全文件 SHA256 见 `SHA256SUMS.txt`
