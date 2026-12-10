const { app, BrowserWindow, ipcMain, screen, shell } = require('electron');
const path = require('path');
const fs = require('fs');
const DBG = path.join(__dirname, 'pet-debug.log');
function dbg(m){ if(!process.env.PET_DEBUG) return; try{ fs.appendFileSync(DBG, new Date().toISOString()+' '+m+'\n'); }catch(e){} }

// 兜底：某些宿主/IDE 会注入 ELECTRON_RUN_AS_NODE，导致打包后以纯 Node 模式启动、窗口不创建、秒退
if (process.env.ELECTRON_RUN_AS_NODE) {
  delete process.env.ELECTRON_RUN_AS_NODE;
}

const WIN_W = 440;
const WIN_H = 200;
const BALL_CX = 80;
const BALL_CY = 80;
const BALL_R = 56;
const SNAP = 12;

let win = null;
let bubbleOn = false;
let menuOn = false;

/* 把窗口裁成圆形（Windows 按矩形并集裁剪），这样 acrylic 只作用在球上 */
function circleRects(cx, cy, r, steps) {
  const out = [];
  for (let i = 0; i < steps; i++) {
    const y0 = cy - r + (2 * r * i) / steps;
    const y1 = cy - r + (2 * r * (i + 1)) / steps;
    const ym = (y0 + y1) / 2;
    const dx = Math.sqrt(Math.max(0, r * r - (ym - cy) * (ym - cy)));
    const w = Math.round(2 * dx);
    if (w < 2) continue;
    out.push({ x: Math.round(cx - dx), y: Math.round(y0), width: w, height: Math.max(1, Math.ceil(y1 - y0)) });
  }
  return out;
}
function applyShape() {
  if (!win || win.isDestroyed()) return;
  try {
    const rects = circleRects(BALL_CX, BALL_CY, BALL_R, BALL_R * 2);
    if (bubbleOn) rects.push({ x: 140, y: 10, width: WIN_W - 148, height: WIN_H - 20 });
    if (menuOn) rects.push({ x: 140, y: 10, width: WIN_W - 148, height: WIN_H - 20 });
    if (process.env.PET_SHAPE === '1') win.setShape(rects);   // 默认不裁圆：窗口保持方形，靠 CSS 画圆 + 鼠标穿透
  } catch (e) { dbg('setShape failed ' + e.message); }
}
let lastInsideState = false;
let menuOpen = false;

function createWindow() {
  win = new BrowserWindow({
    width: WIN_W,
    height: WIN_H,
    frame: false,
    transparent: true,
    resizable: false,
    movable: true,
    maximizable: false,
    minimizable: false,
    fullscreenable: false,
    alwaysOnTop: true,
    hasShadow: false,
    skipTaskbar: true,
    focusable: false,   // 不抢焦点：点击直接生效，且不打断用户当前窗口
    show: false,
    backgroundColor: '#00000000',
    backgroundMaterial: process.env.PET_ACRYLIC ? 'acrylic' : 'none',
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      contextIsolation: true,
      nodeIntegration: false,
      backgroundThrottling: false,
    },
  });

  win.setAlwaysOnTop(true, 'screen-saver');
  win.setVisibleOnAllWorkspaces(true, { visibleOnFullScreen: true });

  const isDemo = process.argv.includes('--demo');
  const q = { lens: process.env.PET_LENS || 'legacy' };
  if (isDemo) q.demo = 'loop';
  win.loadFile('pet.html', { query: q });

  // 页面就绪后才发状态：早发会被忽略（applyStatus 还没挂到 window 上）
  win.webContents.on('did-finish-load', () => {
    pageReady = true;
    if (pendingState) {
      sendState(pendingState);
      pendingState = null;
    }
  });

  win.on('closed', () => { pageReady = false; });

  win.on('move', () => { if (win && !win.isDestroyed()) win.webContents.send('pet:bounds', win.getBounds()); });

  win.once('ready-to-show', () => {
    win.showInactive();
    // 默认：球外点击穿透，但把 mousemove 转发给渲染进程，用于判断鼠标何时进入球内
    win.setIgnoreMouseEvents(true, { forward: true });
    applyShape();
  });

  // —— 光标轮询：不依赖 forward 事件，稳定判断「是否在球内 / 菜单内」——
  setInterval(() => {
    if (!win || win.isDestroyed()) return;
    const pt = screen.getCursorScreenPoint();
    const b = win.getBounds();
    const x = pt.x - b.x;
    const y = pt.y - b.y;
    const dx = x - BALL_CX, dy = y - BALL_CY;
    const inBall = dx * dx + dy * dy <= BALL_R * BALL_R;
    const inMenu = menuOpen && x >= 168 && x <= 372 && y >= 0 && y <= 170;
    const inside = inBall || inMenu;
    if (inside !== lastInsideState) {
      lastInsideState = inside;
      win.setIgnoreMouseEvents(!inside, { forward: true });
      dbg('inside=' + inside + ' x=' + x + ' y=' + y);
    }
  }, 90);
  win.on('moved', snapToEdge);
}

