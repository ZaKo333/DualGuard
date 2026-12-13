const { app, BrowserWindow, shell } = require('electron');
const path = require('path');

// 本地页面没有"版本号"，Chromium 会把 js/css 缓存在 userData 里：改完代码
// 刷新一下看不出变化，很容易被当成没生效（今天就踩过一次）。桌面壳不需要
// HTTP 缓存，直接关掉，配套 route-settings.js 给动态脚本加的 ?v=。
app.commandLine.appendSwitch('disable-http-cache');

// 方案 A（2号 2026-12-08 20:30）：壳不再向 8000 要页面
//   - 页面：本地 file:// 加载 web\index.html（1号 已关掉服务端静态托管，0ab7a12）
//   - 后端：地址经 ?api= 传给页面，route-settings.js 启动时落成 dg_cfg.svc
//   - 开发期想回到"从 8000 取页面"，设 SHENYING_URL 即可（优先于本地页面）
const API_BASE = (process.env.SHENYING_API || 'http://127.0.0.1:8000').replace(/\/+$/, '');
const WEB_INDEX = path.join(__dirname, 'web', 'index.html');
const DEV_URL = process.env.SHENYING_URL || '';
let win = null;

// 只允许一个客户端实例：第二次启动（双击 06-启动监控台.bat、或点悬浮球"打开监控台"）
// 不再开第二个窗口，而是把已有窗口叫到前台。
const hadLock = app.requestSingleInstanceLock();
if (!hadLock) {
  app.quit();
} else {
  app.on('second-instance', () => {
    if (!win || win.isDestroyed()) return;
    if (win.isMinimized()) win.restore();
    win.show();
    win.focus();
    // 三方测试 P1-8：再点一次启动器「什么都没发生」很吓人，给一句明确的提示。
    try {
      const { Notification } = require('electron');
      if (Notification.isSupported()) {
        new Notification({
          title: 'DualGuard 已经在运行了',
          body: '已把现有窗口切到前台，没有重复启动第二份。',
          silent: true,
        }).show();
      }
    } catch { /* 通知失败不影响切窗口 */ }
  });
}

// 关掉客户端 = 收拾整套后台（桌宠 / 悬浮球 / 采集口 / 服务端 / 上游）。
// 只有"用户真的关了这个窗口"才做：
//   - 拿不到实例锁的进程（第二个实例）不算；
//   - 崩溃 / 被强杀 / 启动期异常退出也不算，否则一次意外退出会把正在跑的服务端带走。
let stoppingBackend = false;
let userClosed = false;
function stopBackend() {
  if (!hadLock || !userClosed || stoppingBackend) return;
  stoppingBackend = true;
  try {
    const { spawn } = require('child_process');
    const script = path.join(__dirname, '..', '..', '程序', 'tools', 'stop_all.py');
    const py = process.env.SHENYING_PY || 'python';
    const child = spawn(py, [script, '--quiet', '--delay', '3'], { detached: true, stdio: 'ignore', windowsHide: true });
    child.unref();
    console.log('[shell] 已请求收尾：', script);
  } catch (e) {
    console.log('[shell] 收尾失败：', e && e.message);
  }
}

