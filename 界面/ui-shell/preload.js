const { contextBridge, ipcRenderer } = require('electron');
contextBridge.exposeInMainWorld('shellAPI', {
  minimize: () => ipcRenderer.send('win:minimize'),
  toggleMax: () => ipcRenderer.send('win:toggle-max'),
  fullscreen: () => ipcRenderer.send('win:fullscreen'),
  close: () => ipcRenderer.send('win:close'),
  startResize: (dir) => ipcRenderer.send('win:resize-start', dir),
  endResize: () => ipcRenderer.send('win:resize-end'),
  onWinState: (cb) => ipcRenderer.on('win:state', (_, s) => cb(s)),
  // 取流源切换：window=按标题抓窗口（默认），screen=抓整屏。
  // 窗口源在某些情况下会 NotReadableError（窗口最小化/被 DWM 合成丢弃），这时退整屏。
  capSetMode: (mode) => ipcRenderer.send('win:cap-mode', mode)
});