function snapToEdge() {
  if (!win || win.isDestroyed()) return;
  const b = win.getBounds();
  const work = screen.getDisplayMatching(b).workArea;
  let x = b.x;
  let y = b.y;

  if (Math.abs(b.x - work.x) < SNAP) x = work.x;
  if (Math.abs(b.y - work.y) < SNAP) y = work.y;
  if (Math.abs(b.x + b.width - (work.x + work.width)) < SNAP) x = work.x + work.width - b.width;
  if (Math.abs(b.y + b.height - (work.y + work.height)) < SNAP) y = work.y + work.height - b.height;

  if (x !== b.x || y !== b.y) win.setBounds({ x, y, width: b.width, height: b.height });
}

// 渲染进程根据“鼠标是否在球内 / 菜单是否打开”决定穿透
ipcMain.on('pet:set-ignore', (_e, ignore) => {
  if (!win || win.isDestroyed()) return;
  win.setIgnoreMouseEvents(!!ignore, { forward: true });
});

// 右键菜单改为页面内的玻璃面板：主进程只负责把点击位置告诉渲染进程
ipcMain.on('pet:context-menu', () => { menuOpen = true; dbg('context-menu ipc'); if (win && !win.isDestroyed()) win.webContents.send('pet:menu'); });
ipcMain.on('pet:menu-state', (_e, open) => { menuOpen = !!open; });
ipcMain.on('pet:move-by', (_e, d) => {
  if (!win || win.isDestroyed() || !d) return;
  if (!Number.isFinite(d.dx) || !Number.isFinite(d.dy)) return;
  if (Math.abs(d.dx) > 200 || Math.abs(d.dy) > 200) return;
  const b = win.getBounds();
  win.setBounds({ x: Math.round(b.x + d.dx), y: Math.round(b.y + d.dy), width: b.width, height: b.height });
});

ipcMain.on('pet:quit', () => app.quit());

function sendState(state) {
  if (win && !win.isDestroyed()) win.webContents.send('pet:set-state', state);
}

/* ---- 状态源：轮询服务端 /api/pet/state ----------------------------------
 * 桌宠进程不自己判真假，只负责"把服务端算好的状态画出来"。
 * 服务端 PetHub.snapshot() 已经处理了过期（>30s 自动回落 idle + 暂时没在听），
 * 所以这里不需要再判 stale，原样转发即可。
 *
 * 环境变量：
 *   PET_STATE_URL   默认 http://127.0.0.1:8000/api/pet/state
 *   PET_STATE_TOKEN 鉴权令牌，默认读 SHENYING_TOKEN / SHENYING_API_KEY，再退回 dev-token
 *   PET_POLL_MS     轮询间隔，默认 700ms（状态切换本身有 0.32s 过渡，再快没意义）
 */
const STATE_URL = process.env.PET_STATE_URL || 'http://127.0.0.1:8000/api/pet/state';
const STATE_TOKEN = process.env.PET_STATE_TOKEN
  || process.env.SHENYING_TOKEN
  || process.env.SHENYING_API_KEY
  || 'dev-token';
const POLL_MS = Math.max(200, Number(process.env.PET_POLL_MS || 700));

let pollTimer = null;
let pageReady = false;
let pendingState = null;
let lastSig = '';

