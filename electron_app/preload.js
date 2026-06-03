const { contextBridge, ipcRenderer } = require('electron');
contextBridge.exposeInMainWorld('huanyu', {
  getState: () => ipcRenderer.invoke('get-state'),
  saveConfig: (data) => ipcRenderer.invoke('save-config', data),
  pickFile: () => ipcRenderer.invoke('pick-file'),
  pickImages: () => ipcRenderer.invoke('pick-images'),
  pickDir: () => ipcRenderer.invoke('pick-dir'),
  openDir: (p) => ipcRenderer.invoke('open-dir', p),
  importExcel: (data) => ipcRenderer.invoke('import-excel', data),
  startBatch: (data) => ipcRenderer.invoke('start-batch', data),
  startManual: (data) => ipcRenderer.invoke('start-manual', data),
  stop: () => ipcRenderer.invoke('stop'),
  testConnection: () => ipcRenderer.invoke('test-connection'),
  onState: (cb) => ipcRenderer.on('state', (e, s) => cb(s)),
});
