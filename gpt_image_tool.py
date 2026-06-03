#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
寰宇 GPT Image 2 做图工具
精简功能：供应商地址/API Key 设置、批量做图、手动提交任务。
"""

from __future__ import annotations

import base64
import json
import mimetypes
import os
import queue
import re
import ssl
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import zipfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

APP_NAME = "寰宇GPT做图工具"
MODEL_NAME = "gpt-image-2"
DEFAULT_OUTPUT_DIR = str(Path.home() / "Desktop" / "寰宇GPT做图输出")
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff"}
ASPECT_MAP = {
    "1": "1:1",
    "2": "9:16",
    "3": "16:9",
    "4": "3:4",
    "5": "4:3",
    "6": "2:3",
    "7": "3:2",
}
ASPECT_VALUES = ["auto", "1:1", "9:16", "16:9", "3:4", "4:3", "2:3", "3:2"]
CONFIG_DIR = Path.home() / "Library" / "Application Support" / APP_NAME
CONFIG_PATH = CONFIG_DIR / "config.json"


def ensure_dir(path: str | Path) -> Path:
    p = Path(path).expanduser()
    p.mkdir(parents=True, exist_ok=True)
    return p


def sanitize_filename(name: str, fallback: str = "image") -> str:
    name = (name or "").strip()
    name = re.sub(r"[\\/:*?\"<>|\x00-\x1f]", "_", name)
    name = re.sub(r"\s+", " ", name).strip(" .")
    if not name:
        name = fallback
    # macOS filename length protection
    return name[:160]


def unique_path(directory: str | Path, stem: str, ext: str) -> Path:
    directory = ensure_dir(directory)
    stem = sanitize_filename(stem)
    ext = ext if ext.startswith(".") else f".{ext}"
    candidate = directory / f"{stem}{ext}"
    if not candidate.exists():
        return candidate
    i = 2
    while True:
        candidate = directory / f"{stem}_{i}{ext}"
        if not candidate.exists():
            return candidate
        i += 1


def normalize_base_url(url: str) -> str:
    url = (url or "").strip()
    if not url:
        return ""
    if not re.match(r"^https?://", url, re.I):
        url = "https://" + url
    return url.rstrip("/")


def as_int(value: Any, default: int = 1) -> int:
    try:
        if value is None or value == "":
            return default
        if isinstance(value, float):
            return int(value)
        return int(float(str(value).strip()))
    except Exception:
        return default


def normalize_aspect(value: Any) -> str:
    if value is None:
        return "auto"
    s = str(value).strip()
    if not s:
        return "auto"
    # Excel may read 2.0
    if re.fullmatch(r"\d+(\.0+)?", s):
        s = str(int(float(s)))
    if s in ASPECT_MAP:
        return ASPECT_MAP[s]
    if s in ASPECT_VALUES:
        return s
    return "auto"


def split_refs(value: Any) -> List[str]:
    if value is None:
        return []
    s = str(value).strip()
    if not s:
        return []
    return [x.strip() for x in re.split(r"[,，]\s*", s) if x.strip()]


def mime_from_path(path: str | Path) -> str:
    mt, _ = mimetypes.guess_type(str(path))
    if mt:
        return mt
    ext = Path(path).suffix.lower()
    if ext in {".jpg", ".jpeg"}:
        return "image/jpeg"
    if ext == ".webp":
        return "image/webp"
    if ext == ".gif":
        return "image/gif"
    return "image/png"


def data_url_from_file(path: str | Path, max_mb: int = 15) -> str:
    p = Path(path)
    size = p.stat().st_size
    if size > max_mb * 1024 * 1024:
        raise ValueError(f"参考图过大：{p.name}（{size / 1024 / 1024:.2f} MB），最大 {max_mb} MB")
    data = p.read_bytes()
    return f"data:{mime_from_path(p)};base64," + base64.b64encode(data).decode("ascii")


@dataclass
class BatchTask:
    row_no: int
    prompt: str
    reference_names: List[str]
    aspect: str = "auto"
    repeat: int = 1
    ref_paths: List[str] = field(default_factory=list)
    status: str = "待提交"
    error: str = ""
    task_ids: List[str] = field(default_factory=list)
    outputs: List[str] = field(default_factory=list)

    @property
    def name_stem(self) -> str:
        if self.reference_names:
            return sanitize_filename(Path(self.reference_names[0]).stem, f"row_{self.row_no}")
        return sanitize_filename(f"无参考图_{self.row_no}")

    @property
    def refs_display(self) -> str:
        return ", ".join(self.reference_names)


class ConfigManager:
    def __init__(self) -> None:
        self.path = CONFIG_PATH
        self.data = {
            "base_url": "",
            "api_key": "",
            "output_dir": DEFAULT_OUTPUT_DIR,
            "poll_interval": 6,
            "poll_timeout": 1800,
        }
        self.load()

    def load(self) -> None:
        try:
            if self.path.exists():
                loaded = json.loads(self.path.read_text("utf-8"))
                if isinstance(loaded, dict):
                    self.data.update(loaded)
        except Exception:
            pass

    def save(self) -> None:
        ensure_dir(self.path.parent)
        self.path.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), "utf-8")

    def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(key, default)

    def set(self, key: str, value: Any) -> None:
        self.data[key] = value


class SimpleXlsxReader:
    """Small XLSX reader for the provided template. Avoids external packages."""

    NS_MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    NS_REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
    NS_PKG_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"

    @classmethod
    def read_rows(cls, path: str | Path) -> List[List[Any]]:
        path = Path(path)
        if path.suffix.lower() == ".csv":
            import csv
            with path.open("r", encoding="utf-8-sig", newline="") as f:
                return [row for row in csv.reader(f)]
        with zipfile.ZipFile(path, "r") as z:
            shared = cls._read_shared_strings(z)
            sheet_path = cls._first_sheet_path(z)
            root = ET.fromstring(z.read(sheet_path))
            rows: List[List[Any]] = []
            for row in root.iter(cls.NS_MAIN + "row"):
                values: Dict[int, Any] = {}
                max_col = 0
                for c in row.findall(cls.NS_MAIN + "c"):
                    ref = c.attrib.get("r", "A1")
                    col = cls._col_index(ref)
                    max_col = max(max_col, col)
                    values[col] = cls._cell_value(c, shared)
                if max_col:
                    rows.append([values.get(i, "") for i in range(1, max_col + 1)])
            return rows

    @classmethod
    def _read_shared_strings(cls, z: zipfile.ZipFile) -> List[str]:
        try:
            root = ET.fromstring(z.read("xl/sharedStrings.xml"))
        except KeyError:
            return []
        strings: List[str] = []
        for si in root.findall(cls.NS_MAIN + "si"):
            parts: List[str] = []
            # plain text or rich text runs
            for t in si.iter(cls.NS_MAIN + "t"):
                parts.append(t.text or "")
            strings.append("".join(parts))
        return strings

    @classmethod
    def _first_sheet_path(cls, z: zipfile.ZipFile) -> str:
        try:
            wb = ET.fromstring(z.read("xl/workbook.xml"))
            rels = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
            first_sheet = wb.find(cls.NS_MAIN + "sheets/" + cls.NS_MAIN + "sheet")
            if first_sheet is not None:
                rid = first_sheet.attrib.get(cls.NS_REL + "id")
                if rid:
                    for rel in rels.findall(cls.NS_PKG_REL + "Relationship"):
                        if rel.attrib.get("Id") == rid:
                            target = rel.attrib.get("Target", "worksheets/sheet1.xml")
                            target = target.lstrip("/")
                            if target.startswith("xl/"):
                                return target
                            return "xl/" + target
        except Exception:
            pass
        return "xl/worksheets/sheet1.xml"

    @staticmethod
    def _col_index(ref: str) -> int:
        m = re.match(r"([A-Z]+)", ref.upper())
        letters = m.group(1) if m else "A"
        n = 0
        for ch in letters:
            n = n * 26 + (ord(ch) - ord("A") + 1)
        return n

    @classmethod
    def _cell_value(cls, c: ET.Element, shared: List[str]) -> Any:
        t = c.attrib.get("t")
        if t == "inlineStr":
            parts = [x.text or "" for x in c.iter(cls.NS_MAIN + "t")]
            return "".join(parts)
        v = c.find(cls.NS_MAIN + "v")
        if v is None or v.text is None:
            return ""
        raw = v.text
        if t == "s":
            try:
                return shared[int(raw)]
            except Exception:
                return raw
        if t == "b":
            return raw == "1"
        # Keep simple numbers as int/float where possible
        try:
            if re.fullmatch(r"-?\d+", raw):
                return int(raw)
            if re.fullmatch(r"-?\d+\.\d+", raw):
                return float(raw)
        except Exception:
            pass
        return raw

    @classmethod
    def parse_template(cls, path: str | Path) -> List[BatchTask]:
        rows = cls.read_rows(path)
        tasks: List[BatchTask] = []
        if len(rows) < 3:
            return tasks
        header = [str(x).strip() for x in rows[0]]
        # Current GPT template: 序号 / 提示词 / 模型 / 参考图 / 宽高比 / 次数
        # Also tolerate older template: 序号 / 提示词 / 参考图 / 宽高比 / 次数
        has_model_col = len(header) >= 3 and header[2] in {"模型", "模型版本"}
        for idx, row in enumerate(rows[2:], start=3):
            # pad columns
            r = list(row) + [""] * 8
            prompt = str(r[1] or "").strip()
            if has_model_col:
                refs = split_refs(r[3])
                aspect = normalize_aspect(r[4])
                repeat = max(1, as_int(r[5], 1))
            else:
                refs = split_refs(r[2])
                aspect = normalize_aspect(r[3])
                repeat = max(1, as_int(r[4], 1))
            # Ignore empty rows, but keep rows that have a prompt. Prompt is required by API.
            if not prompt and not refs:
                continue
            task = BatchTask(row_no=idx, prompt=prompt, reference_names=refs, aspect=aspect, repeat=repeat)
            if not prompt:
                task.status = "异常"
                task.error = "提示词不能为空"
            tasks.append(task)
        return tasks


class ImageMatcher:
    def __init__(self, directory: str | Path | None) -> None:
        self.directory = Path(directory).expanduser() if directory else None
        self.by_name: Dict[str, Path] = {}
        self.by_stem: Dict[str, Path] = {}
        self.scan()

    def scan(self) -> None:
        self.by_name.clear()
        self.by_stem.clear()
        if not self.directory or not self.directory.exists():
            return
        for p in self.directory.rglob("*"):
            if p.is_file() and p.suffix.lower() in IMAGE_EXTS:
                self.by_name[p.name.lower()] = p
                # only first stem wins
                self.by_stem.setdefault(p.stem.lower(), p)

    def find(self, name: str) -> Optional[Path]:
        if not name:
            return None
        p = Path(name).expanduser()
        if p.is_absolute() and p.exists():
            return p
        if self.directory:
            joined = self.directory / name
            if joined.exists():
                return joined
        key = Path(name).name.lower()
        if key in self.by_name:
            return self.by_name[key]
        stem = Path(name).stem.lower()
        return self.by_stem.get(stem)

    def attach(self, tasks: List[BatchTask]) -> None:
        for task in tasks:
            task.ref_paths.clear()
            missing: List[str] = []
            for ref in task.reference_names:
                p = self.find(ref)
                if p:
                    task.ref_paths.append(str(p))
                else:
                    missing.append(ref)
            if task.error:
                continue
            if missing:
                task.status = "异常"
                task.error = "参考图未找到：" + ", ".join(missing)
            else:
                task.status = "待提交"
                task.error = ""


class ApiClient:
    def __init__(self, base_url: str, api_key: str, log_fn=None) -> None:
        self.base_url = normalize_base_url(base_url)
        self.api_key = (api_key or "").strip()
        self.log_fn = log_fn or (lambda msg: None)
        self.ssl_context = ssl._create_unverified_context()
        if not self.base_url:
            raise ValueError("请先填写供应商地址")
        if not self.api_key:
            raise ValueError("请先填写 API Key")

    def _log(self, msg: str) -> None:
        try:
            self.log_fn(msg)
        except Exception:
            pass

    def request_json(self, method: str, path: str, data: Any = None, timeout: int = 30) -> Any:
        url = self.base_url + (path if path.startswith("/") else "/" + path)
        body = None
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Accept": "application/json",
            "User-Agent": f"{APP_NAME}/1.0",
        }
        if data is not None:
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=body, headers=headers, method=method.upper())
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=self.ssl_context) as resp:
                raw = resp.read()
                if not raw:
                    return {}
                text = raw.decode("utf-8", errors="replace")
                try:
                    return json.loads(text)
                except Exception:
                    return {"raw": text, "status_code": resp.status}
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", errors="replace")
            msg = raw[:1000]
            try:
                obj = json.loads(raw)
                msg = obj.get("message") or obj.get("error") or json.dumps(obj, ensure_ascii=False)[:1000]
            except Exception:
                pass
            raise RuntimeError(f"HTTP {e.code}: {msg}") from e
        except urllib.error.URLError as e:
            raise RuntimeError(f"网络请求失败：{e.reason}") from e

    def submit_image(self, prompt: str, aspect: str = "auto", ref_paths: Optional[List[str]] = None) -> Any:
        urls: List[str] = []
        for p in ref_paths or []:
            urls.append(data_url_from_file(p))
        payload = {
            "model": MODEL_NAME,
            "prompt": prompt,
            "metadata": {
                "aspectRatio": aspect or "auto",
                "urls": urls,
            },
        }
        # Reference app submits GPT image generation through /v1/videos.
        return self.request_json("POST", "/v1/videos", payload, timeout=60)

    def get_task(self, task_id: str) -> Any:
        return self.request_json("GET", f"/v1/videos/{urllib.parse.quote(str(task_id))}", timeout=30)

    def download_url(self, url: str, save_path_no_ext: Path) -> Path:
        # data URL
        if url.startswith("data:image/"):
            header, b64 = url.split(",", 1)
            mime = header.split(";")[0].replace("data:", "")
            ext = ext_from_mime(mime) or ".png"
            target = unique_path(save_path_no_ext.parent, save_path_no_ext.name, ext)
            target.write_bytes(base64.b64decode(b64))
            return target
        req = urllib.request.Request(url, headers={"User-Agent": f"{APP_NAME}/1.0"})
        with urllib.request.urlopen(req, timeout=120, context=self.ssl_context) as resp:
            content_type = (resp.headers.get("content-type") or "").split(";")[0].strip().lower()
            ext = ext_from_mime(content_type) or Path(urllib.parse.urlparse(url).path).suffix.lower() or ".png"
            if ext not in IMAGE_EXTS:
                ext = ".png"
            target = unique_path(save_path_no_ext.parent, save_path_no_ext.name, ext)
            target.write_bytes(resp.read())
            return target


def ext_from_mime(mime: str) -> Optional[str]:
    mime = (mime or "").lower()
    mapping = {
        "image/png": ".png",
        "image/jpeg": ".jpg",
        "image/jpg": ".jpg",
        "image/webp": ".webp",
        "image/gif": ".gif",
        "image/bmp": ".bmp",
        "image/tiff": ".tiff",
    }
    return mapping.get(mime)


def find_first(obj: Any, keys: Iterable[str]) -> Any:
    keys_lower = {k.lower() for k in keys}
    if isinstance(obj, dict):
        for k, v in obj.items():
            if str(k).lower() in keys_lower and v not in (None, ""):
                return v
        for v in obj.values():
            found = find_first(v, keys_lower)
            if found not in (None, ""):
                return found
    elif isinstance(obj, list):
        for v in obj:
            found = find_first(v, keys_lower)
            if found not in (None, ""):
                return found
    return None


def extract_task_id(resp: Any) -> Optional[str]:
    val = find_first(resp, ["id", "task_id", "taskId", "videoId", "video_id"])
    return str(val) if val not in (None, "") else None


def extract_status(resp: Any) -> str:
    val = find_first(resp, ["status", "state"])
    return str(val).lower() if val not in (None, "") else ""


def collect_result_urls(obj: Any) -> List[str]:
    urls: List[str] = []
    url_keys = {"url", "image_url", "imageUrl", "video_url", "videoUrl", "download_url", "downloadUrl"}
    b64_keys = {"b64_json", "base64", "image_base64"}
    if isinstance(obj, dict):
        for k, v in obj.items():
            if v in (None, ""):
                continue
            if k in url_keys and isinstance(v, str):
                urls.append(v)
            elif k in b64_keys and isinstance(v, str):
                if v.startswith("data:image/"):
                    urls.append(v)
                else:
                    urls.append("data:image/png;base64," + v)
            elif k == "links" and isinstance(v, dict):
                for vv in v.values():
                    if isinstance(vv, str) and vv:
                        urls.append(vv)
            else:
                urls.extend(collect_result_urls(v))
    elif isinstance(obj, list):
        for item in obj:
            urls.extend(collect_result_urls(item))
    # stable de-dup
    seen = set()
    result = []
    for u in urls:
        if isinstance(u, str) and u and u not in seen:
            seen.add(u)
            result.append(u)
    return result


def is_completed_status(status: str) -> bool:
    return status in {"completed", "succeeded", "success", "done", "finished"}


def is_failed_status(status: str) -> bool:
    return status in {"failed", "failure", "error", "cancelled", "canceled", "expired"}


class GptImageToolApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title(APP_NAME)
        self.root.geometry("1080x760")
        self.root.minsize(980, 680)
        self.config = ConfigManager()
        self.ui_queue: queue.Queue[Tuple[str, Any]] = queue.Queue()
        self.tasks: List[BatchTask] = []
        self.stop_event = threading.Event()
        self.worker_thread: Optional[threading.Thread] = None

        self._build_style()
        self._build_ui()
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.root.after(120, self.process_ui_queue)

    def _build_style(self) -> None:
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure("Title.TLabel", font=("PingFang SC", 18, "bold"))
        style.configure("Hint.TLabel", foreground="#666")
        style.configure("Primary.TButton", font=("PingFang SC", 12, "bold"), padding=8)
        style.configure("Small.TButton", padding=5)

    def _build_ui(self) -> None:
        outer = ttk.Frame(self.root, padding=12)
        outer.pack(fill=tk.BOTH, expand=True)

        header = ttk.Frame(outer)
        header.pack(fill=tk.X, pady=(0, 8))
        ttk.Label(header, text="寰宇 GPT Image 2 做图工具", style="Title.TLabel").pack(side=tk.LEFT)
        ttk.Label(header, text="仅保留：供应商/API Key、批量做图（按参考图名命名）、手动提交", style="Hint.TLabel").pack(side=tk.LEFT, padx=14)

        self.notebook = ttk.Notebook(outer)
        self.notebook.pack(fill=tk.BOTH, expand=True)

        self.settings_tab = ttk.Frame(self.notebook, padding=14)
        self.batch_tab = ttk.Frame(self.notebook, padding=14)
        self.manual_tab = ttk.Frame(self.notebook, padding=14)
        self.notebook.add(self.settings_tab, text="① 设置")
        self.notebook.add(self.batch_tab, text="② 批量做图")
        self.notebook.add(self.manual_tab, text="③ 手动提交")

        self._build_settings_tab()
        self._build_batch_tab()
        self._build_manual_tab()

        log_frame = ttk.LabelFrame(outer, text="运行日志", padding=8)
        log_frame.pack(fill=tk.BOTH, expand=False, pady=(10, 0))
        self.log_text = tk.Text(log_frame, height=8, wrap=tk.WORD, font=("Menlo", 11))
        log_scroll = ttk.Scrollbar(log_frame, orient=tk.VERTICAL, command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=log_scroll.set)
        self.log_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        log_scroll.pack(side=tk.RIGHT, fill=tk.Y)

    def _build_settings_tab(self) -> None:
        frm = self.settings_tab
        ttk.Label(frm, text="供应商地址", font=("PingFang SC", 13, "bold")).grid(row=0, column=0, sticky="w", pady=(0, 6))
        self.base_url_var = tk.StringVar(value=self.config.get("base_url", ""))
        ttk.Entry(frm, textvariable=self.base_url_var, width=76).grid(row=1, column=0, sticky="ew", padx=(0, 8))
        ttk.Label(frm, text="例如：https://xxx.example.com（程序会调用 /v1/videos）", style="Hint.TLabel").grid(row=2, column=0, sticky="w", pady=(4, 18))

        ttk.Label(frm, text="API Key", font=("PingFang SC", 13, "bold")).grid(row=3, column=0, sticky="w", pady=(0, 6))
        key_row = ttk.Frame(frm)
        key_row.grid(row=4, column=0, sticky="ew")
        self.api_key_var = tk.StringVar(value=self.config.get("api_key", ""))
        self.api_entry = ttk.Entry(key_row, textvariable=self.api_key_var, show="•")
        self.api_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 8))
        self.show_key_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(key_row, text="显示", variable=self.show_key_var, command=self.toggle_key).pack(side=tk.LEFT)

        ttk.Label(frm, text="固定模型", font=("PingFang SC", 13, "bold")).grid(row=5, column=0, sticky="w", pady=(22, 6))
        ttk.Label(frm, text=f"{MODEL_NAME}（按你的要求，只使用 GPT Image 2）", style="Hint.TLabel").grid(row=6, column=0, sticky="w")

        ttk.Label(frm, text="默认输出目录", font=("PingFang SC", 13, "bold")).grid(row=7, column=0, sticky="w", pady=(22, 6))
        out_row = ttk.Frame(frm)
        out_row.grid(row=8, column=0, sticky="ew")
        self.default_output_var = tk.StringVar(value=self.config.get("output_dir", DEFAULT_OUTPUT_DIR))
        ttk.Entry(out_row, textvariable=self.default_output_var).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 8))
        ttk.Button(out_row, text="选择", command=self.choose_default_output, style="Small.TButton").pack(side=tk.LEFT)

        options = ttk.Frame(frm)
        options.grid(row=9, column=0, sticky="w", pady=(20, 0))
        ttk.Label(options, text="轮询间隔(秒)").pack(side=tk.LEFT)
        self.poll_interval_var = tk.IntVar(value=int(self.config.get("poll_interval", 6)))
        ttk.Spinbox(options, from_=2, to=60, textvariable=self.poll_interval_var, width=6).pack(side=tk.LEFT, padx=(6, 20))
        ttk.Label(options, text="单任务最长等待(秒)").pack(side=tk.LEFT)
        self.poll_timeout_var = tk.IntVar(value=int(self.config.get("poll_timeout", 1800)))
        ttk.Spinbox(options, from_=60, to=7200, increment=60, textvariable=self.poll_timeout_var, width=8).pack(side=tk.LEFT, padx=(6, 0))

        btn_row = ttk.Frame(frm)
        btn_row.grid(row=10, column=0, sticky="w", pady=(28, 0))
        ttk.Button(btn_row, text="保存设置", command=self.save_settings, style="Primary.TButton").pack(side=tk.LEFT, padx=(0, 10))
        ttk.Button(btn_row, text="测试连接", command=self.test_connection).pack(side=tk.LEFT)

        frm.columnconfigure(0, weight=1)

    def _build_batch_tab(self) -> None:
        frm = self.batch_tab
        top = ttk.LabelFrame(frm, text="导入批量模板", padding=10)
        top.pack(fill=tk.X)

        self.excel_path_var = tk.StringVar()
        self.image_dir_var = tk.StringVar()
        self.output_dir_var = tk.StringVar(value=self.config.get("output_dir", DEFAULT_OUTPUT_DIR))

        self._path_row(top, "Excel 模板", self.excel_path_var, self.choose_excel, 0)
        self._path_row(top, "参考图目录", self.image_dir_var, self.choose_image_dir, 1)
        self._path_row(top, "输出目录", self.output_dir_var, self.choose_output_dir, 2)

        action_row = ttk.Frame(top)
        action_row.grid(row=3, column=1, sticky="w", pady=(10, 0))
        ttk.Button(action_row, text="导入/刷新任务", command=self.import_batch).pack(side=tk.LEFT, padx=(0, 8))
        ttk.Button(action_row, text="提交批量任务", command=self.start_batch, style="Primary.TButton").pack(side=tk.LEFT, padx=(0, 8))
        ttk.Button(action_row, text="停止", command=self.stop_work).pack(side=tk.LEFT, padx=(0, 8))
        ttk.Button(action_row, text="打开输出目录", command=lambda: self.open_path(self.output_dir_var.get())).pack(side=tk.LEFT)

        ttk.Label(top, text="命名规则：有参考图时，输出图片使用第一张参考图的文件名；重复/重名自动追加 _2、_3。", style="Hint.TLabel").grid(row=4, column=1, sticky="w", pady=(8, 0))
        top.columnconfigure(1, weight=1)

        mid = ttk.Frame(frm)
        mid.pack(fill=tk.X, pady=(10, 6))
        self.batch_summary_var = tk.StringVar(value="未导入任务")
        ttk.Label(mid, textvariable=self.batch_summary_var, style="Hint.TLabel").pack(side=tk.LEFT)
        self.progress_var = tk.DoubleVar(value=0)
        self.progress = ttk.Progressbar(mid, variable=self.progress_var, maximum=100, length=260)
        self.progress.pack(side=tk.RIGHT)

        table_frame = ttk.Frame(frm)
        table_frame.pack(fill=tk.BOTH, expand=True)
        columns = ("row", "prompt", "refs", "aspect", "repeat", "status", "output")
        self.task_tree = ttk.Treeview(table_frame, columns=columns, show="headings", height=16)
        headings = {
            "row": "行号",
            "prompt": "提示词",
            "refs": "参考图",
            "aspect": "宽高比",
            "repeat": "次数",
            "status": "状态",
            "output": "输出/错误",
        }
        widths = {"row": 60, "prompt": 280, "refs": 220, "aspect": 80, "repeat": 60, "status": 90, "output": 280}
        for c in columns:
            self.task_tree.heading(c, text=headings[c])
            self.task_tree.column(c, width=widths[c], anchor="w")
        yscroll = ttk.Scrollbar(table_frame, orient=tk.VERTICAL, command=self.task_tree.yview)
        xscroll = ttk.Scrollbar(table_frame, orient=tk.HORIZONTAL, command=self.task_tree.xview)
        self.task_tree.configure(yscrollcommand=yscroll.set, xscrollcommand=xscroll.set)
        self.task_tree.grid(row=0, column=0, sticky="nsew")
        yscroll.grid(row=0, column=1, sticky="ns")
        xscroll.grid(row=1, column=0, sticky="ew")
        table_frame.rowconfigure(0, weight=1)
        table_frame.columnconfigure(0, weight=1)

    def _build_manual_tab(self) -> None:
        frm = self.manual_tab
        form = ttk.LabelFrame(frm, text="手动提交单个任务", padding=12)
        form.pack(fill=tk.X)
        form.columnconfigure(1, weight=1)

        ttk.Label(form, text="提示词").grid(row=0, column=0, sticky="nw", padx=(0, 8), pady=(0, 8))
        self.manual_prompt = tk.Text(form, height=8, wrap=tk.WORD)
        self.manual_prompt.grid(row=0, column=1, sticky="ew", pady=(0, 8))

        ttk.Label(form, text="宽高比").grid(row=1, column=0, sticky="w", padx=(0, 8), pady=(0, 8))
        self.manual_aspect_var = tk.StringVar(value="auto")
        ttk.Combobox(form, textvariable=self.manual_aspect_var, values=ASPECT_VALUES, state="readonly", width=14).grid(row=1, column=1, sticky="w", pady=(0, 8))

        ttk.Label(form, text="参考图").grid(row=2, column=0, sticky="w", padx=(0, 8), pady=(0, 8))
        ref_row = ttk.Frame(form)
        ref_row.grid(row=2, column=1, sticky="ew", pady=(0, 8))
        self.manual_refs_var = tk.StringVar(value="未选择（文生图）")
        ttk.Label(ref_row, textvariable=self.manual_refs_var, style="Hint.TLabel").pack(side=tk.LEFT, fill=tk.X, expand=True)
        ttk.Button(ref_row, text="选择图片", command=self.choose_manual_refs).pack(side=tk.LEFT, padx=(8, 4))
        ttk.Button(ref_row, text="清空", command=self.clear_manual_refs).pack(side=tk.LEFT)
        self.manual_ref_paths: List[str] = []

        ttk.Label(form, text="输出目录").grid(row=3, column=0, sticky="w", padx=(0, 8), pady=(0, 8))
        out_row = ttk.Frame(form)
        out_row.grid(row=3, column=1, sticky="ew", pady=(0, 8))
        self.manual_output_var = tk.StringVar(value=self.config.get("output_dir", DEFAULT_OUTPUT_DIR))
        ttk.Entry(out_row, textvariable=self.manual_output_var).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 8))
        ttk.Button(out_row, text="选择", command=self.choose_manual_output).pack(side=tk.LEFT)

        btns = ttk.Frame(form)
        btns.grid(row=4, column=1, sticky="w", pady=(10, 0))
        ttk.Button(btns, text="提交并下载", command=self.start_manual, style="Primary.TButton").pack(side=tk.LEFT, padx=(0, 8))
        ttk.Button(btns, text="停止", command=self.stop_work).pack(side=tk.LEFT, padx=(0, 8))
        ttk.Button(btns, text="打开输出目录", command=lambda: self.open_path(self.manual_output_var.get())).pack(side=tk.LEFT)

        self.manual_status_var = tk.StringVar(value="等待提交")
        ttk.Label(frm, textvariable=self.manual_status_var, style="Hint.TLabel").pack(anchor="w", pady=(12, 0))

    def _path_row(self, parent: ttk.Frame, label: str, var: tk.StringVar, command, row: int) -> None:
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", padx=(0, 8), pady=4)
        ttk.Entry(parent, textvariable=var).grid(row=row, column=1, sticky="ew", pady=4)
        ttk.Button(parent, text="选择", command=command).grid(row=row, column=2, sticky="w", padx=(8, 0), pady=4)

    def toggle_key(self) -> None:
        self.api_entry.configure(show="" if self.show_key_var.get() else "•")

    def choose_default_output(self) -> None:
        path = filedialog.askdirectory(initialdir=self.default_output_var.get() or str(Path.home() / "Desktop"))
        if path:
            self.default_output_var.set(path)

    def choose_excel(self) -> None:
        path = filedialog.askopenfilename(title="选择 Excel 模板", filetypes=[("Excel/CSV", "*.xlsx *.csv"), ("所有文件", "*.*")])
        if path:
            self.excel_path_var.set(path)
            # Auto guess image dir: same folder
            if not self.image_dir_var.get():
                self.image_dir_var.set(str(Path(path).parent))

    def choose_image_dir(self) -> None:
        path = filedialog.askdirectory(title="选择参考图目录", initialdir=self.image_dir_var.get() or str(Path.home() / "Desktop"))
        if path:
            self.image_dir_var.set(path)

    def choose_output_dir(self) -> None:
        path = filedialog.askdirectory(title="选择输出目录", initialdir=self.output_dir_var.get() or str(Path.home() / "Desktop"))
        if path:
            self.output_dir_var.set(path)

    def choose_manual_output(self) -> None:
        path = filedialog.askdirectory(title="选择输出目录", initialdir=self.manual_output_var.get() or str(Path.home() / "Desktop"))
        if path:
            self.manual_output_var.set(path)

    def choose_manual_refs(self) -> None:
        paths = filedialog.askopenfilenames(title="选择参考图", filetypes=[("图片", "*.png *.jpg *.jpeg *.webp *.gif *.bmp *.tif *.tiff"), ("所有文件", "*.*")])
        if paths:
            self.manual_ref_paths = list(paths)
            names = [Path(p).name for p in self.manual_ref_paths]
            self.manual_refs_var.set(", ".join(names))

    def clear_manual_refs(self) -> None:
        self.manual_ref_paths = []
        self.manual_refs_var.set("未选择（文生图）")

    def save_settings(self) -> None:
        self.config.set("base_url", normalize_base_url(self.base_url_var.get()))
        self.config.set("api_key", self.api_key_var.get().strip())
        self.config.set("output_dir", self.default_output_var.get().strip() or DEFAULT_OUTPUT_DIR)
        self.config.set("poll_interval", int(self.poll_interval_var.get() or 6))
        self.config.set("poll_timeout", int(self.poll_timeout_var.get() or 1800))
        self.config.save()
        self.base_url_var.set(self.config.get("base_url", ""))
        self.output_dir_var.set(self.config.get("output_dir", DEFAULT_OUTPUT_DIR))
        self.manual_output_var.set(self.config.get("output_dir", DEFAULT_OUTPUT_DIR))
        self.log("✅ 设置已保存")
        messagebox.showinfo(APP_NAME, "设置已保存")

    def test_connection(self) -> None:
        self.save_settings()
        def worker():
            try:
                client = self.make_client()
                # Prefer harmless status endpoint; if supplier has no status, return body/error in log.
                try:
                    data = client.request_json("GET", "/api/status", timeout=15)
                    self.ui_queue.put(("log", "✅ 连接成功：/api/status 有响应"))
                    self.ui_queue.put(("log", json.dumps(data, ensure_ascii=False)[:600]))
                    self.ui_queue.put(("message", ("测试连接", "连接成功")))
                except Exception as e:
                    self.ui_queue.put(("log", f"⚠️ /api/status 未通过，但地址/API Key 已保存。错误：{e}"))
                    self.ui_queue.put(("message", ("测试连接", "设置已保存。/api/status 未通过，不影响 /v1/videos 供应商接口使用；请提交小任务验证。")))
            except Exception as e:
                self.ui_queue.put(("error", f"测试失败：{e}"))
        threading.Thread(target=worker, daemon=True).start()

    def make_client(self) -> ApiClient:
        return ApiClient(self.config.get("base_url", ""), self.config.get("api_key", ""), log_fn=lambda m: self.ui_queue.put(("log", m)))

    def import_batch(self) -> None:
        path = self.excel_path_var.get().strip()
        if not path:
            messagebox.showwarning(APP_NAME, "请先选择 Excel 模板")
            return
        try:
            self.tasks = SimpleXlsxReader.parse_template(path)
            matcher = ImageMatcher(self.image_dir_var.get().strip())
            matcher.attach(self.tasks)
            self.refresh_task_tree()
            ok = sum(1 for t in self.tasks if not t.error)
            bad = len(self.tasks) - ok
            self.batch_summary_var.set(f"已导入 {len(self.tasks)} 行任务；可提交 {ok}；异常 {bad}。固定模型：{MODEL_NAME}")
            self.log(f"📥 导入完成：总计 {len(self.tasks)}，可提交 {ok}，异常 {bad}")
        except Exception as e:
            self.log("❌ 导入失败：" + str(e))
            self.log(traceback.format_exc())
            messagebox.showerror(APP_NAME, f"导入失败：{e}")

    def refresh_task_tree(self) -> None:
        self.task_tree.delete(*self.task_tree.get_children())
        for idx, t in enumerate(self.tasks):
            output = "; ".join(Path(p).name for p in t.outputs) if t.outputs else t.error
            prompt_short = t.prompt.replace("\n", " ")
            if len(prompt_short) > 120:
                prompt_short = prompt_short[:117] + "..."
            self.task_tree.insert("", tk.END, iid=str(idx), values=(t.row_no, prompt_short, t.refs_display, t.aspect, t.repeat, t.status, output))

    def update_task_row(self, idx: int) -> None:
        if idx < 0 or idx >= len(self.tasks):
            return
        t = self.tasks[idx]
        output = "; ".join(Path(p).name for p in t.outputs) if t.outputs else t.error
        prompt_short = t.prompt.replace("\n", " ")
        if len(prompt_short) > 120:
            prompt_short = prompt_short[:117] + "..."
        if self.task_tree.exists(str(idx)):
            self.task_tree.item(str(idx), values=(t.row_no, prompt_short, t.refs_display, t.aspect, t.repeat, t.status, output))
            self.task_tree.see(str(idx))

    def start_batch(self) -> None:
        self.save_settings()
        if self.worker_thread and self.worker_thread.is_alive():
            messagebox.showwarning(APP_NAME, "已有任务正在运行")
            return
        if not self.tasks:
            self.import_batch()
        runnable = [(i, t) for i, t in enumerate(self.tasks) if not t.error]
        if not runnable:
            messagebox.showwarning(APP_NAME, "没有可提交的任务")
            return
        out_dir = self.output_dir_var.get().strip() or self.config.get("output_dir", DEFAULT_OUTPUT_DIR)
        ensure_dir(out_dir)
        self.stop_event.clear()
        self.progress_var.set(0)
        self.worker_thread = threading.Thread(target=self.batch_worker, args=(runnable, out_dir), daemon=True)
        self.worker_thread.start()

    def start_manual(self) -> None:
        self.save_settings()
        if self.worker_thread and self.worker_thread.is_alive():
            messagebox.showwarning(APP_NAME, "已有任务正在运行")
            return
        prompt = self.manual_prompt.get("1.0", tk.END).strip()
        if not prompt:
            messagebox.showwarning(APP_NAME, "请填写提示词")
            return
        out_dir = self.manual_output_var.get().strip() or self.config.get("output_dir", DEFAULT_OUTPUT_DIR)
        ensure_dir(out_dir)
        aspect = self.manual_aspect_var.get() or "auto"
        refs = list(self.manual_ref_paths)
        self.stop_event.clear()
        self.manual_status_var.set("正在提交...")
        self.worker_thread = threading.Thread(target=self.manual_worker, args=(prompt, aspect, refs, out_dir), daemon=True)
        self.worker_thread.start()

    def stop_work(self) -> None:
        self.stop_event.set()
        self.log("⏸️ 已请求停止。正在等待当前网络请求结束...")

    def batch_worker(self, runnable: List[Tuple[int, BatchTask]], out_dir: str) -> None:
        try:
            client = self.make_client()
            expanded: List[Tuple[int, BatchTask, int]] = []
            for idx, task in runnable:
                for repeat_idx in range(1, task.repeat + 1):
                    expanded.append((idx, task, repeat_idx))
            total = len(expanded)
            pending: List[Dict[str, Any]] = []
            done_count = 0
            self.ui_queue.put(("log", f"🚀 开始提交批量任务：{total} 个生成请求"))

            for pos, (idx, task, repeat_idx) in enumerate(expanded, start=1):
                if self.stop_event.is_set():
                    break
                task.status = f"提交中 {repeat_idx}/{task.repeat}"
                self.ui_queue.put(("task", idx))
                self.ui_queue.put(("log", f"📤 [{pos}/{total}] 提交：行 {task.row_no}，输出名按参考图「{task.name_stem}」"))
                try:
                    resp = client.submit_image(task.prompt, task.aspect, task.ref_paths)
                    task_id = extract_task_id(resp)
                    urls = collect_result_urls(resp)
                    if task_id:
                        task.task_ids.append(task_id)
                    if urls:
                        saved = self.download_first_result(client, urls, Path(out_dir), task.name_stem)
                        task.outputs.append(str(saved))
                        task.status = "已完成"
                        done_count += 1
                        self.ui_queue.put(("log", f"✅ [{pos}/{total}] 已下载：{saved.name}"))
                    elif task_id:
                        task.status = "等待结果"
                        pending.append({"idx": idx, "task": task, "task_id": task_id, "stem": task.name_stem, "submitted_at": time.time(), "pos": pos})
                        self.ui_queue.put(("log", f"🕒 [{pos}/{total}] 任务ID：{task_id}"))
                    else:
                        raise RuntimeError("响应中没有任务ID或图片链接")
                except Exception as e:
                    task.status = "失败"
                    task.error = str(e)
                    done_count += 1
                    self.ui_queue.put(("log", f"❌ [{pos}/{total}] 失败：{e}"))
                self.ui_queue.put(("task", idx))
                self.ui_queue.put(("progress", done_count / total * 100))

            poll_interval = int(self.config.get("poll_interval", 6))
            poll_timeout = int(self.config.get("poll_timeout", 1800))
            self.ui_queue.put(("log", f"🔎 开始轮询 {len(pending)} 个未完成任务"))
            while pending and not self.stop_event.is_set():
                now = time.time()
                next_pending: List[Dict[str, Any]] = []
                for item in pending:
                    idx = item["idx"]
                    task = item["task"]
                    task_id = item["task_id"]
                    if self.stop_event.is_set():
                        next_pending.append(item)
                        continue
                    if now - item["submitted_at"] > poll_timeout:
                        task.status = "超时"
                        task.error = f"等待超过 {poll_timeout} 秒，任务ID：{task_id}"
                        done_count += 1
                        self.ui_queue.put(("task", idx))
                        self.ui_queue.put(("log", f"⏱️ 任务超时：{task_id}"))
                        continue
                    try:
                        resp = client.get_task(task_id)
                        status = extract_status(resp)
                        urls = collect_result_urls(resp)
                        if urls or is_completed_status(status):
                            if not urls:
                                raise RuntimeError("任务已完成，但响应中没有图片链接")
                            saved = self.download_first_result(client, urls, Path(out_dir), item["stem"])
                            task.outputs.append(str(saved))
                            task.status = "已完成"
                            done_count += 1
                            self.ui_queue.put(("log", f"✅ 任务完成并下载：{task_id} -> {saved.name}"))
                        elif is_failed_status(status):
                            err = find_first(resp, ["error", "message"]) or "任务失败"
                            task.status = "失败"
                            task.error = str(err)
                            done_count += 1
                            self.ui_queue.put(("log", f"❌ 任务失败：{task_id}，{err}"))
                        else:
                            task.status = f"生成中 {status or 'pending'}"
                            next_pending.append(item)
                        self.ui_queue.put(("task", idx))
                    except Exception as e:
                        # transient query errors: keep waiting, but log once in row status
                        task.status = "查询中"
                        task.error = f"查询暂时失败：{e}"
                        next_pending.append(item)
                        self.ui_queue.put(("task", idx))
                        self.ui_queue.put(("log", f"⚠️ 查询失败，稍后重试：{task_id}，{e}"))
                    self.ui_queue.put(("progress", done_count / total * 100))
                pending = next_pending
                if pending:
                    time.sleep(poll_interval)

            if self.stop_event.is_set():
                self.ui_queue.put(("log", "⏹️ 批量任务已停止"))
            else:
                self.ui_queue.put(("progress", 100))
                self.ui_queue.put(("log", "🎉 批量任务完成"))
                self.ui_queue.put(("message", ("批量任务", "批量任务完成")))
        except Exception as e:
            self.ui_queue.put(("error", f"批量任务异常：{e}\n{traceback.format_exc()}"))

    def manual_worker(self, prompt: str, aspect: str, refs: List[str], out_dir: str) -> None:
        try:
            client = self.make_client()
            stem = sanitize_filename(Path(refs[0]).stem if refs else f"manual_{time.strftime('%Y%m%d_%H%M%S')}")
            self.ui_queue.put(("manual_status", "正在提交任务..."))
            self.ui_queue.put(("log", f"📤 手动提交：模型 {MODEL_NAME}，参考图 {len(refs)} 张"))
            resp = client.submit_image(prompt, aspect, refs)
            task_id = extract_task_id(resp)
            urls = collect_result_urls(resp)
            if urls:
                saved = self.download_first_result(client, urls, Path(out_dir), stem)
                self.ui_queue.put(("manual_status", f"完成：{saved}"))
                self.ui_queue.put(("log", f"✅ 手动任务已下载：{saved}"))
                self.ui_queue.put(("message", ("手动提交", f"已完成并下载：\n{saved}")))
                return
            if not task_id:
                raise RuntimeError("响应中没有任务ID或图片链接")
            self.ui_queue.put(("manual_status", f"已提交，任务ID：{task_id}，等待生成..."))
            self.ui_queue.put(("log", f"🕒 手动任务ID：{task_id}"))
            start = time.time()
            poll_interval = int(self.config.get("poll_interval", 6))
            poll_timeout = int(self.config.get("poll_timeout", 1800))
            while not self.stop_event.is_set():
                if time.time() - start > poll_timeout:
                    raise TimeoutError(f"等待超过 {poll_timeout} 秒，任务ID：{task_id}")
                resp = client.get_task(task_id)
                status = extract_status(resp)
                urls = collect_result_urls(resp)
                self.ui_queue.put(("manual_status", f"任务ID：{task_id}，状态：{status or 'pending'}"))
                if urls or is_completed_status(status):
                    if not urls:
                        raise RuntimeError("任务已完成，但响应中没有图片链接")
                    saved = self.download_first_result(client, urls, Path(out_dir), stem)
                    self.ui_queue.put(("manual_status", f"完成：{saved}"))
                    self.ui_queue.put(("log", f"✅ 手动任务已下载：{saved}"))
                    self.ui_queue.put(("message", ("手动提交", f"已完成并下载：\n{saved}")))
                    return
                if is_failed_status(status):
                    err = find_first(resp, ["error", "message"]) or "任务失败"
                    raise RuntimeError(str(err))
                time.sleep(poll_interval)
            self.ui_queue.put(("manual_status", "已停止"))
        except Exception as e:
            self.ui_queue.put(("manual_status", f"失败：{e}"))
            self.ui_queue.put(("error", f"手动任务失败：{e}"))

    def download_first_result(self, client: ApiClient, urls: List[str], out_dir: Path, stem: str) -> Path:
        if not urls:
            raise RuntimeError("没有可下载的图片链接")
        # Some APIs return video_url for image tasks, but the URL points to image content.
        return client.download_url(urls[0], out_dir / sanitize_filename(stem))

    def process_ui_queue(self) -> None:
        try:
            while True:
                typ, payload = self.ui_queue.get_nowait()
                if typ == "log":
                    self.log(str(payload))
                elif typ == "error":
                    self.log(str(payload))
                    messagebox.showerror(APP_NAME, str(payload)[:1500])
                elif typ == "message":
                    title, msg = payload
                    messagebox.showinfo(title, msg)
                elif typ == "task":
                    self.update_task_row(int(payload))
                elif typ == "progress":
                    self.progress_var.set(float(payload))
                elif typ == "manual_status":
                    self.manual_status_var.set(str(payload))
        except queue.Empty:
            pass
        self.root.after(120, self.process_ui_queue)

    def log(self, msg: str) -> None:
        ts = time.strftime("%H:%M:%S")
        self.log_text.insert(tk.END, f"[{ts}] {msg}\n")
        self.log_text.see(tk.END)

    def open_path(self, path: str) -> None:
        path = path.strip() or DEFAULT_OUTPUT_DIR
        ensure_dir(path)
        try:
            import subprocess
            subprocess.Popen(["open", path])
        except Exception as e:
            messagebox.showerror(APP_NAME, f"打开失败：{e}")

    def on_close(self) -> None:
        self.stop_event.set()
        try:
            self.save_settings()
        except Exception:
            pass
        self.root.destroy()


def main() -> None:
    root = tk.Tk()
    app = GptImageToolApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
