#!/usr/bin/env python3
# -*- coding: utf-8 -*-
from __future__ import annotations

import base64
import csv
import html
import json
import mimetypes
import os
import re
import ssl
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import uuid
import webbrowser
import zipfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

APP_NAME = "寰宇GPT做图工具"
MODEL_NAME = "gpt-image-2"
DEFAULT_OUTPUT_DIR = str(Path.home() / "Desktop" / "寰宇GPT做图输出")
CONFIG_DIR = Path.home() / "Library" / "Application Support" / APP_NAME
CONFIG_PATH = CONFIG_DIR / "config.json"
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff"}
ASPECT_MAP = {"1":"1:1","2":"9:16","3":"16:9","4":"3:4","5":"4:3","6":"2:3","7":"3:2"}
ASPECT_VALUES = ["auto", "1:1", "9:16", "16:9", "3:4", "4:3", "5:4", "2:3", "3:2"]

logs: List[str] = []
tasks: List[Dict[str, Any]] = []
running = False
stop_flag = False
progress = 0.0
last_error = ""


def log(msg: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(line, flush=True)
    logs.append(line)
    if len(logs) > 1000:
        del logs[:200]


def ensure_dir(path: str | Path) -> Path:
    p = Path(path).expanduser()
    p.mkdir(parents=True, exist_ok=True)
    return p


def load_config() -> Dict[str, Any]:
    data = {"base_url":"", "api_key":"", "output_dir":DEFAULT_OUTPUT_DIR, "poll_interval":6, "poll_timeout":1800}
    try:
        if CONFIG_PATH.exists():
            obj = json.loads(CONFIG_PATH.read_text('utf-8'))
            if isinstance(obj, dict): data.update(obj)
    except Exception:
        pass
    return data


def save_config(data: Dict[str, Any]) -> None:
    ensure_dir(CONFIG_PATH.parent)
    data["base_url"] = normalize_base_url(data.get("base_url", ""))
    data.setdefault("output_dir", DEFAULT_OUTPUT_DIR)
    CONFIG_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), 'utf-8')


def normalize_base_url(url: str) -> str:
    url = (url or '').strip()
    if not url: return ''
    if not re.match(r'^https?://', url, re.I): url = 'https://' + url
    return url.rstrip('/')


def sanitize_filename(name: str, fallback: str = 'image') -> str:
    name = (name or '').strip()
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', '_', name)
    name = re.sub(r'\s+', ' ', name).strip(' .')
    return (name or fallback)[:160]


def unique_path(directory: str | Path, stem: str, ext: str) -> Path:
    d = ensure_dir(directory)
    stem = sanitize_filename(stem)
    ext = ext if ext.startswith('.') else '.' + ext
    p = d / f'{stem}{ext}'
    if not p.exists(): return p
    i = 2
    while True:
        p = d / f'{stem}_{i}{ext}'
        if not p.exists(): return p
        i += 1


def normalize_aspect(v: Any) -> str:
    if v is None: return 'auto'
    s = str(v).strip()
    if not s: return 'auto'
    if re.fullmatch(r'\d+(\.0+)?', s): s = str(int(float(s)))
    return ASPECT_MAP.get(s, s if s in ASPECT_VALUES else 'auto')


def split_refs(v: Any) -> List[str]:
    if v is None: return []
    s = str(v).strip()
    if not s: return []
    return [x.strip() for x in re.split(r'[,，]\s*', s) if x.strip()]


def as_int(v: Any, default=1) -> int:
    try:
        if v is None or v == '': return default
        return int(float(str(v).strip()))
    except Exception:
        return default


def mime_from_path(path: str | Path) -> str:
    mt, _ = mimetypes.guess_type(str(path))
    return mt or 'image/png'


def data_url_from_file(path: str | Path, max_mb=15) -> str:
    p = Path(path)
    size = p.stat().st_size
    if size > max_mb * 1024 * 1024:
        raise ValueError(f'参考图过大：{p.name}（{size/1024/1024:.2f} MB），最大 {max_mb} MB')
    return f'data:{mime_from_path(p)};base64,' + base64.b64encode(p.read_bytes()).decode('ascii')


