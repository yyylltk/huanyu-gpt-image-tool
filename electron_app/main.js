const { app, BrowserWindow, ipcMain, dialog, shell, Menu } = require('electron');
const path = require('path');
const fs = require('fs');
const fsp = require('fs/promises');
const https = require('https');
const http = require('http');
const { spawn } = require('child_process');

const APP_NAME = '寰宇GPT做图工具';
const USER_AGENT = 'HuanyuGPTImageTool/3.0.6';
const DEFAULT_MODEL_NAME = 'gpt-image-2';
const MODEL_OPTIONS = ['gpt-image-2'];
const DEFAULT_OUTPUT_DIR = path.join(app.getPath('desktop'), '寰宇GPT做图输出');
const DEFAULT_MAX_CONCURRENCY = 10;
const CONFIG_PATH = path.join(app.getPath('userData'), 'config.json');
const IMAGE_EXTS = new Set(['.png','.jpg','.jpeg','.webp','.gif','.bmp','.tif','.tiff']);

let mainWindow = null;
let tasks = [];
let logs = [];
let running = false;
let stopRequested = false;
let progress = 0;
let lastError = '';
let config = loadConfig();

function log(msg) {
  const line = `[${new Date().toLocaleTimeString('zh-CN', { hour12: false })}] ${msg}`;
  console.log(line);
  logs.push(line);
  if (logs.length > 1000) logs.splice(0, 200);
  safeSend('state', getState());
}
function safeSend(channel, data) {
  if (mainWindow && !mainWindow.isDestroyed()) mainWindow.webContents.send(channel, data);
}
function normalizeBaseUrl(url) {
  url = String(url || '').trim();
  if (!url) return '';
  if (!/^https?:\/\//i.test(url)) url = 'https://' + url;
  return url.replace(/\/+$/, '');
}
function ensureDir(p) { fs.mkdirSync(p, { recursive: true }); return p; }
function loadConfig() {
  const base = { baseUrl: '', apiKey: '', modelName: DEFAULT_MODEL_NAME, outputDir: DEFAULT_OUTPUT_DIR, pollInterval: 6, pollTimeout: 1800, maxConcurrency: DEFAULT_MAX_CONCURRENCY };
  try {
    if (fs.existsSync(CONFIG_PATH)) Object.assign(base, JSON.parse(fs.readFileSync(CONFIG_PATH, 'utf8')));
  } catch {}
  base.baseUrl = normalizeBaseUrl(base.baseUrl);
  base.modelName = normalizeModelName(base.modelName);
  base.maxConcurrency = Math.max(1, Math.min(50, Number(base.maxConcurrency) || DEFAULT_MAX_CONCURRENCY));
  if (!base.outputDir) base.outputDir = DEFAULT_OUTPUT_DIR;
  return base;
}
function normalizeModelName(modelName) {
  modelName = String(modelName || '').trim();
  if (!modelName) return DEFAULT_MODEL_NAME;
  if (modelName === 'gpt-image2') return 'gpt-image-2';
  return MODEL_OPTIONS.includes(modelName) ? modelName : DEFAULT_MODEL_NAME;
}
function saveConfig(next) {
  config = { ...config, ...next };
  config.baseUrl = normalizeBaseUrl(config.baseUrl);
  config.modelName = normalizeModelName(config.modelName);
  config.pollInterval = Number(config.pollInterval) || 6;
  config.pollTimeout = Number(config.pollTimeout) || 1800;
  config.maxConcurrency = Math.max(1, Math.min(50, Number(config.maxConcurrency) || DEFAULT_MAX_CONCURRENCY));
  if (!config.outputDir) config.outputDir = DEFAULT_OUTPUT_DIR;
  fs.mkdirSync(path.dirname(CONFIG_PATH), { recursive: true });
  fs.writeFileSync(CONFIG_PATH, JSON.stringify(config, null, 2));
  return config;
}
function getState() { return { config, tasks, logs, running, progress, lastError, modelName: normalizeModelName(config.modelName), modelOptions: MODEL_OPTIONS }; }
function sanitizeFilename(name, fallback='image') {
  name = String(name || '').trim().replace(/[\\/:*?"<>|\x00-\x1f]/g, '_').replace(/\s+/g, ' ').replace(/[ .]+$/g, '');
  if (!name) name = fallback;
  return name.slice(0, 160);
}
function uniquePath(dir, stem, ext) {
  ensureDir(dir);
  stem = sanitizeFilename(stem);
  if (!ext.startsWith('.')) ext = '.' + ext;
  let p = path.join(dir, stem + ext);
  if (!fs.existsSync(p)) return p;
  for (let i = 2; ; i++) {
    p = path.join(dir, `${stem}_${i}${ext}`);
    if (!fs.existsSync(p)) return p;
  }
}
function mimeFromPath(p) {
  const e = path.extname(p).toLowerCase();
  if (e === '.jpg' || e === '.jpeg') return 'image/jpeg';
  if (e === '.webp') return 'image/webp';
  if (e === '.gif') return 'image/gif';
  if (e === '.bmp') return 'image/bmp';
  if (e === '.tif' || e === '.tiff') return 'image/tiff';
  return 'image/png';
}
function extFromMime(mime) {
  mime = String(mime || '').toLowerCase();
  return ({ 'image/png': '.png', 'image/jpeg': '.jpg', 'image/jpg': '.jpg', 'image/webp': '.webp', 'image/gif': '.gif', 'image/bmp': '.bmp', 'image/tiff': '.tiff' })[mime] || null;
}
function humanizeApiValue(v) {
  if (v == null || v === '') return '';
  if (typeof v === 'string') return v;
  if (typeof v === 'number' || typeof v === 'boolean') return String(v);
  if (Array.isArray(v)) return v.map(humanizeApiValue).filter(Boolean).join('；');
  if (typeof v === 'object') {
    const nested = v.message || v.msg || v.detail || v.reason || v.error_description;
    if (nested) return humanizeApiValue(nested);
    try { return JSON.stringify(v).slice(0, 800); } catch {}
  }
  return String(v);
}
function apiErrorText(parsed, text='') {
  if (parsed && typeof parsed === 'object') {
    const direct = humanizeApiValue(parsed.message || parsed.msg || parsed.detail || parsed.reason || parsed.error_description);
    if (direct) return direct;
    const err = humanizeApiValue(parsed.error || parsed.errors);
    if (err) return err;
    return humanizeApiValue(parsed);
  }
  return String(text || '').slice(0, 800);
}
async function dataUrlFromFile(p) {
  const stat = await fsp.stat(p);
  const mb = stat.size / 1024 / 1024;
  if (mb > 15) throw new Error(`参考图过大：${path.basename(p)}（${mb.toFixed(2)} MB），最大 15 MB`);
  const b = await fsp.readFile(p);
  return `data:${mimeFromPath(p)};base64,${b.toString('base64')}`;
}
function aspectToSize(aspect) {
  const a = String(aspect || 'auto').trim();
  if (a === '1:1') return '1024x1024';
  if (a === '16:9' || a === '3:2' || a === '4:3') return '1536x1024';
  if (a === '9:16' || a === '2:3' || a === '3:4') return '1024x1536';
  return 'auto';
}
function requestJson(method, url, headers={}, body=null, timeout=30000) {
  return new Promise((resolve, reject) => {
    const u = new URL(url);
    const lib = u.protocol === 'https:' ? https : http;
    const data = body == null ? null : Buffer.from(JSON.stringify(body));
    const req = lib.request({
      method, hostname: u.hostname, port: u.port || (u.protocol === 'https:' ? 443 : 80), path: u.pathname + u.search,
      headers: { 'User-Agent': USER_AGENT, Accept: 'application/json', ...headers, ...(data ? { 'Content-Type': 'application/json', 'Content-Length': data.length } : {}) },
      timeout, rejectUnauthorized: false,
    }, res => {
      const chunks=[]; res.on('data', c=>chunks.push(c)); res.on('end',()=>{
        const text = Buffer.concat(chunks).toString('utf8');
        let parsed = text;
        try { parsed = text ? JSON.parse(text) : {}; } catch {}
        if (res.statusCode < 200 || res.statusCode >= 300) {
          let msg = `HTTP ${res.statusCode}`;
          const detail = apiErrorText(parsed, text);
          if (detail) msg += ': ' + detail;
          reject(new Error(msg));
        } else resolve(parsed);
      });
    });
    req.on('error', reject);
    req.on('timeout', () => { req.destroy(); reject(new Error('请求超时')); });
    if (data) req.write(data);
    req.end();
  });
}
function sleep(ms) { return new Promise(r => setTimeout(r, ms)); }
async function requestJsonWithRetry(method, url, headers={}, body=null, timeout=30000) {
  const retryStatus = /HTTP (429|502|503|504)\b/;
  let lastErr = null;
  for (let attempt = 1; attempt <= 3; attempt++) {
    try {
      return await requestJson(method, url, headers, body, timeout);
    } catch (err) {
      lastErr = err;
      const msg = err.message || String(err);
      if (attempt >= 3 || !retryStatus.test(msg)) throw err;
      const wait = attempt === 1 ? 5000 : 12000;
      log(`⚠️ 供应商临时不可用，${Math.round(wait / 1000)} 秒后重试 ${attempt + 1}/3：${msg}`);
      await sleep(wait);
    }
  }
  throw lastErr;
}
function multipartBody(fields, files=[]) {
  const boundary = '----HuanyuGPTImageTool' + Date.now().toString(16) + Math.random().toString(16).slice(2);
  const chunks = [];
  const push = (x) => chunks.push(Buffer.isBuffer(x) ? x : Buffer.from(String(x)));
  for (const [name, value] of Object.entries(fields)) {
    if (value == null || value === '') continue;
    push(`--${boundary}\r\nContent-Disposition: form-data; name="${name}"\r\n\r\n${value}\r\n`);
  }
  for (const file of files) {
    const field = file.field || 'image[]';
    const filename = path.basename(file.path);
    const mime = mimeFromPath(file.path);
    push(`--${boundary}\r\nContent-Disposition: form-data; name="${field}"; filename="${filename}"\r\nContent-Type: ${mime}\r\n\r\n`);
    chunks.push(file.buffer);
    push('\r\n');
  }
  push(`--${boundary}--\r\n`);
  return { boundary, data: Buffer.concat(chunks) };
}
function requestMultipart(method, url, headers={}, fields={}, files=[], timeout=180000) {
  return new Promise((resolve, reject) => {
    const u = new URL(url);
    const lib = u.protocol === 'https:' ? https : http;
    const { boundary, data } = multipartBody(fields, files);
    const req = lib.request({
      method, hostname: u.hostname, port: u.port || (u.protocol === 'https:' ? 443 : 80), path: u.pathname + u.search,
      headers: { 'User-Agent': USER_AGENT, Accept: 'application/json', ...headers, 'Content-Type': `multipart/form-data; boundary=${boundary}`, 'Content-Length': data.length },
      timeout, rejectUnauthorized: false,
    }, res => {
      const chunks=[]; res.on('data', c=>chunks.push(c)); res.on('end',()=>{
        const text = Buffer.concat(chunks).toString('utf8');
        let parsed = text;
        try { parsed = text ? JSON.parse(text) : {}; } catch {}
        if (res.statusCode < 200 || res.statusCode >= 300) {
          let msg = `HTTP ${res.statusCode}`;
          const detail = apiErrorText(parsed, text);
          if (detail) msg += ': ' + detail;
          reject(new Error(msg));
        } else resolve(parsed);
      });
    });
    req.on('error', reject);
    req.on('timeout', () => { req.destroy(); reject(new Error('请求超时')); });
    req.write(data);
    req.end();
  });
}
async function requestMultipartWithRetry(method, url, headers={}, fields={}, files=[], timeout=180000) {
  const retryStatus = /HTTP (429|502|503|504)\b|请求超时/;
  let lastErr = null;
  for (let attempt = 1; attempt <= 3; attempt++) {
    try {
      return await requestMultipart(method, url, headers, fields, files, timeout);
    } catch (err) {
      lastErr = err;
      const msg = err.message || String(err);
      if (attempt >= 3 || !retryStatus.test(msg)) throw err;
      const wait = attempt === 1 ? 5000 : 12000;
      log(`⚠️ 供应商临时不可用，${Math.round(wait / 1000)} 秒后重试 ${attempt + 1}/3：${msg}`);
      await sleep(wait);
    }
  }
  throw lastErr;
}
class ApiClient {
  constructor(cfg) {
    this.baseUrl = normalizeBaseUrl(cfg.baseUrl);
    this.apiKey = String(cfg.apiKey || '').trim();
    this.modelName = normalizeModelName(cfg.modelName);
    if (!this.baseUrl) throw new Error('请先填写供应商地址');
    if (!this.apiKey) throw new Error('请先填写 API Key');
  }
  async submit(prompt, aspect='auto', refPaths=[]) {
    const refs = refPaths || [];
    if (refs.length) {
      const files = [];
      for (const p of refs) {
        const stat = await fsp.stat(p);
        const mb = stat.size / 1024 / 1024;
        if (mb > 15) throw new Error(`参考图过大：${path.basename(p)}（${mb.toFixed(2)} MB），最大 15 MB`);
        files.push({ field: 'image[]', path: p, buffer: await fsp.readFile(p) });
      }
      const fields = { model: this.modelName, prompt, size: aspectToSize(aspect) };
      return requestMultipartWithRetry('POST', `${this.baseUrl}/v1/images/edits`, { Authorization: `Bearer ${this.apiKey}` }, fields, files, 180000);
    }
    const payload = { model: this.modelName, prompt, size: aspectToSize(aspect) };
    return requestJsonWithRetry('POST', `${this.baseUrl}/v1/images/generations`, { Authorization: `Bearer ${this.apiKey}` }, payload, 180000);
  }
  query(taskId) { return requestJsonWithRetry('GET', `${this.baseUrl}/v1/videos/${encodeURIComponent(taskId)}`, { Authorization: `Bearer ${this.apiKey}` }, null, 30000); }
  async download(url, outDir, stem) {
    if (url.startsWith('data:image/')) {
      const [head, b64] = url.split(',', 2);
      const mime = head.replace('data:', '').split(';')[0];
      const target = uniquePath(outDir, stem, extFromMime(mime) || '.png');
      await fsp.writeFile(target, Buffer.from(b64, 'base64'));
      return target;
    }
    return new Promise((resolve, reject) => {
      const u = new URL(url); const lib = u.protocol === 'https:' ? https : http;
      const req = lib.get({ hostname: u.hostname, port: u.port || (u.protocol === 'https:' ? 443 : 80), path: u.pathname + u.search, headers: { 'User-Agent': USER_AGENT }, rejectUnauthorized: false, timeout: 120000 }, res => {
        const chunks=[]; res.on('data', c=>chunks.push(c)); res.on('end', async()=>{
          if (res.statusCode < 200 || res.statusCode >= 300) return reject(new Error(`下载失败 HTTP ${res.statusCode}`));
          const ct = String(res.headers['content-type'] || '').split(';')[0].toLowerCase();
          let ext = extFromMime(ct) || path.extname(u.pathname).toLowerCase() || '.png';
          if (!IMAGE_EXTS.has(ext)) ext = '.png';
          const target = uniquePath(outDir, stem, ext);
          await fsp.writeFile(target, Buffer.concat(chunks));
          resolve(target);
        });
      });
      req.on('error', reject); req.on('timeout', () => { req.destroy(); reject(new Error('下载超时')); });
    });
  }
}
function findFirst(obj, keys) {
  keys = new Set(keys.map(k => k.toLowerCase()));
  if (Array.isArray(obj)) { for (const x of obj) { const r = findFirst(x, [...keys]); if (r != null && r !== '') return r; } }
  else if (obj && typeof obj === 'object') {
    for (const [k,v] of Object.entries(obj)) if (keys.has(k.toLowerCase()) && v != null && v !== '') return v;
    for (const v of Object.values(obj)) { const r = findFirst(v, [...keys]); if (r != null && r !== '') return r; }
  }
  return null;
}
function extractTaskId(resp) { const v = findFirst(resp, ['id','task_id','taskId','videoId','video_id']); return v == null ? null : String(v); }
function extractStatus(resp) { const v = findFirst(resp, ['status','state']); return v == null ? '' : String(v).toLowerCase(); }
function doneStatus(s) { return ['completed','succeeded','success','done','finished'].includes(s); }
function failStatus(s) { return ['failed','failure','error','cancelled','canceled','expired'].includes(s); }
function collectUrls(obj) {
  const urls=[]; const urlKeys = new Set(['url','image_url','imageUrl','video_url','videoUrl','download_url','downloadUrl']); const b64Keys = new Set(['b64_json','base64','image_base64']);
  const walk = x => {
    if (Array.isArray(x)) x.forEach(walk);
    else if (x && typeof x === 'object') for (const [k,v] of Object.entries(x)) {
      if (v == null || v === '') continue;
      if (urlKeys.has(k) && typeof v === 'string') urls.push(v);
      else if (b64Keys.has(k) && typeof v === 'string') urls.push(v.startsWith('data:image/') ? v : 'data:image/png;base64,' + v);
      else if (k === 'links' && v && typeof v === 'object') Object.values(v).forEach(vv => { if (typeof vv === 'string' && vv) urls.push(vv); });
      else walk(v);
    }
  };
  walk(obj); return [...new Set(urls)];
}
async function submitAndDownload(client, item, outDir, stem) {
  const resp = await client.submit(item.prompt, item.aspect || 'auto', item.refPaths || []);
  let urls = collectUrls(resp);
  if (urls[0]) return { file: await client.download(urls[0], outDir, stem), taskId: extractTaskId(resp) };
  const taskId = extractTaskId(resp);
  if (!taskId) throw new Error('响应中没有任务ID或图片链接');
  item.taskIds = item.taskIds || []; item.taskIds.push(taskId);
  log(`🕒 任务ID：${taskId}，等待生成...`);
  const start = Date.now();
  const interval = Math.max(2, Number(config.pollInterval) || 6) * 1000;
  const timeout = Math.max(60, Number(config.pollTimeout) || 1800) * 1000;
  while (!stopRequested) {
    if (Date.now() - start > timeout) throw new Error(`等待超过 ${Math.round(timeout/1000)} 秒，任务ID：${taskId}`);
    const q = await client.query(taskId);
    const st = extractStatus(q);
    urls = collectUrls(q);
    if (urls[0]) return { file: await client.download(urls[0], outDir, stem), taskId };
    if (doneStatus(st)) throw new Error('任务已完成，但响应中没有图片链接');
    if (failStatus(st)) throw new Error(humanizeApiValue(findFirst(q, ['error','message'])) || '任务失败');
    await new Promise(r => setTimeout(r, interval));
  }
  throw new Error('已停止');
}
async function runBatch(outDir) {
  running = true; stopRequested = false; progress = 0; lastError = ''; safeSend('state', getState());
  try {
    const client = new ApiClient(config);
    outDir = ensureDir(outDir || config.outputDir || DEFAULT_OUTPUT_DIR);
    const expanded=[];
    tasks.forEach((t, idx) => { if (!t.error) for (let i=1; i<=Math.max(1, Number(t.repeat)||1); i++) expanded.push({ idx, t, repeatIdx: i }); });
    if (!expanded.length) throw new Error('没有可提交的任务');
    const maxConcurrency = Math.max(1, Math.min(50, Number(config.maxConcurrency) || DEFAULT_MAX_CONCURRENCY, expanded.length));
    log(`🚀 开始批量提交：${expanded.length} 个生成请求，并发 ${maxConcurrency}`);
    let done = 0;
    let cursor = 0;
    const nextJob = () => {
      if (stopRequested) return null;
      if (cursor >= expanded.length) return null;
      const pos = cursor++;
      return { pos, ...expanded[pos] };
    };
    const worker = async (workerId) => {
      while (!stopRequested) {
        const job = nextJob();
        if (!job) break;
        const { pos, t, repeatIdx } = job;
        t.status = `生成中 ${repeatIdx}/${t.repeat}`; t.error = ''; safeSend('state', getState());
        log(`📤 [${pos+1}/${expanded.length}] 并发${workerId} 行 ${t.rowNo}，输出名：${t.nameStem}`);
        try {
          const { file } = await submitAndDownload(client, t, outDir, t.nameStem);
          t.outputs = t.outputs || []; t.outputs.push(file); t.status = '已完成';
          log(`✅ [${pos+1}/${expanded.length}] 已下载：${path.basename(file)}`);
        } catch (e) {
          t.status = '失败'; t.error = e.message || String(e); log(`❌ [${pos+1}/${expanded.length}] 失败：${t.error}`);
        } finally {
          done++; progress = done / expanded.length * 100; safeSend('state', getState());
        }
      }
    };
    await Promise.all(Array.from({ length: maxConcurrency }, (_, i) => worker(i + 1)));
    log(stopRequested ? '⏹️ 批量已停止' : '🎉 批量完成');
  } catch (e) { lastError = e.message || String(e); log('❌ 批量异常：' + lastError); }
  finally { running = false; safeSend('state', getState()); }
}
async function runManual({ prompt, aspect, refs, outputDir }) {
  running = true; stopRequested = false; progress = 0; lastError = ''; safeSend('state', getState());
  try {
    const client = new ApiClient(config);
    const outDir = ensureDir(outputDir || config.outputDir || DEFAULT_OUTPUT_DIR);
    const stem = sanitizeFilename(refs && refs[0] ? path.basename(refs[0], path.extname(refs[0])) : 'manual_' + new Date().toISOString().replace(/[:.]/g, '-'));
    log(`📤 手动提交：参考图 ${refs.length} 张，输出名：${stem}`);
    const { file } = await submitAndDownload(client, { prompt, aspect, refPaths: refs }, outDir, stem);
    progress = 100; log(`✅ 手动任务完成：${file}`);
  } catch (e) { lastError = e.message || String(e); log('❌ 手动任务失败：' + lastError); }
  finally { running = false; safeSend('state', getState()); }
}
function parseExcel(excelPath, imageDir) {
  return new Promise((resolve, reject) => {
    const py = process.env.PYTHON || '/usr/bin/python3';
    const script = path.join(__dirname, 'parse_xlsx.py');
    const child = spawn(py, [script, excelPath, imageDir || '']);
    let out='', err='';
    child.stdout.on('data', d => out += d);
    child.stderr.on('data', d => err += d);
    child.on('close', code => {
      try {
        const parsed = JSON.parse(out);
        if (!parsed.ok) reject(new Error(parsed.error || err || '解析失败'));
        else resolve(parsed.tasks || []);
      } catch (e) { reject(new Error(err || out || e.message)); }
    });
  });
}
function createWindow() {
  Menu.setApplicationMenu(null);
  mainWindow = new BrowserWindow({
    width: 1180, height: 820, minWidth: 980, minHeight: 680, title: APP_NAME, show: false,
    webPreferences: { preload: path.join(__dirname, 'preload.js'), contextIsolation: true, nodeIntegration: false },
  });
  mainWindow.loadFile(path.join(__dirname, 'renderer', 'index.html'));
  mainWindow.once('ready-to-show', () => { mainWindow.show(); mainWindow.focus(); mainWindow.moveTop(); });
}
app.whenReady().then(() => { ensureDir(DEFAULT_OUTPUT_DIR); createWindow(); });
app.on('activate', () => { if (BrowserWindow.getAllWindows().length === 0) createWindow(); else { mainWindow.show(); mainWindow.focus(); } });
app.on('window-all-closed', () => { if (process.platform !== 'darwin') app.quit(); });

ipcMain.handle('get-state', () => getState());
ipcMain.handle('save-config', (e, next) => ({ ok: true, config: saveConfig(next) }));
ipcMain.handle('pick-file', async () => {
  const r = await dialog.showOpenDialog(mainWindow, { properties: ['openFile'], filters: [{ name: 'Excel/CSV', extensions: ['xlsx','csv'] }] });
  return r.canceled ? null : r.filePaths[0];
});
ipcMain.handle('pick-images', async () => {
  const r = await dialog.showOpenDialog(mainWindow, { properties: ['openFile', 'multiSelections'], filters: [{ name: 'Images', extensions: [...IMAGE_EXTS].map(x => x.slice(1)) }] });
  return r.canceled ? [] : r.filePaths;
});
ipcMain.handle('pick-dir', async () => { const r = await dialog.showOpenDialog(mainWindow, { properties: ['openDirectory'] }); return r.canceled ? null : r.filePaths[0]; });
ipcMain.handle('open-dir', async (e, p) => { ensureDir(p || config.outputDir || DEFAULT_OUTPUT_DIR); await shell.openPath(p || config.outputDir || DEFAULT_OUTPUT_DIR); return { ok: true }; });
ipcMain.handle('import-excel', async (e, { excelPath, imageDir }) => {
  if (!excelPath) return { ok: false, error: '请先选择 Excel 模板' };
  try { tasks = await parseExcel(excelPath, imageDir || ''); progress = 0; lastError = ''; log(`📥 导入完成：${tasks.length} 行`); return { ok: true, tasks }; }
  catch (err) { log('❌ 导入失败：' + err.message); return { ok: false, error: err.message }; }
});
ipcMain.handle('start-batch', async (e, { outputDir }) => { if (running) return { ok: false, error: '已有任务正在运行' }; if (!tasks.length) return { ok: false, error: '请先导入任务' }; runBatch(outputDir); return { ok: true }; });
ipcMain.handle('start-manual', async (e, data) => { if (running) return { ok: false, error: '已有任务正在运行' }; if (!String(data.prompt || '').trim()) return { ok: false, error: '请填写提示词' }; runManual(data); return { ok: true }; });
ipcMain.handle('stop', () => { stopRequested = true; log('⏸️ 已请求停止'); return { ok: true }; });
ipcMain.handle('test-connection', async () => {
  try {
    const c = new ApiClient(config);
    const resp = await requestJson('GET', `${c.baseUrl}/v1/models`, { Authorization: `Bearer ${c.apiKey}` }, null, 20000);
    const models = Array.isArray(resp?.data) ? resp.data : (Array.isArray(resp) ? resp : []);
    const modelIds = models.map(m => String(m?.id || m?.name || m?.model || '')).filter(Boolean);
    const hasModel = modelIds.includes(c.modelName);
    if (modelIds.length && !hasModel) {
      const sample = modelIds.slice(0, 12).join(', ');
      throw new Error(`连接成功，但模型列表里没看到 ${c.modelName}。当前部分模型：${sample}`);
    }
    log(`✅ 连接成功：/v1/models 正常${hasModel ? `，已找到模型 ${c.modelName}` : ''}`);
    return { ok: true };
  }
  catch (e) { log('⚠️ 测试连接：' + e.message); return { ok: false, error: e.message || String(e) }; }
});
