const { contextBridge, ipcRenderer } = require('electron');
contextBridge.exposeInMainWorld('petAPI', {
  setIgnore: (v) => ipcRenderer.send('pet:set-ignore', !!v),
  moveBy: (dx, dy) => ipcRenderer.send('pet:move-by', { dx, dy }),
  contextMenu: () => ipcRenderer.send('pet:context-menu'),
  setMenuOpen: (open) => ipcRenderer.send('pet:menu-state', !!open),
  onMenu: (cb) => ipcRenderer.on('pet:menu', () => cb()),
  onState: (cb) => ipcRenderer.on('pet:set-state', (_e, s) => cb(s)),
  quit: () => ipcRenderer.send('pet:quit'),
  log: (m) => ipcRenderer.send('pet:log', m)
});
contextBridge.exposeInMainWorld('captureAPI', {
  source: () => ipcRenderer.invoke('capture:source'),
  bounds: () => ipcRenderer.invoke('win:bounds'),
  onBounds: (cb) => ipcRenderer.on('pet:bounds', (_e, b) => cb(b)),
  thumb: (rect) => ipcRenderer.invoke('capture:thumb', rect),
  setChrome: (s) => ipcRenderer.send('pet:chrome', s)
});