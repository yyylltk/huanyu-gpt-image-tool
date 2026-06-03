const $ = (id) => document.getElementById(id);
let state = null;

function toast(msg) {
  const el = $('toast');
  el.textContent = msg;
  el.classList.add('show');
  clearTimeout(window.__toastTimer);
  window.__toastTimer = setTimeout(() => el.classList.remove('show'), 2600);
}
function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, m => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[m]));
}
function fillConfig(cfg) {
  $('baseUrlInput').value = cfg.baseUrl || '';
  $('apiKeyInput').value = cfg.apiKey || '';
  $('modelNameSelect').value = cfg.modelName || state?.modelName || 'gpt-image-2';
  $('defaultOutputInput').value = cfg.outputDir || '';
  $('batchOutputInput').value = cfg.outputDir || '';
  $('manualOutputInput').value = cfg.outputDir || '';
  $('pollIntervalInput').value = cfg.pollInterval || 6;
  $('pollTimeoutInput').value = cfg.pollTimeout || 1800;
  $('maxConcurrencyInput').value = cfg.maxConcurrency || 10;
}
function readConfig() {
  return {
    baseUrl: $('baseUrlInput').value.trim(),
    apiKey: $('apiKeyInput').value.trim(),
    modelName: $('modelNameSelect').value,
    outputDir: $('defaultOutputInput').value.trim(),
    pollInterval: Number($('pollIntervalInput').value) || 6,
    pollTimeout: Number($('pollTimeoutInput').value) || 1800,
    maxConcurrency: Number($('maxConcurrencyInput').value) || 10,
  };
}
function render(s) {
  state = s;
  $('modelPill').textContent = s.modelName || 'gpt-image-2';
  $('progressBar').style.width = `${s.progress || 0}%`;
  const tasks = s.tasks || [];
  const ok = tasks.filter(t => !t.error).length;
  $('summaryText').textContent = `总计 ${tasks.length} 行；可提交 ${ok}；异常 ${tasks.length - ok}；运行中：${s.running ? '是' : '否'}`;
  $('manualStatusText').textContent = s.running ? '正在运行...' : (s.lastError ? `失败：${s.lastError}` : '等待提交');
  $('taskBody').innerHTML = tasks.map(t => {
    const statusClass = t.status === '已完成' ? 'status-ok' : (t.status === '失败' || t.status === '异常' ? 'status-bad' : '');
    const output = (t.outputs || []).map(x => String(x).split('/').pop()).join('; ') || t.error || '';
    return `<tr>
      <td>${esc(t.rowNo)}</td><td class="prompt" title="${esc(t.prompt)}">${esc(t.prompt)}</td>
      <td>${esc((t.referenceNames || []).join(', '))}</td><td>${esc(t.aspect)}</td><td>${esc(t.repeat)}</td>
      <td class="${statusClass}">${esc(t.status)}</td><td>${esc(output)}</td>
    </tr>`;
  }).join('');
  $('logText').textContent = (s.logs || []).join('\n');
  $('logText').scrollTop = $('logText').scrollHeight;
  document.querySelectorAll('.actions .btn').forEach(btn => {
    if (btn.id.startsWith('start') || btn.id.startsWith('import')) btn.disabled = !!s.running;
  });
}
async function refresh() { render(await window.huanyu.getState()); }
async function saveSettings(showToast = true) {
  const res = await window.huanyu.saveConfig(readConfig());
  if (res.ok) {
    if (showToast) toast('设置已保存');
    state.config = res.config;
    $('modelPill').textContent = res.config.modelName || 'gpt-image-2';
  }
  return res;
}
function switchTab(name) {
  document.querySelectorAll('.tab').forEach(b => b.classList.toggle('active', b.dataset.tab === name));
  document.querySelectorAll('.panel').forEach(p => p.classList.remove('active'));
  $(`${name}Panel`).classList.add('active');
}

document.querySelectorAll('.tab').forEach(btn => btn.addEventListener('click', () => switchTab(btn.dataset.tab)));

$('toggleKeyBtn').addEventListener('click', () => {
  const input = $('apiKeyInput');
  input.type = input.type === 'password' ? 'text' : 'password';
  $('toggleKeyBtn').textContent = input.type === 'password' ? '显示' : '隐藏';
});
$('saveSettingsBtn').addEventListener('click', () => saveSettings(true));
$('testConnectionBtn').addEventListener('click', async () => {
  await saveSettings(false);
  const res = await window.huanyu.testConnection();
  toast(res.ok ? '连接成功' : res.error);
});
$('chooseDefaultOutputBtn').addEventListener('click', async () => { const p = await window.huanyu.pickDir(); if (p) $('defaultOutputInput').value = p; });
$('chooseExcelBtn').addEventListener('click', async () => { const p = await window.huanyu.pickFile(); if (p) { $('excelPathInput').value = p; if (!$('imageDirInput').value) $('imageDirInput').value = p.split('/').slice(0,-1).join('/'); } });
$('chooseImageDirBtn').addEventListener('click', async () => { const p = await window.huanyu.pickDir(); if (p) $('imageDirInput').value = p; });
$('chooseBatchOutputBtn').addEventListener('click', async () => { const p = await window.huanyu.pickDir(); if (p) $('batchOutputInput').value = p; });
$('chooseManualOutputBtn').addEventListener('click', async () => { const p = await window.huanyu.pickDir(); if (p) $('manualOutputInput').value = p; });
$('chooseManualRefsBtn').addEventListener('click', async () => { const p = await window.huanyu.pickImages(); if (p && p.length) $('manualRefsInput').value = p.join('\n'); });
$('openBatchOutputBtn').addEventListener('click', () => window.huanyu.openDir($('batchOutputInput').value));
$('openManualOutputBtn').addEventListener('click', () => window.huanyu.openDir($('manualOutputInput').value));
$('importBtn').addEventListener('click', async () => {
  const res = await window.huanyu.importExcel({ excelPath: $('excelPathInput').value.trim(), imageDir: $('imageDirInput').value.trim() });
  toast(res.ok ? `已导入 ${res.tasks.length} 行` : res.error);
  await refresh();
});
$('startBatchBtn').addEventListener('click', async () => {
  await saveSettings(false);
  const res = await window.huanyu.startBatch({ outputDir: $('batchOutputInput').value.trim() });
  toast(res.ok ? '批量任务已开始' : res.error);
});
$('stopBatchBtn').addEventListener('click', () => window.huanyu.stop());
$('stopManualBtn').addEventListener('click', () => window.huanyu.stop());
$('startManualBtn').addEventListener('click', async () => {
  await saveSettings(false);
  const refs = $('manualRefsInput').value.split(/\n+/).map(x => x.trim()).filter(Boolean);
  const res = await window.huanyu.startManual({ prompt: $('manualPromptInput').value.trim(), aspect: $('manualAspectSelect').value, refs, outputDir: $('manualOutputInput').value.trim() });
  toast(res.ok ? '手动任务已开始' : res.error);
});

window.huanyu.onState(render);
refresh().then(() => { if (state && state.config) fillConfig(state.config); });