function stateSig(s) {
  if (!s || typeof s !== 'object') return '';
  return [s.status, s.message, s.message_level, s.stale ? 1 : 0].join('|');
}

function pushState(s) {
  if (!s || typeof s !== 'object') return;
  // 不做去重：页面自己有 6~15s 回落定时器，若我们在服务端仍说 alert 时因"签名没变"而不推，
  // 球就会自己滑回 idle 然后一直停在那儿（服务端 30s stale 才是唯一权威）。
  lastSig = stateSig(s);
  if (pageReady) sendState(s);
  else pendingState = s;                // 页面还没加载完，先攒着
}

async function pollState() {
  try {
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), Math.min(2000, POLL_MS * 2));
    let res;
    try {
      res = await fetch(STATE_URL, {
        headers: { Authorization: 'Bearer ' + STATE_TOKEN },
        signal: ctrl.signal
      });
    } finally {
      clearTimeout(timer);
    }
    if (!res.ok) { dbg('pet state http ' + res.status); return; }
    pushState(await res.json());
  } catch (e) {
    // 服务端没起是常态（用户只看球），不弹窗、不打扰，只记日志
    dbg('pet state poll: ' + (e && e.message ? e.message : e));
  }
}

function startStatePolling() {
  if (pollTimer) return;
  pollState();
  pollTimer = setInterval(pollState, POLL_MS);
}

app.whenReady().then(() => {
  createWindow();
  startStatePolling();
  app.on('activate', () => {
    if (BrowserWindow.getAllWindows().length === 0) createWindow();
  });
});

app.on('before-quit', () => {
  if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
});

app.on('window-all-closed', () => app.quit());

/* ---- 屏幕捕获：给液体玻璃提供真实桌面像素 ---- */
const { desktopCapturer } = require('electron');

ipcMain.handle('capture:source', async () => {
  try {
    const primary = screen.getPrimaryDisplay();
    const sources = await desktopCapturer.getSources({
      types: ['screen'],
      thumbnailSize: { width: 0, height: 0 }
    });
    const target = sources.find(s => String(s.display_id) === String(primary.id)) || sources[0];
    if (!target) return null;
    return {
      id: target.id,
      screen: {
        x: primary.bounds.x,
        y: primary.bounds.y,
        width: primary.size.width,
        height: primary.size.height,
        scale: primary.scaleFactor
      }
    };
  } catch (e) {
    return null;
  }
});

ipcMain.on('pet:log', (_e, msg) => { try { require('fs').appendFileSync(require('path').join(__dirname, 'lens-debug.log'), String(msg) + '\r\n'); } catch (e) {} });

ipcMain.on('pet:chrome', (_e, s) => {
  if (!s) return;
  bubbleOn = !!s.bubble;
  menuOn = !!s.menu;
  applyShape();
});

ipcMain.handle('capture:thumb', async (_e, rect) => {
  try {
    const d = screen.getPrimaryDisplay();
    const sw = Math.round(d.size.width * d.scaleFactor);
    const sh = Math.round(d.size.height * d.scaleFactor);
    const TW = 900, TH = Math.round(TW * sh / sw);
    const sources = await desktopCapturer.getSources({ types: ['screen'], thumbnailSize: { width: TW, height: TH } });
    const src = sources.find(s => String(s.display_id) === String(d.id)) || sources[0];
    const x = Math.max(0, Math.min(sw - 1, Math.round(rect.x)));
    const y = Math.max(0, Math.min(sh - 1, Math.round(rect.y)));
    const w = Math.max(8, Math.round(rect.w));
    const h = Math.max(8, Math.round(rect.h));
    const k = TW / sw;
    const crop = src.thumbnail.crop({
      x: Math.round(x * k), y: Math.round(y * k),
      width: Math.min(Math.round(w * k), Math.round(TW - x * k)),
      height: Math.min(Math.round(h * k), Math.round(TH - y * k))
    });
    return crop.toDataURL();
  } catch (e) { return null; }
});

ipcMain.handle('win:bounds', () => {
  if (!win || win.isDestroyed()) return null;
  const b = win.getBounds();
  return { x: b.x, y: b.y, width: b.width, height: b.height };
});