class XlsxReader:
    NS = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
    NS_REL = '{http://schemas.openxmlformats.org/officeDocument/2006/relationships}'
    NS_PKG = '{http://schemas.openxmlformats.org/package/2006/relationships}'

    @classmethod
    def read_rows(cls, path: str | Path) -> List[List[Any]]:
        path = Path(path)
        if path.suffix.lower() == '.csv':
            with path.open('r', encoding='utf-8-sig', newline='') as f:
                return [r for r in csv.reader(f)]
        with zipfile.ZipFile(path, 'r') as z:
            shared = cls._shared(z)
            sheet = cls._sheet_path(z)
            root = ET.fromstring(z.read(sheet))
            rows = []
            for row in root.iter(cls.NS + 'row'):
                vals = {}; max_col = 0
                for c in row.findall(cls.NS + 'c'):
                    col = cls._col(c.attrib.get('r', 'A1'))
                    max_col = max(max_col, col)
                    vals[col] = cls._cell(c, shared)
                if max_col:
                    rows.append([vals.get(i, '') for i in range(1, max_col+1)])
            return rows

    @classmethod
    def _shared(cls, z):
        try: root = ET.fromstring(z.read('xl/sharedStrings.xml'))
        except KeyError: return []
        arr = []
        for si in root.findall(cls.NS + 'si'):
            arr.append(''.join(t.text or '' for t in si.iter(cls.NS + 't')))
        return arr

    @classmethod
    def _sheet_path(cls, z):
        try:
            wb = ET.fromstring(z.read('xl/workbook.xml'))
            rels = ET.fromstring(z.read('xl/_rels/workbook.xml.rels'))
            sh = wb.find(cls.NS + 'sheets/' + cls.NS + 'sheet')
            rid = sh.attrib.get(cls.NS_REL + 'id') if sh is not None else None
            if rid:
                for rel in rels.findall(cls.NS_PKG + 'Relationship'):
                    if rel.attrib.get('Id') == rid:
                        target = rel.attrib.get('Target','worksheets/sheet1.xml').lstrip('/')
                        return target if target.startswith('xl/') else 'xl/' + target
        except Exception:
            pass
        return 'xl/worksheets/sheet1.xml'

    @staticmethod
    def _col(ref):
        m = re.match(r'([A-Z]+)', ref.upper())
        letters = m.group(1) if m else 'A'
        n = 0
        for ch in letters: n = n * 26 + ord(ch) - 64
        return n

    @classmethod
    def _cell(cls, c, shared):
        t = c.attrib.get('t')
        if t == 'inlineStr': return ''.join(x.text or '' for x in c.iter(cls.NS+'t'))
        v = c.find(cls.NS+'v')
        if v is None or v.text is None: return ''
        raw = v.text
        if t == 's':
            try: return shared[int(raw)]
            except Exception: return raw
        try:
            if re.fullmatch(r'-?\d+', raw): return int(raw)
            if re.fullmatch(r'-?\d+\.\d+', raw): return float(raw)
        except Exception: pass
        return raw


def parse_excel(path: str, image_dir: str) -> List[Dict[str, Any]]:
    rows = XlsxReader.read_rows(path)
    out = []
    header = [str(x).strip() for x in rows[0]] if rows else []
    has_model = len(header) >= 3 and header[2] in {'模型','模型版本'}
    matcher = ImageMatcher(image_dir)
    for row_no, row in enumerate(rows[2:], start=3):
        r = list(row) + [''] * 8
        prompt = str(r[1] or '').strip()
        if has_model:
            refs = split_refs(r[3]); aspect = normalize_aspect(r[4]); repeat = max(1, as_int(r[5], 1))
        else:
            refs = split_refs(r[2]); aspect = normalize_aspect(r[3]); repeat = max(1, as_int(r[4], 1))
        if not prompt and not refs: continue
        ref_paths = []; missing = []
        for ref in refs:
            p = matcher.find(ref)
            if p: ref_paths.append(str(p))
            else: missing.append(ref)
        err = ''
        if not prompt: err = '提示词不能为空'
        elif missing: err = '参考图未找到：' + ', '.join(missing)
        out.append({
            'row_no': row_no, 'prompt': prompt, 'reference_names': refs, 'ref_paths': ref_paths,
            'aspect': aspect, 'repeat': repeat, 'status': '异常' if err else '待提交', 'error': err,
            'outputs': [], 'task_ids': [], 'name_stem': sanitize_filename(Path(refs[0]).stem if refs else f'无参考图_{row_no}')
        })
    return out