function roundRectShape(w, h, radius) {
  const r = Math.max(0, Math.min(radius, Math.floor(Math.min(w, h) / 2)));
  const rects = [];
  for (let y = 0; y < h; y++) {
    let inset = 0;
    if (y < r) { const dy = r - y - 0.5; inset = Math.round(r - Math.sqrt(Math.max(0, r * r - dy * dy))); }
    else if (y >= h - r) { const dy = y - (h - r) + 0.5; inset = Math.round(r - Math.sqrt(Math.max(0, r * r - dy * dy))); }
    const wRow = w - inset * 2;
    if (wRow > 1) rects.push({ x: inset, y, width: wRow, height: 1 });
  }
  return rects;
}
function createWindow() {
  win = new BrowserWindow({
    width: 1440,
    height: 900,
    minWidth: 1100,
    minHeight: 700,
    frame: false,
    transparent: process.env.SH_TRANSPARENT !== '0',
    backgroundColor: '#00000000',
    backgroundMaterial: process.env.SH_ACRYLIC === '1' ? 'acrylic' : 'none',
    roundedCorners: true,
    hasShadow: false,
    show: true,
    paintWhenInitiallyHidden: true,
    webPreferences: {
      preload: require('path').join(__dirname, 'preload.js'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: false,
      // file:// 页面的 origin 是 "null"，后端 CORS 白名单是 ^http://(127.0.0.1|localhost):\d+$，
      // 匹配不到 null → 所有 /api/* 的 fetch 都会被浏览器拦掉（实测：pet/state、stats、healthz 全报
      // "No 'Access-Control-Allow-Origin' header"）。关掉 webSecurity 让渲染进程可以直连回环 API。
      // 备选（更严）：壳内起一个 127.0.0.1 静态服务加载页面，origin 变成 http://127.0.0.1:端口，
      // 走现有 CORS 白名单；要换走那条路，把下面这行删掉、改成 loadURL(本地服务地址)。
      webSecurity: false
    }
  });

  const applyShape = () => {
    try {
      if (process.platform !== 'win32' || !win || win.isDestroyed()) return;
      const b = win.getBounds();
      let scale = 1;
      try {
        const { screen } = require('electron');
        const d = screen.getDisplayMatching(b);
        scale = (d && d.scaleFactor) || 1;
      } catch (e) {}
      const wpx = Math.round(b.width * scale);
      const hpx = Math.round(b.height * scale);
      const rpx = Math.round(30 * scale);
      win.setShape(roundRectShape(wpx, hpx, rpx));
    } catch (e) {}
  };
  win.on('resize', applyShape);
  // 用户点了 X（或走 win:close）→ 只有这一种情况才允许收尾整套后台
  win.on('close', () => { userClosed = true; });
  let shapeTimer = null;
  win.on('move', () => { clearTimeout(shapeTimer); shapeTimer = setTimeout(applyShape, 220); });
  win.webContents.on('did-finish-load', applyShape);
  applyShape();

  win.center();

  const showFallback = (why) => {
    const tip = DEV_URL
      ? 'SHENYING_URL = ' + DEV_URL
      : '本地页面 = ' + WEB_INDEX;
    win.loadURL('data:text/html;charset=utf-8,' + encodeURIComponent(
      '<body style="font:15px/1.7 -apple-system,Segoe UI,Microsoft YaHei;padding:48px;color:#22252b;background:transparent">' +
      '<h2 style="margin:0 0 12px">页面没起来</h2>' +
      '<p style="color:#6b7079;margin:0 0 10px">' + (why || '') + '</p>' +
      '<p style="color:#9aa0a8;margin:0;font-size:13px">' + tip + '</p>' +
      '<p style="color:#9aa0a8;margin:6px 0 0;font-size:13px">后端 API：' + API_BASE + '</p></body>'));
  };

  if (DEV_URL) {
    win.loadURL(DEV_URL).catch(() => showFallback('连不上 SHENYING_URL。'));
  } else {
    // v= 启动时刻：file:// 的 index.html 也会被 Chromium 缓存，改了前端却看不到变化，
  // 每次都换一个 query 就永远吃新的（本地文件，重新解析的成本可以忽略）。
  win.loadFile(WEB_INDEX, { query: { bg: 'desktop', api: API_BASE, v: String(Date.now()) } })
      .catch(() => showFallback('找不到本地页面，先跑 npm run prepack 把 web\\ 复制进壳目录。'));
  }

  win.webContents.setWindowOpenHandler(({ url }) => {
    shell.openExternal(url);
    return { action: 'deny' };
  });

  // 冷启动自检：SHENYING_DIAG=1 时，页面加载完在渲染进程里跑一段探针，
  // 把结果写到 %TEMP%\shenying-shell-diag.json —— 打包版验收/联调不必靠肉眼。
  if (process.env.SHENYING_DIAG) {
    win.webContents.once('did-finish-load', () => {
      setTimeout(() => {
        win.webContents.executeJavaScript(`(async () => {
          const out = { href: location.href, title: document.title, origin: String(location.origin) };
          try {
            const secs = document.querySelectorAll('.pgsec');
            out.sections = secs.length;
            out.labels = Array.from(secs).map(s => s.getAttribute('data-label'));
            out.navCount = document.querySelectorAll('.m-item').length;
            out.petReady = document.querySelector('[data-pet-slot="main"]')?.getAttribute('data-pet-ready') || null;
          } catch (e) { out.domErr = String(e); }
          const probe = async (p) => {
            try {
              const r = await fetch('${API_BASE}' + p, { cache: 'no-store' });
              return r.status;
            } catch (e) { return 'ERR:' + (e && e.message || e); }
          };
          out.api = {
            healthz: await probe('/healthz'),
            stats: await probe('/api/stats?range=week'),
            qaHealth: await probe('/api/qa/health'),
            indexHtml: await probe('/index.html')
          };
          return out;
        })()`).then((v) => {
          try {
            require('fs').writeFileSync(
              require('path').join(require('os').tmpdir(), 'shenying-shell-diag.json'),
              JSON.stringify(v, null, 2), 'utf8');
          } catch (e) {}
        }).catch(() => {});
      }, 2500);
    });
  }
}

// 页面里的「实时画面」框原本只有一个空的 <video>，没有任何代码给它接流
// （index.html / monitor.html 里 getUserMedia/getDisplayMedia 只出现在说明文字里）。
// 这里把 Electron 的取流权限打通：页面调 getDisplayMedia() 时，本回调挑一个窗口源给它。
// 优先按标题里出现"腾讯会议"挑，其次第一个窗口，最后退到整屏。
// 想固定抓哪个窗口：set SHENYING_CAPTURE_TITLE=蒸汽机车的快速会议
const CAPTURE_TITLE = process.env.SHENYING_CAPTURE_TITLE || '';
let captureMode = process.env.SHENYING_CAPTURE_MODE || 'window';   // window | screen
let lastPickKey = '';
let loopbackWarned = false;   // audio: 'loopback' 不被支持时只喊一次
function installDisplayMediaHandler() {
  try {
    const { desktopCapturer, session, ipcMain } = require('electron');
    ipcMain.on('win:cap-mode', (_e, mode) => {
      captureMode = mode === 'screen' ? 'screen' : 'window';
      console.log('[capture] mode →', captureMode);
    });
    session.defaultSession.setDisplayMediaRequestHandler(async (_request, callback) => {
      let sources = [];
      try {
        sources = await desktopCapturer.getSources({
          types: ['window', 'screen'],
          thumbnailSize: { width: 0, height: 0 },
          fetchWindowIcons: false
        });
      } catch (e) {
        sources = [];
      }
      const byTitle = (list, needle) => list.find(
        (s) => needle && (s.name || '').includes(needle));
      // 自家窗口与系统壳不能当采集目标：12-13 现场日志里挑中的是 `DGBall`（球，60×60），
      // 预览直接 NotReadableError 再退回整屏。桌宠/壳/任务栏一律排掉，
      // 剩下的按"面积大优先"挑——标题撞不上腾讯会议时，这一步决定抓谁。
      // （`thumbnailSize` 传的是 0×0，拿不到尺寸，所以这里只做排除，不排序。）
      const SELF_OR_JUNK = /dualguard|dgball|program manager|任务栏|nvidia|amd software/i;
      const winSources = sources.filter((s) => s.id && s.id.startsWith('window:')
        && s.name && !SELF_OR_JUNK.test(s.name));
      let pick;
      if (captureMode === 'screen') {
        pick = sources.find((s) => s.id && s.id.startsWith('screen:')) || sources[0];
      } else {
        pick =
          byTitle(sources, CAPTURE_TITLE) ||
          byTitle(sources, '腾讯会议') ||
          sources.find((s) => /wemeet|腾讯会议/i.test(s.name || '')) ||
          winSources[0] ||
          sources.find((s) => s.id && s.id.startsWith('window:')) ||
          sources[0];
      }
      // 同一目标只打一次：窗口关掉后这个回调会被高频调用，日志会无限涨（第四轮 P1-5）
      const key = captureMode + '|' + (pick && pick.id) + '|' + (pick && pick.name);
      if (key !== lastPickKey) {
        lastPickKey = key;
        console.log('[capture] pick', captureMode, pick && pick.id, pick && pick.name);
      }
      if (!pick) { callback({}); return; }
      // 12-13：页面「共享屏幕」分支本来就是 `getDisplayMedia({audio:true})`，但这里只回
      // video，音轨被静默丢掉，于是页面只能退到默认麦克风（本机是 Steam 虚拟设备 = 数字静音
      // -180 dBFS）。Electron 在 Windows 上支持 `audio: 'loopback'`，直接把系统声音给它。
      // 老版本不支持时这个字段会被忽略/抛错，所以兜一层：失败退回纯视频，行为与以前一致。
      try {
        callback({ video: pick, audio: 'loopback' });
      } catch (e) {
        if (!loopbackWarned) {
          loopbackWarned = true;
          console.warn('[capture] audio loopback 不受支持，退回纯视频:', e && e.message);
        }
        callback({ video: pick });
      }
    }, { useSystemPicker: false });
  } catch (e) {
    // 老版本 Electron 没有这个 API：页面那边会一直是"画面未接入"，但不影响其它功能
    console.warn('[capture] setDisplayMediaRequestHandler 不可用:', e && e.message);
  }
}

app.whenReady().then(() => {
  // 先清缓存再载页面：否则改完前端要手动清 userData 才生效（12-10 踩过）
  try { require('electron').session.defaultSession.clearCache(); } catch (e) {}
  if (!hadLock) return;        // 第二个实例：交给已有窗口，自己直接退出
  installDisplayMediaHandler();
  createWindow();
  // 渲染进程的 console 默认只进 DevTools，排"画面接不上"这类问题时看不见。
  // 这里转发到主进程 stdout，起壳时重定向到文件就能查。
  try {
    if (win && win.webContents) {
      win.webContents.on('console-message', (_e, level, message, line, sourceId) => {
        console.log(`[renderer:${level}] ${message} (${sourceId || ''}:${line || 0})`);
      });
      win.webContents.on('did-fail-load', (_e, code, desc) => {
        console.log(`[shell] did-fail-load ${code} ${desc}`);
      });
    }
  } catch (e) {}
});
const { ipcMain } = require('electron');
ipcMain.on('win:minimize', () => win && win.minimize());
let prevBounds = null;

ipcMain.on('win:toggle-max', () => {
  if (!win) return;
  if (win.isMaximized()) {
    win.unmaximize();
    if (prevBounds) { try { win.setBounds(prevBounds); } catch (e) {} }
    prevBounds = null;
  } else {
    prevBounds = win.getBounds();          // 记住最大化之前的位置和大小
    win.maximize();
  }
});

// 把真实状态推给页面
function pushWinState(){
  if (!win) return;
  try { win.webContents.send('win:state', win.isMaximized() ? 'max' : 'normal'); } catch (e) {}
}
ipcMain.on('win:fullscreen', () => { if (!win) return; win.setFullScreen(!win.isFullScreen()); });
ipcMain.on('win:close', () => win && win.close());

app.on('window-all-closed', () => app.quit());
app.on('before-quit', stopBackend);
app.on('activate', () => { if (BrowserWindow.getAllWindows().length === 0) createWindow(); });

/* ---- 边缘拖拽改变窗口大小 ---- */
(function(){
  const { screen } = require('electron');
  let rz = null;
  const MINW = 900, MINH = 560;
  function stop(){ if (rz && rz.timer) clearInterval(rz.timer); rz = null; }
  ipcMain.on('win:resize-start', (e, dir) => {
    if (!win || win.isDestroyed()) return;
    stop();
    rz = { dir: String(dir || ''), b: win.getBounds(), p: screen.getCursorScreenPoint(), timer: null };
    rz.timer = setInterval(() => {
      if (!rz || !win || win.isDestroyed()) { stop(); return; }
      const c = screen.getCursorScreenPoint();
      const dx = c.x - rz.p.x, dy = c.y - rz.p.y;
      const b = rz.b;
      let x = b.x, y = b.y, w = b.width, h = b.height;
      if (rz.dir.indexOf('e') >= 0) w = Math.max(MINW, b.width + dx);
      if (rz.dir.indexOf('s') >= 0) h = Math.max(MINH, b.height + dy);
      if (rz.dir.indexOf('w') >= 0) { const nw = Math.max(MINW, b.width - dx); x = b.x + (b.width - nw); w = nw; }
      if (rz.dir.indexOf('n') >= 0) { const nh = Math.max(MINH, b.height - dy); y = b.y + (b.height - nh); h = nh; }
      if (w !== b.width || h !== b.height || x !== b.x || y !== b.y) win.setBounds({ x, y, width: w, height: h });
    }, 16);
  });
  ipcMain.on('win:resize-end', stop);
})();


// —— 状态同步（尽量早绑定）——
app.on('browser-window-created', (_, w) => {
  w.on('maximize', () => { try { w.webContents.send('win:state','max'); } catch (e) {} });
  w.on('unmaximize', () => { try { w.webContents.send('win:state','normal'); } catch (e) {} });
  w.on('enter-full-screen', () => { try { w.webContents.send('win:state','max'); } catch (e) {} });
  w.on('leave-full-screen', () => { try { w.webContents.send('win:state','normal'); } catch (e) {} });
});