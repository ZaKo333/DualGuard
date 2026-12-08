const { contextBridge, ipcRenderer } = require('electron');
contextBridge.exposeInMainWorld('shellAPI', {
  minimize: () => ipcRenderer.send('win:minimize'),
  toggleMax: () => ipcRenderer.send('win:toggle-max'),
  fullscreen: () => ipcRenderer.send('win:fullscreen'),
  close: () => ipcRenderer.send('win:close'),
  startResize: (dir) => ipcRenderer.send('win:resize-start', dir),
  endResize: () => ipcRenderer.send('win:resize-end'),
  onWinState: (cb) => ipcRenderer.on('win:state', (_, s) => cb(s))
});