class ImageMatcher:
    def __init__(self, directory: str):
        self.directory = Path(directory).expanduser() if directory else None
        self.by_name = {}; self.by_stem = {}
        if self.directory and self.directory.exists():
            for p in self.directory.rglob('*'):
                if p.is_file() and p.suffix.lower() in IMAGE_EXTS:
                    self.by_name[p.name.lower()] = p
                    self.by_stem.setdefault(p.stem.lower(), p)
    def find(self, name: str):
        p = Path(name).expanduser()
        if p.is_absolute() and p.exists(): return p
        if self.directory:
            q = self.directory / name
            if q.exists(): return q
        return self.by_name.get(Path(name).name.lower()) or self.by_stem.get(Path(name).stem.lower())


class ApiClient:
    def __init__(self, cfg: Dict[str, Any]):
        self.base_url = normalize_base_url(cfg.get('base_url',''))
        self.api_key = (cfg.get('api_key','') or '').strip()
        self.ctx = ssl._create_unverified_context()
        if not self.base_url: raise ValueError('请先填写供应商地址')
        if not self.api_key: raise ValueError('请先填写 API Key')
    def request_json(self, method, path, data=None, timeout=30):
        url = self.base_url + (path if path.startswith('/') else '/' + path)
        headers = {'Authorization': f'Bearer {self.api_key}', 'Accept':'application/json', 'User-Agent':APP_NAME}
        body = None
        if data is not None:
            body = json.dumps(data, ensure_ascii=False).encode('utf-8')
            headers['Content-Type'] = 'application/json'
        req = urllib.request.Request(url, data=body, headers=headers, method=method.upper())
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=self.ctx) as resp:
                raw = resp.read().decode('utf-8', 'replace')
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            raw = e.read().decode('utf-8','replace')
            try:
                obj = json.loads(raw); msg = obj.get('message') or obj.get('error') or json.dumps(obj, ensure_ascii=False)
            except Exception: msg = raw
            raise RuntimeError(f'HTTP {e.code}: {msg[:1000]}')
        except urllib.error.URLError as e:
            raise RuntimeError(f'网络请求失败：{e.reason}')
    def submit(self, prompt, aspect='auto', refs=None):
        urls = [data_url_from_file(p) for p in (refs or [])]
        payload = {'model': MODEL_NAME, 'prompt': prompt, 'metadata': {'aspectRatio': aspect or 'auto', 'urls': urls}}
        return self.request_json('POST', '/v1/videos', payload, timeout=60)
    def get_task(self, task_id):
        return self.request_json('GET', '/v1/videos/' + urllib.parse.quote(str(task_id)), timeout=30)
    def download(self, url, out_dir, stem):
        if url.startswith('data:image/'):
            header, b64 = url.split(',',1)
            ext = ext_from_mime(header.split(';')[0].replace('data:','')) or '.png'
            p = unique_path(out_dir, stem, ext); p.write_bytes(base64.b64decode(b64)); return p
        req = urllib.request.Request(url, headers={'User-Agent': APP_NAME})
        with urllib.request.urlopen(req, timeout=120, context=self.ctx) as resp:
            ct = (resp.headers.get('content-type') or '').split(';')[0].lower()
            ext = ext_from_mime(ct) or Path(urllib.parse.urlparse(url).path).suffix.lower() or '.png'
            if ext not in IMAGE_EXTS: ext = '.png'
            p = unique_path(out_dir, stem, ext); p.write_bytes(resp.read()); return p


