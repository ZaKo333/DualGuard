const { app, BrowserWindow, shell } = require('electron');

const SERVER = process.env.SHENYING_URL || 'http://127.0.0.1:8000/?bg=desktop';
let win = null;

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
    transparent: process.env.SH_TRANSPARENT === '1',
    backgroundColor: '#00000000',
    backgroundMaterial: process.env.SH_ACRYLIC === '0' ? 'none' : 'acrylic',
    roundedCorners: true,
    hasShadow: false,
    show: true,
    paintWhenInitiallyHidden: true,
    webPreferences: {
      preload: require('path').join(__dirname, 'preload.js'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: false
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
  let shapeTimer = null;
  win.on('move', () => { clearTimeout(shapeTimer); shapeTimer = setTimeout(applyShape, 220); });
  win.webContents.on('did-finish-load', applyShape);
  applyShape();

  try { require('electron').session.defaultSession.clearCache(); } catch (e) {}
  win.center();
  win.loadURL(SERVER).catch(() => {
    win.loadURL('data:text/html;charset=utf-8,' + encodeURIComponent(
      '<body style="font:15px/1.7 -apple-system,Segoe UI,Microsoft YaHei;padding:48px;color:#22252b;background:transparent">' +
      '<h2 style="margin:0 0 12px">没连上鉴真服务</h2>' +
      '<p style="color:#6b7079;margin:0">请先启动 <b>ShenYingServer.exe</b>（默认 http://127.0.0.1:8000），再打开这个窗口。</p></body>'));
  });

  win.webContents.setWindowOpenHandler(({ url }) => {
    shell.openExternal(url);
    return { action: 'deny' };
  });
}

app.whenReady().then(createWindow);
const { ipcMain } = require('electron');
ipcMain.on('win:minimize', () => win && win.minimize());
ipcMain.on('win:toggle-max', () => { if (!win) return; win.isMaximized() ? win.unmaximize() : win.maximize(); });
ipcMain.on('win:fullscreen', () => { if (!win) return; win.setFullScreen(!win.isFullScreen()); });
ipcMain.on('win:close', () => win && win.close());

app.on('window-all-closed', () => app.quit());
app.on('activate', () => { if (BrowserWindow.getAllWindows().length === 0) createWindow(); });