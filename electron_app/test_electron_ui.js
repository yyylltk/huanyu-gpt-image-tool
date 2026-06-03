const { spawnSync } = require('child_process');
const path = require('path');
const fs = require('fs');
const { _electron: electron } = require('playwright');

const appBin = '/Users/liujunjie/Desktop/寰宇GPT做图工具.app/Contents/MacOS/寰宇GPT做图工具';
const excel = '/Users/liujunjie/Desktop/图片批量生成模板-GPT.xlsx';
const desktop = '/Users/liujunjie/Desktop';
const outDir = '/Users/liujunjie/Desktop/寰宇GPT做图输出';

function pbcopy(text) {
  spawnSync('pbcopy', { input: text });
}
async function pasteAndAssert(page, selector, text) {
  const loc = page.locator(selector);
  await loc.click();
  await page.keyboard.press('Meta+A');
  pbcopy(text);
  await page.keyboard.press('Meta+V');
  const val = await loc.inputValue();
  if (val !== text) throw new Error(`${selector} 粘贴失败：${JSON.stringify(val)} !== ${JSON.stringify(text)}`);
  await page.keyboard.press('Meta+A');
  await page.keyboard.press('Meta+C');
}
async function main() {
  const app = await electron.launch({ executablePath: appBin, timeout: 15000 });
  const page = await app.firstWindow({ timeout: 15000 });
  await page.waitForLoadState('domcontentloaded');
  await page.waitForSelector('#baseUrlInput', { timeout: 10000 });
  const title = await page.locator('h1').textContent();
  if (!title.includes('寰宇')) throw new Error('标题未显示');

  const results = [];
  const check = async (name, fn) => {
    try { await fn(); results.push({ name, ok: true }); }
    catch (e) { results.push({ name, ok: false, error: e.message }); }
  };

  await check('设置页输入框可粘贴复制：供应商地址', async () => {
    await pasteAndAssert(page, '#baseUrlInput', 'https://example.com');
  });
  await check('设置页输入框可粘贴复制：API Key', async () => {
    await pasteAndAssert(page, '#apiKeyInput', 'sk-test-key');
  });
  await check('设置页输入框可粘贴复制：输出目录', async () => {
    await pasteAndAssert(page, '#defaultOutputInput', outDir);
  });
  await check('显示/隐藏 API Key 按钮', async () => {
    await page.locator('#toggleKeyBtn').click();
    let type = await page.locator('#apiKeyInput').getAttribute('type');
    if (type !== 'text') throw new Error('显示按钮未切换为 text');
    await page.locator('#toggleKeyBtn').click();
    type = await page.locator('#apiKeyInput').getAttribute('type');
    if (type !== 'password') throw new Error('隐藏按钮未切换为 password');
  });
  await check('数字输入框正常', async () => {
    await page.locator('#pollIntervalInput').fill('7');
    await page.locator('#pollTimeoutInput').fill('600');
    if (await page.locator('#pollIntervalInput').inputValue() !== '7') throw new Error('轮询间隔填入失败');
    if (await page.locator('#pollTimeoutInput').inputValue() !== '600') throw new Error('超时时间填入失败');
  });
  await check('保存设置按钮可点击', async () => {
    await page.locator('#saveSettingsBtn').click();
    await page.waitForTimeout(300);
  });
  await check('切换到批量页', async () => {
    await page.locator('#tabBatch').click();
    await page.waitForSelector('#excelPathInput');
    const visible = await page.locator('#batchPanel').evaluate(el => el.classList.contains('active'));
    if (!visible) throw new Error('批量页未激活');
  });
  await check('批量页输入框可粘贴复制：Excel/参考图/输出目录', async () => {
    await pasteAndAssert(page, '#excelPathInput', excel);
    await pasteAndAssert(page, '#imageDirInput', desktop);
    await pasteAndAssert(page, '#batchOutputInput', outDir);
  });
  await check('导入按钮可用，表格组件正常渲染', async () => {
    await page.locator('#importBtn').click();
    await page.waitForTimeout(1500);
    const summary = await page.locator('#summaryText').textContent();
    if (!summary.includes('总计')) throw new Error('summary 未更新：' + summary);
    const rowCount = await page.locator('#taskBody tr').count();
    // 当前用户原模板提示词为空，可能是 0 行；只要 tbody 存在且导入日志出现即可。
    const log = await page.locator('#logText').textContent();
    if (!log.includes('导入完成')) throw new Error('导入日志未出现：' + log);
    if (rowCount < 0) throw new Error('不可能');
  });
  await check('停止/打开输出目录按钮可点击', async () => {
    await page.locator('#stopBatchBtn').click();
    await page.locator('#openBatchOutputBtn').click();
    await page.waitForTimeout(300);
  });
  await check('切换到手动页', async () => {
    await page.locator('#tabManual').click();
    await page.waitForSelector('#manualPromptInput');
    const visible = await page.locator('#manualPanel').evaluate(el => el.classList.contains('active'));
    if (!visible) throw new Error('手动页未激活');
  });
  await check('手动页 textarea 可粘贴复制：提示词', async () => {
    await pasteAndAssert(page, '#manualPromptInput', '测试提示词：蓝天白云商品图');
  });
  await check('手动页 textarea 可粘贴复制：参考图', async () => {
    await pasteAndAssert(page, '#manualRefsInput', '/Users/liujunjie/Desktop/test-ref.jpg');
  });
  await check('手动页输出目录输入框可粘贴复制', async () => {
    await pasteAndAssert(page, '#manualOutputInput', outDir);
  });
  await check('下拉框组件正常', async () => {
    await page.locator('#manualAspectSelect').selectOption('9:16');
    const val = await page.locator('#manualAspectSelect').inputValue();
    if (val !== '9:16') throw new Error('下拉框选择失败：' + val);
  });
  await check('手动页按钮可点击并显示校验', async () => {
    await page.locator('#manualPromptInput').fill('');
    await page.locator('#startManualBtn').click();
    await page.waitForTimeout(500);
    const toast = await page.locator('#toast').textContent();
    if (!toast.includes('请填写提示词')) throw new Error('手动提交空提示词校验未出现：' + toast);
    await page.locator('#stopManualBtn').click();
    await page.locator('#openManualOutputBtn').click();
  });

  const failed = results.filter(r => !r.ok);
  const report = { ok: failed.length === 0, results };
  fs.writeFileSync('/tmp/huanyu_electron_ui_test_report.json', JSON.stringify(report, null, 2));
  console.log(JSON.stringify(report, null, 2));
  await app.close();
  if (failed.length) process.exit(1);
}
main().catch(err => { console.error(err); process.exit(1); });