def ext_from_mime(mime):
    return {'image/png':'.png','image/jpeg':'.jpg','image/jpg':'.jpg','image/webp':'.webp','image/gif':'.gif','image/bmp':'.bmp','image/tiff':'.tiff'}.get((mime or '').lower())


def find_first(obj, keys):
    keys = {k.lower() for k in keys}
    if isinstance(obj, dict):
        for k,v in obj.items():
            if str(k).lower() in keys and v not in (None,''): return v
        for v in obj.values():
            x = find_first(v, keys)
            if x not in (None,''): return x
    elif isinstance(obj, list):
        for v in obj:
            x = find_first(v, keys)
            if x not in (None,''): return x
    return None

def extract_task_id(resp):
    x = find_first(resp, ['id','task_id','taskId','videoId','video_id'])
    return str(x) if x not in (None,'') else None

def extract_status(resp):
    x = find_first(resp, ['status','state'])
    return str(x).lower() if x not in (None,'') else ''

def collect_urls(obj):
    res = []
    url_keys = {'url','image_url','imageUrl','video_url','videoUrl','download_url','downloadUrl'}
    b64_keys = {'b64_json','base64','image_base64'}
    if isinstance(obj, dict):
        for k,v in obj.items():
            if v in (None,''): continue
            if k in url_keys and isinstance(v,str): res.append(v)
            elif k in b64_keys and isinstance(v,str): res.append(v if v.startswith('data:image/') else 'data:image/png;base64,'+v)
            elif k == 'links' and isinstance(v, dict):
                res += [vv for vv in v.values() if isinstance(vv,str) and vv]
            else: res += collect_urls(v)
    elif isinstance(obj, list):
        for v in obj: res += collect_urls(v)
    seen=set(); out=[]
    for u in res:
        if u not in seen: seen.add(u); out.append(u)
    return out

def done_status(s): return s in {'completed','succeeded','success','done','finished'}
def fail_status(s): return s in {'failed','failure','error','cancelled','canceled','expired'}


def process_one(client, item, out_dir, stem):
    resp = client.submit(item['prompt'], item.get('aspect','auto'), item.get('ref_paths',[]))
    tid = extract_task_id(resp)
    urls = collect_urls(resp)
    if urls:
        return client.download(urls[0], out_dir, stem), tid
    if not tid: raise RuntimeError('响应中没有任务ID或图片链接')
    item.setdefault('task_ids', []).append(tid)
    start = time.time(); cfg=load_config(); interval=int(cfg.get('poll_interval',6)); timeout=int(cfg.get('poll_timeout',1800))
    while not stop_flag:
        if time.time() - start > timeout: raise TimeoutError(f'等待超过 {timeout} 秒，任务ID：{tid}')
        r = client.get_task(tid); st = extract_status(r); urls = collect_urls(r)
        if urls or done_status(st):
            if not urls: raise RuntimeError('任务已完成，但响应中没有图片链接')
            return client.download(urls[0], out_dir, stem), tid
        if fail_status(st):
            raise RuntimeError(str(find_first(r, ['error','message']) or '任务失败'))
        time.sleep(interval)
    raise RuntimeError('已停止')


