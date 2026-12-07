const { contextBridge, ipcRenderer } = require('electron');
contextBridge.exposeInMainWorld('shellAPI', {
  minimize: () => ipcRenderer.send('win:minimize'),
  toggleMax: () => ipcRenderer.send('win:toggle-max'),
  fullscreen: () => ipcRenderer.send('win:fullscreen'),
  close: () => ipcRenderer.send('win:close')
});