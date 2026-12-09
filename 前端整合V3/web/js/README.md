# JS 目录（前端整合V3\web\js\）

这些文件原本都内联在 `index.html` 里，2026-12-08 19:35 按原位置逐个拆出来。

**顺序 = 加载顺序**，不要重排（下表顺序按 index.html 里的真实出现次序排）：

> 文件名的编号是拆分时的产物，**不代表加载顺序**；以「顺序」列为准。


- CSS 之间靠层叠互相覆盖（后加载的赢），同名选择器分散在好几个文件里是历史遗留；
- JS 之间靠「后置补丁覆盖前置」工作，顺序错了会直接失效（例如注册流程那几块）。

| 顺序 | 文件 | 行 | 大小 | 首个注释 / 选择器 |
|---|---|---|---|---|
| 1 | `script-23.js` | 50 | 1.6 KB | 上下 1.8%（按高度），左右取同一像素 |
| 2 | `script-22.js` | 15 | 0.5 KB | (function(){ |
| 3 | `script-21.js` | 12 | 0.3 KB | (function(){ |
| 4 | `script-20.js` | 14 | 0.5 KB | (function(){ |
| 5 | `script-19.js` | 54 | 2.3 KB | (function(){ |
| 6 | `script-18.js` | 19 | 0.8 KB | 兜底：整块胶囊任何位置点击都开登录 |
| 7 | `script-17.js` | 30 | 1.1 KB | 点遮 |
| 8 | `script-16.js` | 57 | 2.1 KB | 注册入口 |
| 9 | `script-15.js` | 20 | 0.6 KB | (function(){ |
| 10 | `script-14.js` | 6 | 0.2 KB | (function(){ |
| 11 | `script-13.js` | 36 | 1.4 KB | (function(){ |
| 12 | `script-12.js` | 40 | 1.4 KB | (function(){ |
| 13 | `script-11.js` | 45 | 2.1 KB | 灰板内缩：左 2 框、上 2 框、右 3 框、下 3  |
| 14 | `script-10.js` | 16 | 0.4 KB | 保存即生效：轮询 index.html  |
| 15 | `script-09.js` | 61 | 2.3 KB | ===== 统一收口：确认密 |
| 16 | `lgp2wrap-lgp2.js` | 43 | 1.8 KB | 清掉所有不在卡片内的确认密码残留，并保持登录校验生 |
| 17 | `script-07.js` | 42 | 1.9 KB | ===== 收尾补丁 v2：只隐藏重复的确认框，不删容器；注册态校 |
| 18 | `script-06.js` | 18 | 0.6 KB | 每次打开弹窗都回到「登录态」，避免上次的注册态残 |
| 19 | `script-05.js` | 36 | 1.2 KB | ===== 内置管理员账户：Mon3tr / 123 ===== |
| 20 | `script-04.js` | 94 | 4.3 KB | 已登录时点胶 |
| 21 | `script-03.js` | 24 | 0.8 KB | 注册不再需要二次确认：隐藏第二密码框并自动同步其值，兼容旧校 |
| 22 | `script-02.js` | 37 | 1.6 KB | 注册全权接管：不再让旧代码参与，彻底消除"请再次输入密 |
| 23 | `route-settings.js` | 611 | 27.9 KB | ---------- 设置面板 ---------- |
| 24 | `script-01.js` | 35 | 1.5 KB | (function(){ |
| — | `pet-settings.js` | 590 | 28.7 KB | 桌宠管理页整段渲染（由 route-settings.js 在切到该页时动态注入） |
| — | `stats-bind.js` | 276 | 12.8 KB | 检测统计页读取 /api/stats 并渲染进 #statsMount（同样由 route-settings.js 动态注入） |
| — | `home-bind.js` | 173 | 7.5 KB | 首页侧栏四格接 /api/stats + /api/sessions（由 route-settings.js 动态注入） |