def batch_worker(out_dir):
    global running, stop_flag, progress, last_error
    running=True; stop_flag=False; progress=0; last_error=''
    try:
        cfg=load_config(); client=ApiClient(cfg); out=ensure_dir(out_dir or cfg.get('output_dir') or DEFAULT_OUTPUT_DIR)
        expanded=[]
        for i,t in enumerate(tasks):
            if t.get('error'): continue
            for r in range(1, int(t.get('repeat',1))+1): expanded.append((i,t,r))
        total=len(expanded); done=0
        log(f'🚀 开始批量提交：{total} 个生成请求')
        for pos,(idx,t,ridx) in enumerate(expanded, start=1):
            if stop_flag: break
            try:
                t['status']=f'生成中 {ridx}/{t.get("repeat",1)}'; t['error']=''
                log(f'📤 [{pos}/{total}] 行 {t["row_no"]}，按参考图名输出：{t["name_stem"]}')
                p, tid = process_one(client, t, out, t['name_stem'])
                t.setdefault('outputs', []).append(str(p)); t['status']='已完成'
                log(f'✅ [{pos}/{total}] 已下载：{p.name}')
            except Exception as e:
                t['status']='失败'; t['error']=str(e); log(f'❌ [{pos}/{total}] 失败：{e}')
            done += 1; progress = done/total*100 if total else 100
        log('⏹️ 批量已停止' if stop_flag else '🎉 批量完成')
    except Exception as e:
        last_error=str(e); log('❌ 批量异常：'+str(e)); log(traceback.format_exc())
    finally:
        running=False


def manual_worker(prompt, aspect, ref_paths, out_dir):
    global running, stop_flag, progress, last_error
    running=True; stop_flag=False; progress=0; last_error=''
    try:
        cfg=load_config(); client=ApiClient(cfg); out=ensure_dir(out_dir or cfg.get('output_dir') or DEFAULT_OUTPUT_DIR)
        stem=sanitize_filename(Path(ref_paths[0]).stem if ref_paths else 'manual_'+time.strftime('%Y%m%d_%H%M%S'))
        item={'prompt':prompt,'aspect':aspect,'ref_paths':ref_paths,'task_ids':[]}
        log(f'📤 手动提交：参考图 {len(ref_paths)} 张，输出名：{stem}')
        p, tid = process_one(client, item, out, stem)
        progress=100; log(f'✅ 手动任务完成：{p}')
    except Exception as e:
        last_error=str(e); log('❌ 手动任务失败：'+str(e))
    finally:
        running=False


INDEX_HTML = r'''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>寰宇GPT做图工具</title>
<style>body{margin:0;font-family:-apple-system,BlinkMacSystemFont,"PingFang SC",Arial,sans-serif;background:#f5f7fb;color:#182033}.wrap{max-width:1180px;margin:0 auto;padding:22px}.title{font-size:28px;font-weight:800;margin-bottom:6px}.sub{color:#667085;margin-bottom:18px}.tabs{display:flex;gap:8px;margin-bottom:14px}.tab{border:0;background:#e8edf8;padding:10px 18px;border-radius:12px;cursor:pointer;font-weight:700}.tab.active{background:#3264ff;color:white}.card{background:#fff;border:1px solid #e5e7ef;border-radius:16px;padding:18px;margin-bottom:14px;box-shadow:0 5px 18px rgba(20,30,60,.05)}label{display:block;font-weight:700;margin:12px 0 6px}input,textarea,select{box-sizing:border-box;width:100%;border:1px solid #d4d8e4;border-radius:10px;padding:10px 12px;font-size:14px;background:white}textarea{min-height:120px}.row{display:grid;grid-template-columns:1fr auto;gap:10px;align-items:end}.grid2{display:grid;grid-template-columns:1fr 1fr;gap:14px}.btn{border:0;background:#3264ff;color:#fff;border-radius:10px;padding:10px 16px;font-weight:800;cursor:pointer}.btn.secondary{background:#eef2ff;color:#2443a8}.btn.danger{background:#e5484d}.btn:disabled{opacity:.5}.hint{color:#667085;font-size:13px}.hidden{display:none}.log{background:#111827;color:#d1d5db;border-radius:14px;padding:12px;height:190px;overflow:auto;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12px;white-space:pre-wrap}.tablewrap{overflow:auto;max-height:380px;border:1px solid #e5e7ef;border-radius:12px}table{border-collapse:collapse;width:100%;font-size:13px}th,td{border-bottom:1px solid #eef0f6;padding:8px;text-align:left;vertical-align:top}th{position:sticky;top:0;background:#f8f9fc}.ok{color:#11845b;font-weight:700}.bad{color:#c03434;font-weight:700}.bar{height:10px;background:#e8edf8;border-radius:999px;overflow:hidden}.bar span{display:block;height:100%;background:#3264ff;width:0}.pill{display:inline-block;background:#eef2ff;border-radius:999px;padding:4px 9px;margin:2px}.actions{display:flex;gap:10px;flex-wrap:wrap;margin-top:14px}</style></head><body><div class="wrap"><div class="title">寰宇 GPT Image 2 做图工具</div><div class="sub">固定使用 gpt-image-2；批量输出按参考图名称命名；支持手动提交。</div><div class="tabs"><button class="tab active" data-tab="settings">① 设置</button><button class="tab" data-tab="batch">② 批量做图</button><button class="tab" data-tab="manual">③ 手动提交</button></div>
<section id="settings" class="card"><h2>设置</h2><label>供应商地址</label><input id="base_url" placeholder="https://xxx.example.com"><div class="hint">程序调用：供应商地址 + /v1/videos</div><label>API Key</label><input id="api_key" type="password" placeholder="sk-..."><label>默认输出目录</label><input id="output_dir"><div class="grid2"><div><label>轮询间隔（秒）</label><input id="poll_interval" type="number" min="2"></div><div><label>单任务最长等待（秒）</label><input id="poll_timeout" type="number" min="60"></div></div><div class="actions"><button class="btn" onclick="saveSettings()">保存设置</button><button class="btn secondary" onclick="testConnection()">测试连接</button></div><p class="hint">固定模型：<b>gpt-image-2</b></p></section>
<section id="batch" class="card hidden"><h2>批量做图</h2><label>Excel 模板路径</label><div class="row"><input id="excel_path" placeholder="/Users/liujunjie/Desktop/图片批量生成模板-GPT.xlsx"><button class="btn secondary" onclick="pick('file','excel_path')">选择</button></div><label>参考图目录</label><div class="row"><input id="image_dir" placeholder="参考图所在文件夹"><button class="btn secondary" onclick="pick('dir','image_dir')">选择</button></div><label>输出目录</label><div class="row"><input id="batch_output"><button class="btn secondary" onclick="pick('dir','batch_output')">选择</button></div><div class="actions"><button class="btn secondary" onclick="importBatch()">导入/刷新任务</button><button class="btn" onclick="startBatch()">提交批量任务</button><button class="btn danger" onclick="stopWork()">停止</button><button class="btn secondary" onclick="openOutput('batch_output')">打开输出目录</button></div><p class="hint">命名规则：按 Excel「参考图」列第一张参考图文件名命名，重复自动追加 _2、_3。</p><div class="bar"><span id="prog"></span></div><p id="summary" class="hint">未导入任务</p><div class="tablewrap"><table><thead><tr><th>行</th><th>提示词</th><th>参考图</th><th>比例</th><th>次数</th><th>状态</th><th>输出/错误</th></tr></thead><tbody id="task_body"></tbody></table></div></section>
<section id="manual" class="card hidden"><h2>手动提交</h2><label>提示词</label><textarea id="manual_prompt"></textarea><div class="grid2"><div><label>宽高比</label><select id="manual_aspect"><option>auto</option><option>1:1</option><option>9:16</option><option>16:9</option><option>3:4</option><option>4:3</option><option>2:3</option><option>3:2</option></select></div><div><label>输出目录</label><div class="row"><input id="manual_output"><button class="btn secondary" onclick="pick('dir','manual_output')">选择</button></div></div></div><label>参考图路径（可多张，每行一个；不填就是文生图）</label><textarea id="manual_refs" placeholder="/Users/.../ref.jpg"></textarea><div class="actions"><button class="btn" onclick="startManual()">提交并下载</button><button class="btn danger" onclick="stopWork()">停止</button><button class="btn secondary" onclick="openOutput('manual_output')">打开输出目录</button></div><p id="manual_status" class="hint">等待提交</p></section>
<div class="card"><h2>运行日志</h2><div id="log" class="log"></div></div></div><script>
const $=id=>document.getElementById(id);document.querySelectorAll('.tab').forEach(b=>b.onclick=()=>{document.querySelectorAll('.tab').forEach(x=>x.classList.remove('active'));b.classList.add('active');['settings','batch','manual'].forEach(id=>$(id).classList.add('hidden'));$(b.dataset.tab).classList.remove('hidden')});
async function api(path,data){let r=await fetch(path,{method:data?'POST':'GET',headers:{'Content-Type':'application/json'},body:data?JSON.stringify(data):undefined});return await r.json()}
async function load(){let c=await api('/api/config');$('base_url').value=c.base_url||'';$('api_key').value=c.api_key||'';$('output_dir').value=c.output_dir||'';$('batch_output').value=c.output_dir||'';$('manual_output').value=c.output_dir||'';$('poll_interval').value=c.poll_interval||6;$('poll_timeout').value=c.poll_timeout||1800;refresh()}load();
async function saveSettings(){let d={base_url:$('base_url').value,api_key:$('api_key').value,output_dir:$('output_dir').value,poll_interval:+$('poll_interval').value||6,poll_timeout:+$('poll_timeout').value||1800};let r=await api('/api/config',d);alert(r.ok?'已保存':r.error)}
async function testConnection(){await saveSettings();let r=await api('/api/test',{});alert(r.ok?'连接成功':'测试结果：'+r.error)}
async function pick(type,target){let r=await api('/api/pick',{type,target}); if(r.path) $(target).value=r.path}
async function importBatch(){let r=await api('/api/import',{excel_path:$('excel_path').value,image_dir:$('image_dir').value}); if(!r.ok) alert(r.error); refresh()}
async function startBatch(){await saveSettings();let r=await api('/api/start_batch',{output_dir:$('batch_output').value}); if(!r.ok) alert(r.error); refresh()}
async function startManual(){await saveSettings();let refs=$('manual_refs').value.split(/\n+/).map(x=>x.trim()).filter(Boolean);let r=await api('/api/start_manual',{prompt:$('manual_prompt').value,aspect:$('manual_aspect').value,refs,output_dir:$('manual_output').value}); if(!r.ok) alert(r.error); refresh()}
async function stopWork(){await api('/api/stop',{}); refresh()}
async function openOutput(id){await api('/api/open',{path:$(id).value})}
async function refresh(){let s=await api('/api/status');$('prog').style.width=(s.progress||0)+'%';$('log').textContent=(s.logs||[]).join('\n');$('log').scrollTop=$('log').scrollHeight;$('manual_status').textContent=s.running?'正在运行...':(s.last_error?'失败：'+s.last_error:'等待提交');let ts=s.tasks||[];let ok=ts.filter(t=>!t.error).length;$('summary').textContent=`总计 ${ts.length} 行；可提交 ${ok}；异常 ${ts.length-ok}；运行中：${s.running?'是':'否'}`;$('task_body').innerHTML=ts.map(t=>`<tr><td>${t.row_no}</td><td>${esc(t.prompt).slice(0,160)}</td><td>${esc((t.reference_names||[]).join(', '))}</td><td>${esc(t.aspect)}</td><td>${t.repeat}</td><td class="${t.error?'bad':(t.status==='已完成'?'ok':'')}">${esc(t.status)}</td><td>${esc((t.outputs||[]).map(x=>x.split('/').pop()).join('; ')||t.error||'')}</td></tr>`).join('')}
function esc(s){return String(s||'').replace(/[&<>"']/g,m=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[m]))}setInterval(refresh,1500);
</script></body></html>'''


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args): pass
    def send_json(self, obj):
        data=json.dumps(obj, ensure_ascii=False).encode('utf-8')
        self.send_response(200); self.send_header('Content-Type','application/json; charset=utf-8'); self.send_header('Content-Length',str(len(data))); self.end_headers(); self.wfile.write(data)
    def body(self):
        n=int(self.headers.get('Content-Length') or 0)
        return json.loads(self.rfile.read(n).decode('utf-8') or '{}') if n else {}
    def do_GET(self):
        if self.path == '/' or self.path.startswith('/?'):
            data=INDEX_HTML.encode('utf-8'); self.send_response(200); self.send_header('Content-Type','text/html; charset=utf-8'); self.send_header('Content-Length',str(len(data))); self.end_headers(); self.wfile.write(data); return
        if self.path == '/api/config': self.send_json(load_config()); return
        if self.path == '/api/status': self.send_json({'logs':logs,'tasks':tasks,'running':running,'progress':progress,'last_error':last_error}); return
        self.send_error(404)
    def do_POST(self):
        global tasks, running, stop_flag, progress, last_error
        try: data=self.body()
        except Exception as e: self.send_json({'ok':False,'error':str(e)}); return
        try:
            if self.path == '/api/config': save_config(data); self.send_json({'ok':True}); return
            if self.path == '/api/test':
                try:
                    c=ApiClient(load_config())
                    try: c.request_json('GET','/api/status',timeout=15); self.send_json({'ok':True})
                    except Exception as e: self.send_json({'ok':False,'error':'/api/status 未通过；设置已保存，可提交小任务验证。'+str(e)})
                except Exception as e: self.send_json({'ok':False,'error':str(e)})
                return
            if self.path == '/api/import':
                p=data.get('excel_path',''); img=data.get('image_dir','')
                if not p: self.send_json({'ok':False,'error':'请填写 Excel 路径'}); return
                tasks=parse_excel(p,img); progress=0; last_error=''; log(f'📥 导入完成：{len(tasks)} 行')
                self.send_json({'ok':True,'count':len(tasks)}); return
            if self.path == '/api/start_batch':
                if running: self.send_json({'ok':False,'error':'已有任务正在运行'}); return
                if not tasks: self.send_json({'ok':False,'error':'请先导入任务'}); return
                stop_flag=False; threading.Thread(target=batch_worker,args=(data.get('output_dir') or load_config().get('output_dir'),),daemon=True).start(); self.send_json({'ok':True}); return
            if self.path == '/api/start_manual':
                if running: self.send_json({'ok':False,'error':'已有任务正在运行'}); return
                if not (data.get('prompt') or '').strip(): self.send_json({'ok':False,'error':'请填写提示词'}); return
                stop_flag=False; threading.Thread(target=manual_worker,args=(data.get('prompt'),data.get('aspect') or 'auto',data.get('refs') or [],data.get('output_dir') or load_config().get('output_dir')),daemon=True).start(); self.send_json({'ok':True}); return
            if self.path == '/api/stop': stop_flag=True; log('⏸️ 已请求停止'); self.send_json({'ok':True}); return
            if self.path == '/api/open':
                p=data.get('path') or load_config().get('output_dir') or DEFAULT_OUTPUT_DIR; ensure_dir(p); subprocess.Popen(['open',p]); self.send_json({'ok':True}); return
            if self.path == '/api/pick':
                typ=data.get('type'); script=''
                if typ == 'dir': script='POSIX path of (choose folder)'
                else: script='POSIX path of (choose file)'
                try:
                    out=subprocess.check_output(['osascript','-e',script], text=True).strip()
                except Exception: out=''
                self.send_json({'ok':True,'path':out}); return
            self.send_error(404)
        except Exception as e:
            log('❌ 接口错误：'+str(e)); log(traceback.format_exc()); self.send_json({'ok':False,'error':str(e)})


def main():
    ensure_dir(DEFAULT_OUTPUT_DIR); cfg=load_config(); save_config(cfg)
    server=ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    port=server.server_address[1]
    url=f'http://127.0.0.1:{port}/'
    log(f'✅ {APP_NAME} 已启动：{url}')
    threading.Timer(0.4, lambda: subprocess.Popen(['open', url])).start()
    try: server.serve_forever()
    except KeyboardInterrupt: pass

if __name__ == '__main__': main()
