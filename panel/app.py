#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Grok Register 账号面板 + 启动注册（代理/节点由本机 Clash 管理）"""

from __future__ import annotations

import hashlib
import io
import math
import json
import os
import queue
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from collections import deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Ensure stdout/stderr use UTF-8 on Windows (default is GBK/CP936)
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
from typing import Any, Deque, Dict, List, Optional, Set, Tuple
from flask import (
    Flask,
    Response,
    jsonify,
    redirect,
    render_template_string,
    request,
    send_file,
    session,
    url_for,
)
from concurrency import clamp_concurrency
from pagination import paginate_rows

# Project root = parent of panel/ (Windows / portable layout)
_DEFAULT_ROOT = Path(__file__).resolve().parent.parent
BASE_DIR = Path(os.environ.get("GROK_REGISTER_DIR", str(_DEFAULT_ROOT))).resolve()
# 面板默认不设登录密码（本机 127.0.0.1）。若需开启：PANEL_AUTH=1 且 PANEL_PASSWORD=xxx
PANEL_AUTH = os.environ.get("PANEL_AUTH", "0").strip() not in ("0", "false", "False", "no", "")
PANEL_PASSWORD = os.environ.get("PANEL_PASSWORD", "admin")
HOST = os.environ.get("PANEL_HOST", "0.0.0.0")
PORT = int(os.environ.get("PANEL_PORT", "8787"))
SECRET = REPLACE_ME"PANEL_SECRET", "grok-register-panel-local-secret")
CLASH_API = os.environ.get("CLASH_API", "http://127.0.0.1:9090").rstrip("/")
CLASH_SECRET = os.environ.get("CLASH_SECRET", "")
# Prefer project venv; Windows uses Scripts\python.exe
_VENV_WIN = BASE_DIR / ".venv" / "Scripts" / "python.exe"
_VENV_UNIX = BASE_DIR / ".venv" / "bin" / "python"
_DEFAULT_PY = (
    str(_VENV_WIN)
    if _VENV_WIN.exists()
    else (str(_VENV_UNIX) if _VENV_UNIX.exists() else sys.executable)
)
VENV_PYTHON = os.environ.get("GROK_PYTHON", _DEFAULT_PY)
MAIN_SCRIPT = BASE_DIR / "grok_register_ttk.py"
CONFIG_PATH = BASE_DIR / "config.json"
PROXY_URL = os.environ.get("GROK_PROXY", "http://127.0.0.1:7890")
LOG_DIR = Path(os.environ.get("PANEL_LOG_DIR", str(BASE_DIR / "data" / "logs"))).resolve()
LOG_DIR.mkdir(parents=True, exist_ok=True)
ICLOUD_DATA_DIR = BASE_DIR / "data"
ICLOUD_DATA_DIR.mkdir(parents=True, exist_ok=True)
ICLOUD_POOL_PATH = Path(
    os.environ.get("ICLOUD_POOL_FILE", str(ICLOUD_DATA_DIR / "icloud_pool.txt"))
).resolve()
ICLOUD_REGISTRY_PATH = Path(
    os.environ.get(
        "ICLOUD_REGISTRY_FILE",
        str(ICLOUD_DATA_DIR / "icloud_mailboxes.json"),
    )
).resolve()
MICROSOFT_POOL_PATH = Path(
    os.environ.get("MICROSOFT_POOL_FILE", str(ICLOUD_DATA_DIR / "microsoft_pool.txt"))
).resolve()
MICROSOFT_REGISTRY_PATH = Path(
    os.environ.get(
        "MICROSOFT_REGISTRY_FILE",
        str(ICLOUD_DATA_DIR / "microsoft_mailboxes.json"),
    )
).resolve()

# SSO → real CPA (CLIProxyAPI OAuth JSON)
CPA_DIR = Path(os.environ.get("CPA_DIR", str(BASE_DIR / "data" / "cpa"))).resolve()
CPA_DIR.mkdir(parents=True, exist_ok=True)
CONSOLE_DIR = Path(os.environ.get("GROK_CONSOLE_DIR", str(BASE_DIR / "console"))).resolve()
CONSOLE_DIR.mkdir(parents=True, exist_ok=True)
CONSOLE_PROTOCOL_PATH = Path(
    os.environ.get("GROK_CONSOLE_OUTPUT_FILE", str(CONSOLE_DIR / "console_protocol.json"))
).resolve()
CONSOLE_PUSH_INDEX_PATH = Path(
    os.environ.get(
        "GROK_CONSOLE_PUSH_INDEX_PATH",
        str(BASE_DIR / "data" / "console_push_index.json"),
    )
).resolve()
CPA_INDEX_PATH = CPA_DIR / "index.json"
CPA_FAILED_PATH = CPA_DIR / "failed.jsonl"
EXPORT_INDEX_PATH = Path(
    os.environ.get(
        "SSO_EXPORT_INDEX_PATH",
        str(BASE_DIR / "data" / "sso_export_index.json"),
    )
).resolve()
EXPORT_INDEX_PATH.parent.mkdir(parents=True, exist_ok=True)
ARCHIVE_DIR = Path(
    os.environ.get("ARCHIVE_DIR", str(BASE_DIR / "data" / "archive"))
).resolve()
ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
SSO2CPA_PATH = Path(
    os.environ.get("SSO2CPA_PATH", str(BASE_DIR / "lib"))
).resolve()
AUTO_CPA = os.environ.get("AUTO_CPA", "1").strip() not in ("0", "false", "False", "no")
CPA_DELAY = float(os.environ.get("CPA_DELAY", "1.0"))
# workspace mode: register (本机注册) | upload (上传 SSO 整批替换)
_workspace_mode = "register"
_workspace_batch = 0
_workspace_meta: Dict = {
    "mode": "register",
    "batch": 0,
    "source": "",
    "total": 0,
    "queued": 0,
    "updated_at": "",
}
# Hard wall-clock per register round (one account). Stuck process is killed, next round starts.
DEFAULT_ROUND_TIMEOUT_SEC = 300
DEFAULT_STABLE_REGISTER_CONCURRENCY = int(
    os.environ.get("GROK_STABLE_REGISTER_CONCURRENCY", "8")
)

BEIJING_TZ = timezone(timedelta(hours=8))
LOG_TIME_RE = re.compile(r"\[(\d{2}):(\d{2}):(\d{2})\]")
LOG_FILE_DATE_RE = re.compile(r"run_(\d{8})_(\d{6})")
ROUND_FAIL_RE = re.compile(r"第\s+(\d+)\s+轮失败")
DEFAULT_PROTOCOL_REGISTER_CONCURRENCY = int(
    os.environ.get("GROK_PROTOCOL_REGISTER_CONCURRENCY", "50")
)
MAX_PROTOCOL_REGISTER_CONCURRENCY = 50
MAX_EXPORT_COUNT = 500
REGISTER_START_STAGGER_SEC = float(
    os.environ.get("GROK_REGISTER_START_STAGGER_SEC", "1.2")
)
PROTOCOL_START_STAGGER_SEC = float(
    os.environ.get("GROK_PROTOCOL_START_STAGGER_SEC", "0.05")
)
REGISTER_FAIL_COOLDOWN_SEC = float(
    os.environ.get("GROK_REGISTER_FAIL_COOLDOWN_SEC", "6")
)
# Optional: talk to local Clash Meta external-controller for node list.
# Default: external Clash managed by user; node UI is best-effort.
ENABLE_CLASH_UI = os.environ.get("ENABLE_CLASH_UI", "1").strip() not in (
    "0",
    "false",
    "False",
    "no",
)
USE_EMBEDDED_CLASH = os.environ.get("USE_EMBEDDED_CLASH", "1").strip() not in (
    "0",
    "false",
    "False",
    "no",
)

# import shared convert core
for _p in (str(SSO2CPA_PATH), str(BASE_DIR / "lib"), str(Path(__file__).resolve().parent)):
    if _p and _p not in sys.path:
        sys.path.insert(0, _p)
try:
    from sso2cpa_core import (  # type: ignore
        build_sub2_payload,
        cpa_to_sub2_account,
        convert_one,
        normalize_sso,
        parse_uploaded_records,
        safe_filename as cpa_safe_filename,
        sso_fingerprint,
    )

    _CPA_CORE_OK = True
    _CPA_CORE_ERR = ""
except Exception as _e:  # pragma: no cover
    convert_one = None  # type: ignore
    build_sub2_payload = None  # type: ignore
    cpa_to_sub2_account = None  # type: ignore
    parse_uploaded_records = None  # type: ignore
    normalize_sso = lambda t: (t or "").strip()  # type: ignore
    cpa_safe_filename = lambda s: re.sub(r"[^\w.@+-]+", "_", s or "unknown")[:100]  # type: ignore
    sso_fingerprint = lambda s: hashlib.sha256((s or "").encode()).hexdigest()  # type: ignore
    _CPA_CORE_OK = False
    _CPA_CORE_ERR = str(_e)

try:
    import clash_manager as _clash_mgr  # type: ignore

    _CLASH_MGR_OK = True
    _CLASH_MGR_ERR = ""
except Exception as _e:  # pragma: no cover
    _clash_mgr = None  # type: ignore
    _CLASH_MGR_OK = False
    _CLASH_MGR_ERR = str(_e)

try:
    from base_mailbox import ICloudMailbox as _ICloudMailbox

    _ICLOUD_IMPORT_OK = True
    _ICLOUD_IMPORT_ERR = ""
except Exception as _e:  # pragma: no cover
    _ICloudMailbox = None  # type: ignore
    _ICLOUD_IMPORT_OK = False
    _ICLOUD_IMPORT_ERR = str(_e)

try:
    from base_mailbox import MicrosoftMailbox as _MicrosoftMailbox

    _MICROSOFT_IMPORT_OK = True
    _MICROSOFT_IMPORT_ERR = ""
except Exception as _e:  # pragma: no cover
    _MicrosoftMailbox = None  # type: ignore
    _MICROSOFT_IMPORT_OK = False
    _MICROSOFT_IMPORT_ERR = str(_e)

HK_RE = re.compile(r"(香港|Hong\s*Kong|\bHK\b|🇭🇰)", re.I)

app = Flask(__name__)
app.secret_key = SECRET

# --------------- job state ---------------
_job_lock = threading.Lock()
_job: Dict = {
    "running": False,
    "stop": False,
    "pid": None,
    "started_at": None,
    "finished_at": None,
    "count": 0,
    "concurrency": 1,
    "requested_concurrency": 1,
    "effective_concurrency": 1,
    "register_mode": "browser",
    "active_rounds": [],
    "success": 0,
    "fail": 0,
    "current_round": 0,
    "current_node": "",
    "node_mode": "fixed",  # fixed | rotate_on_fail | rotate_each
    "node_list": [],
    "node_index": 0,
    "log_path": "",
    "last_error": "",
    "status": "idle",
}
_icloud_check_lock = threading.Lock()
_icloud_check_job: Dict[str, Any] = {
    "running": False,
    "total": 0,
    "finished": 0,
    "success": 0,
    "failed": 0,
    "started_at": "",
    "finished_at": "",
}
_microsoft_check_lock = threading.Lock()
_microsoft_check_job: Dict[str, Any] = {
    "running": False,
    "total": 0,
    "finished": 0,
    "success": 0,
    "failed": 0,
    "started_at": "",
    "finished_at": "",
}
_microsoft_registry_lock = threading.Lock()
LOG_MEMORY_LIMIT = int(os.environ.get("PANEL_LOG_MEMORY_LIMIT", "800"))
LOG_RESPONSE_LIMIT = int(os.environ.get("PANEL_LOG_RESPONSE_LIMIT", "350"))
_logs: Deque[str] = deque(maxlen=max(200, LOG_MEMORY_LIMIT))
_proc_lock = threading.Lock()
_active_procs: Dict[int, subprocess.Popen] = {}
_config_write_lock = threading.Lock()

# --------------- CPA auto-convert queue ---------------
_cpa_lock = threading.Lock()
_cpa_q: "queue.Queue[Optional[dict]]" = queue.Queue()
_cpa_state: Dict = {
    "enabled": AUTO_CPA,
    "core_ok": _CPA_CORE_OK,
    "core_error": _CPA_CORE_ERR,
    "pending": 0,
    "ok": 0,
    "fail": 0,
    "running": False,
    "last_error": "",
    "last_ok_email": "",
}
_cpa_done: Set[str] = set()  # sso fingerprints already converted
_cpa_inflight: Set[str] = set()
_sso_export_done: Set[str] = set()
_sso_export_lock = threading.Lock()


def log_line(msg: str):
    ts = datetime.now().strftime("%H:%M:%S")
    line = f"[{ts}] {msg}"
    _logs.append(line)
    path = _job.get("log_path")
    if path:
        try:
            with open(path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception:
            pass


# 日志过滤：只保留关键信息，屏蔽第三方库噪音
# 注意：不要把业务日志里的 Camoufox/Playwright 字样当噪音误杀
_LOG_NOISE_PATTERNS = re.compile(
    r"(?i)"
    r"(<html|<!doctype|<div|<script|<svg|<path\b)"          # HTML 片段
    r"|(?:^|\s)(?:playwright|drissionpage|selenium|urllib3)[\s:.]"  # 库调试，不含业务 Camoufox
    r"|(connection\.(reusable|pool)|starting new (http|https))"  # urllib3 连接日志
    r"|(\bDEBUG\b|\bTRACE\b)"                                # 调试级别
    r"|(node:|child_process|events\.js|node_modules)"        # Node.js 内部
    r"|(pip\s|Downloading\s|Installing collected)"           # pip 安装
)
_LOG_KEY_PREFIXES = ("[*]", "[+]", "[-]", "[!]", "[Debug]", "[i]", "[OK]", "[ERR]")
_LOG_KEY_KEYWORDS = (
    "注册成功", "注册失败", "任务结束", "任务异常", "浏览器已启动", "开始注册",
    "验证码", "邮箱", "NSFW", "CPA", "SSO", "OAuth", "账号", "停止", "清理",
    "成功账号", "当前统计", "保存", "失败", "成功", "启动", "结束",
    "浏览器", "Camoufox", "Chromium", "硬超时", "下载", "就绪",
)
# 噪音行模式（即使是 [*] 前缀也过滤）：Cloudflare 轮询、GC 回收、网络模式重复
_LOG_NOISE_LINES = re.compile(
    r"(?i)"
    r"(等待\s*Cloudflare\s*人机验证)"           # Cloudflare 轮询刷屏
    r"|(Cloudflare\s*token\s*为空.*继续检测)"    # Cloudflare token 空轮询
    r"|(Python\s*GC\s*已回收)"                  # GC 回收细节
    r"|(浏览器网络模式)"                        # 每轮重复的网络模式
    r"|(浏览器已启动)(?!.*\b第\b)"              # 第 N 轮以外的「浏览器已启动」重复
    r"|(邮箱源\s*\w+\s*创建成功)"               # 与「已创建邮箱」重复
    r"|(已创建邮箱.*源=)"                       # 与「已创建 tempmailer 邮箱」重复
    r"|(资料已填:)"                             # 与「已填写注册资料并提交」重复
    r"|(Turnstile\s*二次复用完成)"              # 调试细节
    r"|(提交前仍卡住.*复用\s*Turnstile)"        # 调试细节
    r"|(\[Debug\]\s*(CreateEmailValidationCode|VerifyEmailValidationCode|CreateUserAndSession(?:V2)?|/auth/).*\bHTTP\s+200\b)"  # 成功协议请求
    r"|(\[Debug\]\s*(set_tos_accepted|set_birth_date|update_nsfw).*status:\s*200\b)"  # 成功设置请求
    r"|(Protocol\s+SSO\s+candidate\s+#\d+\s+invalid)"  # 旧版本候选试错日志
)


def _strip_inner_timestamp(line: str) -> str:
    """去掉子进程日志自带的时间戳，避免与 panel 的 log_line 时间戳重复。
    子进程原始行形如 "[02:30:39] [*] CLI 已加载配置" → 去掉前导时间戳 → "[*] CLI 已加载配置"
    这样 log_line 再加时间戳就只有一层 "[02:30:39] [*] CLI 已加载配置"。
    """
    # 标准形式：[HH:MM:SS] 后跟内容
    m = re.match(r"^\[\d{2}:\d{2}:\d{2}\]\s+(.*)$", line)
    if m:
        return m.group(1)
    # 带 > 前缀形式：> [HH:MM:SS] [*] xxx
    m = re.match(r"^>\s*\[\d{2}:\d{2}:\d{2}\]\s+(.*)$", line)
    if m:
        return m.group(1)
    return line


def _truncate_line(line: str, max_len: int = 200) -> str:
    """超长行截断，保留前部关键信息。"""
    if len(line) <= max_len:
        return line
    return line[:max_len] + " …"


def _is_key_log(line: str) -> bool:
    """判断一行日志是否为关键信息，应保留显示。"""
    if not line:
        return False
    stripped = line.strip()
    if not stripped:
        return False
    # 超长单行通常是 URL 或 HTML 片段
    if len(stripped) > 400:
        return False
    # 即使带 [*] 前缀的噪音行也过滤（Cloudflare 轮询、GC、网络模式重复）
    if _LOG_NOISE_LINES.search(stripped):
        return False
    # 业务前缀优先保留（避免 “Camoufox/Playwright” 字样被整行误杀）
    for prefix in _LOG_KEY_PREFIXES:
        if prefix in stripped:
            return True
    # 噪音模式（无业务前缀时）
    if _LOG_NOISE_PATTERNS.search(stripped):
        return False
    # 关键业务关键词
    for kw in _LOG_KEY_KEYWORDS:
        if kw in stripped:
            return True
    # panel 自己写的 [!] 前缀日志（已带时间戳）
    if stripped.startswith("[") and "]" in stripped[:9]:
        rest = stripped[stripped.find("]") + 1 :].strip()
        if rest.startswith("[!]") or rest.startswith("[*]") or rest.startswith("[+]"):
            return True
    # 默认过滤（非关键噪音）
    return False


def require_login():
    """默认关闭鉴权；仅当 PANEL_AUTH=1 时校验 session。"""
    if not PANEL_AUTH:
        return None
    if session.get("ok"):
        return None
    # API requests get JSON 401
    if request.path.startswith("/api/"):
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    return redirect(url_for("login", next=request.path))


def list_account_files() -> List[Path]:
    return sorted(
        BASE_DIR.glob("accounts_*.txt"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )


def read_account_lines(path: Path) -> List[str]:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return []
    return [ln.strip() for ln in text.splitlines() if ln.strip()]


def collect_all_accounts() -> List[Tuple[str, str]]:
    items = []
    for f in list_account_files():
        for line in read_account_lines(f):
            items.append((f.name, line))
    return items


def parse_line(line: str):
    parts = line.split("----")
    if len(parts) >= 3:
        return {
            "email": parts[0],
            "password": parts[1],
            "sso": "----".join(parts[2:]),
            "raw": line,
        }
    return {"email": line, "password": "", "sso": "", "raw": line}


def _b64url_json(segment: str):
    import base64

    try:
        pad = "=" * (-len(segment) % 4)
        raw = base64.urlsafe_b64decode(segment + pad)
        return json.loads(raw.decode("utf-8", "replace"))
    except Exception:
        return {}


def decode_sso_meta(sso: str) -> dict:
    """Best-effort parse web SSO JWT payload (not xAI OAuth)."""
    if not sso or sso.count(".") < 2:
        return {}
    return _b64url_json(sso.split(".")[1])


def unique_accounts() -> List[dict]:
    seen = set()
    out = []
    for source, line in collect_all_accounts():
        if line in seen:
            continue
        seen.add(line)
        info = parse_line(line)
        info["source"] = source
        meta = decode_sso_meta(info.get("sso") or "")
        info["session_id"] = meta.get("session_id") or meta.get("sid") or ""
        out.append(info)
    return out


ACCOUNT_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
ACCOUNT_SUCCESS_MARKERS = (
    "注册成功",
    "[+] 注册成功",
    "协议创建账号",
    "协议路径任务结束。成功",
    "SSO 已写入",
    "Console 自动推送成功",
)
ACCOUNT_FAIL_MARKERS = (
    "注册失败",
    "SSO 无效或已过期",
    "无效或已过期",
    "失败",
    "FAIL",
    "error",
    "Error",
)


def _account_source_kind(name: str) -> str:
    lower = str(name or "").lower()
    if "protocol" in lower:
        return "纯协议"
    if "upload" in lower:
        return "上传"
    return "浏览器"


def _account_exported_set() -> Set[str]:
    with _sso_export_lock:
        return set(_sso_export_done)


def _account_cpa_fps() -> Set[str]:
    fps: Set[str] = set()
    for p in list_active_cpa_files():
        try:
            obj = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        sso = normalize_sso((obj or {}).get("sso") or "")
        if sso:
            fps.add(sso_fingerprint(sso))
    return fps


def _iter_log_files() -> List[Path]:
    files: List[Path] = []
    if LOG_DIR.exists():
        files.extend(sorted(LOG_DIR.glob("*.log"), key=lambda p: p.stat().st_mtime))
    return files


def _log_file_start_utc(path: Path) -> datetime:
    match = LOG_FILE_DATE_RE.search(path.name)
    if match:
        try:
            return datetime.strptime(
                match.group(1) + match.group(2), "%Y%m%d%H%M%S"
            ).replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    return datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)


def _iter_log_records() -> List[Tuple[str, str, datetime]]:
    records: List[Tuple[str, str, datetime]] = []
    for p in _iter_log_files():
        try:
            raw_lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
        except Exception:
            continue
        start_utc = _log_file_start_utc(p)
        current_day = start_utc.date()
        previous_seconds = -1
        day_offset = 0
        for line in raw_lines:
            line = line.strip()
            if not line:
                continue
            stamp = LOG_TIME_RE.search(line)
            if stamp:
                seconds = (
                    int(stamp.group(1)) * 3600
                    + int(stamp.group(2)) * 60
                    + int(stamp.group(3))
                )
                if previous_seconds >= 0 and seconds < previous_seconds - 43200:
                    day_offset += 1
                previous_seconds = seconds
                dt_utc = datetime.combine(
                    current_day + timedelta(days=day_offset),
                    datetime.min.time(),
                    tzinfo=timezone.utc,
                ) + timedelta(seconds=seconds)
            else:
                dt_utc = start_utc + timedelta(seconds=len(records))
            records.append((p.name, line, dt_utc.astimezone(BEIJING_TZ)))
    for line in _logs:
        line = str(line or "").strip()
        if line:
            stamp = LOG_TIME_RE.search(line)
            dt = datetime.now(BEIJING_TZ)
            if stamp:
                dt = dt.replace(
                    hour=int(stamp.group(1)),
                    minute=int(stamp.group(2)),
                    second=int(stamp.group(3)),
                    microsecond=0,
                )
            records.append(("live", line, dt))
    return records


def _iter_all_log_lines() -> List[Tuple[str, str]]:
    return [(name, line) for name, line, _ in _iter_log_records()]


def _format_beijing_time(value: Optional[datetime]) -> str:
    if not value:
        return ""
    return value.astimezone(BEIJING_TZ).strftime("%Y-%m-%d %H:%M:%S")


def _beijing_file_time(path: Path) -> str:
    try:
        return _format_beijing_time(
            datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
        )
    except Exception:
        return ""


def _display_log_line(log_file: str, line: str, dt: datetime) -> str:
    clean = LOG_TIME_RE.sub("", line, count=1).strip()
    return f"[{log_file}] [北京时间 {_format_beijing_time(dt)}] {clean}"


def _extract_emails(text: str) -> List[str]:
    emails = []
    seen = set()
    for email in ACCOUNT_EMAIL_RE.findall(str(text or "")):
        key = email.lower()
        if key in seen:
            continue
        seen.add(key)
        emails.append(email)
    return emails


def _account_row_key(row: dict) -> str:
    email = str(row.get("email") or "").strip().lower()
    if email:
        return email
    raw = str(row.get("raw") or "").strip()
    if raw:
        return hashlib.sha256(raw.encode("utf-8", "replace")).hexdigest()
    return hashlib.sha256(repr(sorted(row.items())).encode("utf-8", "replace")).hexdigest()


def _update_account_row(dst: dict, src: dict) -> dict:
    if not dst:
        return dict(src)
    priority = {"fail": 0, "pending": 1, "success": 2}
    if priority.get(src.get("status"), 0) > priority.get(dst.get("status"), 0):
        dst["status"] = src.get("status", dst.get("status", "pending"))
    for key in (
        "raw",
        "password",
        "sso",
        "source_file",
        "source_kind",
        "mtime",
        "registered_at",
        "exported",
        "cpa",
        "console",
        "pushed",
    ):
        if src.get(key) and not dst.get(key):
            dst[key] = src[key]
    dst.setdefault("logs", [])
    if src.get("last_log"):
        dst["last_log"] = src["last_log"]
    if src.get("log_file"):
        dst["log_file"] = src["log_file"]
    return dst


def collect_account_rows() -> List[dict]:
    """Build account-level rows from success files + failure logs."""
    rows: Dict[str, dict] = {}
    exported_fps = _account_exported_set()
    cpa_fps = _account_cpa_fps()
    console_accounts = {str(x.get("email") or "").strip().lower(): x for x in load_console_protocol_accounts(active_only=True)}
    pushed_emails = _console_pushed_email_set()

    for source, line in collect_all_accounts():
        info = parse_line(line)
        email = str(info.get("email") or "").strip().lower()
        sso = str(info.get("sso") or "").strip()
        fp = sso_fingerprint(normalize_sso(sso)) if sso else ""
        source_path = BASE_DIR / source
        row = {
            "email": str(info.get("email") or "").strip(),
            "password": str(info.get("password") or "").strip(),
            "sso": sso,
            "raw": str(info.get("raw") or "").strip(),
            "source_file": source,
            "source_kind": _account_source_kind(source),
            "mtime": _beijing_file_time(source_path),
            "registered_at": _beijing_file_time(source_path),
            "status": "success",
            "status_text": "成功",
            "exported": bool(fp and fp in exported_fps),
            "cpa": bool(fp and fp in cpa_fps),
            "console": bool(email and email in console_accounts),
            "pushed": bool(email and email in pushed_emails),
            "fp": fp,
        }
        rows[_account_row_key(row)] = row

    records = _iter_log_records()
    email_log_records: Dict[str, List[Tuple[str, str, datetime]]] = {}
    orphan_fail_rows: Dict[str, dict] = {}
    for log_file, line, dt in records:
        emails = _extract_emails(line)
        lowered = line.lower()
        round_fail = ROUND_FAIL_RE.search(line)
        if round_fail and not emails:
            round_no = round_fail.group(1)
            key = f"failed-round:{log_file}:{round_no}"
            orphan_fail_rows[key] = {
                "email": f"第 {round_no} 轮失败（邮箱未写出）",
                "password": "",
                "sso": "",
                "raw": "",
                "source_file": log_file,
                "source_kind": "日志",
                "mtime": "",
                "registered_at": _format_beijing_time(dt),
                "status": "fail",
                "status_text": "失败",
                "exported": False,
                "cpa": False,
                "console": False,
                "pushed": False,
                "fp": "",
                "last_log": line,
                "log_file": log_file,
                "logs": [_display_log_line(log_file, line, dt)],
            }
        if not emails:
            continue
        status = None
        if any(marker.lower() in lowered for marker in ACCOUNT_SUCCESS_MARKERS):
            status = "success"
        elif any(marker.lower() in lowered for marker in ACCOUNT_FAIL_MARKERS):
            status = "fail"
        if not status:
            continue
        for email in emails:
            key = email.lower()
            email_log_records.setdefault(key, []).append((log_file, line, dt))
            row = rows.get(key)
            patch = {
                "email": email,
                "status": status,
                "status_text": "成功" if status == "success" else "失败",
                "last_log": line,
                "log_file": log_file,
                "registered_at": _format_beijing_time(dt),
            }
            if row:
                rows[key] = _update_account_row(row, patch)
            else:
                rows[key] = {
                    "email": email,
                    "password": "",
                    "sso": "",
                    "raw": "",
                    "source_file": log_file,
                    "source_kind": "日志",
                    "mtime": "",
                    "registered_at": _format_beijing_time(dt),
                    "status": status,
                    "status_text": "成功" if status == "success" else "失败",
                    "exported": False,
                    "cpa": False,
                    "console": False,
                    "pushed": bool(key and key in pushed_emails),
                    "fp": "",
                    "last_log": line,
                    "log_file": log_file,
                }

    for key, row in orphan_fail_rows.items():
        rows.setdefault(key, row)

    for email, row_records in email_log_records.items():
        row = rows.get(email)
        if not row:
            continue
        row["logs"] = [
            _display_log_line(log_file, line, dt)
            for log_file, line, dt in row_records
        ]
        latest_dt = max(item[2] for item in row_records)
        current_time = str(row.get("registered_at") or row.get("mtime") or "")
        latest_time = _format_beijing_time(latest_dt)
        row["registered_at"] = max(current_time, latest_time) if current_time else latest_time
        row["log_file"] = row_records[-1][0]

    out = list(rows.values())
    out.sort(
        key=lambda x: (
            str(x.get("registered_at") or x.get("mtime") or ""),
            str(x.get("email") or "").lower(),
        ),
        reverse=True,
    )
    return out


def get_account_row_detail(key: str) -> dict:
    key = str(key or "").strip().lower()
    rows = collect_account_rows()
    row = None
    for item in rows:
        if _account_row_key(item) == key or str(item.get("email") or "").strip().lower() == key:
            row = item
            break
    if row is None:
        return {"ok": False, "error": "account not found"}
    email = str(row.get("email") or "").strip().lower()
    raw = str(row.get("raw") or "").strip()
    fp = str(row.get("fp") or "").strip()
    matches: List[str] = []
    if email or raw:
        needle = email or raw
        records = _iter_log_records()
        hit_indexes = []
        for idx, (log_file, line, dt) in enumerate(records):
            hay = line.lower()
            if (email and email in hay) or (raw and raw[:40].lower() in hay):
                hit_indexes.append(idx)
        if hit_indexes:
            selected = set()
            for idx in hit_indexes:
                selected.update(range(max(0, idx - 3), min(len(records), idx + 8)))
            for idx in sorted(selected):
                log_file, line, dt = records[idx]
                matches.append(_display_log_line(log_file, line, dt))
        if not matches and fp:
            for log_file, line, dt in records:
                if fp[:12] and fp[:12] in line:
                    matches.append(_display_log_line(log_file, line, dt))
    return {
        "ok": True,
        "row": row,
        "logs": matches[-200:],
    }


def _icloud_public_record(record: dict) -> dict:
    status = str(record.get("status") or "pending").strip().lower()
    status_text = {
        "pending": "待检测",
        "checking": "检测中",
        "available": "可用",
        "invalid": "不可用",
        "assigned": "已分配",
    }.get(status, status)
    status_class = {
        "available": "status-success",
        "invalid": "status-fail",
        "checking": "status-pending",
        "pending": "status-pending",
        "assigned": "status-pending",
    }.get(status, "status-pending")
    return {
        "id": str(record.get("id") or record.get("email") or ""),
        "email": str(record.get("email") or ""),
        "imap_user": str(record.get("imap_user") or ""),
        "source_file": str(record.get("source_file") or ICLOUD_POOL_PATH.name),
        "mtime": str(record.get("imported_at") or ""),
        "status": status,
        "status_text": status_text,
        "status_class": status_class,
        "message_count": int(record.get("message_count") or 0),
        "last_check": str(record.get("last_check") or ""),
        "last_error": str(record.get("last_error") or ""),
        "last_message_at": str(record.get("last_message_at") or ""),
        "provider": "iCloud",
        "provider_id": "icloud",
    }


def _microsoft_public_record(record: dict) -> dict:
    status = str(record.get("status") or "pending").strip().lower()
    status_text = {
        "pending": "待检测",
        "checking": "检测中",
        "available": "可用",
        "invalid": "不可用",
        "assigned": "已分配",
    }.get(status, status)
    status_class = {
        "available": "status-success",
        "invalid": "status-fail",
        "checking": "status-pending",
        "pending": "status-pending",
        "assigned": "status-pending",
    }.get(status, "status-pending")
    return {
        "id": str(record.get("id") or record.get("email") or ""),
        "email": str(record.get("email") or ""),
        "source_file": str(record.get("source_file") or MICROSOFT_POOL_PATH.name),
        "mtime": str(record.get("imported_at") or ""),
        "status": status,
        "status_text": status_text,
        "status_class": status_class,
        "message_count": int(record.get("message_count") or 0),
        "last_check": str(record.get("last_check") or ""),
        "last_error": str(record.get("last_error") or ""),
        "last_message_at": str(record.get("last_message_at") or ""),
        "provider": "Microsoft",
        "provider_id": "microsoft",
    }


def _load_icloud_registry() -> List[dict]:
    if not ICLOUD_REGISTRY_PATH.exists():
        return []
    try:
        payload = json.loads(
            ICLOUD_REGISTRY_PATH.read_text(encoding="utf-8-sig")
        )
    except Exception:
        return []
    records = payload.get("records") if isinstance(payload, dict) else payload
    return [item for item in records if isinstance(item, dict)] if isinstance(records, list) else []


def _load_microsoft_registry() -> List[dict]:
    if not MICROSOFT_REGISTRY_PATH.exists():
        return []
    try:
        payload = json.loads(
            MICROSOFT_REGISTRY_PATH.read_text(encoding="utf-8-sig")
        )
    except Exception:
        return []
    records = payload.get("records") if isinstance(payload, dict) else payload
    return [item for item in records if isinstance(item, dict)] if isinstance(records, list) else []


def _save_microsoft_registry(records: List[dict]) -> None:
    MICROSOFT_REGISTRY_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = MICROSOFT_REGISTRY_PATH.with_suffix(".json.tmp")
    tmp.write_text(
        json.dumps({"records": records}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    os.replace(tmp, MICROSOFT_REGISTRY_PATH)


def _microsoft_config(cfg: Optional[dict] = None) -> dict:
    c = cfg if isinstance(cfg, dict) else load_config()
    return {
        "pool_file": str(c.get("microsoft_pool_file") or MICROSOFT_POOL_PATH).strip(),
        "pool_dir": str(c.get("microsoft_pool_dir") or "").strip(),
        "backend": str(c.get("outlook_backend") or "graph").strip(),
        "imap_server": str(c.get("outlook_imap_server") or "").strip(),
        "imap_port": str(c.get("outlook_imap_port") or "993").strip(),
        "token_endpoint": str(c.get("outlook_token_endpoint") or "").strip(),
        "graph_api_base": str(
            c.get("outlook_graph_api_base") or "https://example.com"
        ).strip(),
        "check_concurrency": max(1, min(int(c.get("microsoft_check_concurrency") or 50), 50)),
    }


def _load_all_mailbox_records() -> List[dict]:
    rows = [_icloud_public_record(item) for item in _load_icloud_registry()]
    rows.extend(_microsoft_public_record(item) for item in _load_microsoft_registry())
    return rows


def _save_icloud_registry(records: List[dict]) -> None:
    ICLOUD_REGISTRY_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = ICLOUD_REGISTRY_PATH.with_suffix(".json.tmp")
    tmp.write_text(
        json.dumps({"records": records}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    os.replace(tmp, ICLOUD_REGISTRY_PATH)


def _icloud_config(cfg: Optional[dict] = None) -> dict:
    c = cfg if isinstance(cfg, dict) else load_config()
    pool_file = str(c.get("icloud_pool_file") or ICLOUD_POOL_PATH).strip()
    pool_dir = str(c.get("icloud_pool_dir") or "").strip()
    return {
        "pool_file": pool_file,
        "pool_dir": pool_dir,
        "imap_server": str(c.get("icloud_imap_server") or "example.com").strip(),
        "imap_port": str(c.get("icloud_imap_port") or "993").strip(),
        "folders": str(
            c.get("icloud_folders") or "INBOX,Junk,Spam,Bulk Mail,Junk E-mail"
        ).strip(),
        "sender_filter": str(c.get("icloud_sender_filter") or "").strip(),
        "delete_after_code": bool(c.get("icloud_delete_after_code", False)),
    }


def _icloud_record_for_email(email: str) -> Optional[dict]:
    needle = str(email or "").strip().lower()
    if not needle:
        return None
    for record in _load_icloud_registry():
        if str(record.get("email") or "").strip().lower() == needle:
            return record
    return None


def _icloud_update_record(email: str, **updates) -> Optional[dict]:
    needle = str(email or "").strip().lower()
    records = _load_icloud_registry()
    found = None
    for record in records:
        if str(record.get("email") or "").strip().lower() == needle:
            record.update(updates)
            found = record
            break
    if found is not None:
        _save_icloud_registry(records)
    return found


def _microsoft_record_for_email(email: str) -> Optional[dict]:
    needle = str(email or "").strip().lower()
    if not needle:
        return None
    for record in _load_microsoft_registry():
        if str(record.get("email") or "").strip().lower() == needle:
            return record
    return None


def _microsoft_update_record(email: str, **updates) -> Optional[dict]:
    needle = str(email or "").strip().lower()
    with _microsoft_registry_lock:
        records = _load_microsoft_registry()
        found = None
        for record in records:
            if str(record.get("email") or "").strip().lower() == needle:
                record.update(updates)
                found = record
                break
        if found is not None:
            _save_microsoft_registry(records)
        return found


def _microsoft_update_records_batch(updates: Dict[str, dict]) -> None:
    if not updates:
        return
    with _microsoft_registry_lock:
        records = _load_microsoft_registry()
        by_email = {
            str(record.get("email") or "").strip().lower(): record
            for record in records
            if str(record.get("email") or "").strip()
        }
        changed = False
        for email, fields in updates.items():
            record = by_email.get(str(email or "").strip().lower())
            if record is None or not isinstance(fields, dict):
                continue
            record.update(fields)
            changed = True
        if changed:
            _save_microsoft_registry(records)


def _icloud_mailbox(cfg: Optional[dict] = None):
    if not _ICLOUD_IMPORT_OK or _ICloudMailbox is None:
        raise RuntimeError(f"iCloud mailbox 不可用: {_ICLOUD_IMPORT_ERR}")
    settings = _icloud_config(cfg)
    return _ICloudMailbox(
        pool_file=settings["pool_file"],
        pool_dir=settings["pool_dir"],
        imap_server=settings["imap_server"],
        imap_port=settings["imap_port"],
        folders=settings["folders"],
        sender_filter=settings["sender_filter"],
        delete_after_code=settings["delete_after_code"],
    )


def _microsoft_mailbox(cfg: Optional[dict] = None):
    if not _MICROSOFT_IMPORT_OK or _MicrosoftMailbox is None:
        raise RuntimeError(f"Microsoft mailbox 不可用: {_MICROSOFT_IMPORT_ERR}")
    settings = _microsoft_config(cfg)
    return _MicrosoftMailbox(
        pool_file=settings["pool_file"],
        pool_dir=settings["pool_dir"],
        backend=settings["backend"],
        imap_server=settings["imap_server"],
        imap_port=settings["imap_port"],
        token_endpoint=settings["token_endpoint"],
        graph_api_base=settings["graph_api_base"],
    )


def _icloud_run_check(emails: Optional[List[str]] = None) -> None:
    records = _load_icloud_registry()
    wanted = {str(item or "").strip().lower() for item in (emails or []) if str(item or "").strip()}
    selected = [
        record
        for record in records
        if not wanted or str(record.get("email") or "").strip().lower() in wanted
    ]
    with _icloud_check_lock:
        _icloud_check_job.update(
            {
                "running": True,
                "total": len(selected),
                "finished": 0,
                "success": 0,
                "failed": 0,
                "started_at": _format_beijing_time(datetime.now(timezone.utc)),
                "finished_at": "",
            }
        )
    mailbox = _icloud_mailbox()
    for record in selected:
        email = str(record.get("email") or "").strip()
        if not email:
            continue
        _icloud_update_record(
            email,
            status="checking",
            last_check=_format_beijing_time(datetime.now(timezone.utc)),
            last_error="",
        )
        result = mailbox.probe_record(record)
        now = _format_beijing_time(datetime.now(timezone.utc))
        if result.get("ok"):
            _icloud_update_record(
                email,
                status="available",
                last_check=now,
                last_error="",
                message_count=int(result.get("message_count") or 0),
            )
            with _icloud_check_lock:
                _icloud_check_job["success"] += 1
        else:
            _icloud_update_record(
                email,
                status="invalid",
                last_check=now,
                last_error=str(result.get("message") or "IMAP 登录失败"),
                message_count=0,
            )
            with _icloud_check_lock:
                _icloud_check_job["failed"] += 1
        with _icloud_check_lock:
            _icloud_check_job["finished"] += 1
    with _icloud_check_lock:
        _icloud_check_job["running"] = False
        _icloud_check_job["finished_at"] = _format_beijing_time(datetime.now(timezone.utc))


def _microsoft_run_check(emails: Optional[List[str]] = None) -> None:
    records = _load_microsoft_registry()
    wanted = {
        str(item or "").strip().lower()
        for item in (emails or [])
        if str(item or "").strip()
    }
    selected = [
        record
        for record in records
        if not wanted or str(record.get("email") or "").strip().lower() in wanted
    ]
    with _microsoft_check_lock:
        _microsoft_check_job.update(
            {
                "running": True,
                "total": len(selected),
                "finished": 0,
                "success": 0,
                "failed": 0,
                "started_at": _format_beijing_time(datetime.now(timezone.utc)),
                "finished_at": "",
            }
        )
    if not selected:
        with _microsoft_check_lock:
            _microsoft_check_job["running"] = False
            _microsoft_check_job["finished_at"] = _format_beijing_time(datetime.now(timezone.utc))
        return

    settings = _microsoft_config()
    concurrency = settings["check_concurrency"]
    mailbox = _microsoft_mailbox(settings)
    pending_updates: Dict[str, dict] = {}

    def check_one(record: dict) -> tuple[str, dict]:
        email = str(record.get("email") or "").strip()
        try:
            result = mailbox.probe_record(record)
        except Exception as exc:
            result = {"ok": False, "message": f"Microsoft 检测失败: {exc}", "message_count": 0}
        return email, result

    started_at = _format_beijing_time(datetime.now(timezone.utc))
    pending_updates = {
        str(record.get("email") or "").strip(): {
            "status": "checking",
            "last_check": started_at,
            "last_error": "",
        }
        for record in selected
        if str(record.get("email") or "").strip()
    }
    _microsoft_update_records_batch(pending_updates)
    pending_updates.clear()

    try:
        with ThreadPoolExecutor(max_workers=min(concurrency, len(selected))) as executor:
            futures = [executor.submit(check_one, record) for record in selected]
            for future in as_completed(futures):
                try:
                    email, result = future.result()
                except Exception as exc:
                    email, result = "", {
                        "ok": False,
                        "message": f"Microsoft 检测任务异常: {exc}",
                        "message_count": 0,
                    }
                if not email:
                    with _microsoft_check_lock:
                        _microsoft_check_job["failed"] += 1
                        _microsoft_check_job["finished"] += 1
                    continue

                now = _format_beijing_time(datetime.now(timezone.utc))
                if result.get("ok"):
                    pending_updates[email] = {
                        "status": "available",
                        "last_check": now,
                        "last_error": "",
                        "message_count": int(result.get("message_count") or 0),
                    }
                    with _microsoft_check_lock:
                        _microsoft_check_job["success"] += 1
                else:
                    pending_updates[email] = {
                        "status": "invalid",
                        "last_check": now,
                        "last_error": str(
                            result.get("message") or "Microsoft OAuth 登录失败"
                        ),
                        "message_count": 0,
                    }
                    with _microsoft_check_lock:
                        _microsoft_check_job["failed"] += 1
                with _microsoft_check_lock:
                    _microsoft_check_job["finished"] += 1

                if len(pending_updates) >= 25:
                    _microsoft_update_records_batch(pending_updates)
                    pending_updates.clear()
    finally:
        _microsoft_update_records_batch(pending_updates)
        with _microsoft_check_lock:
            _microsoft_check_job["running"] = False
            _microsoft_check_job["finished_at"] = _format_beijing_time(
                datetime.now(timezone.utc)
            )


def load_mailbox_records() -> List[dict]:
    account_pool_records = _load_all_mailbox_records()
    if account_pool_records:
        return account_pool_records

    path = BASE_DIR / "mail_credentials.txt"
    if not path.exists():
        return []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except Exception:
        return []
    records: List[dict] = []
    for idx, line in enumerate(lines, 1):
        raw = str(line or "").strip()
        if not raw:
            continue
        email = ""
        token = ""
        if "\t" in raw:
            email, token = REPLACE_ME"\t", 1)
        elif "----" in raw:
            email, token = REPLACE_ME"----", 1)
        else:
            email = raw
        email = email.strip()
        records.append(
            {
                "index": idx,
                "email": email,
                "token": token.strip(),
                "source_file": path.name,
                "mtime": _beijing_file_time(path),
                "status": "normal" if email else "empty",
                "status_text": "正常" if email else "空",
                "status_class": "status-success" if email else "status-pending",
                "message_count": 0,
                "provider": "CF Worker",
            }
        )
    return records


def _mailbox_provider_from_email(email: str) -> str:
    domain = str(email or "").rsplit("@", 1)[-1].strip().lower()
    if domain in {"example.com", "example.com"}:
        return "microsoft"
    if domain == "example.com":
        return "icloud"
    return ""


def _append_pool_lines(path: Path, lines: List[str]) -> None:
    if not lines:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = (
        path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
        if path.exists()
        else []
    )
    existing_keys = {str(line).strip().lower() for line in existing if str(line).strip()}
    append = [line for line in lines if str(line).strip().lower() not in existing_keys]
    if not append:
        return
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        if path.stat().st_size:
            handle.write("\n")
        handle.write("\n".join(append) + "\n")


def _start_mailbox_check(provider: str, emails: List[str]) -> None:
    target = "microsoft" if provider == "microsoft" else "icloud"
    if target == "microsoft":
        with _microsoft_check_lock:
            running = bool(_microsoft_check_job.get("running"))
        if not running:
            threading.Thread(
                target=_microsoft_run_check,
                args=(emails,),
                name="microsoft-import-check",
                daemon=True,
            ).start()
        return
    with _icloud_check_lock:
        running = bool(_icloud_check_job.get("running"))
    if not running:
        threading.Thread(
            target=_icloud_run_check,
            args=(emails,),
            name="icloud-import-check",
            daemon=True,
        ).start()


def safe_filename_part(s: str) -> str:
    s = re.sub(r"[^\w.@+-]+", "_", s or "unknown")
    return s[:80] or "unknown"


def account_line_set() -> Set[str]:
    return {line for _, line in collect_all_accounts()}


def load_cpa_index() -> None:
    """Load converted SSO fingerprints + counts from disk."""
    global _cpa_done
    done: Set[str] = set()
    ok_count = 0
    if CPA_INDEX_PATH.exists():
        try:
            data = json.loads(CPA_INDEX_PATH.read_text(encoding="utf-8"))
            items = data.get("items") if isinstance(data, dict) else data
            if isinstance(items, dict):
                for fp, meta in items.items():
                    done.add(fp)
                    if isinstance(meta, dict) and meta.get("file"):
                        ok_count += 1
            elif isinstance(items, list):
                for it in items:
                    if isinstance(it, dict) and it.get("fp"):
                        done.add(it["fp"])
                        ok_count += 1
        except Exception:
            pass
    # also scan existing json files
    for p in CPA_DIR.glob("xai-*.json"):
        try:
            obj = json.loads(p.read_text(encoding="utf-8"))
            sso = normalize_sso(obj.get("sso") or "")
            if sso:
                done.add(sso_fingerprint(sso))
                ok_count = max(ok_count, 1)
        except Exception:
            continue
    with _cpa_lock:
        _cpa_done = done
        if ok_count and not _cpa_state.get("ok"):
            _cpa_state["ok"] = len(done)


def save_cpa_index_item(fp: str, meta: dict) -> None:
    items: Dict[str, dict] = {}
    if CPA_INDEX_PATH.exists():
        try:
            data = json.loads(CPA_INDEX_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("items"), dict):
                items = data["items"]
        except Exception:
            items = {}
    items[fp] = meta
    CPA_INDEX_PATH.write_text(
        json.dumps(
            {"updated_at": datetime.now().isoformat(timespec="seconds"), "items": items},
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


def load_export_index() -> None:
    """Load exported SSO fingerprints from disk."""
    global _sso_export_done
    done: Set[str] = set()
    if EXPORT_INDEX_PATH.exists():
        try:
            data = json.loads(EXPORT_INDEX_PATH.read_text(encoding="utf-8"))
            items = data.get("items") if isinstance(data, dict) else data
            if isinstance(items, dict):
                for fp in items.keys():
                    if fp:
                        done.add(str(fp))
            elif isinstance(items, list):
                for it in items:
                    if isinstance(it, dict) and it.get("fp"):
                        done.add(str(it["fp"]))
        except Exception:
            pass
    with _sso_export_lock:
        _sso_export_done = done


def save_export_index_item(fp: str, meta: dict) -> None:
    items: Dict[str, dict] = {}
    if EXPORT_INDEX_PATH.exists():
        try:
            data = json.loads(EXPORT_INDEX_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("items"), dict):
                items = data["items"]
        except Exception:
            items = {}
    items[fp] = meta
    EXPORT_INDEX_PATH.write_text(
        json.dumps(
            {
                "updated_at": datetime.now().isoformat(timespec="seconds"),
                "items": items,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


def clear_export_index() -> None:
    """Reset export history for a newly replaced workspace."""
    global _sso_export_done
    with _sso_export_lock:
        _sso_export_done.clear()
    try:
        if EXPORT_INDEX_PATH.exists():
            EXPORT_INDEX_PATH.unlink()
    except Exception:
        pass


def list_cpa_files() -> List[Path]:
    return sorted(CPA_DIR.glob("xai-*.json"), key=lambda p: p.stat().st_mtime, reverse=True)


def active_identity_sets() -> Tuple[Set[str], Set[str]]:
    """Emails + SSO fingerprints currently visible on the panel."""
    emails: Set[str] = set()
    fps: Set[str] = set()
    for acc in unique_accounts():
        email = str(acc.get("email") or "").strip().lower()
        if email and email not in ("unknown",):
            emails.add(email)
        sso = normalize_sso(acc.get("sso") or "")
        if sso:
            fps.add(sso_fingerprint(sso))
    return emails, fps


def cpa_matches_active(obj: dict, emails: Set[str], fps: Set[str]) -> bool:
    if not isinstance(obj, dict):
        return False
    sso = normalize_sso(obj.get("sso") or "")
    if sso and sso_fingerprint(sso) in fps:
        return True
    email = str(obj.get("email") or "").strip().lower()
    if email and email in emails:
        return True
    return False


def list_active_cpa_files() -> List[Path]:
    """CPA files that belong to current panel accounts only."""
    emails, fps = active_identity_sets()
    if not emails and not fps:
        return []
    out: List[Path] = []
    for p in list_cpa_files():
        try:
            obj = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        if cpa_matches_active(obj, emails, fps):
            out.append(p)
    return out


def _normalize_console_protocol_account(item: dict) -> dict:
    token = REPLACE_ME"sso_token") or item.get("token") or "")
    name = str(item.get("name") or "").strip()
    if not name:
        name = "Grok Console " + sso_fingerprint(token)[:8]
    out = {
        "name": name,
        "sso_token": token,
        "token": "",
        "cloudflare_cookies": str(item.get("cloudflare_cookies") or ""),
    }
    email = str(item.get("email") or "").strip()
    user_id = str(item.get("user_id") or "").strip()
    if email:
        out["email"] = email
    if user_id:
        out["user_id"] = user_id
    return out


def load_console_protocol_accounts(active_only: bool = True) -> List[dict]:
    """Read grok2api-compatible Console SSO accounts generated by protocol registration."""
    if not CONSOLE_PROTOCOL_PATH.exists():
        return []
    try:
        data = json.loads(CONSOLE_PROTOCOL_PATH.read_text(encoding="utf-8"))
    except Exception:
        return []
    accounts = data.get("accounts") if isinstance(data, dict) else []
    if not isinstance(accounts, list):
        return []
    items = [_normalize_console_protocol_account(x) for x in accounts if isinstance(x, dict)]
    if not active_only:
        return items
    emails, fps = active_identity_sets()
    if not emails and not fps:
        return []
    out: List[dict] = []
    for item in items:
        email = str(item.get("email") or "").strip().lower()
        token = REPLACE_ME"sso_token") or item.get("token") or "")
        if (email and email in emails) or (token and sso_fingerprint(token) in fps):
            out.append(item)
    return out


def console_protocol_count() -> int:
    return len(load_console_protocol_accounts(active_only=True))


def _console_pushed_email_set() -> Set[str]:
    if not CONSOLE_PUSH_INDEX_PATH.exists():
        return set()
    try:
        data = json.loads(CONSOLE_PUSH_INDEX_PATH.read_text(encoding="utf-8"))
    except Exception:
        return set()
    raw_items = data.get("emails") if isinstance(data, dict) else data
    if not isinstance(raw_items, list):
        return set()
    return {
        str(item or "").strip().lower()
        for item in raw_items
        if str(item or "").strip()
    }


def _mark_console_push_success() -> None:
    pushed = _console_pushed_email_set()
    for item in load_console_protocol_accounts(active_only=False):
        email = str(item.get("email") or "").strip().lower()
        if email:
            pushed.add(email)
    CONSOLE_PUSH_INDEX_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONSOLE_PUSH_INDEX_PATH.write_text(
        json.dumps(
            {
                "updated_at": _format_beijing_time(datetime.now(timezone.utc)),
                "emails": sorted(pushed),
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


def prune_orphan_cpa() -> int:
    """Delete CPA JSON not matching any current panel account."""
    emails, fps = active_identity_sets()
    removed = 0
    removed_fps: Set[str] = set()
    for p in list(list_cpa_files()):
        try:
            obj = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            try:
                p.unlink()
                removed += 1
            except Exception:
                pass
            continue
        keep = bool(emails or fps) and cpa_matches_active(obj, emails, fps)
        if keep:
            continue
        try:
            sso = normalize_sso((obj or {}).get("sso") or "")
            if sso:
                removed_fps.add(sso_fingerprint(sso))
            p.unlink()
            removed += 1
        except Exception:
            pass
    if removed_fps or removed:
        # drop index entries for removed fingerprints; rebuild lightly
        try:
            items: Dict[str, dict] = {}
            if CPA_INDEX_PATH.exists():
                data = json.loads(CPA_INDEX_PATH.read_text(encoding="utf-8"))
                if isinstance(data, dict) and isinstance(data.get("items"), dict):
                    items = {
                        k: v
                        for k, v in data["items"].items()
                        if k not in removed_fps
                    }
            # also drop index rows whose file is gone
            alive_files = {p.name for p in list_cpa_files()}
            items = {
                k: v
                for k, v in items.items()
                if not isinstance(v, dict)
                or not v.get("file")
                or v.get("file") in alive_files
            }
            CPA_INDEX_PATH.write_text(
                json.dumps(
                    {
                        "updated_at": datetime.now().isoformat(timespec="seconds"),
                        "items": items,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
        except Exception:
            pass
        with _cpa_lock:
            if removed_fps:
                _cpa_done.difference_update(removed_fps)
            # recount done roughly by remaining files
            _cpa_state["ok"] = len(list_cpa_files())
    return removed


def cpa_stats() -> dict:
    with _cpa_lock:
        st = dict(_cpa_state)
        done_n = len(_cpa_done)
    # UI / download count = current panel batch only
    files = list_active_cpa_files()
    st["files"] = len(files)
    st["done"] = done_n
    st["dir"] = str(CPA_DIR)
    return st


def enqueue_cpa_convert(
    email: str,
    sso: str,
    password: str = "",
    source: str = "",
    force: bool = False,
) -> Tuple[bool, str]:
    """Queue one SSO for real OAuth CPA conversion. Returns (queued, reason)."""
    if not AUTO_CPA and not force:
        return False, "auto_cpa disabled"
    if not _CPA_CORE_OK or convert_one is None:
        return False, f"sso2cpa core unavailable: {_CPA_CORE_ERR}"
    sso = normalize_sso(sso)
    if not sso:
        return False, "empty sso"
    fp = sso_fingerprint(sso)
    with _cpa_lock:
        if not force and (fp in _cpa_done or fp in _cpa_inflight):
            return False, "already converted or queued"
        _cpa_inflight.add(fp)
        _cpa_state["pending"] = int(_cpa_state.get("pending") or 0) + 1
    _cpa_q.put(
        {
            "email": email or "",
            "sso": sso,
            "password": password or "",
            "source": source or "",
            "fp": fp,
            "force": force,
        }
    )
    return True, "queued"


def enqueue_new_accounts(before: Set[str]) -> int:
    """Diff account lines after a round and queue new ones."""
    after = account_line_set()
    new_lines = after - before
    n = 0
    for line in new_lines:
        info = parse_line(line)
        ok, _ = enqueue_cpa_convert(
            email=info.get("email") or "",
            sso=info.get("sso") or "",
            password=REPLACE_ME"password") or "",
            source="register",
        )
        if ok:
            n += 1
    return n


def enqueue_missing_accounts(limit: int = 500) -> int:
    """Queue accounts that have SSO but no CPA file yet."""
    n = 0
    for acc in unique_accounts():
        if n >= limit:
            break
        ok, _ = enqueue_cpa_convert(
            email=acc.get("email") or "",
            sso=acc.get("sso") or "",
            password=REPLACE_ME"password") or "",
            source=acc.get("source") or "",
        )
        if ok:
            n += 1
    return n


def _cpa_worker_loop():
    log_line(
        f"[CPA] worker start · core={'ok' if _CPA_CORE_OK else 'FAIL'} · auto={AUTO_CPA} · dir={CPA_DIR}"
    )
    if not _CPA_CORE_OK:
        log_line(f"[CPA] core import error: {_CPA_CORE_ERR}")
    while True:
        item = _cpa_q.get()
        if item is None:
            break
        email = item.get("email") or ""
        sso = item.get("sso") or ""
        fp = item.get("fp") or sso_fingerprint(sso)
        with _cpa_lock:
            _cpa_state["running"] = True
            _cpa_state["pending"] = max(0, int(_cpa_state.get("pending") or 0) - 1)
        try:
            if convert_one is None:
                raise RuntimeError(f"core missing: {_CPA_CORE_ERR}")
            entry = convert_one(sso, email=email, proxy=PROXY_URL)
            # keep password if known (not required by CPA, useful for bookkeeping)
            if item.get("password") and not entry.get("password"):
                entry["password"] = item["password"]
            entry["_source"] = "grok-register-auto-cpa"
            entry["_source_file"] = item.get("source") or ""
            email_out = entry.get("email") or email or "unknown"
            fname = f"xai-{cpa_safe_filename(email_out)}.json"
            path = CPA_DIR / fname
            if path.exists():
                try:
                    old = json.loads(path.read_text(encoding="utf-8"))
                    old_fp = sso_fingerprint(normalize_sso(old.get("sso") or ""))
                except Exception:
                    old_fp = ""
                if old_fp and old_fp != fp:
                    fname = f"xai-{cpa_safe_filename(email_out)}-{fp[:8]}.json"
                    path = CPA_DIR / fname
            path.write_text(
                json.dumps(entry, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            save_cpa_index_item(
                fp,
                {
                    "email": email_out,
                    "file": fname,
                    "at": datetime.now().isoformat(timespec="seconds"),
                    "auth_kind": entry.get("auth_kind"),
                },
            )
            with _cpa_lock:
                _cpa_done.add(fp)
                _cpa_inflight.discard(fp)
                _cpa_state["ok"] = int(_cpa_state.get("ok") or 0) + 1
                _cpa_state["last_ok_email"] = email_out
                _cpa_state["last_error"] = ""
            log_line(f"[CPA] OK {email_out} -> {fname}")
        except Exception as e:
            err = str(e)
            with _cpa_lock:
                _cpa_inflight.discard(fp)
                _cpa_state["fail"] = int(_cpa_state.get("fail") or 0) + 1
                _cpa_state["last_error"] = err
            try:
                with open(CPA_FAILED_PATH, "a", encoding="utf-8") as f:
                    f.write(
                        json.dumps(
                            {
                                "at": datetime.now().isoformat(timespec="seconds"),
                                "email": email,
                                "fp": fp,
                                "error": err,
                            },
                            ensure_ascii=False,
                        )
                        + "\n"
                    )
            except Exception:
                pass
            log_line(f"[CPA] FAIL {email or fp[:12]}: {err}")
        finally:
            with _cpa_lock:
                _cpa_state["running"] = not _cpa_q.empty()
            if CPA_DELAY > 0:
                time.sleep(CPA_DELAY)
            _cpa_q.task_done()


def start_cpa_worker() -> None:
    load_cpa_index()
    load_export_index()
    th = threading.Thread(target=_cpa_worker_loop, name="cpa-worker", daemon=True)
    th.start()


def _drain_cpa_queue() -> int:
    """Drop pending convert jobs without processing them."""
    n = 0
    while True:
        try:
            item = _cpa_q.get_nowait()
        except queue.Empty:
            break
        if item is None:
            break
        n += 1
        try:
            _cpa_q.task_done()
        except Exception:
            pass
    with _cpa_lock:
        _cpa_inflight.clear()
        _cpa_state["pending"] = 0
        _cpa_state["running"] = False
    return n


def _archive_current_workspace(reason: str = "replace") -> Optional[Path]:
    """Move current accounts_*.txt + data/cpa into data/archive/<ts>/."""
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    dest = ARCHIVE_DIR / f"{ts}_{reason}"
    moved_any = False
    try:
        dest.mkdir(parents=True, exist_ok=True)
        acc_dir = dest / "accounts"
        cpa_dir = dest / "cpa"
        acc_dir.mkdir(exist_ok=True)
        cpa_dir.mkdir(exist_ok=True)
        for p in list_account_files():
            try:
                shutil.move(str(p), str(acc_dir / p.name))
                moved_any = True
            except Exception as e:
                log_line(f"[WORKSPACE] archive account fail {p.name}: {e}")
        if CPA_DIR.exists():
            for p in CPA_DIR.iterdir():
                if not p.is_file():
                    continue
                try:
                    shutil.move(str(p), str(cpa_dir / p.name))
                    moved_any = True
                except Exception as e:
                    log_line(f"[WORKSPACE] archive cpa fail {p.name}: {e}")
        if moved_any:
            log_line(f"[WORKSPACE] 已归档旧数据 → {dest}")
            return dest
        # empty archive folder: remove
        try:
            shutil.rmtree(dest, ignore_errors=True)
        except Exception:
            pass
    except Exception as e:
        log_line(f"[WORKSPACE] archive error: {e}")
    return None


def reset_workspace_for_upload(source_name: str, total: int) -> dict:
    """Whole-batch replace: archive old data, clear CPA state, enter upload mode."""
    global _workspace_mode, _workspace_batch, _workspace_meta
    drained = _drain_cpa_queue()
    archived = _archive_current_workspace("upload")
    with _cpa_lock:
        _cpa_done.clear()
        _cpa_inflight.clear()
        _cpa_state["pending"] = 0
        _cpa_state["ok"] = 0
        _cpa_state["fail"] = 0
        _cpa_state["last_error"] = ""
        _cpa_state["last_ok_email"] = ""
        _cpa_state["running"] = False
    clear_export_index()
    # ensure empty cpa dir
    CPA_DIR.mkdir(parents=True, exist_ok=True)
    for leftover in list(CPA_DIR.glob("*")):
        if leftover.is_file():
            try:
                leftover.unlink()
            except Exception:
                pass
    _workspace_mode = "upload"
    _workspace_batch += 1
    _workspace_meta = {
        "mode": "upload",
        "batch": _workspace_batch,
        "source": source_name or "upload.txt",
        "total": int(total or 0),
        "queued": 0,
        "updated_at": datetime.now().isoformat(timespec="seconds"),
        "archived": str(archived) if archived else "",
        "drained": drained,
    }
    return dict(_workspace_meta)


def set_workspace_register_mode(reason: str = "register") -> None:
    """Switch UI mode marker back to register (does not delete upload batch)."""
    global _workspace_mode, _workspace_meta
    _workspace_mode = "register"
    _workspace_meta = {
        "mode": "register",
        "batch": _workspace_batch,
        "source": reason,
        "total": 0,
        "queued": 0,
        "updated_at": datetime.now().isoformat(timespec="seconds"),
    }


def workspace_stats() -> dict:
    meta = dict(_workspace_meta)
    meta["mode"] = _workspace_mode
    meta["account_count"] = len(unique_accounts())
    meta["cpa_files"] = len(list_cpa_files())
    meta["console_files"] = console_protocol_count()
    meta["exported_count"] = len(_sso_export_done)
    meta["exportable_count"] = exportable_sso_count()
    return meta


def write_upload_accounts_file(records: List[dict], source_name: str = "") -> Path:
    """Write current batch as single accounts_upload_*.txt (email----password----sso)."""
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = BASE_DIR / f"accounts_upload_{ts}.txt"
    lines = []
    for rec in records:
        email = str(rec.get("email") or "").strip() or "unknown"
        password = REPLACE_ME"password") or "").strip()
        sso = normalize_sso(rec.get("sso") or "")
        if not sso:
            continue
        lines.append(f"{email}----{password}----{sso}")
    path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    return path


def parse_upload_file_bytes(raw: bytes, filename: str = "") -> List[dict]:
    """Parse uploaded SSO txt/json into {email,password,sso} records."""
    if parse_uploaded_records is None:
        raise RuntimeError(f"sso2cpa core unavailable: {_CPA_CORE_ERR}")
    base = parse_uploaded_records(raw, filename=filename or "")
    # recover password when line is email----password----sso
    text = raw.decode("utf-8", "replace")
    pass_map: Dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "----" in line:
            parts = line.split("----")
            if len(parts) >= 3:
                email = parts[0].strip()
                password = REPLACE_ME
                sso = normalize_sso(parts[-1])
                if sso:
                    pass_map[sso] = password
                    if email:
                        pass_map[f"e:{email.lower()}"] = password
    out = []
    for rec in base:
        sso = normalize_sso(rec.get("sso") or "")
        if not sso:
            continue
        email = str(rec.get("email") or "").strip()
        password = (
            str(rec.get("password") or "").strip()
            or pass_map.get(sso, "")
            or pass_map.get(f"e:{email.lower()}", "")
        )
        out.append({"email": email, "password": password, "sso": sso})
    return out


def to_grok2api_pool(accounts: List[dict]) -> dict:
    """grok2api-style local token pool using web SSO tokens."""
    tokens = []
    for acc in accounts:
        sso = (acc.get("sso") or "").strip()
        if not sso:
            continue
        tokens.append(
            {
                "token": sso,
                "email": acc.get("email") or "",
                "status": "active",
            }
        )
    return {
        "ssoBasic": tokens,
        "ssoSuper": [],
    }


def load_config() -> dict:
    if CONFIG_PATH.exists():
        try:
            return json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig"))
        except Exception:
            pass
    return {}


def email_config_public(cfg: Optional[dict] = None) -> dict:
    """Email settings for panel UI (multi-provider dropdown)."""
    c = cfg if isinstance(cfg, dict) else load_config()
    provider = str(c.get("email_provider") or "cfworker").strip().lower()
    # cloudflare/custom/tempmailer are all aliases of cfworker (same protocol)
    # tempmail_lol/duckmail/gptmail: removed public providers (xAI 拒收), fall back to cfworker
    if provider in ("tempmailer", "inboxkitten", "inbox_kitten", "custom", "cloudflare",
                    "tempmail_lol", "duckmail", "gptmail"):
        provider = "cfworker"
    if provider in ("outlook",):
        provider = "microsoft"
    # alias yyds -> maliapi for UI
    if provider == "yyds":
        provider = "maliapi"

    choices = [
        {"id": "cfworker", "label": "CF Worker", "group": "自建"},
        {"id": "moemail", "label": "MoeMail", "group": "自建"},
        {"id": "freemail", "label": "Freemail", "group": "自建"},
        {"id": "opentrashmail", "label": "OpenTrashMail", "group": "自建"},
        {"id": "maliapi", "label": "MaliAPI", "group": "付费"},
        {"id": "luckmail", "label": "LuckMail", "group": "付费"},
        {"id": "skymail", "label": "SkyMail", "group": "付费"},
        {"id": "cloudmail", "label": "CloudMail", "group": "付费"},
        {"id": "laoudo", "label": "Laoudo", "group": "付费"},
        {"id": "microsoft", "label": "Microsoft / Outlook", "group": "账号池"},
        {"id": "icloud", "label": "iCloud IMAP", "group": "账号池"},
    ]
    valid = {x["id"] for x in choices}
    if provider not in valid:
        provider = "cfworker"

    return {
        "provider": provider,
        "choices": choices,
        "email_failover": bool(c.get("email_failover", True)),
        # cfworker (cloudflare_temp_email protocol; cloudflare_*/defaultDomains kept as legacy aliases)
        "cfworker_api_url": str(c.get("cfworker_api_url") or c.get("cloudflare_api_base") or "").strip(),
        "cfworker_admin_token": str(c.get("cfworker_admin_token") or c.get("cloudflare_api_key") or "").strip(),
        "cfworker_domain": str(c.get("cfworker_domain") or c.get("defaultDomains") or "").strip(),
        "cfworker_custom_auth": str(c.get("cfworker_custom_auth") or "").strip(),
        "cfworker_subdomain": str(c.get("cfworker_subdomain") or "").strip(),
        # providers
        "moemail_api_url": str(c.get("moemail_api_url") or "https://example.com").strip(),
        "moemail_api_key": str(c.get("moemail_api_key") or "").strip(),
        "maliapi_base_url": str(c.get("maliapi_base_url") or "https://example.com").strip(),
        "maliapi_api_key": str(c.get("maliapi_api_key") or c.get("yyds_api_key") or "").strip(),
        "maliapi_domain": str(c.get("maliapi_domain") or "").strip(),
        "luckmail_base_url": str(c.get("luckmail_base_url") or "https://example.com").strip(),
        "luckmail_api_key": str(c.get("luckmail_api_key") or "").strip(),
        "luckmail_project_code": str(c.get("luckmail_project_code") or "grok").strip(),
        "luckmail_domain": str(c.get("luckmail_domain") or "").strip(),
        "skymail_api_base": str(c.get("skymail_api_base") or "https://example.com").strip(),
        "skymail_token": str(c.get("skymail_token") or "").strip(),
        "skymail_domain": str(c.get("skymail_domain") or "").strip(),
        "cloudmail_api_base": str(c.get("cloudmail_api_base") or "").strip(),
        "cloudmail_admin_email": str(c.get("cloudmail_admin_email") or "").strip(),
        "cloudmail_admin_password": str(c.get("cloudmail_admin_password") or "").strip(),
        "cloudmail_domain": str(c.get("cloudmail_domain") or "").strip(),
        "freemail_api_url": str(c.get("freemail_api_url") or "").strip(),
        "freemail_admin_token": str(c.get("freemail_admin_token") or "").strip(),
        "freemail_domain": str(c.get("freemail_domain") or "").strip(),
        "opentrashmail_api_url": str(c.get("opentrashmail_api_url") or "").strip(),
        "opentrashmail_domain": str(c.get("opentrashmail_domain") or "").strip(),
        "opentrashmail_password": str(c.get("opentrashmail_password") or "").strip(),
        "laoudo_auth": str(c.get("laoudo_auth") or "").strip(),
        "laoudo_email": str(c.get("laoudo_email") or "").strip(),
        "laoudo_account_id": str(c.get("laoudo_account_id") or "").strip(),
        "outlook_backend": str(c.get("outlook_backend") or "graph").strip(),
        "outlook_imap_server": str(c.get("outlook_imap_server") or "").strip(),
        "outlook_imap_port": str(c.get("outlook_imap_port") or "993").strip(),
        "outlook_token_endpoint": str(c.get("outlook_token_endpoint") or "").strip(),
        "outlook_graph_api_base": str(c.get("outlook_graph_api_base") or "https://example.com").strip(),
        "microsoft_pool_file": str(c.get("microsoft_pool_file") or MICROSOFT_POOL_PATH).strip(),
        "microsoft_pool_dir": str(c.get("microsoft_pool_dir") or "").strip(),
        "microsoft_check_concurrency": max(
            1, min(int(c.get("microsoft_check_concurrency") or 50), 50)
        ),
        "icloud_pool_file": str(c.get("icloud_pool_file") or ICLOUD_POOL_PATH).strip(),
        "icloud_pool_dir": str(c.get("icloud_pool_dir") or "").strip(),
        "icloud_imap_server": str(c.get("icloud_imap_server") or "example.com").strip(),
        "icloud_imap_port": str(c.get("icloud_imap_port") or "993").strip(),
        "icloud_folders": str(
            c.get("icloud_folders") or "INBOX,Junk,Spam,Bulk Mail,Junk E-mail"
        ).strip(),
        "icloud_sender_filter": str(c.get("icloud_sender_filter") or "").strip(),
        "icloud_delete_after_code": bool(c.get("icloud_delete_after_code", False)),
    }


def apply_email_config_from_ui(data: dict) -> dict:
    """Merge panel email form into config.json and return public view."""
    cfg = load_config()
    provider = str(data.get("provider") or "cfworker").strip().lower()
    # cloudflare/custom/tempmailer are all aliases of cfworker (same protocol)
    # tempmail_lol/duckmail/gptmail: removed public providers (xAI 拒收), fall back to cfworker
    if provider in ("tempmailer", "inboxkitten", "inbox_kitten", "custom", "cloudflare",
                    "tempmail_lol", "duckmail", "gptmail"):
        provider = "cfworker"
    if provider in ("outlook",):
        provider = "microsoft"
    if provider == "yyds":
        provider = "maliapi"

    valid = {
        "cfworker", "moemail",
        "maliapi", "luckmail", "skymail", "cloudmail", "freemail", "opentrashmail", "laoudo", "microsoft", "icloud",
    }
    if provider not in valid:
        raise ValueError(f"不支持的邮箱源: {provider}")

    cfg["email_failover"] = bool(data.get("email_failover", True))
    cfg["email_provider"] = provider
    cfg["email_providers"] = [provider]

    def g(key, default=""):
        return str(data.get(key, cfg.get(key, default)) or default).strip()

    # cfworker fields (also sync to cloudflare_*/defaultDomains legacy keys for back-compat)
    cfg["cfworker_api_url"] = g("cfworker_api_url")
    cfg["cfworker_admin_token"] = g("cfworker_admin_token")
    cfg["cfworker_domain"] = g("cfworker_domain")
    cfg["cfworker_custom_auth"] = g("cfworker_custom_auth")
    cfg["cfworker_subdomain"] = g("cfworker_subdomain")
    cfg["cloudflare_api_base"] = cfg["cfworker_api_url"]
    cfg["cloudflare_api_key"] = cfg["cfworker_admin_token"]
    cfg["defaultDomains"] = cfg["cfworker_domain"]

    for key in (
        "moemail_api_url", "moemail_api_key",
        "maliapi_base_url", "maliapi_api_key", "maliapi_domain",
        "luckmail_base_url", "luckmail_api_key", "luckmail_project_code", "luckmail_domain",
        "skymail_api_base", "skymail_token", "skymail_domain",
        "cloudmail_api_base", "cloudmail_admin_email", "cloudmail_admin_password", "cloudmail_domain",
        "freemail_api_url", "freemail_admin_token", "freemail_domain",
        "opentrashmail_api_url", "opentrashmail_domain", "opentrashmail_password",
        "laoudo_auth", "laoudo_email", "laoudo_account_id",
        "outlook_backend", "outlook_imap_server", "outlook_imap_port", "outlook_token_endpoint", "outlook_graph_api_base",
        "microsoft_pool_file", "microsoft_pool_dir", "microsoft_check_concurrency",
        "icloud_pool_file", "icloud_pool_dir", "icloud_imap_server", "icloud_imap_port",
        "icloud_folders", "icloud_sender_filter",
    ):
        if key in data or key in cfg:
            cfg[key] = g(key, cfg.get(key, ""))
    cfg["icloud_pool_file"] = g("icloud_pool_file", str(ICLOUD_POOL_PATH))
    cfg["microsoft_pool_file"] = g("microsoft_pool_file", str(MICROSOFT_POOL_PATH))
    try:
        cfg["microsoft_check_concurrency"] = max(
            1, min(int(data.get("microsoft_check_concurrency", cfg.get("microsoft_check_concurrency", 50)) or 50), 50)
        )
    except (TypeError, ValueError):
        cfg["microsoft_check_concurrency"] = 50
    cfg["icloud_delete_after_code"] = bool(
        data.get("icloud_delete_after_code", cfg.get("icloud_delete_after_code", False))
    )

    # sync yyds keys for legacy
    if cfg.get("maliapi_api_key") and not cfg.get("yyds_api_key"):
        cfg["yyds_api_key"] = cfg["maliapi_api_key"]

    # required fields soft-check for selected provider
    need = {
        "cfworker": ["cfworker_api_url"],
        "luckmail": ["luckmail_api_key"],
        "skymail": ["skymail_token"],
        "cloudmail": ["cloudmail_api_base"],
        "freemail": ["freemail_api_url"],
        "opentrashmail": ["opentrashmail_api_url"],
        "laoudo": ["laoudo_email"],
        "maliapi": ["maliapi_api_key"],
        "microsoft": [],
        "icloud": [],
    }
    for field in need.get(provider, []):
        if not str(cfg.get(field) or "").strip():
            raise ValueError(f"邮箱源 {provider} 需要配置: {field}")

    cfg.pop("tempmailer_api_base", None)
    cfg.pop("tempmailer_domain", None)
    cfg.pop("tempmailer_domains", None)
    save_config(cfg)
    return email_config_public(cfg)


def protocol_config_public(cfg: Optional[dict] = None) -> dict:
    c = cfg if isinstance(cfg, dict) else load_config()
    anti_abuse = str(c.get("protocol_anti_abuse_token") or c.get("protocol_turnstile_token") or "").strip()
    return {
        "protocol_anti_abuse_token": anti_abuse,
        "protocol_turnstile_token": anti_abuse,
        "protocol_castle_token": str(c.get("protocol_castle_token") or "").strip(),
        "capmonster_client_key": str(c.get("capmonster_client_key") or "").strip(),
        "capmonster_website_key": str(c.get("capmonster_website_key") or "0x4AAAAAAAhr9JGVDZbrZOo0").strip(),
        "capmonster_website_url": str(
            c.get("capmonster_website_url")
            or "https://example.com"
        ).strip(),
    }


def apply_protocol_config_from_ui(data: dict) -> dict:
    cfg = load_config()
    anti_abuse = str(
        data.get("protocol_anti_abuse_token")
        or data.get("protocol_turnstile_token")
        or cfg.get("protocol_anti_abuse_token")
        or cfg.get("protocol_turnstile_token")
        or ""
    ).strip()
    castle_token = str(data.get("protocol_castle_token") or cfg.get("protocol_castle_token") or "").strip()
    capmonster_key = str(data.get("capmonster_client_key") or cfg.get("capmonster_client_key") or "").strip()
    capmonster_sitekey = str(
        data.get("capmonster_website_key")
        or cfg.get("capmonster_website_key")
        or "0x4AAAAAAAhr9JGVDZbrZOo0"
    ).strip()
    capmonster_url = str(
        data.get("capmonster_website_url")
        or cfg.get("capmonster_website_url")
        or "https://example.com"
    ).strip()
    cfg["protocol_anti_abuse_token"] = anti_abuse
    cfg["protocol_turnstile_token"] = anti_abuse
    cfg["protocol_castle_token"] = castle_token
    cfg["capmonster_client_key"] = capmonster_key
    cfg["capmonster_website_key"] = capmonster_sitekey
    cfg["capmonster_website_url"] = capmonster_url
    save_config(cfg)
    return protocol_config_public(cfg)


def console_push_config_public(cfg: Optional[dict] = None) -> dict:
    c = cfg if isinstance(cfg, dict) else load_config()
    base = str(c.get("grok2api_console_push_base") or "").strip()
    username = str(c.get("grok2api_console_push_username") or "").strip()
    password_configured = bool(str(c.get("grok2api_console_push_password") or "").strip())
    return {
        "grok2api_console_push_enabled": bool(
            c.get("grok2api_console_push_enabled", False)
        ),
        "grok2api_console_push_base": base,
        "grok2api_console_push_username": username,
        "grok2api_console_push_password_configured": password_configured,
    }


def apply_console_push_config_from_ui(data: dict) -> dict:
    cfg = load_config()
    base = str(data.get("grok2api_console_push_base") or "").strip().rstrip("/")
    username = str(data.get("grok2api_console_push_username") or "").strip()
    password_input = str(data.get("grok2api_console_push_password") or "").strip()
    password = REPLACE_ME or str(
        cfg.get("grok2api_console_push_password") or ""
    ).strip()
    enabled = bool(base and username and password)
    cfg["grok2api_console_push_enabled"] = enabled
    cfg["grok2api_console_push_base"] = base
    cfg["grok2api_console_push_username"] = username
    cfg["grok2api_console_push_password"] = password
    save_config(cfg)
    return console_push_config_public(cfg)


def resolve_proxy_url() -> str:
    """Prefer config.json proxy; auto-probe common Clash ports if dead."""
    import socket
    from urllib.parse import urlparse

    def open_port(host: str, port: int, timeout: float = 0.35) -> bool:
        try:
            s = socket.create_connection((host, port), timeout=timeout)
            s.close()
            return True
        except Exception:
            return False

    preferred = ""
    try:
        cfg = load_config()
        preferred = str(cfg.get("proxy") or "").strip()
    except Exception:
        preferred = ""
    preferred = preferred or os.environ.get("GROK_PROXY", "").strip() or PROXY_URL

    def ok(url: str) -> bool:
        u = urlparse(url if "://" in url else "http://" + url)
        return open_port(u.hostname or "127.0.0.1", u.port or 7890)

    if preferred and ok(preferred):
        return preferred
    for port in (7897, 7890, 7891, 7892, 10809, 20171, 1080, 2080, 8888):
        url = f"http://127.0.0.1:{port}"
        if ok(url):
            return url
    return preferred or "http://127.0.0.1:7890"


def save_config(cfg: dict):
    payload = json.dumps(cfg, indent=2, ensure_ascii=False) + "\n"
    with _config_write_lock:
        fd, temp_name = tempfile.mkstemp(
            prefix=f"{CONFIG_PATH.name}.",
            suffix=".tmp",
            dir=str(CONFIG_PATH.parent),
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_name, CONFIG_PATH)
        finally:
            try:
                os.unlink(temp_name)
            except FileNotFoundError:
                pass


# --------------- Clash helpers (external controller + embedded mihomo) ---------------
def _proxy_port_from_url(url: str, default: int = 7897) -> int:
    try:
        from urllib.parse import urlparse

        u = urlparse(url if "://" in url else "http://" + url)
        return int(u.port or default)
    except Exception:
        return default


def clash_settings() -> dict:
    """Merge config.json + env for Clash UI / embedded mihomo."""
    cfg = {}
    try:
        cfg = load_config()
    except Exception:
        cfg = {}
    sub = str(
        cfg.get("clash_subscription")
        or cfg.get("subscription_url")
        or os.environ.get("CLASH_SUBSCRIPTION", "")
        or ""
    ).strip()
    api = str(
        cfg.get("clash_api") or os.environ.get("CLASH_API") or CLASH_API or "http://127.0.0.1:9090"
    ).strip().rstrip("/")
    secret = str(
        cfg.get("clash_secret")
        if cfg.get("clash_secret") is not None
        else (os.environ.get("CLASH_SECRET") or CLASH_SECRET or "")
    )
    proxy = str(cfg.get("proxy") or PROXY_URL or "http://127.0.0.1:7897").strip()
    mixed = int(cfg.get("clash_mixed_port") or _proxy_port_from_url(proxy, 7897))
    use_emb = cfg.get("use_embedded_clash")
    if use_emb is None:
        use_emb = USE_EMBEDDED_CLASH
    else:
        use_emb = bool(use_emb)
    return {
        "subscription": sub,
        "api": api,
        "secret": secret,
        "proxy": proxy,
        "mixed_port": mixed,
        "use_embedded": use_emb,
        "last_node": str(cfg.get("clash_last_node") or "").strip(),
    }


def save_clash_settings(
    *,
    subscription: Optional[str] = None,
    api: Optional[str] = None,
    secret: REPLACE_ME = None,
    mixed_port: Optional[int] = None,
    use_embedded: Optional[bool] = None,
    last_node: Optional[str] = None,
    proxy: Optional[str] = None,
) -> dict:
    cfg = load_config()
    if subscription is not None:
        cfg["clash_subscription"] = str(subscription).strip()
    if api is not None:
        cfg["clash_api"] = str(api).strip().rstrip("/")
    if secret is not None:
        cfg["clash_secret"] = str(secret)
    if mixed_port is not None:
        cfg["clash_mixed_port"] = int(mixed_port)
        cfg["proxy"] = f"http://127.0.0.1:{int(mixed_port)}"
    if use_embedded is not None:
        cfg["use_embedded_clash"] = bool(use_embedded)
    if last_node is not None:
        cfg["clash_last_node"] = str(last_node).strip()
    if proxy is not None:
        cfg["proxy"] = str(proxy).strip()
    save_config(cfg)
    global PROXY_URL, CLASH_API, CLASH_SECRET
    st = clash_settings()
    PROXY_URL = st["proxy"]
    CLASH_API = st["api"]
    CLASH_SECRET = st["secret"]
    os.environ["GROK_PROXY"] = PROXY_URL
    os.environ["CLASH_API"] = CLASH_API
    return st


def clash_request(method: str, path: str, data=None, timeout=15):
    if not ENABLE_CLASH_UI:
        raise RuntimeError("clash ui disabled")
    st = clash_settings()
    if _CLASH_MGR_OK and _clash_mgr is not None:
        return _clash_mgr.api_request(
            method,
            path,
            data,
            api=st["api"],
            secret=st["secret"],
            timeout=timeout,
        )
    url = st["api"] + path
    body = None if data is None else json.dumps(data).encode()
    headers = {"Content-Type": "application/json"}
    if st["secret"]:
        headers["Authorization"] = f"Bearer {st['secret']}"
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        if not raw:
            return None
        return json.loads(raw.decode())


def clash_list_nodes() -> dict:
    """Return leaf nodes + selectors + current selection."""
    st = clash_settings()
    if _CLASH_MGR_OK and _clash_mgr is not None:
        result = _clash_mgr.list_nodes(api=st["api"], secret=st["secret"])
        if st.get("last_node") and not result.get("current"):
            result["current"] = st["last_node"]
        return result
    try:
        prox = clash_request("GET", "/proxies")["proxies"]
        cfg = clash_request("GET", "/configs") or {}
    except Exception as e:
        return {
            "ok": False,
            "error": str(e),
            "nodes": [],
            "selectors": {},
            "hint": "未检测到 Clash API。可在下方填订阅链接并用内置 mihomo，或启动本机 Clash Verge。",
        }

    leaves = []
    for name, v in prox.items():
        t = v.get("type") or ""
        if t in (
            "Selector",
            "URLTest",
            "Fallback",
            "LoadBalance",
            "Relay",
            "Direct",
            "Reject",
            "Compatible",
            "Pass",
            "Dns",
        ):
            continue
        if name in ("PASS-RULE", "REJECT-DROP", "DIRECT", "REJECT"):
            continue
        leaves.append({"name": name, "type": t})

    pref = ["JP", "日本", "US", "SG", "TW", "MY", "TH", "UK"]

    def key(n):
        name = n["name"].upper()
        for i, p in enumerate(pref):
            if p.upper() in name or p in n["name"]:
                return (0 if p in ("JP", "日本") else i, name)
        return (99, name)

    leaves.sort(key=key)

    selectors = {}
    for name, v in prox.items():
        if v.get("type") == "Selector":
            selectors[name] = {"now": v.get("now"), "all": v.get("all") or []}

    current = ""
    for key_name in ("PROXY", "🚀 使用节点", "节点选择", "GLOBAL", "Proxy"):
        if key_name in selectors and selectors[key_name].get("now"):
            current = selectors[key_name]["now"]
            break

    return {
        "ok": True,
        "mode": cfg.get("mode"),
        "nodes": leaves,
        "selectors": selectors,
        "current": current or st.get("last_node") or "",
        "global_now": (selectors.get("GLOBAL") or {}).get("now"),
        "main_now": (selectors.get("PROXY") or selectors.get("🚀 使用节点") or {}).get("now"),
        "count": len(leaves),
    }


def clash_set_node(node: str) -> Tuple[bool, str]:
    if not node:
        return True, "未指定节点（使用 Clash 当前节点）"
    if not ENABLE_CLASH_UI:
        return True, "Clash UI 关闭：请在本机 Clash 客户端切换节点"
    st = clash_settings()
    if _CLASH_MGR_OK and _clash_mgr is not None:
        ok, msg = _clash_mgr.set_node(node, api=st["api"], secret=st["secret"])
        if ok:
            try:
                save_clash_settings(last_node=node)
            except Exception:
                pass
        return ok, msg
    try:
        try:
            clash_request("PATCH", "/configs", {"mode": "global"})
        except Exception:
            pass
        prox = clash_request("GET", "/proxies")["proxies"]
        set_count = 0
        for name, v in prox.items():
            if v.get("type") != "Selector":
                continue
            alln = v.get("all") or []
            if node not in alln:
                continue
            try:
                clash_request(
                    "PUT",
                    "/proxies/" + urllib.parse.quote(name, safe=""),
                    {"name": node},
                )
                set_count += 1
            except Exception as e:
                log_line(f"[Clash] set {name} fail: {e}")
        if set_count == 0:
            return False, f"节点 {node} 不在任何选择器中（也可直接在 Clash 客户端切换）"
        try:
            save_clash_settings(last_node=node)
        except Exception:
            pass
        return True, f"已切换到 {node}（{set_count} 个选择器）"
    except Exception as e:
        return False, f"Clash API 不可用（{e}）；请在客户端自选节点"


def clash_exit_ip() -> str:
    st = clash_settings()
    proxy = st.get("proxy") or PROXY_URL
    if _CLASH_MGR_OK and _clash_mgr is not None:
        return _clash_mgr.exit_ip(proxy)
    try:
        proxy_handler = urllib.request.ProxyHandler(
            {"http": proxy, "https": proxy}
        )
        opener = urllib.request.build_opener(proxy_handler)
        with opener.open(
            "https://example.com", timeout=12
        ) as resp:
            d = json.loads(resp.read().decode())
            return f"{d.get('query')} {d.get('country')}/{d.get('city')} ({d.get('isp')})"
    except Exception as e:
        return f"unknown ({e})"


def clash_status_payload() -> dict:
    st = clash_settings()
    status = {
        "ok": False,
        "mode": "offline",
        "api": st["api"],
        "api_up": False,
        "proxy_up": False,
        "proxy_ports": [],
        "mixed_port": st["mixed_port"],
        "embedded_pid": None,
        "binary": "",
        "version": "",
    }
    if _CLASH_MGR_OK and _clash_mgr is not None:
        status = _clash_mgr.detect_status(
            api=st["api"], secret=st["secret"], mixed_port=st["mixed_port"]
        )
    nodes = clash_list_nodes() if status.get("api_up") else {
        "ok": False,
        "nodes": [],
        "current": st.get("last_node") or "",
        "count": 0,
    }
    return {
        "ok": True,
        "settings": {
            "subscription": st["subscription"],
            "api": st["api"],
            "secret": st["secret"],
            "mixed_port": st["mixed_port"],
            "proxy": st["proxy"],
            "use_embedded": st["use_embedded"],
            "last_node": st.get("last_node") or "",
            "mgr_ok": _CLASH_MGR_OK,
            "mgr_error": _CLASH_MGR_ERR,
        },
        "status": status,
        "nodes": nodes,
        "exit": "",
    }


# --------------- job runner ---------------
def _update_stats_from_log(line: str):
    if "注册成功" in line or "[+] 注册成功" in line:
        with _job_lock:
            _job["success"] = int(_job.get("success") or 0) + 1
    if "注册失败" in line or "[-] 注册失败" in line:
        with _job_lock:
            _job["fail"] = int(_job.get("fail") or 0) + 1


def resolve_round_timeout_sec(cfg: Optional[dict] = None) -> int:
    """Per-account wall-clock timeout (seconds). Default 300; clamp 60..3600."""
    for key in ("ROUND_TIMEOUT_SEC", "ROUND_TIMEOUT"):
        raw = os.environ.get(key, "").strip()
        if not raw:
            continue
        try:
            return max(60, min(int(float(raw)), 3600))
        except Exception:
            pass
    try:
        c = cfg if isinstance(cfg, dict) else load_config()
        raw_cfg = c.get("round_timeout_sec", DEFAULT_ROUND_TIMEOUT_SEC)
        return max(60, min(int(float(raw_cfg)), 3600))
    except Exception:
        return DEFAULT_ROUND_TIMEOUT_SEC


def resolve_register_concurrency(value=None, cfg: Optional[dict] = None) -> int:
    if value is None:
        source = cfg if isinstance(cfg, dict) else load_config()
        value = source.get("register_concurrency", 1)
    return clamp_concurrency(value)


def normalize_register_mode(value: Optional[str]) -> str:
    mode = str(value or "").strip().lower()
    if mode in ("protocol", "http", "api", "pure_protocol", "pure-protocol"):
        return "protocol"
    return "browser"


def resolve_effective_register_concurrency(
    value=None, cfg: Optional[dict] = None, mode: Optional[str] = None
) -> int:
    """Return the execution cap for the selected registration path."""
    requested = resolve_register_concurrency(value, cfg)
    if normalize_register_mode(mode or (cfg or {}).get("register_mode")) == "protocol":
        raw_protocol = os.environ.get("GROK_PROTOCOL_REGISTER_CONCURRENCY", "").strip()
        try:
            cap = (
                max(1, min(int(float(raw_protocol)), MAX_PROTOCOL_REGISTER_CONCURRENCY))
                if raw_protocol
                else DEFAULT_PROTOCOL_REGISTER_CONCURRENCY
            )
        except Exception:
            cap = DEFAULT_PROTOCOL_REGISTER_CONCURRENCY
        return max(1, min(requested, cap, MAX_PROTOCOL_REGISTER_CONCURRENCY))
    raw = os.environ.get("GROK_STABLE_REGISTER_CONCURRENCY", "").strip()
    if raw:
        try:
            safe_cap = max(1, min(int(float(raw)), 20))
        except Exception:
            safe_cap = int(DEFAULT_STABLE_REGISTER_CONCURRENCY)
    else:
        cpu = os.cpu_count() or 4
        safe_cap = max(2, min(4, max(2, cpu // 2)))
    return max(1, min(requested, safe_cap))


def _terminate_register_proc(proc: Optional[subprocess.Popen]) -> None:
    """Kill one register CLI together with its browser process group."""
    if proc is None:
        return
    pid = getattr(proc, "pid", None)
    try:
        if os.name == "nt" and pid:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=15,
            )
        elif pid:
            try:
                os.killpg(os.getpgid(pid), signal.SIGTERM)
            except Exception:
                try:
                    proc.send_signal(signal.SIGINT)
                except Exception:
                    pass
            try:
                proc.wait(timeout=5)
                return
            except Exception:
                pass
            try:
                os.killpg(os.getpgid(pid), signal.SIGKILL)
            except Exception:
                proc.kill()
            except Exception:
                pass
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
    try:
        proc.wait(timeout=10)
    except Exception:
        pass


def _cleanup_browser_leftovers() -> None:
    """Best-effort cleanup of temp browser profiles (Windows/Linux)."""
    with _proc_lock:
        if _active_procs:
            return
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/FI", "WINDOWTITLE eq *autoPortData*", "/T"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
            )
        else:
            subprocess.run(
                ["pkill", "-f", "camoufox"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
            )
            subprocess.run(
                ["pkill", "-f", "chromium.*autoPortData"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
            )
    except Exception:
        pass


def _run_one_round(round_no: int, total: int) -> bool:
    """Run register_count=1 once. Return True if success detected.

    Enforces round_timeout_sec (default 300s): if the CLI hangs (Turnstile /
    proxy / browser dead), kill the process tree and let job_worker start the
    next account instead of blocking forever.
    """
    proc: Optional[subprocess.Popen] = None
    cfg = load_config()
    # 面板每轮强制 register_count=1（job_worker 自己控轮数），但不要永久改坏用户配置
    cfg_run = dict(cfg)
    cfg_run["register_count"] = 1
    cfg_run["proxy"] = resolve_proxy_url()
    global PROXY_URL
    PROXY_URL = cfg_run["proxy"]
    os.environ["GROK_PROXY"] = PROXY_URL
    cfg_run.setdefault("email_provider", "cfworker")
    # 服务器发行版：固定 Camoufox 无头
    engine = "camoufox"
    cfg_run["browser_engine"] = engine
    # 只把代理/引擎写回；register_count 保持用户原值
    # Shared config is saved once before parallel rounds start.
    cfg = cfg_run

    round_timeout = resolve_round_timeout_sec(cfg)
    # 子进程强制单账号；用环境变量覆盖，避免改坏 config.json 里的 register_count
    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    env["GROK_BROWSER_ENGINE"] = engine
    env["ROUND_TIMEOUT_SEC"] = str(round_timeout)
    env["GROK_REGISTER_COUNT"] = "1"
    # Windows / local: use system Chrome/Edge; allow override (chromium engine only)
    if engine == "chromium":
        if os.name == "nt":
            if not env.get("BROWSER_PATH"):
                for cand in (
                    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
                    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
                ):
                    if Path(cand).exists():
                        env["BROWSER_PATH"] = cand
                        break
        else:
            env["DISPLAY"] = env.get("DISPLAY") or ":0"
            env.setdefault("BROWSER_PATH", env.get("BROWSER_PATH") or "")

    log_line(f"=== 第 {round_no}/{total} 轮开始 · 节点 {_job.get('current_node') or '外部Clash'} ===")
    engine_label = "Camoufox 无头" if engine == "camoufox" else "Chromium 有头"
    log_line(
        f"[*] proxy={PROXY_URL} engine={engine_label} python={VENV_PYTHON} "
        f"round_timeout={round_timeout}s"
    )

    # 注册前检查邮箱源是否可用
    try:
        mail_cfg = load_config()
        mail_prov = str(mail_cfg.get("email_provider") or "cfworker").strip().lower()
        # cloudflare/custom/tempmailer are all aliases of cfworker
        # tempmail_lol/duckmail/gptmail: removed public providers (xAI 拒收), fall back to cfworker
        if mail_prov in ("tempmailer", "inboxkitten", "inbox_kitten", "custom", "cloudflare",
                         "tempmail_lol", "duckmail", "gptmail"):
            mail_prov = "cfworker"
        if mail_prov == "yyds":
            mail_prov = "maliapi"
        # no-key providers
        free_ok = mail_prov in ("moemail",)
        has_cf = bool(str(mail_cfg.get("cfworker_api_url") or mail_cfg.get("cloudflare_api_base") or "").strip())
        has_luck = bool(str(mail_cfg.get("luckmail_api_key") or "").strip())
        has_mali = bool(str(mail_cfg.get("maliapi_api_key") or mail_cfg.get("yyds_api_key") or "").strip())
        has_sky = bool(str(mail_cfg.get("skymail_token") or "").strip())
        has_cloud = bool(str(mail_cfg.get("cloudmail_api_base") or "").strip())
        has_free = bool(str(mail_cfg.get("freemail_api_url") or "").strip())
        has_otm = bool(str(mail_cfg.get("opentrashmail_api_url") or "").strip())
        has_lao = bool(str(mail_cfg.get("laoudo_email") or "").strip())
        ok = free_ok
        if mail_prov == "cfworker":
            ok = has_cf
        elif mail_prov == "luckmail":
            ok = has_luck
        elif mail_prov == "maliapi":
            ok = has_mali
        elif mail_prov == "skymail":
            ok = has_sky
        elif mail_prov == "cloudmail":
            ok = has_cloud
        elif mail_prov == "freemail":
            ok = has_free
        elif mail_prov == "opentrashmail":
            ok = has_otm
        elif mail_prov == "laoudo":
            ok = has_lao
        if not ok:
            log_line(f"[!] 邮箱源 {mail_prov} 尚未配置完整，请到面板「邮箱服务」填写后保存")
            return False
        log_line(f"[*] 邮箱源: {mail_prov}")
    except Exception as e:
        log_line(f"[!] 检查邮箱配置失败: {e}")
        return False

    # Camoufox 首次要下载浏览器二进制，不计入 5 分钟注册超时
    if engine == "camoufox":
        try:
            lib_dir = str(BASE_DIR / "lib")
            if lib_dir not in sys.path:
                sys.path.insert(0, lib_dir)
            from camoufox_backend import ensure_camoufox_ready  # type: ignore

            log_line("[*] 检查 Camoufox 浏览器（首次会下载，可能几分钟）...")
            exe = ensure_camoufox_ready(log_callback=log_line)
            log_line(f"[*] Camoufox 就绪: {exe}")
        except Exception as e:
            log_line(f"[!] Camoufox 准备失败: {e}")
            log_line("[!] 可改用 Chromium 有头引擎，或手动执行: .venv\\Scripts\\python.exe -m camoufox fetch")
            return False

    cmd = [
        VENV_PYTHON,
        "-u",
        str(MAIN_SCRIPT),
        "cli",
    ]
    try:
        proc = subprocess.Popen(
            cmd,
            cwd=str(BASE_DIR),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env=env,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            start_new_session=(os.name != "nt"),
        )
    except Exception as e:
        log_line(f"[!] 启动失败: {e}")
        return False

    with _job_lock:
        _job["pid"] = proc.pid
    with _proc_lock:
        _active_procs[round_no] = proc
        _job["round_timeout_sec"] = round_timeout
        _job["round_deadline"] = time.time() + round_timeout

    # send start
    try:
        assert proc.stdin is not None
        proc.stdin.write("start\n")
        proc.stdin.flush()
    except Exception as e:
        log_line(f"[!] 写入 start 失败: {e}")

    success = False
    failed = False
    timed_out = False
    stopped = False
    line_q: "queue.Queue[Optional[str]]" = queue.Queue()

    def _stdout_reader() -> None:
        try:
            assert proc is not None and proc.stdout is not None
            for raw in proc.stdout:
                line_q.put(raw)
        except Exception:
            pass
        finally:
            line_q.put(None)

    reader = threading.Thread(target=_stdout_reader, name=f"round-{round_no}-stdout", daemon=True)
    reader.start()

    deadline = time.time() + round_timeout
    while True:
        if _job.get("stop"):
            stopped = True
            log_line("[!] 收到停止指令，终止当前轮")
            _terminate_register_proc(proc)
            break

        remaining = deadline - time.time()
        if remaining <= 0:
            timed_out = True
            log_line(
                f"[!] 第 {round_no} 轮超时（{round_timeout}s），终止进程并进入下一轮"
            )
            with _job_lock:
                _job["last_error"] = f"round {round_no} timeout after {round_timeout}s"
            _terminate_register_proc(proc)
            break

        try:
            raw = line_q.get(timeout=min(1.0, max(0.05, remaining)))
        except queue.Empty:
            if proc.poll() is not None:
                # process exited; drain residual lines briefly
                drain_deadline = time.time() + 1.0
                while time.time() < drain_deadline:
                    try:
                        raw = line_q.get(timeout=0.1)
                    except queue.Empty:
                        break
                    if raw is None:
                        break
                    line = raw.rstrip("\n")
                    if not line:
                        continue
                    if _is_key_log(line):
                        log_line(_truncate_line(_strip_inner_timestamp(line)))
                    if "注册成功" in line or "[+] 注册成功" in line:
                        success = True
                    if "注册失败" in line or "[-] 注册失败" in line:
                        failed = True
                break
            continue

        if raw is None:
            break

        line = raw.rstrip("\n")
        if not line:
            continue
        # 只有关键日志才写入面板显示，但状态检测仍基于原始内容
        if _is_key_log(line):
            log_line(_truncate_line(_strip_inner_timestamp(line)))
        if "注册成功" in line or "[+] 注册成功" in line:
            success = True
        if "注册失败" in line or "[-] 注册失败" in line:
            failed = True
        if "任务结束" in line and ("成功" in line or "失败" in line):
            # final summary line often has both
            pass

    if proc is not None and proc.poll() is None:
        _terminate_register_proc(proc)
    try:
        if proc is not None:
            proc.wait(timeout=15)
    except Exception:
        _terminate_register_proc(proc)

    with _job_lock:
        if _job.get("pid") == getattr(proc, "pid", None):
            _job["pid"] = None
        _job.pop("round_deadline", None)
    with _proc_lock:
        _active_procs.pop(round_no, None)
    _cleanup_browser_leftovers()

    if stopped:
        return False
    # 已打出「注册成功」后若在 NSFW/关浏览器阶段卡住被硬超时杀掉，账号其实已可用
    if success:
        if timed_out:
            log_line(
                f"[!] 第 {round_no} 轮在成功后超时被终止，仍记为成功（账号文件可能已写入）"
            )
        return True
    if timed_out:
        log_line(f"[-] 第 {round_no} 轮因超时记为失败")
        return False
    return False


def _run_one_round_protocol(round_no: int, total: int) -> bool:
    """Run one account through the independent protocol CLI path."""
    cfg = load_config()
    proxy_now = resolve_proxy_url()
    round_timeout = resolve_round_timeout_sec(cfg)
    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    env["GROK_REGISTER_MODE"] = "protocol"
    env["GROK_PROXY"] = proxy_now
    env["ROUND_TIMEOUT_SEC"] = str(round_timeout)
    env["GROK_REGISTER_COUNT"] = "1"
    env["GROK_CONSOLE_OUTPUT_FILE"] = str(CONSOLE_PROTOCOL_PATH)
    batch_stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    env["GROK_ACCOUNTS_OUTPUT_FILE"] = str(
        BASE_DIR / f"accounts_protocol_{batch_stamp}_{round_no}.txt"
    )
    env["GROK_SSO_OUTPUT_FILE"] = str(
        BASE_DIR / f"sso_protocol_{batch_stamp}_{round_no}.txt"
    )

    cmd = [VENV_PYTHON, "-u", str(MAIN_SCRIPT), "protocol-cli"]
    log_line(
        f"=== 第 {round_no}/{total} 轮开始 · 协议路径 · proxy={proxy_now} "
        f"timeout={round_timeout}s ==="
    )
    try:
        proc = subprocess.Popen(
            cmd,
            cwd=str(BASE_DIR),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env=env,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            start_new_session=(os.name != "nt"),
        )
    except Exception as exc:
        log_line(f"[!] 协议路径启动失败: {exc}")
        return False

    with _proc_lock:
        _active_procs[round_no] = proc
    with _job_lock:
        _job["pid"] = proc.pid

    try:
        if proc.stdin is not None:
            proc.stdin.write("start\n")
            proc.stdin.flush()
    except Exception:
        pass

    success = False
    round_email = ""
    last_error = ""
    deadline = time.time() + round_timeout
    try:
        assert proc.stdout is not None
        while True:
            if _job.get("stop"):
                log_line("[!] 收到停止指令，终止协议路径")
                _terminate_register_proc(proc)
                return False
            if time.time() >= deadline:
                log_line(f"[!] 协议路径第 {round_no} 轮超时（{round_timeout}s）")
                _terminate_register_proc(proc)
                return False
            line = proc.stdout.readline()
            if not line:
                if proc.poll() is not None:
                    break
                time.sleep(0.1)
                continue
            line = line.rstrip("\n")
            if not line:
                continue
            if _is_key_log(line):
                log_line(_truncate_line(_strip_inner_timestamp(line)))
            emails = _extract_emails(line)
            if emails:
                round_email = emails[-1]
            if "注册成功" in line or "[+] 注册成功" in line:
                success = True
            if "注册失败" in line or "[-] 注册失败" in line:
                last_error = _strip_inner_timestamp(line)
            if "协议路径未完成" in line or "PROTOCOL_NOT_READY" in line:
                with _job_lock:
                    _job["last_error"] = line
    finally:
        if proc.poll() is None:
            _terminate_register_proc(proc)
        with _proc_lock:
            _active_procs.pop(round_no, None)
        with _job_lock:
            if _job.get("pid") == getattr(proc, "pid", None):
                _job["pid"] = None
    if not success:
        if round_email:
            suffix = f" · {last_error}" if last_error else ""
            log_line(f"[-] 注册失败: {round_email}（第 {round_no} 轮）{suffix}")
    return success


def _run_console_batch_push() -> bool:
    """Push the accumulated Console document once after a registration batch."""
    cfg = load_config()
    if not cfg.get("grok2api_console_push_enabled", False):
        return True
    if not CONSOLE_PROTOCOL_PATH.exists():
        log_line("[Console] 没有本地 Console 包，跳过批量推送")
        return True
    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    env["GROK_CONSOLE_OUTPUT_FILE"] = str(CONSOLE_PROTOCOL_PATH)
    cmd = [VENV_PYTHON, "-u", str(MAIN_SCRIPT), "console-push"]
    log_line("[Console] 注册批次结束，开始统一推送 Console 包")
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(BASE_DIR),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=240,
        )
    except Exception as exc:
        log_line(f"[Console] 批量推送进程启动失败: {exc}")
        return False
    output = str(proc.stdout or "").strip()
    if output:
        for line in output.splitlines():
            if line.strip():
                log_line(_truncate_line(_strip_inner_timestamp(line)))
    if proc.returncode != 0:
        log_line(f"[Console] 批量推送失败，保留本地 Console 包（exit={proc.returncode}）")
        return False
    _mark_console_push_success()
    log_line("[Console] 批量推送成功，账号已标记为已推送")
    return True


def _next_node(nodes: List[str], index: int) -> Tuple[str, int]:
    if not nodes:
        return "", 0
    index = (index + 1) % len(nodes)
    return nodes[index], index


def job_worker(
    count: int,
    concurrency: int = 1,
    node: str = "",
    node_mode: str = "fixed",
    node_list: Optional[List[str]] = None,
):
    """Run register rounds. Node switching is intentionally not managed here —
    user selects nodes in their own Clash client."""
    global _job
    concurrency = resolve_register_concurrency(concurrency)
    try:
        with _job_lock:
            _job["running"] = True
            _job["stop"] = False
            _job["status"] = "running"
            _job["count"] = count
            _job["concurrency"] = concurrency
            _job["active_rounds"] = []
            _job["success"] = 0
            _job["fail"] = 0
            _job["current_round"] = 0
            _job["node_mode"] = "external"
            _job["node_list"] = []
            _job["current_node"] = "external-clash"
            _job["started_at"] = datetime.now().isoformat(timespec="seconds")
            _job["finished_at"] = None
            _job["last_error"] = ""

        proxy_now = resolve_proxy_url()
        global PROXY_URL
        PROXY_URL = proxy_now
        os.environ["GROK_PROXY"] = proxy_now
        try:
            cfg0 = load_config(); cfg0["proxy"] = proxy_now; save_config(cfg0)
        except Exception:
            pass
        try:
            stc = clash_settings()
            cur_node = stc.get("last_node") or ""
            if not cur_node and _CLASH_MGR_OK and _clash_mgr is not None:
                nodes_info = _clash_mgr.list_nodes(api=stc["api"], secret=stc["secret"])
                cur_node = (nodes_info or {}).get("current") or ""
            if cur_node:
                with _job_lock:
                    _job["current_node"] = cur_node
        except Exception:
            cur_node = ""
        if cur_node:
            log_line(f"[*] 使用代理: {proxy_now} · 节点: {cur_node}")
        else:
            log_line(f"[*] 使用代理: {proxy_now}（可在面板 Clash 区选节点）")
        log_line(f"[*] 出口探测: {clash_exit_ip()}")
        log_line(f"[*] 出口探测: {clash_exit_ip()}")

        for i in range(1, count + 1):
            if _job.get("stop"):
                log_line("[!] 用户停止，结束任务")
                break

            with _job_lock:
                _job["current_round"] = i

            before_lines = account_line_set()
            ok = _run_one_round(i, count)

            # 无论本轮判定成功/失败，都扫一遍新账号文件：
            # 避免「已写入 accounts 但日志未刷出/成功后硬超时」漏掉 CPA 转换
            queued = 0
            if AUTO_CPA:
                time.sleep(0.8)
                queued = enqueue_new_accounts(before_lines)
                if queued:
                    log_line(f"[CPA] 本轮新账号入队转换: {queued}")
                elif ok:
                    queued2 = enqueue_missing_accounts(limit=3)
                    if queued2:
                        log_line(f"[CPA] 未匹配到新行，补队最近未转换: {queued2}")
                        queued = queued2
                    else:
                        log_line("[CPA] 本轮未发现可转换的新 SSO（可能文件未写出）")

            # 日志没成功但文件里多了账号 → 也算成功
            if not ok and queued > 0:
                ok = True
                log_line(f"[+] 第 {i} 轮日志未显示成功，但检测到 {queued} 个新账号，记为成功")

            if ok:
                with _job_lock:
                    _job["success"] = int(_job.get("success") or 0) + 1
                log_line(f"[+] 第 {i} 轮成功（累计成功 {_job['success']}）")
            else:
                with _job_lock:
                    _job["fail"] = int(_job.get("fail") or 0) + 1
                log_line(f"[-] 第 {i} 轮失败（累计失败 {_job['fail']}），继续下一轮")

            time.sleep(1)

        log_line(
            f"[*] 全部结束：成功 {_job.get('success')} | 失败 {_job.get('fail')} / 目标 {count}"
        )
    except Exception as e:
        log_line(f"[!] 任务异常: {e}")
        log_line(traceback.format_exc())
        with _job_lock:
            _job["last_error"] = str(e)
    finally:
        with _job_lock:
            _job["running"] = False
            _job["status"] = "idle"
            _job["finished_at"] = datetime.now().isoformat(timespec="seconds")
            _job["pid"] = None


def job_worker_parallel(count: int, concurrency: int, register_mode: str = "browser") -> None:
    """Run independent registration rounds in bounded adaptive batches."""
    global PROXY_URL
    register_mode = normalize_register_mode(register_mode)
    requested = resolve_register_concurrency(concurrency)
    effective = resolve_effective_register_concurrency(requested, mode=register_mode)
    round_runner = _run_one_round_protocol if register_mode == "protocol" else _run_one_round
    start_stagger = PROTOCOL_START_STAGGER_SEC if register_mode == "protocol" else REGISTER_START_STAGGER_SEC
    try:
        with _job_lock:
            _job["running"] = True
            _job["stop"] = False
            _job["status"] = "running"
            _job["count"] = count
            _job["concurrency"] = requested
            _job["requested_concurrency"] = requested
            _job["effective_concurrency"] = effective
            _job["register_mode"] = register_mode
            _job["active_rounds"] = []
            _job["current_round"] = 0
            _job["success"] = 0
            _job["fail"] = 0
            _job["started_at"] = datetime.now().isoformat(timespec="seconds")
            _job["finished_at"] = None
            _job["last_error"] = ""

        proxy_now = resolve_proxy_url()
        PROXY_URL = proxy_now
        os.environ["GROK_PROXY"] = proxy_now
        try:
            cfg = load_config()
            cfg["proxy"] = proxy_now
            cfg["register_mode"] = register_mode
            cfg["register_concurrency"] = requested
            cfg["register_concurrency_effective"] = effective
            save_config(cfg)
        except Exception:
            pass
        log_line(
            f"[*] 并发注册启动：路径={register_mode} 目标={count} "
            f"请求并发={requested} 安全并发={effective} "
            f"proxy={proxy_now}"
        )
        log_line(f"[*] 出口探测: {clash_exit_ip()}")

        next_round = 1
        if register_mode == "protocol":
            window = max(1, effective)
        else:
            window = max(1, min(effective, 4))
        stable_hits = 0
        breaker_until = 0.0
        with ThreadPoolExecutor(max_workers=effective, thread_name_prefix="register") as executor:
            while next_round <= count and not _job.get("stop"):
                now = time.time()
                if breaker_until > now:
                    sleep_for = min(breaker_until - now, 5.0)
                    if sleep_for > 0:
                        log_line(f"[*] 检测到不稳定，冷却 {sleep_for:.1f}s 后继续")
                        time.sleep(sleep_for)

                remaining = count - next_round + 1
                batch_size = max(1, min(window, remaining))
                batch = list(range(next_round, next_round + batch_size))
                before_lines = account_line_set()
                with _job_lock:
                    _job["current_round"] = batch[0]
                    _job["active_rounds"] = list(batch)
                log_line(
                    f"[*] 并发批次启动：轮次{batch[0]}-{batch[-1]} "
                    f"并发={len(batch)}/{effective}"
                )

                futures = {}
                for idx, round_no in enumerate(batch):
                    if idx and start_stagger > 0:
                        time.sleep(start_stagger)
                    futures[executor.submit(round_runner, round_no, count)] = round_no

                batch_ok = 0
                batch_fail = 0
                for future in as_completed(futures):
                    round_no = futures[future]
                    try:
                        ok = bool(future.result())
                    except Exception as exc:
                        ok = False
                        log_line(f"[!] 第 {round_no} 轮异常: {exc}")
                    with _job_lock:
                        active = list(_job.get("active_rounds") or [])
                        if round_no in active:
                            active.remove(round_no)
                        _job["active_rounds"] = active
                        _job["current_round"] = round_no
                        if ok:
                            _job["success"] = int(_job.get("success") or 0) + 1
                            batch_ok += 1
                            total_success = _job["success"]
                        else:
                            _job["fail"] = int(_job.get("fail") or 0) + 1
                            batch_fail += 1
                            total_fail = _job["fail"]
                    if ok:
                        log_line(f"[+] 第 {round_no} 轮成功（累计成功 {total_success}）")
                    else:
                        log_line(f"[-] 第 {round_no} 轮失败（累计失败 {total_fail}）")

                batch_total = batch_ok + batch_fail
                if batch_total:
                    fail_rate = batch_fail / batch_total
                    if batch_fail == 0:
                        stable_hits += 1
                        if stable_hits >= 2 and window < effective:
                            window += 1
                            stable_hits = 0
                            log_line(f"[*] 批次稳定，自动升档到 {window}")
                    else:
                        stable_hits = 0
                        if fail_rate >= 0.5 and window > 1:
                            new_window = max(1, min(window - 1, max(1, window // 2)))
                            if new_window < window:
                                window = new_window
                                breaker_until = time.time() + REGISTER_FAIL_COOLDOWN_SEC
                                log_line(
                                    f"[!] 批次失败率 {fail_rate:.0%}，自动降并发到 {window}，"
                                    f"冷却 {REGISTER_FAIL_COOLDOWN_SEC:.0f}s"
                                )

                if AUTO_CPA:
                    time.sleep(0.8)
                    queued = enqueue_new_accounts(before_lines)
                    if queued:
                        log_line(f"[CPA] 并发批次新账号入队转换: {queued}")
                    elif batch_ok:
                        queued = enqueue_missing_accounts(limit=max(3, effective))
                        if queued:
                            log_line(f"[CPA] 并发批次补队最近未转换: {queued}")
                next_round += batch_size

        if register_mode == "protocol":
            _run_console_batch_push()
        log_line(
            f"[*] 全部结束：成功 {_job.get('success')} | "
            f"失败 {_job.get('fail')} / 目标 {count}"
        )
    except Exception as exc:
        log_line(f"[!] 并发任务异常: {exc}")
        log_line(traceback.format_exc())
        with _job_lock:
            _job["last_error"] = str(exc)
    finally:
        with _job_lock:
            _job["running"] = False
            _job["status"] = "idle"
            _job["active_rounds"] = []
            _job["finished_at"] = datetime.now().isoformat(timespec="seconds")
            _job["pid"] = None
def start_job(
    count: int,
    node: str = "",
    node_mode: str = "fixed",
    concurrency: Optional[int] = None,
    register_mode: str = "browser",
) -> Tuple[bool, str]:
    with _job_lock:
        if _job.get("running"):
            return False, "已有任务在运行"
    if count < 1 or count > 500:
        return False, "轮数范围 1-500"
    register_mode = normalize_register_mode(register_mode)
    concurrency = resolve_register_concurrency(concurrency)
    effective = resolve_effective_register_concurrency(concurrency, mode=register_mode)

    log_path = LOG_DIR / f"run_{datetime.now().strftime('%Y%m%d_%H%M%S')}.log"
    with _job_lock:
        _job["log_path"] = str(log_path)
    _logs.clear()
    cfg = load_config()
    cfg["register_mode"] = register_mode
    cfg["register_concurrency"] = concurrency
    cfg["register_concurrency_effective"] = effective
    save_config(cfg)
    log_line(
        f"任务创建：路径={register_mode} 轮数={count} "
        f"请求并发={concurrency} 安全并发={effective} "
        f"proxy={PROXY_URL}（节点由本机 Clash 管理）"
    )

    th = threading.Thread(
        target=job_worker_parallel,
        args=(count, concurrency, register_mode),
        daemon=True,
    )
    th.start()
    return True, "已启动"


def stop_job() -> Tuple[bool, str]:
    with _job_lock:
        if not _job.get("running"):
            return False, "当前没有运行中的任务"
        _job["stop"] = True
    log_line("[!] 正在停止…")
    with _proc_lock:
        procs = list(_active_procs.values())
    for proc in procs:
        _terminate_register_proc(proc)
    _cleanup_browser_leftovers()
    return True, "已发送停止"


# --------------- HTML ---------------
LOGIN_HTML = """
<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8"/>
  <meta name="viewport" content="width=device-width,initial-scale=1"/>
  <title>登录 · Grok Register</title>
  <style>
    :root{--bg:#0b0e14;--card:#141a26;--fg:#eef2fb;--muted:#8b97b0;--line:#222b3d;--accent:#6ea8fe;--accent2:#4f8cff}
    *{box-sizing:border-box}
    body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;font-family:system-ui,-apple-system,"Segoe UI",Roboto,Arial,sans-serif;
      background:radial-gradient(1200px 600px at 20% -10%,#1a2540 0%,transparent 55%),radial-gradient(900px 500px at 80% 100%,#1a1f3a 0%,transparent 50%),var(--bg);color:var(--fg);-webkit-font-smoothing:antialiased}
    .card{width:min(420px,92vw);background:var(--card);border:1px solid var(--line);border-radius:18px;padding:32px;box-shadow:0 20px 60px rgba(0,0,0,.5)}
    .brand{display:flex;align-items:center;gap:12px;margin-bottom:6px}
    .logo{width:40px;height:40px;border-radius:11px;background:#000;display:flex;align-items:center;justify-content:center;font-size:22px;font-weight:900;color:#fff;flex-shrink:0;box-shadow:0 6px 18px rgba(0,0,0,.35);letter-spacing:-1px}
    h1{margin:0;font-size:22px;font-weight:700} p{margin:6px 0 22px;color:var(--muted);font-size:13.5px}
    input{width:100%;padding:12px 14px;border-radius:10px;border:1px solid var(--line);background:#0f131c;color:var(--fg);font-size:14px;font-family:inherit;transition:border-color .15s}
    input:focus{outline:0;border-color:var(--accent);box-shadow:0 0 0 3px rgba(110,168,254,.15)}
    button{margin-top:16px;width:100%;padding:12px;border:0;border-radius:10px;background:linear-gradient(135deg,var(--accent2),var(--accent));color:#fff;font-weight:600;font-size:14px;cursor:pointer;transition:box-shadow .15s}
    button:hover{box-shadow:0 6px 18px rgba(79,140,255,.45)}
    .err{color:#ff8f8f;margin-top:10px;font-size:13px}
    /* Firefly-inspired dashboard shell */
    :root{
      --bg-1:#ffeaf2; --bg-2:#f3eaff; --bg-3:#e8f6ff;
      --panel:#ffffff;
      --line:#fde2ee; --line-strong:#f6cfe1;
      --txt:#4a3357; --txt-2:#7a6592; --muted:#b6a4c9;
      --sakura:#ff8fb1; --sakura-2:#ff6aa0;
      --violet:#a78bfa; --violet-2:#8b6df0;
      --mint:#5eead4; --sky:#93c5fd; --lemon:#fde68a;
      --ok:#34d399; --warn:#fbbf24; --bad:#fb7185;
      --side-1:#fff0f7; --side-2:#f0e8ff;
      --shadow-sm:0 1px 2px rgba(244,114,182,.08),0 1px 1px rgba(167,139,250,.06);
      --shadow:0 8px 24px rgba(244,114,182,.14),0 2px 6px rgba(167,139,250,.10);
      --shadow-lg:0 24px 50px rgba(244,114,182,.22);
      --radius:16px;
    }
    html{scroll-behavior:smooth}
    body{
      margin:0;min-height:100vh;
      font:14px/1.6 "Noto Sans SC","M PLUS Rounded 1c",-apple-system,Segoe UI,Roboto,sans-serif;
      color:var(--txt);
      background:
        radial-gradient(900px 600px at -10% 0%, var(--bg-1) 0%, transparent 55%),
        radial-gradient(800px 600px at 110% 20%, var(--bg-3) 0%, transparent 55%),
        radial-gradient(700px 700px at 50% 110%, var(--bg-2) 0%, transparent 55%),
        #fff7fb;
      display:grid;grid-template-columns:248px 1fr;
      align-items:start;
      -webkit-font-smoothing:antialiased;
    }
    body::before{
      content:"";position:fixed;inset:0;pointer-events:none;z-index:0;
      background-image:
        radial-gradient(2px 2px at 14% 22%, rgba(255,143,177,.55) 50%, transparent 51%),
        radial-gradient(2px 2px at 78% 14%, rgba(167,139,250,.55) 50%, transparent 51%),
        radial-gradient(1.6px 1.6px at 32% 78%, rgba(94,234,212,.65) 50%, transparent 51%),
        radial-gradient(2px 2px at 64% 62%, rgba(147,197,253,.55) 50%, transparent 51%),
        radial-gradient(1.4px 1.4px at 88% 88%, rgba(253,224,71,.7) 50%, transparent 51%);
    }
    body > *{position:relative;z-index:1}
    h1,h2,h3,.brand .name{font-family:"M PLUS Rounded 1c","Noto Sans SC",sans-serif;letter-spacing:.01em}
    .shell{display:grid;grid-template-columns:248px minmax(0,1fr);min-height:100vh}
    .sidebar{
      background:linear-gradient(180deg,var(--side-1),var(--side-2));
      border-right:1px solid var(--line);
      padding:20px 14px 22px;display:flex;flex-direction:column;gap:4px;
      position:sticky;top:0;align-self:start;height:100vh;overflow-y:auto;
    }
    .sidebar::-webkit-scrollbar{width:6px}
    .sidebar::-webkit-scrollbar-thumb{background:rgba(244,114,182,.35);border-radius:3px}
    .sidebar-brand{display:flex;align-items:center;gap:12px;padding:6px 10px 18px;margin-bottom:10px}
    .sidebar-brand .brand-copy{display:none}
    .side-nav{display:flex;flex-direction:column;gap:6px}
    .side-nav a{
      display:flex;align-items:center;gap:11px;padding:10px 14px;border-radius:12px;
      color:var(--txt-2);text-decoration:none;font-size:13.5px;font-weight:600;
      transition:all .18s ease;
    }
    .side-nav a::before{content:"";width:10px;height:10px;border-radius:3px;background:linear-gradient(135deg,var(--sakura),var(--violet));box-shadow:0 0 0 4px rgba(167,139,250,.08)}
    .side-nav a:hover{background:rgba(255,255,255,.7);color:var(--sakura-2);transform:translateX(2px)}
    .side-nav a.active{background:linear-gradient(120deg,var(--sakura),var(--violet));color:#fff;box-shadow:0 10px 22px rgba(244,114,182,.35), inset 0 1px 0 rgba(255,255,255,.4)}
    .sidebar-metrics{display:grid;grid-template-columns:1fr 1fr;gap:10px;margin-top:auto}
    .sidebar-stat{border:1px solid var(--line);border-radius:16px;padding:12px 12px 10px;background:rgba(255,255,255,.7);box-shadow:var(--shadow-sm)}
    .sidebar-stat span{display:block;font-size:11px;color:var(--muted);margin-bottom:8px}
    .sidebar-stat strong{display:block;font-family:"M PLUS Rounded 1c","Noto Sans SC",sans-serif;font-size:22px;line-height:1;color:var(--txt)}
    .sidebar-footer{display:flex;flex-direction:column;gap:10px;padding-top:6px}
    .sidebar-note{font-size:12px;line-height:1.6;color:var(--txt-2);padding:12px 14px;border:1px solid var(--line);border-radius:16px;background:rgba(255,255,255,.75)}
    .side-logout{
      display:flex;align-items:center;justify-content:center;padding:11px 14px;border-radius:14px;cursor:pointer;
      background:rgba(255,255,255,.7);border:1px solid var(--line);color:var(--txt-2);font-weight:700;font-size:13.5px;
      transition:all .18s ease;text-decoration:none;
    }
    .side-logout:hover{background:linear-gradient(135deg,#fff0f5,#f5ecff);border-color:var(--sakura);color:var(--sakura-2);transform:translateY(-1px);box-shadow:0 6px 14px rgba(244,114,182,.18)}
    .main{min-width:0}
    .wrap{max-width:none;margin:0;padding:16px 28px 48px;display:grid;grid-template-columns:minmax(0,1.1fr) minmax(360px,.9fr);gap:16px 18px;align-items:start}
    .wrap > header,.wrap > .hero,.wrap > .grid,#proxy,#accounts{grid-column:1/-1}
    #engine,#protocol,#mail{grid-column:1}
    #console,#upload,#logs{grid-column:2}
    .wrap > .card{margin-top:0}
    header{
      padding:16px 0 12px;border-bottom:1px solid var(--line);
      background:rgba(255,255,255,.7);backdrop-filter:saturate(180%) blur(10px);
      position:sticky;top:0;z-index:5;display:flex;align-items:center;justify-content:space-between;gap:18px;
    }
    .brand{display:flex;align-items:center;gap:14px;padding:0;flex:1}
    .logo{width:42px;height:42px;border-radius:14px;background:linear-gradient(135deg,#ff9ec7,#a78bfa);display:grid;place-items:center;font-size:22px;font-weight:900;color:#fff;flex-shrink:0;box-shadow:0 8px 22px rgba(244,114,182,.45), inset 0 1px 0 rgba(255,255,255,.5);position:relative}
    .logo::after{content:"✦";position:absolute;top:-4px;right:-6px;color:#fbbf24;font-size:14px}
    h1{margin:0;font-size:20px;font-weight:800;color:var(--txt)}
    h1 .slash{color:var(--sakura)}
    .actions{--control-h:44px;display:flex;flex-wrap:wrap;align-items:center;gap:8px}
    .actions label{display:flex;align-items:center;height:var(--control-h);margin:0}
    .actions input,.actions select{height:var(--control-h);box-sizing:border-box}
    .actions .btn{
      min-height:var(--control-h);height:var(--control-h);box-sizing:border-box;border:0;background:transparent;color:var(--txt-2);padding:0 16px;border-radius:12px;text-decoration:none;font-family:var(--font-body);font-size:12.5px;font-weight:700;cursor:pointer;transition:background .12s;display:inline-flex;align-items:center;gap:6px;white-space:nowrap
    }
    .actions .btn:hover{background:rgba(255,255,255,.55)}
    a.btn,button.btn{
      border:1px solid var(--line);background:#fff;color:var(--txt);padding:10px 16px;border-radius:12px;text-decoration:none;font-size:12.5px;font-family:var(--font-body);font-weight:600;cursor:pointer;transition:all .12s;display:inline-flex;align-items:center;gap:6px;box-shadow:var(--shadow-sm)
    }
    a.btn:hover,button.btn:hover{background:#fff;transform:translateY(-1px);box-shadow:var(--shadow)}
    a.btn:active,button.btn:active{transform:translateY(1px)}
    a.btn.primary,button.btn.primary{background:linear-gradient(135deg,var(--sakura),var(--violet));color:#fff;border-color:transparent}
    a.btn.primary:hover,button.btn.primary:hover{background:linear-gradient(135deg,var(--sakura-2),var(--violet-2))}
    a.btn.ok,button.btn.ok{background:linear-gradient(135deg,var(--mint),#34d399);color:#fff;border-color:transparent}
    a.btn.sub2,button.btn.sub2{background:linear-gradient(135deg,#f59e0b,#f97316);color:var(--txt);border-color:transparent}
    a.btn.danger,button.btn.danger{background:#fff;color:var(--bad);border-color:var(--line-strong)}
    a.btn.danger:hover,button.btn.danger:hover{background:rgba(251,113,133,.08);color:var(--bad)}
    button.btn:disabled{opacity:.4;cursor:not-allowed}
    .hero{
      position:relative;overflow:hidden;
      background:linear-gradient(120deg,#fff,#fff5fa 50%,#f3eaff);
      border:1px solid var(--line);border-radius:20px;padding:24px 28px;box-shadow:var(--shadow-sm);
      display:flex;align-items:center;justify-content:space-between;gap:20px;margin:18px 0 16px;
    }
    .hero .greet h2{margin:0 0 4px;font-size:22px;font-weight:800;color:var(--txt)}
    .hero .greet p{margin:0;color:var(--txt-2);font-size:13.5px}
    .hero::after{content:"✦ ✿ ✦";position:absolute;top:18px;right:22px;color:var(--sakura);opacity:.4;letter-spacing:6px;font-size:18px}
    .hero-kicker{display:none}
    .hero-card{min-width:280px;padding:16px 18px;border:1px solid var(--line);border-radius:22px;background:#fff;box-shadow:var(--shadow-sm)}
    .hero-card-title{font-size:12px;letter-spacing:.16em;text-transform:uppercase;color:var(--muted)}
    .hero-card-row{display:flex;align-items:center;gap:10px;margin-top:14px;font-size:18px;font-weight:800;color:var(--txt)}
    .hero-card-grid{display:grid;grid-template-columns:1fr 1fr;gap:12px;margin-top:18px;font-size:12px;color:var(--txt-2)}
    .hero-card-grid b{display:block;margin-top:6px;color:var(--txt);font-size:14px}
    .hero-meta{display:flex;flex-wrap:wrap;gap:10px;margin-top:18px}
    .hero-chip{padding:8px 12px;border:1px solid var(--line);border-radius:999px;background:#fff;color:var(--txt);font-size:12px;box-shadow:var(--shadow-sm)}
    .grid{display:grid;grid-template-columns:repeat(6,1fr);gap:16px;margin-bottom:16px}
    .stat{position:relative;background:#fff;border:1px solid var(--line);border-radius:18px;padding:20px 22px;box-shadow:var(--shadow-sm);transition:transform .18s ease,box-shadow .18s ease;overflow:hidden}
    .stat:hover{transform:translateY(-3px);box-shadow:var(--shadow)}
    .stat::before{content:"";position:absolute;right:-20px;top:-20px;width:80px;height:80px;background:radial-gradient(circle,currentColor 30%,transparent 70%);opacity:.10}
    .stat .k{font-family:var(--font-body);font-size:11px;color:var(--muted);letter-spacing:.3px;text-transform:uppercase}
    .stat .v{font-family:"M PLUS Rounded 1c","Noto Sans SC",sans-serif;font-weight:800;font-size:34px;line-height:1;margin-top:10px;letter-spacing:-.02em;color:var(--txt)}
    .dot{display:inline-block;width:7px;height:7px;border-radius:50%;margin-right:6px;background:var(--muted);vertical-align:middle}
    .dot.run{background:var(--ok);box-shadow:0 0 0 2px rgba(52,211,153,.15);animation:pulse 1.4s ease-in-out infinite}
    @keyframes pulse{0%,100%{opacity:1}50%{opacity:.5}}
    .card{position:relative;background:#fff;border:1px solid var(--line);border-radius:18px;padding:0;box-shadow:var(--shadow-sm);transition:transform .18s ease,box-shadow .18s ease;overflow:hidden;margin-top:16px}
    .card:hover{transform:translateY(-2px);box-shadow:var(--shadow)}
    .card h2{margin:0;padding:12px 16px;border-bottom:1px solid var(--line);font-family:var(--font-display);font-weight:700;font-size:16px;display:flex;align-items:center;gap:10px;color:var(--txt)}
    .card h2::before{content:"";width:3px;height:14px;background:var(--sakura);border-radius:1px}
    .card-body{padding:20px 16px}
    .row{display:flex;flex-wrap:wrap;gap:14px;align-items:flex-end}
    label{display:flex;flex-direction:column;gap:6px;font-family:var(--font-body);font-size:11.5px;color:var(--txt-2)}
    input,select{background:#fff;border:1px solid var(--line-strong);color:var(--txt);border-radius:12px;padding:10px 14px;min-width:150px;font-size:13px;font-family:var(--font-mono);appearance:none;outline:none}
    input:focus,select:focus{border-color:var(--sakura);box-shadow:0 0 0 5px rgba(255,143,177,.18)}
    select{background-image:linear-gradient(45deg,transparent 50%,var(--violet) 50%),linear-gradient(135deg,var(--violet) 50%,transparent 50%);background-position:calc(100% - 16px) 50%,calc(100% - 11px) 50%;background-size:5px 5px;background-repeat:no-repeat;padding-right:30px}
    input[type=number]{font-weight:500}
    input[type=checkbox]{width:16px;height:16px;min-width:0;accent-color:var(--sakura)}
    input[type=file]{min-width:200px}
    .mail-box{display:none;margin-top:14px;border:1px solid var(--line);padding:14px;background:#fff;border-radius:16px}
    .muted{color:var(--muted);font-size:12px}
    .hint-box{font-family:var(--font-body);font-size:12px;color:var(--txt-2);border-left:2px solid var(--ink);background:transparent;padding:6px 14px;margin:12px 0;line-height:1.7}
    code{background:var(--paper-2);padding:1px 5px;border-radius:2px;font-family:var(--font-mono);font-size:11px;color:var(--txt)}
    #logbox{height:340px;overflow:auto;background:#1a1a18;color:#d8d3c4;border:1px solid var(--ink);border-top:0;border-radius:14px;padding:16px 18px;font-family:var(--font-mono);font-size:12px;line-height:1.7;white-space:pre-wrap}
    table{width:100%;border-collapse:collapse}
    th,td{padding:11px 14px;border-bottom:1px solid var(--line);text-align:left;font-size:12.5px;vertical-align:middle}
    th{font-family:var(--font-body);font-size:11px;font-weight:700;color:var(--muted);background:linear-gradient(180deg,#fff7fb,#fdf2f8);border-bottom:1px solid var(--line-strong);text-transform:uppercase;letter-spacing:.08em}
    tbody tr:hover{background:linear-gradient(90deg,#fff7fb,#fdf4ff)}
    .mono{font-family:var(--font-mono);word-break:break-all}
    .tag{display:inline-flex;align-items:center;gap:6px;padding:4px 10px;border-radius:999px;background:#fdf2f8;border:1px solid var(--line);color:var(--txt-2);font-size:12px}
    .toast{position:fixed;right:24px;bottom:24px;background:#fff;color:var(--txt);border:1px solid var(--line);padding:12px 18px;border-radius:14px;font-family:var(--font-body);font-size:12px;display:none;z-index:50;box-shadow:var(--shadow-lg)}
    .panel{background:#fff;border:1px solid var(--line);border-radius:16px;padding:22px;box-shadow:var(--shadow-sm)}
    .panel h3{margin:0 0 14px;font-size:14.5px;font-weight:700;color:var(--txt);display:flex;align-items:center;gap:10px}
    .muted-small{font-size:11.5px;color:var(--muted);font-weight:600;margin-left:auto}
    .dash-grid{display:grid;grid-template-columns:1fr 1fr;gap:18px}
    .chart-panel{display:flex;flex-direction:column}
    .donut-wrap{display:grid;grid-template-columns:auto 1fr;gap:24px;align-items:center}
    .donut{width:180px;height:180px;border-radius:50%;position:relative;background:conic-gradient(#eee 0% 100%);box-shadow:inset 0 0 0 1px var(--line), 0 8px 20px rgba(244,114,182,.15)}
    .donut::after{content:"";position:absolute;inset:22px;background:#fff;border-radius:50%;box-shadow:inset 0 0 0 1px var(--line);z-index:1}
    .donut-hole{position:absolute;inset:0;display:flex;flex-direction:column;align-items:center;justify-content:center;text-align:center;z-index:2;gap:2px;pointer-events:none}
    .donut-num{font-size:30px;font-weight:800;color:var(--txt);font-family:"M PLUS Rounded 1c","Noto Sans SC",sans-serif;line-height:1}
    .donut-sub{font-size:11.5px;color:var(--muted);font-weight:700;margin-top:3px;letter-spacing:.1em}
    .legend{display:flex;flex-direction:column;gap:10px}
    .legend-grid{display:grid;grid-template-columns:1fr 1fr;gap:8px 16px}
    .lg-item{display:flex;align-items:center;gap:8px;font-size:12.5px}
    .lg-item .dot{width:10px;height:10px;border-radius:50%}
    .lg-name{color:var(--txt-2);font-weight:600;min-width:60px}
    .lg-val{margin-left:auto;color:var(--txt);font-weight:700}
    .lg-val small{color:var(--muted);font-weight:600;margin-left:4px}
    .gauge-wrap{display:flex;flex-direction:column;align-items:center;gap:14px}
    .gauge{width:100%;max-width:280px;height:auto}
    .gauge-bg{fill:none;stroke:#fde2ee;stroke-width:18;stroke-linecap:round}
    .gauge-fg{fill:none;stroke:url(#gaugeGrad);stroke-width:18;stroke-linecap:round;transition:d .6s}
    .gauge-pct{font-size:22px;font-weight:800;fill:var(--txt);font-family:"M PLUS Rounded 1c","Noto Sans SC",sans-serif}
    .gauge-sub{font-size:10.5px;fill:var(--muted);font-weight:700;letter-spacing:.1em}
    .gauge-stats{display:flex;gap:24px;font-size:12.5px;color:var(--txt-2);font-weight:600}
    .gauge-stats b{color:var(--txt);font-weight:800;margin-left:4px}
    .vbars{display:flex;gap:14px;align-items:flex-end;height:220px;padding:10px 4px 4px;border-bottom:1px dashed var(--line-strong)}
    .vbar-col{flex:1;display:flex;flex-direction:column;align-items:center;gap:6px;height:100%}
    .vbar-stack{width:42px;min-height:6px;display:flex;flex-direction:column-reverse;border-radius:8px 8px 6px 6px;overflow:hidden;box-shadow:0 6px 14px rgba(244,114,182,.15)}
    .vbar-seg{transition:flex .6s}
    .vbar-seg.seg-success{background:linear-gradient(180deg,#34d399,#10b981)}
    .vbar-seg.seg-shipped{background:linear-gradient(180deg,#a78bfa,#8b5cf6)}
    .vbar-seg.seg-info{background:linear-gradient(180deg,#60a5fa,#3b82f6)}
    .vbar-seg.seg-bad{background:linear-gradient(180deg,#fb7185,#ef4444)}
    .vbar-num{font-size:12.5px;font-weight:800;color:var(--txt)}
    .vbar-name{font-size:11px;color:var(--muted);font-weight:700;text-transform:uppercase;letter-spacing:.05em}
    .vbars-legend{display:flex;gap:18px;padding-top:14px;font-size:12px;color:var(--txt-2);font-weight:600;flex-wrap:wrap}
    .heatmap{display:grid;grid-template-columns:repeat(30,1fr);gap:6px;padding:6px 0 4px}
    .heat-cell{aspect-ratio:1;border-radius:6px;background:#fdf2f8;transition:transform .15s}
    .heat-cell:hover{transform:scale(1.15);cursor:pointer}
    .heat-cell.lv0{background:#fdf2f8}.heat-cell.lv1{background:#fbcfe8}.heat-cell.lv2{background:#f9a8d4}.heat-cell.lv3{background:#f472b6}.heat-cell.lv4{background:linear-gradient(135deg,#ec4899,#a78bfa)}
    .heatmap-legend{display:flex;gap:5px;align-items:center;padding-top:10px;font-size:11.5px;color:var(--muted);font-weight:700;flex-wrap:wrap}
    .heatmap-legend .heat-cell{width:14px;aspect-ratio:1}
    .empty,.placeholder{padding:56px 24px;text-align:center;color:var(--muted);background:linear-gradient(180deg,#fff,#fff7fb);border:1px solid var(--line);border-radius:20px;box-shadow:var(--shadow-sm)}
    .placeholder{border:2px dashed var(--line-strong)}
    .placeholder .em{width:72px;height:72px;margin:0 auto 14px;border-radius:22px;background:linear-gradient(135deg,#ffe4ef,#ede2ff);display:grid;place-items:center;font-size:32px;box-shadow:inset 0 -3px 6px rgba(244,114,182,.10)}
    .placeholder h2{margin:0 0 6px;font-size:18px;color:var(--txt);font-weight:700}
    .placeholder p{margin:0;max-width:440px;margin-inline:auto;line-height:1.7;color:var(--txt-2)}
    .placeholder .tag{display:inline-block;margin-top:16px;padding:5px 12px;border-radius:999px;background:linear-gradient(135deg,#ffe4ef,#ede4ff);color:var(--violet-2);font-size:11.5px;font-weight:700}
    main>*{animation:fadeIn .28s ease both}
    .hero .greet h2{animation:none}
    @keyframes fadeIn{from{opacity:0;transform:translateY(-6px)}to{opacity:1;transform:none}}
    @media (max-width:1180px){.shell{grid-template-columns:1fr}.sidebar{position:relative;height:auto}.sidebar-metrics{grid-template-columns:repeat(4,minmax(0,1fr))}.wrap{padding:16px 20px 40px}}
    @media (max-width:900px){body{grid-template-columns:1fr}.sidebar{height:auto;position:relative}.hero{flex-direction:column;align-items:stretch}.hero-card{min-width:0}.grid{grid-template-columns:repeat(2,minmax(0,1fr))}.stat{min-height:110px}.sidebar-metrics{grid-template-columns:repeat(2,minmax(0,1fr))}.dash-grid{grid-template-columns:1fr}}
    /* Keep the login page isolated from dashboard theme rules above. */
    :root{--bg:#0b0e14;--card:#141a26;--fg:#eef2fb;--muted:#8b97b0;--line:#222b3d;--accent:#6ea8fe;--accent2:#4f8cff}
    body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;font-family:system-ui,-apple-system,"Segoe UI",Roboto,Arial,sans-serif;background:radial-gradient(1200px 600px at 20% -10%,#1a2540 0%,transparent 55%),radial-gradient(900px 500px at 80% 100%,#1a1f3a 0%,transparent 50%),var(--bg);color:var(--fg);-webkit-font-smoothing:antialiased}
    .card{width:min(420px,92vw);background:var(--card);border:1px solid var(--line);border-radius:18px;padding:32px;box-shadow:0 20px 60px rgba(0,0,0,.5);margin:0}
    .brand{display:flex;align-items:center;gap:12px;margin-bottom:6px;padding:0}
    .logo{width:40px;height:40px;border-radius:11px;background:#000;display:flex;align-items:center;justify-content:center;font-size:22px;font-weight:900;color:#fff;flex-shrink:0;box-shadow:0 6px 18px rgba(0,0,0,.35);letter-spacing:-1px}
    .logo::after{content:none}
    h1{margin:0;font-size:22px;font-weight:700;color:var(--fg)}
    p{margin:6px 0 22px;color:var(--muted);font-size:13.5px}
    input{width:100%;padding:12px 14px;border-radius:10px;border:1px solid var(--line);background:#0f131c;color:var(--fg);font-size:14px;font-family:inherit;transition:border-color .15s}
    input:focus{outline:0;border-color:var(--accent);box-shadow:0 0 0 3px rgba(110,168,254,.15)}
    button{margin-top:16px;width:100%;padding:12px;border:0;border-radius:10px;background:linear-gradient(135deg,var(--accent2),var(--accent));color:#fff;font-weight:600;font-size:14px;cursor:pointer;transition:box-shadow .15s}
    button:hover{box-shadow:0 6px 18px rgba(79,140,255,.45)}
    .err{color:#ff8f8f;margin-top:10px;font-size:13px}
  </style>
</head>
<body>
<form class="card" method="post">
  <div class="brand"><div class="logo">G</div><h1>Grok Register</h1></div>
  <p>账号面板 · 启动注册 · 外置 Clash 代理</p>
  <input type="password" name="password" placeholder="面板密码" autofocus required/>
  {% if error %}<div class="err">{{ error }}</div>{% endif %}
  <button type="submit">进入</button>
</form>
</body></html>
"""

INDEX_HTML = r"""
<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8"/>
  <meta name="viewport" content="width=device-width,initial-scale=1"/>
  <title>Grok 注册控制台</title>
  <link rel="preconnect" href="https://example.com">
  <link rel="preconnect" href="https://example.com" crossorigin>
  <link href="https://example.com" rel="stylesheet">
  <style>
    :root{
      --paper:#f7f4ed;--paper-2:#efebe0;--ink:#1a1a18;--ink-2:#2a2a26;
      --steel:#6b685f;--steel-2:#9a968a;--line:#d8d3c4;
      --rust:#c8351a;--amber:#d98324;--ok:#2f6b2f;
      --log-bg:#1a1a18;--log-fg:#d8d3c4;--log-dim:#9a968a;
      --font-display:"Bricolage Grotesque","Noto Sans SC",sans-serif;
      --font-body:"IBM Plex Sans","Noto Sans SC",sans-serif;
      --font-mono:"IBM Plex Mono","Noto Sans SC",monospace;
    }
    *{box-sizing:border-box}
    body{margin:0;font-family:var(--font-body);background:var(--paper);color:var(--ink);min-height:100vh;-webkit-font-smoothing:antialiased}
    .wrap{max-width:1240px;margin:0 auto;padding:0 20px 56px}

    header{display:flex;align-items:stretch;flex-wrap:wrap;border:1px solid var(--ink);background:var(--ink);color:var(--paper)}
    .brand{display:flex;align-items:center;gap:14px;padding:14px 18px;flex:1}
    .logo{width:38px;height:38px;border:1px solid var(--paper);display:grid;place-items:center;font-family:var(--font-display);font-weight:800;font-size:20px;background:var(--rust);color:var(--paper);letter-spacing:-1px;flex-shrink:0}
    h1{margin:0;font-family:var(--font-display);font-weight:800;font-size:24px;letter-spacing:-.5px;line-height:1}
    h1 .slash{color:var(--rust)}
    .sub{font-family:var(--font-mono);font-size:11px;color:#9a968a;margin-top:4px;letter-spacing:.5px}
    .actions{display:flex;flex-wrap:wrap;align-items:stretch}
    .actions .btn{border:0;border-right:1px solid var(--paper);background:transparent;color:var(--paper);padding:14px 18px;border-radius:0;text-decoration:none;font-family:var(--font-body);font-size:12.5px;font-weight:500;cursor:pointer;transition:background .12s;display:inline-flex;align-items:center;gap:6px}
    .actions .btn:last-child{border-right:0}
    .actions .btn:hover{background:var(--rust)}

    a.btn,button.btn{border:1px solid var(--ink);background:var(--paper);color:var(--ink);padding:10px 16px;border-radius:2px;text-decoration:none;font-size:12.5px;font-family:var(--font-body);font-weight:500;cursor:pointer;transition:all .12s;display:inline-flex;align-items:center;gap:6px}
    a.btn:hover,button.btn:hover{background:var(--ink);color:var(--paper)}
    a.btn:active,button.btn:active{transform:translateY(1px)}
    a.btn.primary,button.btn.primary{background:var(--rust);color:var(--paper);border-color:var(--ink)}
    a.btn.primary:hover,button.btn.primary:hover{background:var(--ink)}
    a.btn.ok,button.btn.ok{background:var(--ok);color:#fff;border-color:var(--ink)}
    a.btn.ok:hover,button.btn.ok:hover{background:var(--ink)}
    a.btn.sub2,button.btn.sub2{background:var(--amber);color:var(--ink);border-color:var(--ink)}
    a.btn.sub2:hover,button.btn.sub2:hover{background:var(--ink);color:var(--paper)}
    a.btn.danger,button.btn.danger{background:var(--ink);color:var(--paper);border-color:var(--ink)}
    a.btn.danger:hover,button.btn.danger:hover{background:var(--rust)}
    button.btn:disabled{opacity:.4;cursor:not-allowed}

    .grid{display:grid;grid-template-columns:repeat(6,1fr);border:1px solid var(--ink);border-top:0;background:var(--paper)}
    .stat{border-right:1px solid var(--ink);padding:16px;background:var(--paper)}
    .stat:last-child{border-right:0}
    .stat .k{font-family:var(--font-body);font-size:11px;color:var(--steel);letter-spacing:.3px}
    .stat .v{font-family:var(--font-display);font-weight:700;font-size:30px;line-height:1;margin-top:10px;letter-spacing:-1px;color:var(--ink)}
    .dot{display:inline-block;width:7px;height:7px;border-radius:50%;margin-right:6px;background:var(--steel-2);vertical-align:middle}
    .dot.run{background:var(--ok);box-shadow:0 0 0 2px rgba(47,107,47,.15);animation:pulse 1.4s ease-in-out infinite}
    @keyframes pulse{0%,100%{opacity:1}50%{opacity:.5}}

    .card{border:1px solid var(--ink);border-top:0;background:var(--paper);position:relative}
    .card h2{margin:0;padding:12px 16px;border-bottom:1px solid var(--line);font-family:var(--font-display);font-weight:600;font-size:16px;display:flex;align-items:center;gap:10px}
    .card h2::before{content:"";width:3px;height:14px;background:var(--rust);border-radius:1px}
    .card-body{padding:20px 16px}

    .row{display:flex;flex-wrap:wrap;gap:14px;align-items:flex-end}
    label{display:flex;flex-direction:column;gap:6px;font-family:var(--font-body);font-size:11.5px;color:var(--steel)}
    input,select{background:var(--paper);border:1px solid var(--line);color:var(--ink);border-radius:2px;padding:10px 12px;min-width:150px;font-size:13px;font-family:var(--font-mono);appearance:none;outline:none}
    input:focus,select:focus{border-color:var(--ink)}
    select{background-image:linear-gradient(45deg,transparent 50%,var(--ink) 50%),linear-gradient(135deg,var(--ink) 50%,transparent 50%);background-position:calc(100% - 16px) 50%,calc(100% - 11px) 50%;background-size:5px 5px;background-repeat:no-repeat;padding-right:30px}
    input[type=number]{font-weight:500}
    input[type=checkbox]{width:16px;height:16px;min-width:0;accent-color:var(--rust)}
    input[type=file]{min-width:200px}

    .mail-box{display:none;margin-top:14px;border:1px solid var(--line);padding:14px;background:var(--paper)}

    .muted{color:var(--steel);font-size:12px}
    .hint-box{font-family:var(--font-body);font-size:12px;color:var(--steel);border-left:2px solid var(--ink);background:transparent;padding:6px 14px;margin:12px 0;line-height:1.7}
    code{background:var(--paper-2);padding:1px 5px;border-radius:2px;font-family:var(--font-mono);font-size:11px;color:var(--ink)}

    #logbox{height:340px;overflow:auto;background:var(--log-bg);color:var(--log-fg);border:1px solid var(--ink);border-top:0;border-radius:0;padding:16px 18px;font-family:var(--font-mono);font-size:12px;line-height:1.7;white-space:pre-wrap}
    #logbox::-webkit-scrollbar{width:10px}
    #logbox::-webkit-scrollbar-track{background:var(--ink-2)}
    #logbox::-webkit-scrollbar-thumb{background:var(--steel-2)}

    table{width:100%;border-collapse:collapse}
    th,td{padding:11px 14px;border-bottom:1px solid var(--line);text-align:left;font-size:12.5px;vertical-align:middle}
    th{font-family:var(--font-body);font-size:11px;font-weight:500;color:var(--steel);background:var(--paper);border-bottom:1px solid var(--ink)}
    tbody tr:hover{background:var(--paper-2)}
    .mono{font-family:var(--font-mono);word-break:break-all}
    .tag{display:inline-flex;align-items:center;gap:6px;padding:4px 10px;border-radius:999px;background:var(--paper-2);border:1px solid var(--line);color:var(--steel);font-size:12px}

    .toast{position:fixed;right:24px;bottom:24px;background:var(--ink);color:var(--paper);border:1px solid var(--ink);padding:12px 18px;border-radius:0;font-family:var(--font-body);font-size:12px;display:none;z-index:50}

    @media(max-width:900px){
      .grid{grid-template-columns:repeat(3,1fr)}
      .stat:nth-child(3){border-right:0}
      .row{flex-direction:column;align-items:stretch}
      input,select{min-width:0}
      .actions{width:100%}
      .actions .btn{flex:1;justify-content:center}
    }
    /* Firefly dashboard layout */
    :root{
      --bg-1:#ffeaf2; --bg-2:#f3eaff; --bg-3:#e8f6ff;
      --panel:#ffffff;
      --line:#fde2ee; --line-strong:#f6cfe1;
      --txt:#4a3357; --txt-2:#7a6592; --muted:#b6a4c9;
      --sakura:#ff8fb1; --sakura-2:#ff6aa0;
      --violet:#a78bfa; --violet-2:#8b6df0;
      --mint:#5eead4; --ok:#34d399; --warn:#fbbf24; --bad:#fb7185;
      --side-1:#fff0f7; --side-2:#f0e8ff;
      --shadow-sm:0 1px 2px rgba(244,114,182,.08),0 1px 1px rgba(167,139,250,.06);
      --shadow:0 8px 24px rgba(244,114,182,.14),0 2px 6px rgba(167,139,250,.10);
      --shadow-lg:0 24px 50px rgba(244,114,182,.22);
      --radius:16px;
    }
    html{scroll-behavior:smooth}
    body{
      display:block;margin:0;min-height:100vh;color:var(--txt);
      font:14px/1.6 "Noto Sans SC","M PLUS Rounded 1c",-apple-system,Segoe UI,Roboto,sans-serif;
      background:
        radial-gradient(900px 600px at -10% 0%, var(--bg-1) 0%, transparent 55%),
        radial-gradient(800px 600px at 110% 20%, var(--bg-3) 0%, transparent 55%),
        radial-gradient(700px 700px at 50% 110%, var(--bg-2) 0%, transparent 55%),
        #fff7fb;
      -webkit-font-smoothing:antialiased;
    }
    body::before{
      content:"";position:fixed;inset:0;pointer-events:none;z-index:0;
      background-image:
        radial-gradient(2px 2px at 14% 22%, rgba(255,143,177,.55) 50%, transparent 51%),
        radial-gradient(2px 2px at 78% 14%, rgba(167,139,250,.55) 50%, transparent 51%),
        radial-gradient(1.6px 1.6px at 32% 78%, rgba(94,234,212,.65) 50%, transparent 51%),
        radial-gradient(2px 2px at 64% 62%, rgba(147,197,253,.55) 50%, transparent 51%);
    }
    body > *{position:relative;z-index:1}
    h1,h2,h3,.brand .name{font-family:"M PLUS Rounded 1c","Noto Sans SC",sans-serif;letter-spacing:.01em}
    .shell{display:grid;grid-template-columns:248px minmax(0,1fr);min-height:100vh}
    .sidebar{
      background:linear-gradient(180deg,var(--side-1),var(--side-2));
      border-right:1px solid var(--line);
      padding:20px 14px 22px;display:flex;flex-direction:column;gap:4px;
      position:sticky;top:0;align-self:start;height:100vh;overflow-y:auto;
    }
    .sidebar::-webkit-scrollbar{width:6px}
    .sidebar::-webkit-scrollbar-thumb{background:rgba(244,114,182,.35);border-radius:3px}
    .sidebar-brand{display:flex;align-items:center;justify-content:center;padding:6px 10px 18px;margin-bottom:10px}
    .side-nav{display:flex;flex-direction:column;gap:6px}
    .side-nav a{
      display:flex;align-items:center;gap:11px;padding:10px 14px;border-radius:12px;
      color:var(--txt-2);text-decoration:none;font-size:13.5px;font-weight:600;
      transition:all .18s ease;
    }
    .side-nav a::before{content:"";width:10px;height:10px;border-radius:3px;background:linear-gradient(135deg,var(--sakura),var(--violet));box-shadow:0 0 0 4px rgba(167,139,250,.08)}
    .side-nav a:hover{background:rgba(255,255,255,.7);color:var(--sakura-2);transform:translateX(2px)}
    .side-nav a.active{background:linear-gradient(120deg,var(--sakura),var(--violet));color:#fff;box-shadow:0 10px 22px rgba(244,114,182,.35), inset 0 1px 0 rgba(255,255,255,.4)}
    .sidebar-footer{display:flex;flex-direction:column;gap:10px;padding-top:6px}
    .side-logout{display:flex;align-items:center;justify-content:center;padding:11px 14px;border-radius:14px;background:rgba(255,255,255,.7);border:1px solid var(--line);color:var(--txt-2);font-weight:700;font-size:13.5px;text-decoration:none;transition:all .18s ease}
    .side-logout:hover{background:linear-gradient(135deg,#fff0f5,#f5ecff);border-color:var(--sakura);color:var(--sakura-2);transform:translateY(-1px);box-shadow:0 6px 14px rgba(244,114,182,.18)}
    .main{min-width:0}
    .wrap{max-width:none;margin:0;padding:16px 28px 48px}
    header{
      position:sticky;top:0;z-index:5;display:flex;align-items:center;justify-content:space-between;gap:18px;
      padding:16px 0 12px;margin-bottom:18px;border:0;border-bottom:1px solid var(--line);
      background:rgba(255,255,255,.72);color:var(--txt);backdrop-filter:saturate(180%) blur(10px);
    }
    .brand{display:flex;align-items:center;gap:14px;padding:0;flex:1}
    .logo{width:42px;height:42px;border:0;border-radius:14px;background:linear-gradient(135deg,#ff9ec7,#a78bfa);display:grid;place-items:center;font-size:22px;font-weight:900;color:#fff;flex-shrink:0;box-shadow:0 8px 22px rgba(244,114,182,.45), inset 0 1px 0 rgba(255,255,255,.5);position:relative}
    .logo::after{content:"✦";position:absolute;top:-4px;right:-6px;color:#fbbf24;font-size:14px}
    h1{margin:0;font-size:20px;font-weight:800;color:var(--txt)}
    h1 .slash{color:var(--sakura)}
    .sub{font-size:11.5px;color:var(--muted);margin-top:4px;letter-spacing:.5px}
    .actions{display:flex;flex-wrap:wrap;align-items:stretch;gap:8px}
    .actions label{min-width:118px}
    .actions .btn{border:1px solid var(--line);border-radius:12px;background:#fff;color:var(--txt);box-shadow:var(--shadow-sm);padding:11px 14px}
    .actions .btn:hover{background:#fff;transform:translateY(-1px);box-shadow:var(--shadow)}
    a.btn,button.btn{border:1px solid var(--line);background:#fff;color:var(--txt);padding:10px 16px;border-radius:12px;text-decoration:none;font-size:12.5px;font-family:var(--font-body);font-weight:600;cursor:pointer;transition:all .12s;display:inline-flex;align-items:center;gap:6px;box-shadow:var(--shadow-sm)}
    a.btn:hover,button.btn:hover{background:#fff;transform:translateY(-1px);box-shadow:var(--shadow)}
    a.btn.primary,button.btn.primary{background:linear-gradient(135deg,var(--sakura),var(--violet));color:#fff;border-color:transparent}
    a.btn.primary:hover,button.btn.primary:hover{background:linear-gradient(135deg,var(--sakura-2),var(--violet-2))}
    a.btn.ok,button.btn.ok{background:linear-gradient(135deg,var(--mint),#34d399);color:#fff;border-color:transparent}
    a.btn.sub2,button.btn.sub2{background:linear-gradient(135deg,#f59e0b,#f97316);color:#fff;border-color:transparent}
    a.btn.danger,button.btn.danger{background:#fff;color:var(--bad);border-color:var(--line-strong)}
    a.btn.danger:hover,button.btn.danger:hover{background:rgba(251,113,133,.08);color:var(--bad)}
    button.btn:disabled{opacity:.4;cursor:not-allowed}
    .hero{position:relative;overflow:hidden;background:linear-gradient(120deg,#fff,#fff5fa 50%,#f3eaff);border:1px solid var(--line);border-radius:20px;padding:24px 28px;box-shadow:var(--shadow-sm);display:flex;align-items:center;justify-content:space-between;gap:20px;margin:18px 0 16px}
    .hero h2{margin:0 0 4px;font-size:22px;font-weight:800;color:var(--txt)}
    .hero p{margin:0;color:var(--txt-2);font-size:13.5px}
    .hero::after{content:"✦ ✿ ✦";position:absolute;top:18px;right:22px;color:var(--sakura);opacity:.4;letter-spacing:6px;font-size:18px}
    .hero-kicker{display:none}
    .hero-card{min-width:280px;padding:16px 18px;border:1px solid var(--line);border-radius:22px;background:#fff;box-shadow:var(--shadow-sm)}
    .hero-card-title{font-size:12px;letter-spacing:.16em;text-transform:uppercase;color:var(--muted)}
    .hero-card-row{display:flex;align-items:center;gap:10px;margin-top:14px;font-size:18px;font-weight:800;color:var(--txt)}
    .hero-card-grid{display:grid;grid-template-columns:1fr 1fr;gap:12px;margin-top:18px;font-size:12px;color:var(--txt-2)}
    .hero-card-grid b{display:block;margin-top:6px;color:var(--txt);font-size:14px}
    .hero-meta{display:flex;flex-wrap:wrap;gap:10px;margin-top:18px}
    .hero-chip{padding:8px 12px;border:1px solid var(--line);border-radius:999px;background:#fff;color:var(--txt);font-size:12px;box-shadow:var(--shadow-sm)}
    .grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:16px;margin:0 0 16px;border:0;background:transparent}
    .stat{position:relative;background:#fff;border:1px solid var(--line);border-radius:18px;padding:20px 22px;box-shadow:var(--shadow-sm);transition:transform .18s ease,box-shadow .18s ease;overflow:hidden}
    .stat:hover{transform:translateY(-3px);box-shadow:var(--shadow)}
    .stat::before{content:"";position:absolute;right:-20px;top:-20px;width:80px;height:80px;background:radial-gradient(circle,currentColor 30%,transparent 70%);opacity:.10}
    .stat .k{font-size:11px;color:var(--muted);letter-spacing:.3px;text-transform:uppercase}
    .stat .v{font-family:"M PLUS Rounded 1c","Noto Sans SC",sans-serif;font-weight:800;font-size:34px;line-height:1;margin-top:10px;letter-spacing:-.02em;color:var(--txt)}
    .dot{display:inline-block;width:7px;height:7px;border-radius:50%;margin-right:6px;background:var(--muted);vertical-align:middle}
    .dot.run{background:var(--ok);box-shadow:0 0 0 2px rgba(52,211,153,.15);animation:pulse 1.4s ease-in-out infinite}
    @keyframes pulse{0%,100%{opacity:1}50%{opacity:.5}}
    .card{position:relative;background:#fff;border:1px solid var(--line);border-radius:18px;padding:0;box-shadow:var(--shadow-sm);transition:transform .18s ease,box-shadow .18s ease;overflow:hidden;margin-top:16px}
    .card:hover{transform:translateY(-2px);box-shadow:var(--shadow)}
    .card h2{margin:0;padding:12px 16px;border-bottom:1px solid var(--line);font-family:var(--font-display);font-weight:700;font-size:16px;display:flex;align-items:center;gap:10px;color:var(--txt)}
    .card h2::before{content:"";width:3px;height:14px;background:var(--sakura);border-radius:1px}
    .card-body{padding:20px 16px}
    .system-stack,.engine-stack{display:grid;grid-template-columns:1fr;gap:16px}
    .engine-stack{margin-top:16px}
    .engine-stack .card{margin-top:0}
    #system{grid-column:1/-1}
    .row{display:flex;flex-wrap:wrap;gap:14px;align-items:flex-end}
    label{display:flex;flex-direction:column;gap:6px;font-size:11.5px;color:var(--txt-2)}
    input,select{background:#fff;border:1px solid var(--line-strong);color:var(--txt);border-radius:12px;padding:10px 14px;min-width:150px;font-size:13px;font-family:var(--font-mono);appearance:none;outline:none}
    input:focus,select:focus{border-color:var(--sakura);box-shadow:0 0 0 5px rgba(255,143,177,.18)}
    select{background-image:linear-gradient(45deg,transparent 50%,var(--violet) 50%),linear-gradient(135deg,var(--violet) 50%,transparent 50%);background-position:calc(100% - 16px) 50%,calc(100% - 11px) 50%;background-size:5px 5px;background-repeat:no-repeat;padding-right:30px}
    input[type=checkbox]{width:16px;height:16px;min-width:0;accent-color:var(--sakura)}
    .mail-box{display:none;margin-top:14px;border:1px solid var(--line);padding:14px;background:#fff;border-radius:16px}
    .muted{color:var(--muted);font-size:12px}
    .hint-box{font-size:12px;color:var(--txt-2);border-left:2px solid var(--sakura);background:#fff7fb;padding:8px 14px;margin:12px 0;line-height:1.7;border-radius:0 12px 12px 0}
    code{background:#fdf2f8;padding:1px 5px;border-radius:6px;font-family:var(--font-mono);font-size:11px;color:var(--txt)}
    #logbox{height:340px;overflow:auto;background:#1a1a18;color:#d8d3c4;border:1px solid #1a1a18;border-top:0;border-radius:0 0 14px 14px;padding:16px 18px;font-family:var(--font-mono);font-size:12px;line-height:1.7;white-space:pre-wrap}
    table{width:100%;border-collapse:collapse}
    th,td{padding:11px 14px;border-bottom:1px solid var(--line);text-align:left;font-size:12.5px;vertical-align:middle}
    th{font-size:11px;font-weight:700;color:var(--muted);background:linear-gradient(180deg,#fff7fb,#fdf2f8);border-bottom:1px solid var(--line-strong);text-transform:uppercase;letter-spacing:.08em}
    tbody tr:hover{background:linear-gradient(90deg,#fff7fb,#fdf4ff)}
    .mono{font-family:var(--font-mono);word-break:break-all}
    .tag{display:inline-flex;align-items:center;gap:6px;padding:4px 10px;border-radius:999px;background:#fdf2f8;border:1px solid var(--line);color:var(--txt-2);font-size:12px}
    .accounts-head{padding:12px 16px;display:flex;flex-wrap:wrap;gap:12px;align-items:center;border-bottom:1px solid var(--line)}
    .accounts-head h2{margin:0;border:0;padding:0}
    .accounts-actions,.accounts-pager{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
    .accounts-actions{margin-left:auto}
    .accounts-pager{width:100%;justify-content:space-between;padding-top:4px}
    .accounts-pager .pager-left,.accounts-pager .pager-right{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
    .accounts-pager label{flex-direction:row;align-items:center;gap:8px}
    .accounts-pager select{min-width:86px}
    .pager-link.disabled{opacity:.42;pointer-events:none}
    .account-toolbar{width:100%;display:grid;grid-template-columns:minmax(260px,1fr) 150px 150px auto;gap:10px;align-items:center}
    .account-toolbar input,.account-toolbar select{min-width:0;width:100%}
    .status-badge{display:inline-flex;align-items:center;gap:6px;border-radius:999px;padding:5px 10px;font-weight:800;font-size:12px}
    .status-badge::before{content:"";width:7px;height:7px;border-radius:50%;background:currentColor}
    .status-success{background:rgba(52,211,153,.16);color:#059669}
    .status-fail{background:rgba(251,113,133,.16);color:#e11d48}
    .status-pending{background:rgba(251,191,36,.16);color:#b45309}
    .outbound-pill{display:inline-flex;align-items:center;gap:6px;border-radius:999px;padding:5px 10px;background:rgba(167,139,250,.14);color:var(--violet-2);font-weight:800;font-size:12px}
    .outbound-pill.exported{background:rgba(59,130,246,.14);color:#2563eb}
    .outbound-pill.not-exported{background:rgba(245,158,11,.18);color:#b45309}
    .state-pill{display:inline-flex;align-items:center;gap:6px;border-radius:999px;padding:5px 10px;border:1px solid transparent;font-weight:800;font-size:12px}
    .state-pill.converted,.state-pill.pushed{background:rgba(59,130,246,.12);border-color:rgba(59,130,246,.22);color:#2563eb}
    .state-pill.pending,.state-pill.not-pushed{background:rgba(245,158,11,.16);border-color:rgba(245,158,11,.24);color:#b45309}
    .table-actions{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
    .log-modal{position:fixed;inset:0;z-index:80;display:none;align-items:center;justify-content:center;background:rgba(10,7,13,.62);padding:24px}
    .log-modal.open{display:flex}
    .log-panel{width:min(920px,92vw);max-height:min(82vh,760px);border:1px solid var(--line-strong);border-radius:20px;background:#fff;box-shadow:var(--shadow-lg);overflow:hidden;display:flex;flex-direction:column}
    .log-panel-head{display:flex;align-items:center;gap:12px;padding:14px 16px;border-bottom:1px solid var(--line)}
    .log-panel-head h3{margin:0;font-size:16px}
    .log-panel-head button{margin-left:auto}
    .log-pre{margin:0;max-height:62vh;overflow:auto;padding:16px;background:#14101a;color:#f4ecff;font-family:var(--font-mono);font-size:12px;line-height:1.7;white-space:pre-wrap}
    .mail-message-list{display:grid;gap:10px;padding:14px 16px;overflow:auto;background:var(--surface)}
    .mail-message-card{border:1px solid var(--line);border-radius:14px;padding:12px 14px;background:var(--card);box-shadow:0 6px 18px rgba(64,36,92,.06)}
    .mail-message-meta{display:flex;flex-wrap:wrap;gap:8px;align-items:center;color:var(--txt-2);font-size:12px}
    .mail-message-subject{margin-top:7px;font-weight:800;color:var(--txt);font-size:15px}
    .mail-message-text{display:none;margin-top:8px;color:var(--txt-2);font-size:13px;line-height:1.65;white-space:pre-wrap;word-break:break-word}
    .mail-message-card.expanded .mail-message-text{display:block}
    .mail-code{display:inline-flex;align-items:center;padding:4px 9px;border-radius:999px;background:rgba(239,68,68,.12);color:#dc2626;font-weight:900;letter-spacing:.04em}
    .mail-detail-btn{margin-top:10px}
    .mail-empty{padding:28px 16px;text-align:center;color:var(--txt-2)}
    .mailbox-stack{display:grid;gap:16px}
    .mailbox-summary{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px}
    .mailbox-summary .tag{justify-content:center;padding:10px 12px;font-weight:800}
    .toast{position:fixed;right:24px;bottom:24px;background:#fff;color:var(--txt);border:1px solid var(--line);padding:12px 18px;border-radius:14px;font-size:12px;display:none;z-index:50;box-shadow:var(--shadow-lg)}
    main>*{animation:fadeIn .28s ease both}
    @keyframes fadeIn{from{opacity:0;transform:translateY(-6px)}to{opacity:1;transform:none}}
    @media (max-width:1180px){
      .shell{grid-template-columns:1fr}
      .sidebar{position:relative;height:auto}
      .wrap{padding:16px 20px 40px;grid-template-columns:1fr}
      .wrap > header,.wrap > .hero,.wrap > .grid,#system,#engine-stack,#accounts,#mailbox{grid-column:1}
      .grid{grid-template-columns:repeat(2,minmax(0,1fr))}
      .account-toolbar{grid-template-columns:1fr 1fr}
    }
    @media (max-width:900px){
      .hero{flex-direction:column;align-items:stretch}
      .hero-card{min-width:0}
      .grid{grid-template-columns:repeat(2,minmax(0,1fr))}
      .stat{min-height:110px}
      .actions{width:100%}
      .actions .btn{flex:1;justify-content:center}
    }
    @media (max-width:640px){
      .wrap{padding:12px}
      .grid{grid-template-columns:1fr}
      .account-toolbar{grid-template-columns:1fr}
      .mailbox-summary{grid-template-columns:1fr}
      header{position:relative;align-items:stretch;flex-direction:column}
      .actions label,.actions input,.actions select{width:100%;min-width:0}
    }
    body[data-theme="dark"]{
      --bg-1:#18121f; --bg-2:#0f0c13; --bg-3:#1f1728;
      --panel:#17121d;
      --line:#30263b; --line-strong:#4a3a5b;
      --txt:#f4ecff; --txt-2:#ccb9de; --muted:#9f8cb4;
      --sakura:#ff91bc; --sakura-2:#ff6aa0;
      --violet:#af93ff; --violet-2:#8c6df3;
      --mint:#69edd8; --ok:#4ade80; --warn:#fbbf24; --bad:#fb7185;
      --side-1:#16111d; --side-2:#1d1524;
      --shadow-sm:0 1px 2px rgba(0,0,0,.35),0 1px 1px rgba(0,0,0,.22);
      --shadow:0 10px 26px rgba(0,0,0,.34),0 2px 8px rgba(0,0,0,.24);
      --shadow-lg:0 24px 50px rgba(0,0,0,.46);
      color:var(--txt);
      background:
        radial-gradient(900px 600px at -10% 0%, rgba(175,147,255,.10) 0%, transparent 55%),
        radial-gradient(800px 600px at 110% 20%, rgba(255,145,188,.10) 0%, transparent 55%),
        radial-gradient(700px 700px at 50% 110%, rgba(104,240,211,.05) 0%, transparent 55%),
        #0d0a11;
    }
    body[data-theme="dark"]::before{
      background-image:
        radial-gradient(2px 2px at 14% 22%, rgba(255,145,188,.38) 50%, transparent 51%),
        radial-gradient(2px 2px at 78% 14%, rgba(175,147,255,.32) 50%, transparent 51%),
        radial-gradient(1.6px 1.6px at 32% 78%, rgba(105,237,216,.28) 50%, transparent 51%),
        radial-gradient(2px 2px at 64% 62%, rgba(147,197,253,.22) 50%, transparent 51%);
    }
    body[data-theme="dark"] .sidebar,
    body[data-theme="dark"] header,
    body[data-theme="dark"] .hero,
    body[data-theme="dark"] .stat,
    body[data-theme="dark"] .card,
    body[data-theme="dark"] .sidebar-stat,
    body[data-theme="dark"] .sidebar-note,
    body[data-theme="dark"] .mail-box,
    body[data-theme="dark"] .panel,
    body[data-theme="dark"] .placeholder,
    body[data-theme="dark"] .empty{
      background:rgba(18,14,24,.86);
      border-color:var(--line);
      color:var(--txt);
    }
    body[data-theme="dark"] .sidebar{background:linear-gradient(180deg,var(--side-1),var(--side-2))}
    body[data-theme="dark"] .hero{background:linear-gradient(120deg,#17111e,#1b1524 55%,#14111b)}
    body[data-theme="dark"] .hero-card{background:rgba(24,18,31,.96);border-color:var(--line)}
    body[data-theme="dark"] .hero-chip,
    body[data-theme="dark"] .tag,
    body[data-theme="dark"] code{background:#241b30;color:var(--txt)}
    body[data-theme="dark"] input,
    body[data-theme="dark"] select{
      background:#14101a;color:var(--txt);border-color:var(--line-strong);
    }
    body[data-theme="dark"] a.btn,
    body[data-theme="dark"] button.btn{
      background:#191421;color:var(--txt);border-color:var(--line-strong);
    }
    body[data-theme="dark"] a.btn.primary,
    body[data-theme="dark"] button.btn.primary{background:linear-gradient(135deg,var(--sakura),var(--violet));color:#fff;border-color:transparent}
    body[data-theme="dark"] a.btn.ok,
    body[data-theme="dark"] button.btn.ok{background:linear-gradient(135deg,var(--mint),#34d399);color:#07110d;border-color:transparent}
    body[data-theme="dark"] a.btn.sub2,
    body[data-theme="dark"] button.btn.sub2{background:linear-gradient(135deg,#f59e0b,#f97316);color:#150b02;border-color:transparent}
    body[data-theme="dark"] .actions .btn:hover,
    body[data-theme="dark"] a.btn:hover,
    body[data-theme="dark"] button.btn:hover{background:#21192b}
    body[data-theme="dark"] th{background:#1a1421;color:var(--muted);border-bottom-color:var(--line-strong)}
    body[data-theme="dark"] tbody tr:hover{background:#1c1525}
    body[data-theme="dark"] #logbox{background:#0f0d13;color:#dfd7ea;border-color:#241d2f}
    body[data-theme="dark"] .muted,
    body[data-theme="dark"] .sub,
    body[data-theme="dark"] .hero p,
    body[data-theme="dark"] .sidebar-sub,
    body[data-theme="dark"] .sidebar-note,
    body[data-theme="dark"] .card .muted,
    body[data-theme="dark"] .hint-box,
    body[data-theme="dark"] th,
    body[data-theme="dark"] .stat .k,
    body[data-theme="dark"] .sidebar-stat span{color:var(--muted)}

    /* Sky Blue visual theme: replace the previous pink/violet accent across the panel. */
    :root{
      --bg-1:#eaf6ff; --bg-2:#eef7ff; --bg-3:#dff3ff;
      --line:#d7ebf8; --line-strong:#b9ddf2;
      --txt:#243b53; --txt-2:#526b84; --muted:#7891a8;
      --sakura:#38bdf8; --sakura-2:#0ea5e9;
      --violet:#60a5fa; --violet-2:#2563eb;
      --side-1:#f1f9ff; --side-2:#e5f2ff;
      --shadow-sm:0 1px 2px rgba(14,165,233,.08),0 1px 1px rgba(37,99,235,.06);
      --shadow:0 8px 24px rgba(14,165,233,.14),0 2px 6px rgba(37,99,235,.10);
      --shadow-lg:0 24px 50px rgba(14,165,233,.20);
    }
    body{
      color:var(--txt);
      background:
        radial-gradient(900px 600px at -10% 0%,var(--bg-1) 0%,transparent 55%),
        radial-gradient(800px 600px at 110% 20%,var(--bg-3) 0%,transparent 55%),
        radial-gradient(700px 700px at 50% 110%,var(--bg-2) 0%,transparent 55%),
        #f7fcff;
    }
    body::before{
      background-image:
        radial-gradient(2px 2px at 14% 22%,rgba(56,189,248,.42) 50%,transparent 51%),
        radial-gradient(2px 2px at 78% 14%,rgba(96,165,250,.42) 50%,transparent 51%),
        radial-gradient(1.6px 1.6px at 32% 78%,rgba(94,234,212,.55) 50%,transparent 51%),
        radial-gradient(2px 2px at 64% 62%,rgba(14,165,233,.34) 50%,transparent 51%);
    }
    .sidebar{background:linear-gradient(180deg,var(--side-1),var(--side-2));border-color:var(--line)}
    .sidebar::-webkit-scrollbar-thumb{background:rgba(14,165,233,.34)}
    .side-nav a::before{background:linear-gradient(135deg,var(--sakura),var(--violet));box-shadow:0 0 0 4px rgba(96,165,250,.10)}
    .side-nav a:hover{color:var(--sakura-2)}
    .side-nav a.active{background:linear-gradient(120deg,var(--sakura),var(--violet));box-shadow:0 10px 22px rgba(14,165,233,.28),inset 0 1px 0 rgba(255,255,255,.5)}
    .side-logout:hover{background:linear-gradient(135deg,#e8f7ff,#eaf2ff);border-color:var(--sakura);color:var(--sakura-2);box-shadow:0 6px 14px rgba(14,165,233,.16)}
    .logo{background:linear-gradient(135deg,#38bdf8,#2563eb);box-shadow:0 8px 22px rgba(14,165,233,.36),inset 0 1px 0 rgba(255,255,255,.5)}
    .hero{background:linear-gradient(120deg,#fff,#f0f9ff 50%,#eaf2ff)}
    .input:focus,input:focus,select:focus{border-color:var(--sakura);box-shadow:0 0 0 5px rgba(56,189,248,.18)}
    input[type=checkbox]{accent-color:var(--sakura)}
    th{background:linear-gradient(180deg,#f5fbff,#edf7ff)}
    tbody tr:hover{background:linear-gradient(90deg,#f5fbff,#eef7ff)}
    .tag,code{background:#eef8ff}
    .hint-box{border-left-color:var(--sakura);background:#f2faff}
    .donut{box-shadow:inset 0 0 0 1px var(--line),0 8px 20px rgba(14,165,233,.14)}
    .gauge-bg{stroke:#d7ebf8}
    .vbar-stack{box-shadow:0 6px 14px rgba(14,165,233,.14)}
    .heat-cell{background:#eef8ff}
    .heat-cell.lv0{background:#eef8ff}
    .heat-cell.lv1{background:#bae6fd}
    .heat-cell.lv2{background:#7dd3fc}
    .heat-cell.lv3{background:#38bdf8}
    .heat-cell.lv4{background:linear-gradient(135deg,#0ea5e9,#2563eb)}
    .empty,.placeholder{background:linear-gradient(180deg,#fff,#f2faff)}
    .placeholder .em{background:linear-gradient(135deg,#dff5ff,#e5efff);box-shadow:inset 0 -3px 6px rgba(14,165,233,.10)}
    .placeholder .tag{background:linear-gradient(135deg,#dff5ff,#e8efff);color:var(--violet-2)}
    .outbound-pill{background:rgba(96,165,250,.14);color:var(--violet-2)}
    body[data-theme="dark"]{
      --bg-1:#102b3b; --bg-2:#0e1d2e; --bg-3:#123447;
      --line:#1e4055; --line-strong:#2c6380;
      --txt:#e8f6ff; --txt-2:#b5d5e8; --muted:#85a9be;
      --sakura:#38bdf8; --sakura-2:#7dd3fc;
      --violet:#60a5fa; --violet-2:#93c5fd;
      --side-1:#101c29; --side-2:#0d2434;
      background:
        radial-gradient(900px 600px at -10% 0%,rgba(56,189,248,.13) 0%,transparent 55%),
        radial-gradient(800px 600px at 110% 20%,rgba(37,99,235,.12) 0%,transparent 55%),
        radial-gradient(700px 700px at 50% 110%,rgba(104,240,211,.05) 0%,transparent 55%),
        #08131d;
    }
    body[data-theme="dark"]::before{
      background-image:
        radial-gradient(2px 2px at 14% 22%,rgba(56,189,248,.32) 50%,transparent 51%),
        radial-gradient(2px 2px at 78% 14%,rgba(96,165,250,.28) 50%,transparent 51%),
        radial-gradient(1.6px 1.6px at 32% 78%,rgba(105,237,216,.24) 50%,transparent 51%),
        radial-gradient(2px 2px at 64% 62%,rgba(147,197,253,.20) 50%,transparent 51%);
    }
    body[data-theme="dark"] .hero{background:linear-gradient(120deg,#102431,#102b3b 55%,#0e2030)}
    body[data-theme="dark"] .hero-card{background:rgba(12,29,42,.96)}
    body[data-theme="dark"] .hero-chip,
    body[data-theme="dark"] .tag,
    body[data-theme="dark"] code{background:#123044;color:var(--txt)}
    body[data-theme="dark"] input,
    body[data-theme="dark"] select{background:#0d202d;color:var(--txt);border-color:var(--line-strong)}
    body[data-theme="dark"] a.btn.primary,
    body[data-theme="dark"] button.btn.primary{background:linear-gradient(135deg,#0ea5e9,#2563eb)}
    body[data-theme="dark"] th{background:#102a3a}
    body[data-theme="dark"] tbody tr:hover{background:#123044}
  </style>
</head>
<body>
<div class="shell">
  <aside class="sidebar">
    <div class="sidebar-brand">
      <div class="logo">G</div>
    </div>
    <nav class="side-nav">
      <a class="active" href="#overview">概览</a>
      <a href="#accounts">账号管理</a>
      <a href="#mailbox">邮箱管理</a>
      <a href="#system">系统设置</a>
    </nav>
    <div class="sidebar-footer">
      <a class="side-logout" href="/logout">退出登录</a>
    </div>
  </aside>
  <main class="main">
<div class="wrap">

  <header>
    <div class="brand">
      <div class="logo">G</div>
      <div>
        <h1>GROK<span class="slash">//</span>注册控制台</h1>
      </div>
    </div>
    <div class="actions">
      <label style="min-width:118px;font-size:12px">
        <input type="number" id="sso_export_count" min="{{ 1 if exportable_count > 0 else 0 }}" max="{{ [exportable_count, 500] | min if exportable_count > 0 else 0 }}" value="{{ [exportable_count, 500] | min if exportable_count > 0 else 0 }}" style="min-width:118px;width:118px" aria-label="导出条数" oninput="this.dataset.userEdited='1';syncSsoExportCount()"/>
      </label>
      <label style="min-width:190px;font-size:12px">
        <select id="sso_export_format" style="min-width:190px;width:190px" aria-label="导出内容">
          <option value="full">完整包：email----password----sso</option>
          <option value="email_sso">邮箱 + SSO：email----sso</option>
          <option value="sso">纯 SSO：仅保留后半段</option>
        </select>
      </label>
      <button class="btn" type="button" id="theme_toggle" onclick="toggleTheme()" title="切换暗色 / 亮色">☾ 暗色</button>
      <button class="btn primary" type="button" onclick="downloadSsoExportPrompt()" title="选择数量和格式导出 SSO 账号包">⬇ 导出 SSO 包</button>
      <button class="btn primary" type="button" onclick="downloadProtocolSsoPrompt()" title="选择数量导出协议注册保留的原始纯 SSO 文本">⬇ 原始 SSO</button>
      <button class="btn primary" type="button" onclick="downloadConsolePrompt()" title="选择数量导出 Grok Console SSO JSON">⬇ Console 账号包</button>
      <a class="btn ok" href="/download/cpa.zip" title="CPA OAuth JSON（CLIProxyAPI 可用）">⬇ CPA 凭证</a>
      <a class="btn sub2" href="/download/sub2.zip" title="Sub2API 官方导入包">⬇ Sub2 导入包</a>
    </div>
  </header>

  <div class="grid" data-view="overview" data-layout="grid">
    <div class="stat"><div class="k">文件数</div><div class="v" id="st_files">{{ file_count }}</div></div>
    <div class="stat"><div class="k">SSO 账号</div><div class="v" id="st_accounts">{{ account_count }}</div></div>
    <div class="stat"><div class="k">可导出</div><div class="v" id="st_exportable">{{ exportable_count }}</div></div>
    <div class="stat"><div class="k">已转 CPA</div><div class="v" id="st_cpa_ok">{{ cpa_files }}</div></div>
    <div class="stat"><div class="k">Console 包</div><div class="v" id="st_console_ok">{{ console_files }}</div></div>
    <div class="stat"><div class="k">CPA 队列</div><div class="v" style="font-size:16px" id="st_cpa_q">0 / 0 / 0</div></div>
    <div class="stat"><div class="k">任务状态</div><div class="v" style="font-size:16px"><span class="dot" id="st_dot"></span><span id="st_status">idle</span></div></div>
    <div class="stat"><div class="k">注册 成功/失败</div><div class="v" style="font-size:16px"><span id="st_sf">0 / 0</span></div></div>
  </div>

  <section class="system-stack" id="system" data-view="system" data-layout="block">
  <div class="card" id="proxy">
    <h2>Clash 代理 / 订阅</h2>
    <div class="card-body">
      <div class="row">
        <label style="flex:3;min-width:220px">订阅链接
          <input type="text" id="clash_sub" placeholder="https://example.com / mihomo 订阅 URL）" style="min-width:0;width:100%"/>
        </label>
        <label>混合端口
          <input type="number" id="clash_mixed_port" min="1" max="65535" value="7897" style="min-width:100px"/>
        </label>
        <label style="min-width:auto;flex-direction:row;align-items:center;gap:8px;padding-bottom:10px">
          <input type="checkbox" id="clash_use_embedded" checked style="width:auto;min-width:0"/> 内置 mihomo
        </label>
      </div>
      <div class="row" style="margin-top:10px">
        <label style="flex:2;min-width:180px">Clash API
          <input type="text" id="clash_api" placeholder="http://127.0.0.1:9090" style="min-width:0;width:100%"/>
        </label>
        <label>API Secret
          <input type="password" id="clash_secret" placeholder="可空" style="min-width:120px"/>
        </label>
        <button class="btn primary" type="button" onclick="saveClashSettings()">保存设置</button>
        <button class="btn ok" type="button" id="btn_clash_update" onclick="updateClashSubscription()">更新订阅</button>
        <button class="btn" type="button" onclick="refreshClash()">刷新状态</button>
      </div>
      <div class="row" style="margin-top:10px">
        <label style="flex:2;min-width:220px">选择节点
          <select id="clash_node" style="min-width:0;width:100%">
            <option value="">— 先更新订阅或连接 Clash —</option>
          </select>
        </label>
        <button class="btn primary" type="button" onclick="selectClashNode()">切换节点</button>
        <button class="btn ok" type="button" id="btn_clash_delay" onclick="testClashDelay()">测延迟</button>
        <button class="btn" type="button" onclick="probeClashExit()">探测出口 IP</button>
      </div>
      <div class="muted" style="margin-top:10px;font-size:12px;line-height:1.55" id="clash_hint">
        填入机场订阅链接 → 保存 → 更新订阅 → 测延迟 → 选节点。无本机 Clash 时会自动下载并启动内置 mihomo。
        实测 <strong style="color:var(--ok)">日本</strong> 节点注册更稳。
      </div>
      <div style="margin-top:10px;display:flex;flex-wrap:wrap;gap:8px;align-items:center;font-size:12.5px">
        <span class="tag" id="clash_mode_tag">mode: —</span>
        <span class="tag" id="clash_api_tag">API: —</span>
        <span class="tag" id="clash_proxy_tag">proxy: —</span>
        <span class="tag" id="clash_node_tag">节点: —</span>
        <span class="tag" id="clash_count_tag">0 节点</span>
        <span class="tag" id="clash_delay_tag">延迟: —</span>
        <span class="muted" id="clash_exit" style="font-size:12px"></span>
      </div>
    </div>
  </div>

  <div class="card" id="protocol">
    <h2>纯协议配置</h2>
    <div class="card-body">
      <div class="row">
        <label style="flex:2;min-width:260px">人机 token / anti-abuse token
          <input type="password" id="protocol_anti_abuse_token" placeholder="打码平台或浏览器探针返回的 token" style="min-width:0;width:100%"/>
        </label>
        <label style="flex:2;min-width:220px">Castle token
          <input type="password" id="protocol_castle_token" placeholder="可选，抓包里 castleRequestToken" style="min-width:0;width:100%"/>
        </label>
        <button class="btn primary" type="button" onclick="saveProtocolConfig()">保存协议配置</button>
      </div>
      <div class="row" style="margin-top:8px">
        <label style="flex:2;min-width:260px">CapMonster ClientKey
          <input type="password" id="capmonster_client_key" placeholder="配置后每个账号自动申请新 token" style="min-width:0;width:100%"/>
        </label>
        <label style="flex:2;min-width:220px">Turnstile sitekey
          <input type="text" id="capmonster_website_key" placeholder="0x4..." style="min-width:0;width:100%"/>
        </label>
        <label style="flex:2;min-width:260px">验证页面 URL
          <input type="text" id="capmonster_website_url" placeholder="https://example.com" style="min-width:0;width:100%"/>
        </label>
      </div>
      <div class="muted" style="margin-top:10px" id="protocol_hint">
        配置 CapMonster ClientKey 后，纯协议路径会为每个账号单独申请 Turnstile token；原浏览器路径不读取这里的配置。
      </div>
    </div>
  </div>

  <div class="card" id="console">
    <h2>Console 自动推送</h2>
    <div class="card-body">
      <div class="row">
        <label style="flex:2;min-width:260px">目标服务 URL
          <input type="text" id="console_push_base" placeholder="例如 http://127.0.0.1:8000" style="min-width:0;width:100%"/>
        </label>
        <label style="flex:1;min-width:180px">管理员账号
          <input type="text" id="console_push_username" placeholder="admin" style="min-width:0;width:100%"/>
        </label>
        <label style="flex:1;min-width:220px">管理员密码
          <input type="password" id="console_push_password" placeholder="留空表示保留已保存密码" style="min-width:0;width:100%"/>
        </label>
        <button class="btn primary" type="button" onclick="saveConsolePushConfig()">保存推送设置</button>
      </div>
      <div class="muted" style="margin-top:10px" id="console_push_hint">
        填写 URL、管理员账号、管理员密码后，协议注册成功会自动推送到兼容 grok2api API 的 Console 后台。
      </div>
    </div>
  </div>

  <div class="card" id="upload">
    <h2>SSO 续期上传</h2>
    <div class="card-body">
      <div class="hint-box">支持 <code>email----password----sso</code> / <code>email----sso</code> / 纯 SSO。上传会整批替换当前工作区（旧数据归档到 <code>data/archive/</code>）。</div>
      <div class="row">
        <label style="flex:2">SSO 文件
          <input type="file" id="sso_upload_file" accept=".txt,.json,text/plain,application/json"/>
        </label>
        <button class="btn primary" id="btn_upload_convert" onclick="uploadSsoConvert()">⬆ 上传并转换</button>
      </div>
      <div class="muted" style="margin-top:10px" id="upload_hint">
        当前模式：注册 · 未上传批次
      </div>
    </div>
  </div>

  </section>

  <section class="mailbox-stack" id="mailbox" data-view="mailbox" data-layout="grid">
    <div class="mailbox-summary">
      <span class="tag">邮箱池：{{ mailbox_count }} 个</span>
      <span class="tag">当前源：<span id="mailbox_active_provider">-</span></span>
      <span class="tag">Microsoft：Graph 检测 + 邮件取件</span>
    </div>

    <div class="card" id="mailbox-pool" style="padding:0;overflow:hidden">
      <div class="accounts-head">
        <h2>邮箱池</h2>
        <div class="accounts-actions">
          <button class="btn" type="button" onclick="refreshMailboxPool()">刷新</button>
          <button class="btn" type="button" onclick="checkMailboxPool()">检测全部</button>
          <label class="btn" style="cursor:pointer">
            导入邮箱
            <input type="file" id="mailbox_pool_file_input" accept=".txt,.csv" onchange="importMailboxPool(this)" style="display:none"/>
          </label>
        </div>
        <div class="accounts-pager">
          <div class="pager-left">
            <span class="tag">邮箱 {{ mailbox_total_rows }} 条</span>
            <span class="tag">第 {{ mailbox_page }} / {{ mailbox_total_pages }} 页</span>
            <label>每页
              <select onchange="changeMailboxPageSize(this.value)">
                {% for n in mailbox_page_size_options %}
                <option value="{{ n }}" {% if n == mailbox_page_size %}selected{% endif %}>{{ n }}</option>
                {% endfor %}
              </select>
            </label>
          </div>
          <div class="pager-right">
            <a class="btn pager-link {% if mailbox_page <= 1 %}disabled{% endif %}" href="/?page={{ account_page }}&page_size={{ account_page_size }}&q={{ account_query|urlencode }}&status={{ account_status|urlencode }}&kind={{ account_kind|urlencode }}&mail_page={{ mailbox_page - 1 }}&mail_page_size={{ mailbox_page_size }}#mailbox">上一页</a>
            <a class="btn pager-link {% if mailbox_page >= mailbox_total_pages %}disabled{% endif %}" href="/?page={{ account_page }}&page_size={{ account_page_size }}&q={{ account_query|urlencode }}&status={{ account_status|urlencode }}&kind={{ account_kind|urlencode }}&mail_page={{ mailbox_page + 1 }}&mail_page_size={{ mailbox_page_size }}#mailbox">下一页</a>
          </div>
        </div>
      </div>
      {% if paged_mailboxes %}
      <table>
        <thead>
          <tr>
            <th style="width:44px"><input type="checkbox" disabled title="后续接入批量操作"/></th>
            <th>邮箱</th><th>邮箱类型</th><th>导入时间（北京时间）</th><th>状态</th><th>邮件数</th><th>操作</th>
          </tr>
        </thead>
        <tbody>
        {% for m in paged_mailboxes %}
          <tr>
            <td><input type="checkbox" disabled/></td>
            <td class="mono">{{ m.email }}</td>
            <td><span class="tag">{{ m.provider or 'icloud' }}</span></td>
            <td class="muted">{{ m.mtime }}</td>
            <td><span class="status-badge {{ m.status_class or 'status-pending' }}">{{ m.status_text }}</span></td>
            <td>{{ m.message_count or 0 }}</td>
            <td class="table-actions">
              <button class="btn" type="button" onclick="checkMailbox('{{ m.provider_id or 'icloud' }}','{{ m.email|e }}')">检测</button>
              <button class="btn" type="button" onclick="openMailboxMessages('{{ m.provider_id or 'icloud' }}','{{ m.email|e }}')">取件</button>
            </td>
          </tr>
        {% endfor %}
        </tbody>
      </table>
      {% else %}
      <div class="empty" style="margin:16px">暂无邮箱。请先在系统设置中配置邮箱源，再导入邮箱账号池。</div>
      {% endif %}
    </div>

  </section>

  <div class="card" id="mail" data-view="system" data-layout="block">
    <h2>邮箱管理</h2>
    <div class="card-body">
      <div class="row">
        <label>邮箱源
          <select id="email_provider" onchange="onEmailProviderChange()"></select>
        </label>
        <label style="min-width:auto;flex-direction:row;align-items:center;gap:8px;padding-bottom:10px">
          <input type="checkbox" id="email_failover" style="width:auto;min-width:0"/> 失败时自动换源
        </label>
        <button class="btn primary" onclick="saveEmailConfig()">💾 保存邮箱设置</button>
      </div>

      <div id="box_cfworker" class="mail-box" style="display:none;margin-top:10px">
        <div class="row">
          <label style="flex:2">API URL
            <input type="text" id="cfworker_api_url" placeholder="https://example.com"/>
          </label>
          <label>管理员令牌
            <input type="password" id="cfworker_admin_token" placeholder="管理员密钥"/>
          </label>
        </div>
        <div class="row" style="margin-top:8px">
          <label>域名
            <input type="text" id="cfworker_domain" placeholder="example.com"/>
          </label>
          <label>站点密码
            <input type="password" id="cfworker_custom_auth" placeholder="可选"/>
          </label>
          <label>子域名
            <input type="text" id="cfworker_subdomain" placeholder="可选"/>
          </label>
        </div>
      </div>

      <div id="box_moemail" class="mail-box" style="display:none;margin-top:10px">
        <div class="row">
          <label style="flex:2">API URL
            <input type="text" id="moemail_api_url" placeholder="https://example.com"/>
          </label>
          <label>API Key
            <input type="password" id="moemail_api_key" placeholder="可选"/>
          </label>
        </div>
      </div>

      <div id="box_maliapi" class="mail-box" style="display:none;margin-top:10px">
        <div class="row">
          <label style="flex:2">API URL
            <input type="text" id="maliapi_base_url" placeholder="https://example.com"/>
          </label>
          <label>API Key
            <input type="password" id="maliapi_api_key"/>
          </label>
          <label>域名
            <input type="text" id="maliapi_domain" placeholder="可选"/>
          </label>
        </div>
      </div>

      <div id="box_luckmail" class="mail-box" style="display:none;margin-top:10px">
        <div class="row">
          <label style="flex:2">平台地址
            <input type="text" id="luckmail_base_url" placeholder="https://example.com"/>
          </label>
          <label>API Key
            <input type="password" id="luckmail_api_key"/>
          </label>
        </div>
        <div class="row" style="margin-top:8px">
          <label>项目代码
            <input type="text" id="luckmail_project_code" placeholder="grok"/>
          </label>
          <label>域名
            <input type="text" id="luckmail_domain" placeholder="可选"/>
          </label>
        </div>
      </div>

      <div id="box_skymail" class="mail-box" style="display:none;margin-top:10px">
        <div class="row">
          <label style="flex:2">API 地址
            <input type="text" id="skymail_api_base" placeholder="https://example.com"/>
          </label>
          <label>令牌
            <input type="password" id="skymail_token"/>
          </label>
          <label>域名
            <input type="text" id="skymail_domain"/>
          </label>
        </div>
      </div>

      <div id="box_cloudmail" class="mail-box" style="display:none;margin-top:10px">
        <div class="row">
          <label style="flex:2">API 地址
            <input type="text" id="cloudmail_api_base"/>
          </label>
          <label>管理员邮箱
            <input type="text" id="cloudmail_admin_email"/>
          </label>
          <label>管理员密码
            <input type="password" id="cloudmail_admin_password"/>
          </label>
        </div>
        <div class="row" style="margin-top:8px">
          <label>域名
            <input type="text" id="cloudmail_domain"/>
          </label>
        </div>
      </div>

      <div id="box_freemail" class="mail-box" style="display:none;margin-top:10px">
        <div class="row">
          <label style="flex:2">API URL
            <input type="text" id="freemail_api_url"/>
          </label>
          <label>管理员令牌
            <input type="password" id="freemail_admin_token"/>
          </label>
          <label>域名
            <input type="text" id="freemail_domain"/>
          </label>
        </div>
      </div>

      <div id="box_opentrashmail" class="mail-box" style="display:none;margin-top:10px">
        <div class="row">
          <label style="flex:2">API URL
            <input type="text" id="opentrashmail_api_url"/>
          </label>
          <label>域名
            <input type="text" id="opentrashmail_domain"/>
          </label>
          <label>密码
            <input type="password" id="opentrashmail_password"/>
          </label>
        </div>
      </div>

      <div id="box_laoudo" class="mail-box" style="display:none;margin-top:10px">
        <div class="row">
          <label>Auth
            <input type="password" id="laoudo_auth"/>
          </label>
          <label>邮箱
            <input type="text" id="laoudo_email"/>
          </label>
          <label>账号 ID
            <input type="text" id="laoudo_account_id"/>
          </label>
        </div>
      </div>

      <div id="box_microsoft" class="mail-box" style="display:none;margin-top:10px">
        <div class="hint-box">
          已接入内置 OutlookMailbox：支持 Microsoft Graph / IMAP。账号池由后端邮箱账号表提供，取件时自动消耗可用邮箱。
        </div>
        <div class="row">
          <label>取件后端
            <select id="outlook_backend">
              <option value="graph">Microsoft Graph</option>
              <option value="imap">IMAP / XOAUTH2</option>
            </select>
          </label>
          <label>IMAP Server
            <input type="text" id="outlook_imap_server" placeholder="example.com"/>
          </label>
          <label>IMAP Port
            <input type="number" id="outlook_imap_port" value="993"/>
          </label>
        </div>
        <div class="row" style="margin-top:8px">
          <label style="flex:2;min-width:260px">Token Endpoint
            <input type="text" id="outlook_token_endpoint" placeholder="留空自动尝试 Microsoft 默认端点" style="min-width:0;width:100%"/>
          </label>
          <label style="flex:2;min-width:260px">Graph API Base
            <input type="text" id="outlook_graph_api_base" placeholder="https://example.com" style="min-width:0;width:100%"/>
          </label>
        </div>
        <div class="row" style="margin-top:8px">
          <label style="flex:2;min-width:260px">Microsoft 邮箱池文件
            <input type="text" id="microsoft_pool_file" placeholder="/opt/grok-register-multithread/data/microsoft_pool.txt" style="min-width:0;width:100%"/>
          </label>
          <label style="flex:2;min-width:220px">邮箱池目录（可选）
            <input type="text" id="microsoft_pool_dir" placeholder="可选：目录下的 txt/csv 会合并读取" style="min-width:0;width:100%"/>
          </label>
          <label>检测并发
            <input type="number" id="microsoft_check_concurrency" min="1" max="50" value="50"/>
          </label>
        </div>
      </div>

      <div id="box_icloud" class="mail-box" style="display:none;margin-top:10px">
        <div class="hint-box">
          导入格式：<code>注册邮箱----App专用密码</code>；如果注册邮箱是 Hide My Email 别名，使用
          <code>注册邮箱----App专用密码----Apple ID登录邮箱</code>。密码只保存在服务器，不在页面回显。
        </div>
        <div class="row">
          <label style="flex:2;min-width:260px">邮箱池文件
            <input type="text" id="icloud_pool_file" placeholder="/opt/grok-register-multithread/data/icloud_pool.txt" style="min-width:0;width:100%"/>
          </label>
          <label style="flex:2;min-width:220px">邮箱池目录（可选）
            <input type="text" id="icloud_pool_dir" placeholder="可选：目录下的 txt/csv 会合并读取" style="min-width:0;width:100%"/>
          </label>
        </div>
        <div class="row" style="margin-top:8px">
          <label>IMAP Server
            <input type="text" id="icloud_imap_server" placeholder="example.com"/>
          </label>
          <label>IMAP Port
            <input type="number" id="icloud_imap_port" value="993"/>
          </label>
          <label style="flex:2;min-width:260px">邮箱文件夹
            <input type="text" id="icloud_folders" placeholder="INBOX,Junk,Spam,Bulk Mail,Junk E-mail" style="min-width:0;width:100%"/>
          </label>
        </div>
        <div class="row" style="margin-top:8px">
          <label style="flex:2;min-width:260px">发件人过滤（可选）
            <input type="text" id="icloud_sender_filter" placeholder="例如 example.com 或 grok" style="min-width:0;width:100%"/>
          </label>
          <label style="min-width:auto;flex-direction:row;align-items:center;gap:8px;padding-bottom:10px">
            <input type="checkbox" id="icloud_delete_after_code" style="width:auto;min-width:0"/> 取到验证码后删除邮件
          </label>
        </div>
      </div>

      <div class="muted" style="margin-top:10px;display:none" id="email_hint"></div>
    </div>
  </div>

  <div class="log-modal" id="icloud_message_modal" onclick="closeICloudMessages(event)">
    <div class="log-panel" onclick="event.stopPropagation()">
      <div class="log-panel-head">
        <h3 id="icloud_message_title">邮箱邮件</h3>
        <button class="btn" type="button" onclick="closeICloudMessages()">关闭</button>
      </div>
      <div class="mail-message-list" id="icloud_message_list">
        <div class="mail-empty">加载中…</div>
      </div>
    </div>
  </div>

  <section class="engine-stack" id="engine-stack" data-view="accounts" data-layout="grid">
    <div class="card" id="engine">
      <h2>注册引擎</h2>
      <div class="card-body">
        <div class="row">
          <label>轮数
            <input type="number" id="count" min="1" max="500" value="1"/>
          </label>
          <label>注册路径
            <select id="register_mode" onchange="saveRegisterMode()" title="浏览器路径保留现有注册逻辑；纯协议路径使用独立执行器">
              <option value="browser">浏览器路径</option>
              <option value="protocol">纯协议路径（实验）</option>
            </select>
          </label>
          <label>并发
          <input type="number" id="concurrency" min="1" max="50" value="1"
                 title="纯协议路径可填写 1-50；服务端会按失败率自动降档"/>
          </label>
          <label>浏览器引擎
            <select id="browser_engine" onchange="saveBrowserEngine()" disabled title="服务器版仅支持无头">
              <option value="camoufox" selected>Camoufox 无头（服务器版仅此模式）</option>
            </select>
          </label>
          <button class="btn ok" id="btn_start" onclick="startJob()">▶ 开始注册</button>
          <button class="btn danger" id="btn_stop" onclick="stopJob()">■ 停止</button>
          <button class="btn" onclick="backfillCpa()" title="把尚未转成 CPA 的历史 SSO 入队">⟳ 补转 CPA</button>
        </div>
        <div class="muted" style="margin-top:10px" id="cpa_hint">浏览器路径默认保守限流；纯协议路径支持最高 50 并发，失败率过高时会自动降档保护稳定性。</div>
      </div>
    </div>

    <div class="card" id="logs">
      <h2>运行日志</h2>
      <div id="logbox">等待任务…</div>
    </div>
  </section>

  <div class="card" id="accounts" data-view="accounts" style="padding:0;overflow:hidden">
    <div class="accounts-head">
      <h2>账号池</h2>
      <div class="accounts-actions">
        <button class="btn" type="button" onclick="toggleSelectAllAccounts(true)">全选</button>
        <button class="btn" type="button" onclick="toggleSelectAllAccounts(false)">取消全选</button>
        <button class="btn danger" type="button" onclick="deleteSelectedAccounts()">删除选中</button>
      </div>
      <div class="account-toolbar">
        <input type="search" id="account_query" value="{{ account_query }}" placeholder="搜索 email / 来源文件"/>
        <select id="account_status_filter">
          <option value="all" {% if account_status == 'all' %}selected{% endif %}>全部状态</option>
          <option value="success" {% if account_status == 'success' %}selected{% endif %}>成功</option>
          <option value="fail" {% if account_status == 'fail' %}selected{% endif %}>失败</option>
        </select>
        <select id="account_kind_filter">
          <option value="all" {% if account_kind == 'all' %}selected{% endif %}>全部账户类型</option>
          <option value="纯协议" {% if account_kind == '纯协议' %}selected{% endif %}>纯协议</option>
          <option value="浏览器" {% if account_kind == '浏览器' %}selected{% endif %}>浏览器</option>
          <option value="上传" {% if account_kind == '上传' %}selected{% endif %}>上传</option>
          <option value="日志" {% if account_kind == '日志' %}selected{% endif %}>日志</option>
        </select>
        <button class="btn" type="button" onclick="applyAccountFilters()">刷新 / 筛选</button>
      </div>
      <div class="accounts-pager">
        <div class="pager-left">
          <span class="tag">账号 {{ accounts_total_rows }} 条</span>
          <span class="tag">文件 {{ accounts_total_files }} 个</span>
          <span class="tag">第 {{ account_page }} / {{ account_total_pages }} 页</span>
          <label>每页
            <select onchange="changeAccountPageSize(this.value)">
              {% for n in page_size_options %}
              <option value="{{ n }}" {% if n == account_page_size %}selected{% endif %}>{{ n }}</option>
              {% endfor %}
            </select>
          </label>
        </div>
        <div class="pager-right">
          <a class="btn pager-link {% if account_page <= 1 %}disabled{% endif %}" href="/?page={{ account_page - 1 }}&page_size={{ account_page_size }}&q={{ account_query|urlencode }}&status={{ account_status|urlencode }}&kind={{ account_kind|urlencode }}&mail_page={{ mailbox_page }}&mail_page_size={{ mailbox_page_size }}#accounts">上一页</a>
          <a class="btn pager-link {% if account_page >= account_total_pages %}disabled{% endif %}" href="/?page={{ account_page + 1 }}&page_size={{ account_page_size }}&q={{ account_query|urlencode }}&status={{ account_status|urlencode }}&kind={{ account_kind|urlencode }}&mail_page={{ mailbox_page }}&mail_page_size={{ mailbox_page_size }}#accounts">下一页</a>
        </div>
      </div>
    </div>
    {% if account_rows %}
    <table>
      <thead>
        <tr>
          <th style="width:44px"><input type="checkbox" id="chk_all_accounts" onclick="toggleSelectAllAccounts(this.checked)" title="全选"/></th>
          <th>邮箱</th><th>注册账户类型</th><th>注册时间（北京时间）</th><th>状态</th><th>是否出库</th><th>转换</th><th>操作</th>
        </tr>
      </thead>
      <tbody>
      {% for a in account_rows %}
        <tr>
          <td><input type="checkbox" class="chk-account" data-email="{{ a.email }}" data-source="{{ a.source_file }}" data-raw="{{ a.raw }}"/></td>
          <td class="mono">{{ a.email or '-' }}</td>
          <td><span class="tag">{{ a.source_kind }}</span></td>
          <td class="muted">{{ a.registered_at or a.mtime or '-' }}</td>
          <td><span class="status-badge status-{{ a.status }}">{{ a.status_text }}</span></td>
          <td><span class="outbound-pill {{ 'exported' if a.exported else 'not-exported' }}">{{ '已出库' if a.exported else '未出库' }}</span></td>
          <td>
            <span class="state-pill {{ 'converted' if a.cpa else 'pending' }}">CPA {{ '已转' if a.cpa else '未转' }}</span>
            <span class="state-pill {{ 'converted' if a.console else 'pending' }}">Console {{ '已转' if a.console else '未转' }}</span>
            <span class="state-pill {{ 'pushed' if a.pushed else 'not-pushed' }}">推送 {{ '已推送' if a.pushed else '未推送' }}</span>
          </td>
          <td class="table-actions">
            {% if '@' in a.email %}
            <a class="btn primary" href="/download/account.txt?key={{ a.email }}">下载</a>
            {% else %}
            <span class="tag">无账号文件</span>
            {% endif %}
            <button class="btn" type="button" onclick="openAccountLog('{{ a.email }}')">日志</button>
          </td>
        </tr>
      {% endfor %}
      </tbody>
    </table>
    {% else %}
    <div class="empty" style="margin:16px">暂无符合条件的账号记录。成功账号来自 accounts_*.txt，失败账号来自运行日志。</div>
    {% endif %}
  </div>

  <div class="log-modal" id="account_log_modal" onclick="closeAccountLog(event)">
    <div class="log-panel" onclick="event.stopPropagation()">
      <div class="log-panel-head">
        <h3 id="account_log_title">账号日志（北京时间）</h3>
        <button class="btn" type="button" onclick="closeAccountLog()">关闭</button>
      </div>
      <pre class="log-pre" id="account_log_pre">加载中…</pre>
    </div>
  </div>

</div>
</main>
</div>
<div class="toast" id="toast"></div>
<script>
function toast(m){const t=document.getElementById('toast');t.textContent=m;t.style.display='block';setTimeout(()=>t.style.display='none',2200)}
const EXPORT_LIMIT=500;
const EXPORTABLE_SSO_COUNT={{ exportable_count|int }};
const PROTOCOL_SSO_COUNT={{ protocol_sso_count|int }};
const CONSOLE_COUNT={{ console_files|int }};
const THEME_KEY='grok_panel_theme';
function updateThemeButton(theme){
  const btn=document.getElementById('theme_toggle');
  if(!btn) return;
  btn.textContent=theme==='dark' ? '☀ 浅色' : '☾ 暗色';
  btn.setAttribute('aria-pressed', theme==='dark' ? 'true' : 'false');
}
function applyTheme(theme){
  const next=theme==='dark' ? 'dark' : 'light';
  document.body.dataset.theme=next;
  try{ localStorage.setItem(THEME_KEY,next); }catch(e){}
  updateThemeButton(next);
}
function loadTheme(){
  let saved=null;
  try{ saved=localStorage.getItem(THEME_KEY); }catch(e){}
  const preferDark=window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches;
  applyTheme(saved || (preferDark ? 'dark' : 'light'));
}
function toggleTheme(){
  applyTheme(document.body.dataset.theme==='dark' ? 'light' : 'dark');
}
function syncWorkspaceView(){
  const hash=(location.hash||'#overview').replace(/[^#\w-]/g,'');
  const rawView=(hash.slice(1)||'overview');
  const view=(rawView==='logs' || rawView==='engine') ? 'accounts' : rawView;
  document.querySelectorAll('.side-nav a').forEach(a=>{
    a.classList.toggle('active', a.getAttribute('href')==='#'+view);
  });
  document.querySelectorAll('[data-view]').forEach(el=>{
    const show=(el.dataset.view===view);
    el.style.display=show ? (el.dataset.layout||'block') : 'none';
  });
}
function changeAccountPageSize(size){
  const n=parseInt(size||'20',10)||20;
  const q=document.getElementById('account_query')?.value||'';
  const status=document.getElementById('account_status_filter')?.value||'all';
  const kind=document.getElementById('account_kind_filter')?.value||'all';
  const params=new URLSearchParams();
  params.set('page','1');
  params.set('page_size',String(n));
  params.set('q',q);
  params.set('status',status);
  params.set('kind',kind);
  params.set('mail_page',new URLSearchParams(window.location.search).get('mail_page')||'1');
  params.set('mail_page_size',new URLSearchParams(window.location.search).get('mail_page_size')||'20');
  window.location.href='/?'+params.toString()+'#accounts';
}
function changeMailboxPageSize(size){
  const n=parseInt(size||'20',10)||20;
  const params=new URLSearchParams(window.location.search);
  params.set('mail_page','1');
  params.set('mail_page_size',String(n));
  window.location.href='/?'+params.toString()+'#mailbox';
}
function applyAccountFilters(){
  const size=document.querySelector('.accounts-pager select')?.value||'20';
  changeAccountPageSize(size);
}
function toggleSelectAllAccounts(checked){
  document.querySelectorAll('.chk-account').forEach(b=>{ b.checked=!!checked; });
  const all=document.getElementById('chk_all_accounts');
  if(all) all.checked=!!checked;
}
async function deleteSelectedAccounts(){
  const rows=[...document.querySelectorAll('.chk-account:checked')].map(b=>({
    email:b.dataset.email||'',
    source_file:b.dataset.source||'',
    raw:b.dataset.raw||''
  }));
  if(!rows.length){ toast('未选择账号'); return; }
  if(!confirm('确定删除选中的 '+rows.length+' 条账号？')) return;
  try{
    const j=await api('/api/accounts/delete',{
      method:'POST',
      headers:{'Content-Type':'application/json'},
      body:JSON.stringify({rows})
    });
    toast(j.message||'已删除');
    setTimeout(()=>location.reload(),700);
  }catch(err){ toast('删除失败: '+err.message); }
}
async function openAccountLog(key){
  const modal=document.getElementById('account_log_modal');
  const pre=document.getElementById('account_log_pre');
  const title=document.getElementById('account_log_title');
  if(modal) modal.classList.add('open');
  if(pre) pre.textContent='加载中…';
  if(title) title.textContent='账号日志（北京时间） · '+(key||'-');
  try{
    const j=await api('/api/account/log?key='+encodeURIComponent(key||''));
    const logs=j.logs||[];
    if(pre) pre.textContent=logs.length?logs.join('\n'):'没有匹配到该账号的历史日志。后续注册日志会自动关联 email。';
  }catch(err){
    if(pre) pre.textContent='加载失败: '+err.message;
  }
}
function closeAccountLog(event){
  if(event && event.target && event.target.id!=='account_log_modal') return;
  const modal=document.getElementById('account_log_modal');
  if(modal) modal.classList.remove('open');
}
async function api(url, opt){
  const r = await fetch(url, Object.assign({credentials:'same-origin'}, opt||{}));
  const j = await r.json().catch(()=>({}));
  if(!r.ok) throw new Error(j.error||r.statusText||'request failed');
  return j;
}
function onEmailProviderChange(){
  const p=document.getElementById('email_provider').value||'cfworker';
  document.querySelectorAll('.mail-box').forEach(el=>{ el.style.display='none'; });
  const box=document.getElementById('box_'+p);
  if(box) box.style.display='block';
}
function showMailboxHint(email){
  const row=[...document.querySelectorAll('#mailbox-pool tbody tr')].find(el=>el.textContent.includes(email||''));
  const provider=row?.querySelector('td:nth-child(3)')?.textContent?.toLowerCase().includes('microsoft')?'microsoft':'icloud';
  openMailboxMessages(provider,email);
}
function _val(id){const el=document.getElementById(id); return el?el.value:'';}
function _set(id,v){const el=document.getElementById(id); if(el) el.value=v||'';}
function _check(id,v){const el=document.getElementById(id); if(el) el.checked=!!v;}
function syncSsoExportCount(){
  const input=document.getElementById('sso_export_count');
  if(!input) return 1;
  const max=parseInt(input.max||'0',10)||0;
  if(max<1){
    input.value='0';
    return 0;
  }
  let value=parseInt(input.value||'1',10);
  if(!Number.isFinite(value) || value<1) value=1;
  if(value>max) value=max;
  input.value=String(value);
  return value;
}
function buildSsoExportUrl(){
  const count=syncSsoExportCount();
  if(count<1) return '';
  const formatInput=document.getElementById('sso_export_format');
  const format=(formatInput&&formatInput.value)||'full';
  return `/download/sso.txt?count=${encodeURIComponent(count)}&format=${encodeURIComponent(format)}`;
}
function downloadSsoExport(){
  const url=buildSsoExportUrl();
  if(!url){
    toast('没有可导出的 SSO，已导出过的不会重复导出');
    return;
  }
  window.location.href=url;
}
function promptExportCount(label, available){
  const total=Math.max(0, Number(available)||0);
  if(total<1){
    toast(label+'暂无可导出数据');
    return 0;
  }
  const maximum=Math.min(EXPORT_LIMIT,total);
  const raw=window.prompt(label+'数量（最多 '+EXPORT_LIMIT+' 个，当前可用 '+total+' 个）',String(maximum));
  if(raw===null) return 0;
  let count=parseInt(String(raw).trim(),10);
  if(!Number.isFinite(count)||count<1) count=maximum;
  if(count>maximum) count=maximum;
  return count;
}
function downloadSsoExportPrompt(){
  const count=promptExportCount('SSO 包',EXPORTABLE_SSO_COUNT);
  if(count<1) return;
  const formatInput=document.getElementById('sso_export_format');
  const format=(formatInput&&formatInput.value)||'full';
  window.location.href=`/download/sso.txt?count=${encodeURIComponent(count)}&format=${encodeURIComponent(format)}`;
}
function downloadProtocolSsoPrompt(){
  const count=promptExportCount('原始 SSO',PROTOCOL_SSO_COUNT);
  if(count<1) return;
  window.location.href=`/download/sso-protocol.txt?count=${encodeURIComponent(count)}`;
}
function downloadConsolePrompt(){
  const count=promptExportCount('Console 账号包',CONSOLE_COUNT);
  if(count<1) return;
  window.location.href=`/download/console.json?count=${encodeURIComponent(count)}`;
}
async function loadEmailConfig(){
  try{
    const j=await api('/api/config/email');
    const e=j.email||{};
    const active=document.getElementById('mailbox_active_provider');
    if(active) active.textContent=e.provider||'-';
    const sel=document.getElementById('email_provider');
    sel.innerHTML='';
    const _groups={};
    (e.choices||[]).forEach(c=>{
      const g=c.group||'';
      if(!_groups[g]) _groups[g]=[];
      _groups[g].push(c);
    });
    ['自建','付费','账号池',''].forEach(g=>{
      if(!_groups[g]) return;
      let parent=sel;
      if(g){
        const og=document.createElement('optgroup');
        og.label=g;
        sel.appendChild(og);
        parent=og;
      }
      _groups[g].forEach(c=>{
        const o=document.createElement('option');
        o.value=c.id; o.textContent=c.label;
        parent.appendChild(o);
      });
    });
    let prov=e.provider||'cfworker';
    if(![...sel.options].some(o=>o.value===prov)) prov='cfworker';
    sel.value=prov;
    _check('email_failover', e.email_failover);
    _set('cfworker_api_url', e.cfworker_api_url);
    _set('cfworker_admin_token', e.cfworker_admin_token);
    _set('cfworker_domain', e.cfworker_domain);
    _set('cfworker_custom_auth', e.cfworker_custom_auth);
    _set('cfworker_subdomain', e.cfworker_subdomain);
    _set('moemail_api_url', e.moemail_api_url||'https://example.com');
    _set('moemail_api_key', e.moemail_api_key);
    _set('maliapi_base_url', e.maliapi_base_url||'https://example.com');
    _set('maliapi_api_key', e.maliapi_api_key);
    _set('maliapi_domain', e.maliapi_domain);
    _set('luckmail_base_url', e.luckmail_base_url||'https://example.com');
    _set('luckmail_api_key', e.luckmail_api_key);
    _set('luckmail_project_code', e.luckmail_project_code||'grok');
    _set('luckmail_domain', e.luckmail_domain);
    _set('skymail_api_base', e.skymail_api_base||'https://example.com');
    _set('skymail_token', e.skymail_token);
    _set('skymail_domain', e.skymail_domain);
    _set('cloudmail_api_base', e.cloudmail_api_base);
    _set('cloudmail_admin_email', e.cloudmail_admin_email);
    _set('cloudmail_admin_password', e.cloudmail_admin_password);
    _set('cloudmail_domain', e.cloudmail_domain);
    _set('freemail_api_url', e.freemail_api_url);
    _set('freemail_admin_token', e.freemail_admin_token);
    _set('freemail_domain', e.freemail_domain);
    _set('opentrashmail_api_url', e.opentrashmail_api_url);
    _set('opentrashmail_domain', e.opentrashmail_domain);
    _set('opentrashmail_password', e.opentrashmail_password);
    _set('laoudo_auth', e.laoudo_auth);
    _set('laoudo_email', e.laoudo_email);
    _set('laoudo_account_id', e.laoudo_account_id);
    _set('outlook_backend', e.outlook_backend||'graph');
    _set('outlook_imap_server', e.outlook_imap_server);
    _set('outlook_imap_port', e.outlook_imap_port||'993');
    _set('outlook_token_endpoint', e.outlook_token_endpoint);
    _set('outlook_graph_api_base', e.outlook_graph_api_base||'https://example.com');
    _set('microsoft_pool_file', e.microsoft_pool_file||'');
    _set('microsoft_pool_dir', e.microsoft_pool_dir||'');
    _set('microsoft_check_concurrency', e.microsoft_check_concurrency||50);
    _set('icloud_pool_file', e.icloud_pool_file||'');
    _set('icloud_pool_dir', e.icloud_pool_dir||'');
    _set('icloud_imap_server', e.icloud_imap_server||'example.com');
    _set('icloud_imap_port', e.icloud_imap_port||'993');
    _set('icloud_folders', e.icloud_folders||'INBOX,Junk,Spam,Bulk Mail,Junk E-mail');
    _set('icloud_sender_filter', e.icloud_sender_filter||'');
    _check('icloud_delete_after_code', e.icloud_delete_after_code);
    setEmailHint(e.hint||'');
    onEmailProviderChange();
  }catch(err){
    setEmailHint('加载邮箱配置失败: '+err.message);
  }
}
async function saveEmailConfig(){
  const body={
    provider: (document.getElementById('email_provider').value||'cfworker'),
    email_failover: document.getElementById('email_failover').checked,
    cfworker_api_url: _val('cfworker_api_url'),
    cfworker_admin_token: _val('cfworker_admin_token'),
    cfworker_domain: _val('cfworker_domain'),
    cfworker_custom_auth: _val('cfworker_custom_auth'),
    cfworker_subdomain: _val('cfworker_subdomain'),
    moemail_api_url: _val('moemail_api_url'),
    moemail_api_key: _val('moemail_api_key'),
    maliapi_base_url: _val('maliapi_base_url'),
    maliapi_api_key: _val('maliapi_api_key'),
    maliapi_domain: _val('maliapi_domain'),
    luckmail_base_url: _val('luckmail_base_url'),
    luckmail_api_key: _val('luckmail_api_key'),
    luckmail_project_code: _val('luckmail_project_code'),
    luckmail_domain: _val('luckmail_domain'),
    skymail_api_base: _val('skymail_api_base'),
    skymail_token: _val('skymail_token'),
    skymail_domain: _val('skymail_domain'),
    cloudmail_api_base: _val('cloudmail_api_base'),
    cloudmail_admin_email: _val('cloudmail_admin_email'),
    cloudmail_admin_password: _val('cloudmail_admin_password'),
    cloudmail_domain: _val('cloudmail_domain'),
    freemail_api_url: _val('freemail_api_url'),
    freemail_admin_token: _val('freemail_admin_token'),
    freemail_domain: _val('freemail_domain'),
    opentrashmail_api_url: _val('opentrashmail_api_url'),
    opentrashmail_domain: _val('opentrashmail_domain'),
    opentrashmail_password: _val('opentrashmail_password'),
    laoudo_auth: _val('laoudo_auth'),
    laoudo_email: _val('laoudo_email'),
    laoudo_account_id: _val('laoudo_account_id'),
    outlook_backend: _val('outlook_backend'),
    outlook_imap_server: _val('outlook_imap_server'),
    outlook_imap_port: _val('outlook_imap_port'),
    outlook_token_endpoint: _val('outlook_token_endpoint'),
    outlook_graph_api_base: _val('outlook_graph_api_base'),
    microsoft_pool_file: _val('microsoft_pool_file'),
    microsoft_pool_dir: _val('microsoft_pool_dir'),
    microsoft_check_concurrency: Number(_val('microsoft_check_concurrency')||50),
    icloud_pool_file: _val('icloud_pool_file'),
    icloud_pool_dir: _val('icloud_pool_dir'),
    icloud_imap_server: _val('icloud_imap_server'),
    icloud_imap_port: _val('icloud_imap_port'),
    icloud_folders: _val('icloud_folders'),
    icloud_sender_filter: _val('icloud_sender_filter'),
    icloud_delete_after_code: !!document.getElementById('icloud_delete_after_code')?.checked,
  };
  try{
    const j=await api('/api/config/email',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
    toast(j.message||'邮箱设置已保存');
    if(j.email){
      setEmailHint('已保存 · 当前: '+(j.email.provider||''));
    }
  }catch(e){toast('保存失败: '+e.message)}
}
async function refreshMailboxPool(){
  try{
    const j=await api('/api/mailboxes');
    toast('邮箱池已刷新，共 '+(Number(j.total)||((j.records||[]).length))+' 个');
    setTimeout(()=>location.reload(),350);
  }catch(e){toast('刷新邮箱池失败: '+e.message)}
}
async function importMailboxPool(input){
  const file=input?.files?.[0];
  if(!file) return;
  const fd=new FormData();
  fd.append('file',file);
  try{
    const j=await api('/api/mailboxes/import',{method:'POST',body:fd});
    toast(j.message||'邮箱导入完成');
    setTimeout(()=>location.reload(),500);
  }catch(e){toast('邮箱导入失败: '+e.message)}
  finally{ if(input) input.value=''; }
}
async function checkMailboxPool(){
  try{
    const j=await api('/api/mailboxes/check',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({})});
    toast(j.message||'已开始检测邮箱池');
    setTimeout(()=>location.reload(),700);
  }catch(e){toast('启动检测失败: '+e.message)}
}
async function checkMailbox(provider,email){
  try{
    const j=await api('/api/mailboxes/check',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({provider:provider,emails:[email]})});
    toast(j.message||('已开始检测 '+email));
    setTimeout(()=>location.reload(),700);
  }catch(e){toast('检测失败: '+e.message)}
}
async function openMailboxMessages(provider,email){
  const modal=document.getElementById('icloud_message_modal');
  const list=document.getElementById('icloud_message_list');
  const title=document.getElementById('icloud_message_title');
  if(modal && modal.parentElement!==document.body) document.body.appendChild(modal);
  if(modal) modal.classList.add('open');
  if(title) title.textContent='邮箱邮件（北京时间） · '+(email||'-');
  if(list) list.innerHTML='<div class="mail-empty">加载中…</div>';
  try{
    const j=await api('/api/mailboxes/messages?provider='+encodeURIComponent(provider||'icloud')+'&email='+encodeURIComponent(email||'')+'&limit=20&summary=1');
    const rows=j.messages||[];
    if(!rows.length){
      if(list) list.innerHTML='<div class="mail-empty">暂无邮件，或该邮箱当前没有可读取的邮件。</div>';
      return;
    }
    const esc=(v)=>String(v??'').replace(/[&<>"']/g,ch=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
    if(list) list.innerHTML=rows.map((m,i)=>{
      const code=m.code?`<span class="mail-code">验证码 ${esc(m.code)}</span>`:'<span class="tag">未识别验证码</span>';
      const providerId=esc(provider||'icloud');
      const msgId=esc(m.id||'');
      const detailBtn=msgId?`<button class="btn mail-detail-btn" type="button" onclick="loadMailboxMessageDetail(this,'${providerId}','${esc(email||'')}','${msgId}')">查看详情</button>`:'';
      return `<article class="mail-message-card" data-message-id="${msgId}">
        <div class="mail-message-meta"><span>${esc(m.from||'未知发件人')}</span>${code}<span>${esc(m.date||'-')}</span></div>
        <div class="mail-message-subject">${esc(m.subject||'(无主题)')}</div>
        ${detailBtn}
        <div class="mail-message-text"></div>
      </article>`;
    }).join('');
  }catch(e){
    if(list) list.innerHTML='<div class="mail-empty">读取失败：'+String(e.message||e)+'</div>';
  }
}
async function loadMailboxMessageDetail(btn,provider,email,messageId){
  const card=btn?.closest('.mail-message-card');
  const text=card?.querySelector('.mail-message-text');
  if(!card||!text) return;
  if(card.classList.contains('expanded')){
    card.classList.remove('expanded');
    btn.textContent='查看详情';
    return;
  }
  btn.disabled=true;
  const old=btn.textContent;
  btn.textContent='读取中...';
  try{
    const url='/api/mailboxes/messages?provider='+encodeURIComponent(provider||'icloud')+
      '&email='+encodeURIComponent(email||'')+
      '&limit=1&summary=0&message_id='+encodeURIComponent(messageId||'');
    const j=await api(url);
    const msg=(j.messages||[])[0]||{};
    const esc=(v)=>String(v??'').replace(/[&<>"']/g,ch=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
    text.innerHTML=esc(String(msg.text||'暂无正文').slice(0,8000));
    card.classList.add('expanded');
    btn.textContent='收起详情';
  }catch(e){
    text.textContent='详情读取失败：'+String(e.message||e);
    card.classList.add('expanded');
    btn.textContent=old;
  }finally{
    btn.disabled=false;
  }
}
function closeICloudMessages(event){
  if(event && event.target && event.target.id!=='icloud_message_modal') return;
  const modal=document.getElementById('icloud_message_modal');
  if(modal) modal.classList.remove('open');
}
function setEmailHint(text){
  const el=document.getElementById('email_hint');
  if(!el) return;
  const t=String(text||'').trim();
  el.textContent=t;
  el.style.display=t ? '' : 'none';
}
function toggleSelectAllFiles(on){
  const boxes=document.querySelectorAll('.chk-file');
  boxes.forEach(b=>{ b.checked=!!on; });
  const all=document.getElementById('chk_all_files');
  if(all) all.checked=!!on;
}
async function deleteSelectedFiles(){
  const files=[...document.querySelectorAll('.chk-file:checked')].map(b=>b.value);
  if(!files.length){
    toast('请先勾选要删除的账号文件');
    return;
  }
  if(!confirm('确认删除选中的 '+files.length+' 个账号文件？\n删除后无法恢复，下载 SSO 时也不会再包含它们。')){
    return;
  }
  try{
    const j=await api('/api/accounts/delete',{
      method:'POST',
      headers:{'Content-Type':'application/json'},
      body:JSON.stringify({files})
    });
    toast(j.message||('已删除 '+((j.deleted||[]).length)+' 个文件'));
    setTimeout(()=>location.reload(), 500);
  }catch(e){toast('删除失败: '+e.message)}
}
async function loadBrowserEngine(){
  try{
    const j=await api('/api/config/browser');
    document.getElementById('browser_engine').value='camoufox';
  }catch(e){}
}
async function saveBrowserEngine(){
  const browser_engine='camoufox';
  try{
    const j=await api('/api/config/browser',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({browser_engine})});
    toast(j.message||('浏览器引擎: '+(j.browser_engine||browser_engine)));
  }catch(e){toast('保存浏览器引擎失败: '+e.message)}
}
async function loadRegisterMode(){
  try{
    const j=await api('/api/config/job');
    const mode=((j&&j.job&&j.job.register_mode)||'browser');
    const sel=document.getElementById('register_mode');
    if(sel) sel.value=(mode==='protocol'?'protocol':'browser');
  }catch(e){}
}
async function saveRegisterMode(){
  const register_mode=(document.getElementById('register_mode').value||'browser');
  try{
    const j=await api('/api/config/job',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({register_mode})});
    toast(j.message||('注册路径: '+(j.job&&j.job.register_mode||register_mode)));
  }catch(e){toast('保存注册路径失败: '+e.message)}
}
async function loadProtocolConfig(){
  try{
    const j=await api('/api/config/protocol');
    const p=(j&&j.protocol)||{};
    _set('protocol_anti_abuse_token', p.protocol_anti_abuse_token||p.protocol_turnstile_token||'');
    _set('protocol_castle_token', p.protocol_castle_token||'');
    _set('capmonster_client_key', p.capmonster_client_key||'');
    _set('capmonster_website_key', p.capmonster_website_key||'0x4AAAAAAAhr9JGVDZbrZOo0');
    _set('capmonster_website_url', p.capmonster_website_url||'https://example.com');
    const hint=document.getElementById('protocol_hint');
    if(hint){
      hint.textContent=(p.protocol_anti_abuse_token||p.protocol_turnstile_token)
        ? '协议 token 已配置。切换到“纯协议路径”后会在创建账号阶段使用。'
        : '只影响“纯协议路径”。原浏览器路径不读取这里的值；token 为空时，创建账号阶段会被 anti-abuse 拦截。';
    }
  }catch(e){
    const hint=document.getElementById('protocol_hint');
    if(hint) hint.textContent='加载协议配置失败: '+e.message;
  }
}
async function saveProtocolConfig(){
  const body={
    protocol_anti_abuse_token: _val('protocol_anti_abuse_token'),
    protocol_turnstile_token: _val('protocol_anti_abuse_token'),
    protocol_castle_token: _val('protocol_castle_token'),
    capmonster_client_key: _val('capmonster_client_key'),
    capmonster_website_key: _val('capmonster_website_key'),
    capmonster_website_url: _val('capmonster_website_url'),
  };
  try{
    const j=await api('/api/config/protocol',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
    toast(j.message||'协议配置已保存');
    const hint=document.getElementById('protocol_hint');
    if(hint) hint.textContent='协议配置已保存；只影响纯协议路径。';
  }catch(e){toast('保存协议配置失败: '+e.message)}
}
async function loadConsolePushConfig(){
  try{
    const j=await api('/api/config/console-push');
    const p=(j&&j.console_push)||{};
    _set('console_push_base', p.grok2api_console_push_base||'');
    _set('console_push_username', p.grok2api_console_push_username||'');
    const hint=document.getElementById('console_push_hint');
    if(hint){
      hint.textContent=p.grok2api_console_push_enabled
        ? '自动推送已启用；本批协议注册结束后会统一导入目标后台。'
        : (p.grok2api_console_push_password_configured
          ? '目标信息已保存，自动推送当前未启用。'
          : '填写 URL、管理员账号、管理员密码后，协议注册成功会自动推送。');
    }
  }catch(e){
    const hint=document.getElementById('console_push_hint');
    if(hint) hint.textContent='加载推送配置失败: '+e.message;
  }
}
async function saveConsolePushConfig(){
  const body={
    grok2api_console_push_base:_val('console_push_base'),
    grok2api_console_push_username:_val('console_push_username'),
    grok2api_console_push_password:_val('console_push_password'),
  };
  try{
    const j=await api('/api/config/console-push',{
      method:'POST',
      headers:{'Content-Type':'application/json'},
      body:JSON.stringify(body)
    });
    toast(j.message||'Console 自动推送设置已保存');
    const hint=document.getElementById('console_push_hint');
    if(hint){
      hint.textContent=(j.console_push&&j.console_push.grok2api_console_push_enabled)
        ? '自动推送已启用；下一批协议注册结束后会统一导入目标后台。'
        : '配置未完整，自动推送未启用。';
    }
    const pass=document.getElementById('console_push_password');
    if(pass) pass.value='';
  }catch(e){toast('保存推送配置失败: '+e.message)}
}
function formatDelay(d){
  if(d===undefined||d===null||d==='') return '';
  const n=Number(d);
  if(!Number.isFinite(n)||n<=0) return '超时';
  return n+'ms';
}
function renderClash(j){
  const s=(j&&j.settings)||{};
  const st=(j&&j.status)||{};
  const nodesWrap=(j&&j.nodes)||{};
  if(document.getElementById('clash_sub') && s.subscription!==undefined){
    if(!window._clashFormDirty){
      document.getElementById('clash_sub').value=s.subscription||'';
      document.getElementById('clash_api').value=s.api||'http://127.0.0.1:9090';
      document.getElementById('clash_secret').value=s.secret||'';
      document.getElementById('clash_mixed_port').value=s.mixed_port||7897;
      document.getElementById('clash_use_embedded').checked=s.use_embedded!==false;
    }
  }
  const mode=st.mode||'offline';
  const apiUp=!!st.api_up;
  document.getElementById('clash_mode_tag').textContent='mode: '+mode+(st.version?(' · '+st.version):'');
  document.getElementById('clash_api_tag').textContent='API: '+(apiUp?'在线':'离线')+' '+(s.api||st.api||'');
  document.getElementById('clash_proxy_tag').textContent='proxy: '+(st.proxy_up?'开':'关')+' '+(s.proxy||(':'+(st.mixed_port||'')));
  const cur=nodesWrap.current||s.last_node||'—';
  document.getElementById('clash_node_tag').textContent='节点: '+cur;
  document.getElementById('clash_count_tag').textContent=(nodesWrap.count||(nodesWrap.nodes||[]).length||0)+' 节点';
  if(j&&j.exit){ document.getElementById('clash_exit').textContent='出口: '+j.exit; }
  const sel=document.getElementById('clash_node');
  const list=nodesWrap.nodes||[];
  const prev=sel.value || cur || '';
  const sorted=[...list].sort((a,b)=>{
    const da=Number(a.delay), db=Number(b.delay);
    const sa=(Number.isFinite(da)&&da>0)?0:(da===0?2:1);
    const sb=(Number.isFinite(db)&&db>0)?0:(db===0?2:1);
    if(sa!==sb) return sa-sb;
    if(sa===0 && da!==db) return da-db;
    return String(a.name).localeCompare(String(b.name),'zh');
  });
  sel.innerHTML='';
  if(!sorted.length){
    const o=document.createElement('option');
    o.value=''; o.textContent=apiUp?'— 暂无节点，请更新订阅 —':'— Clash 离线，请填订阅并更新 —';
    sel.appendChild(o);
  }else{
    sorted.forEach(n=>{
      const o=document.createElement('option');
      o.value=n.name;
      const dtxt=formatDelay(n.delay);
      o.textContent=(dtxt?('['+dtxt+'] '):'')+n.name+(n.type?(' · '+n.type):'');
      if(Number(n.delay)>0) o.style.color='#3dd68c';
      else if(n.delay===0) o.style.color='#ff7b7b';
      sel.appendChild(o);
    });
    if(prev){
      const exists=[...sel.options].some(o=>o.value===prev);
      if(exists) sel.value=prev;
    }
  }
  const curNode=sorted.find(n=>n.name===sel.value)||sorted.find(n=>n.name===cur);
  const delayTag=document.getElementById('clash_delay_tag');
  if(delayTag){
    if(j&&(j.alive!==undefined)){
      delayTag.textContent='延迟: 可用 '+(j.alive||0)+' / 超时 '+(j.dead||0);
    }else if(curNode && curNode.delay!==undefined && curNode.delay!==null && curNode.delay!==''){
      delayTag.textContent='延迟: '+formatDelay(curNode.delay);
    }else{
      delayTag.textContent='延迟: 未测';
    }
  }
  const hint=document.getElementById('clash_hint');
  if(!apiUp){
    hint.innerHTML='Clash API 离线。粘贴订阅链接后点「更新订阅」：无本机 Clash 时会自动下载启动内置 <code>mihomo</code>。';
  }else if(!sorted.length){
    hint.innerHTML='API 已连接，但还没有节点。点「更新订阅」拉取机场节点，再「测延迟」筛选可用节点。';
  }else{
    hint.innerHTML='已连接 · 共 <strong style="color:var(--ok)">'+(sorted.length)+'</strong> 个节点。建议先点「测延迟」，优先选 <strong style="color:var(--ok)">日本</strong> 且延迟较低的节点。';
  }
  if(nodesWrap.error){
    hint.innerHTML += ' <span style="color:var(--bad)">('+(nodesWrap.error||'')+')</span>';
  }
}
async function loadClash(){
  try{
    const j=await api('/api/clash/status');
    window._clashFormDirty=false;
    renderClash(j);
  }catch(e){
    const h=document.getElementById('clash_hint');
    if(h) h.textContent='加载 Clash 状态失败: '+e.message;
  }
}
async function refreshClash(){
  try{
    const j=await api('/api/clash/status');
    renderClash(j);
    toast('已刷新 Clash 状态');
  }catch(e){toast('刷新失败: '+e.message)}
}
function clashFormBody(){
  return {
    subscription: document.getElementById('clash_sub').value.trim(),
    api: document.getElementById('clash_api').value.trim()||'http://127.0.0.1:9090',
    secret: REPLACE_ME'clash_secret').value,
    mixed_port: parseInt(document.getElementById('clash_mixed_port').value||'7897',10),
    use_embedded: document.getElementById('clash_use_embedded').checked,
  };
}
async function saveClashSettings(){
  try{
    const j=await api('/api/clash/settings',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(clashFormBody())});
    window._clashFormDirty=false;
    toast(j.message||'Clash 设置已保存');
    if(j.settings||j.status) renderClash(j);
    else await loadClash();
  }catch(e){toast('保存失败: '+e.message)}
}
async function updateClashSubscription(){
  const btn=document.getElementById('btn_clash_update');
  const old=btn?btn.textContent:'';
  if(btn){ btn.disabled=true; btn.textContent='更新中…'; }
  try{
    await api('/api/clash/settings',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(clashFormBody())});
    window._clashFormDirty=false;
    const j=await api('/api/clash/update',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(clashFormBody())});
    toast(j.message||'订阅已更新');
    renderClash(j);
  }catch(e){toast('更新订阅失败: '+e.message)}
  finally{ if(btn){ btn.disabled=false; btn.textContent=old||'更新订阅'; } }
}
async function selectClashNode(){
  const node=document.getElementById('clash_node').value;
  if(!node){ toast('请先选择节点'); return; }
  try{
    const j=await api('/api/nodes/select',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({node})});
    toast(j.message||('已切换: '+node));
    if(j.exit) document.getElementById('clash_exit').textContent='出口: '+j.exit;
    document.getElementById('clash_node_tag').textContent='节点: '+node;
    await loadClash();
  }catch(e){toast('切换节点失败: '+e.message)}
}
async function probeClashExit(){
  try{
    const j=await api('/api/clash/exit');
    document.getElementById('clash_exit').textContent='出口: '+(j.exit||'unknown');
    toast(j.exit||'探测完成');
  }catch(e){toast('探测失败: '+e.message)}
}
async function testClashDelay(){
  const btn=document.getElementById('btn_clash_delay');
  const old=btn?btn.textContent:'';
  if(btn){ btn.disabled=true; btn.textContent='测速中…'; }
  try{
    const j=await api('/api/clash/delay',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({timeout_ms:4000})});
    toast(j.message||'延迟测试完成');
    renderClash(j);
  }catch(e){toast('测延迟失败: '+e.message)}
  finally{ if(btn){ btn.disabled=false; btn.textContent=old||'测延迟'; } }
}
['clash_sub','clash_api','clash_secret','clash_mixed_port','clash_use_embedded'].forEach(id=>{
  const el=document.getElementById(id);
  if(!el) return;
  el.addEventListener('input',()=>{window._clashFormDirty=true});
  el.addEventListener('change',()=>{window._clashFormDirty=true});
});
function syncSidebarActive(){
  syncWorkspaceView();
}
window.addEventListener('hashchange', syncSidebarActive);
loadTheme();
syncSidebarActive();

async function startJob(){
  const count=parseInt(document.getElementById('count').value||'1',10);
  const concurrency=Math.max(1,Math.min(50,parseInt(document.getElementById('concurrency').value||'1',10)||1));
  const register_mode=(document.getElementById('register_mode').value||'browser');
  try{
    // auto-save email settings before start
    try{ await saveEmailConfig(); }catch(e){}
    try{ await saveBrowserEngine(); }catch(e){}
    try{ await saveRegisterMode(); }catch(e){}
    try{ await saveProtocolConfig(); }catch(e){}
    try{ await saveClashSettings(); }catch(e){}
    const node=(document.getElementById('clash_node')||{}).value||'';
    if(node){
      try{ await api('/api/nodes/select',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({node})}); }catch(e){}
    }
    const j=await api('/api/job/start',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({count, concurrency, register_mode, browser_engine: 'camoufox', node})});
    toast(j.message||'已启动');
    poll();
  }catch(e){toast('启动失败: '+e.message)}
}
async function stopJob(){
  try{
    const j=await api('/api/job/stop',{method:'POST'});
    toast(j.message||'已停止');
  }catch(e){toast('停止失败: '+e.message)}
}
async function backfillCpa(){
  try{
    const j=await api('/api/cpa/backfill',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({limit:200})});
    toast(j.message||('已入队 '+j.queued));
    poll();
  }catch(e){toast('补转失败: '+e.message)}
}
async function uploadSsoConvert(){
  const input=document.getElementById('sso_upload_file');
  if(!input || !input.files || !input.files.length){
    toast('请先选择 SSO txt/json 文件');
    return;
  }
  if(!confirm('上传后会整批替换当前工作区（旧账号与 CPA 会归档）。确定继续？')){
    return;
  }
  const fd=new FormData();
  fd.append('file', input.files[0]);
  const btn=document.getElementById('btn_upload_convert');
  if(btn) btn.disabled=true;
  try{
    const r=await fetch('/api/sso/upload-convert',{method:'POST',body:fd,credentials:'same-origin'});
    const j=await r.json();
    if(!r.ok || j.ok===false){
      throw new Error(j.error||('HTTP '+r.status));
    }
    toast(j.message||('已入队 '+j.queued+' 个'));
    if(input) input.value='';
    poll();
    setTimeout(()=>location.reload(), 800);
  }catch(e){
    toast('上传转换失败: '+e.message);
  }finally{
    if(btn) btn.disabled=false;
  }
}
let lastLogSig='';
let concurrencyLoaded=false;
async function poll(){
  try{
    const j=await api('/api/job/status');
    const st=j.job||{};
    const cpa=j.cpa||{};
    const ws=j.workspace||{};
    const requested=Number(st.requested_concurrency||st.concurrency||1);
    const effective=Number(st.effective_concurrency||st.concurrency||1);
    const active=(st.active_rounds||[]).length;
    const heroStatus=document.getElementById('hero_status');
    const heroDot=document.getElementById('hero_dot');
    if(heroStatus) heroStatus.textContent=st.running
      ? `${st.status||'running'} · ${active}/${effective}${requested>effective?' · 请求'+requested:''}`
      : (st.status||'idle');
    if(heroDot) heroDot.className='dot'+(st.running?' run':'');
    document.getElementById('st_status').textContent=st.running
      ? `${st.status||'running'} · ${active}/${effective}${requested>effective?' · 请求'+requested:''}`
      : (st.status||'idle');
    document.getElementById('st_dot').className='dot'+(st.running?' run':'');
    document.getElementById('st_sf').textContent=`${st.success||0} / ${st.fail||0}`;
    document.getElementById('btn_start').disabled=!!st.running;
    const concurrencyInput=document.getElementById('concurrency');
    if(concurrencyInput && !st.running && !concurrencyLoaded && st.concurrency!=null){
      concurrencyInput.value=String(st.concurrency);
      concurrencyLoaded=true;
    }
    if(document.getElementById('st_cpa_ok')){
      document.getElementById('st_cpa_ok').textContent=String(cpa.files||0);
    }
    if(document.getElementById('st_console_ok')){
      document.getElementById('st_console_ok').textContent=String(ws.console_files||0);
    }
    if(document.getElementById('st_cpa_q')){
      document.getElementById('st_cpa_q').textContent=
        `${cpa.pending||0}待 / ${cpa.ok||0}成 / ${cpa.fail||0}败`;
    }
    if(document.getElementById('st_accounts')){
      document.getElementById('st_accounts').textContent=String(ws.account_count!=null?ws.account_count:(j.accounts||0));
    }
    if(document.getElementById('st_exportable')){
      const exportable=Number(ws.exportable_count!=null?ws.exportable_count:0);
      document.getElementById('st_exportable').textContent=String(exportable);
      const exportInput=document.getElementById('sso_export_count');
      if(exportInput){
        exportInput.min=String(exportable>0?1:0);
        exportInput.max=String(exportable>0?exportable:0);
        if(!exportInput.dataset.userEdited && exportable>0){
          exportInput.value=String(exportable);
        }
        syncSsoExportCount();
      }
    }
    if(document.getElementById('cpa_hint')){
      const core = cpa.core_ok ? 'core就绪' : ('core失败: '+(cpa.core_error||''));
      const last = cpa.last_ok_email ? (' · 最近OK: '+cpa.last_ok_email) : '';
      const err = cpa.last_error ? (' · 最近错: '+cpa.last_error) : '';
      document.getElementById('cpa_hint').textContent =
        `代理走本机 Clash · 自动CPA: ${cpa.enabled?'开':'关'} · ${core} · 文件 ${cpa.files||0}${last}${err}`;
    }
    if(document.getElementById('upload_hint')){
      const mode = ws.mode==='upload' ? '上传' : '注册';
      const src = ws.source ? (' · 来源 '+ws.source) : '';
      const tot = ws.total!=null ? (' · 本批 '+ws.total) : '';
      const q = ws.queued!=null ? (' · 已入队 '+ws.queued) : '';
      const okf = ' · CPA文件 '+(cpa.files||0);
      document.getElementById('upload_hint').textContent =
        '当前模式：'+mode+src+tot+q+okf;
    }
    const box=document.getElementById('logbox');
    const logs=j.logs||[];
    const logSig=logs.length?`${logs.length}:${logs[logs.length-1]}`:'0';
    if(logSig!==lastLogSig){
      box.textContent=logs.join('\n');
      box.scrollTop=box.scrollHeight;
      lastLogSig=logSig;
    }
  }catch(e){}
}
loadEmailConfig();
loadBrowserEngine();
loadClash();
loadRegisterMode();
loadProtocolConfig();
loadConsolePushConfig();
poll();
setInterval(poll, 2000);
</script>
</body></html>

"""

PREVIEW_HTML = """
<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"/><meta name="viewport" content="width=device-width,initial-scale=1"/>
<title>预览 {{ name }}</title>
<style>
:root{--bg:#0b0e14;--card:#141a26;--fg:#eef2fb;--muted:#8b97b0;--line:#222b3d;--accent:#6ea8fe;--accent2:#4f8cff;--bg2:#0f131c}
*{box-sizing:border-box}
body{margin:0;font-family:system-ui,-apple-system,"Segoe UI",Roboto,Arial,sans-serif;
  background:radial-gradient(1000px 500px at 12% -18%,#1a2540 0%,transparent 55%),var(--bg);color:var(--fg);-webkit-font-smoothing:antialiased}
.wrap{max-width:1000px;margin:0 auto;padding:24px 16px 56px}
.top{display:flex;justify-content:space-between;align-items:center;margin-bottom:18px;padding-bottom:16px;border-bottom:1px solid var(--line);flex-wrap:wrap;gap:10px}
.top a{color:var(--accent);text-decoration:none;font-size:13.5px;padding:8px 14px;border:1px solid var(--line);border-radius:8px;transition:all .15s}
.top a:hover{border-color:var(--accent);background:rgba(110,168,254,.06)}
.brand{display:flex;align-items:center;gap:10px}
.logo{width:32px;height:32px;border-radius:9px;background:#000;display:flex;align-items:center;justify-content:center;font-size:17px;font-weight:900;color:#fff;letter-spacing:-1px}
h1{margin:0;font-size:18px;font-weight:700}
pre{background:var(--bg2);border:1px solid var(--line);border-radius:12px;padding:18px;overflow:auto;white-space:pre-wrap;word-break:break-all;font-family:ui-monospace,"JetBrains Mono",Menlo,Consolas,monospace;font-size:13px;line-height:1.5;color:var(--muted)}
pre::-webkit-scrollbar{width:8px}
pre::-webkit-scrollbar-thumb{background:var(--line);border-radius:4px}
</style>
</head><body><div class="wrap">
<div class="top">
  <div class="brand"><div class="logo">G</div><h1>{{ name }}</h1></div>
  <div><a href="/">← 返回</a> · <a href="/download/{{ name }}">下载</a></div>
</div>
<pre>{{ content }}</pre>
</div></body></html>
"""


# --------------- routes ---------------
@app.get("/login")
def login():
    # 默认无密码：直接进面板
    if not PANEL_AUTH:
        return redirect(url_for("index"))
    if session.get("ok"):
        return redirect(url_for("index"))
    return render_template_string(LOGIN_HTML, error=None)


@app.post("/login")
def login_post():
    if not PANEL_AUTH:
        return redirect(url_for("index"))
    if request.form.get("password") == PANEL_PASSWORD:
        session["ok"] = True
        return redirect(request.args.get("next") or url_for("index"))
    return render_template_string(LOGIN_HTML, error="密码错误"), 401


@app.get("/logout")
def logout():
    session.clear()
    if not PANEL_AUTH:
        return redirect(url_for("index"))
    return redirect(url_for("login"))


@app.get("/")
def index():
    need = require_login()
    if need:
        return need
    page_size_options = [10, 20, 50, 100]
    try:
        account_page_size = int(request.args.get("page_size", "20"))
    except ValueError:
        account_page_size = 20
    if account_page_size not in page_size_options:
        account_page_size = 20
    try:
        account_page = int(request.args.get("page", "1"))
    except ValueError:
        account_page = 1
    account_query = str(request.args.get("q") or "").strip()
    account_status = str(request.args.get("status") or "all").strip().lower()
    account_kind = str(request.args.get("kind") or "all").strip()
    rows = collect_account_rows()
    total = len(unique_accounts())
    if account_query:
        needle = account_query.lower()
        rows = [
            row
            for row in rows
            if needle in str(row.get("email") or "").lower()
            or needle in str(row.get("source_file") or "").lower()
        ]
    if account_status in ("success", "fail"):
        rows = [row for row in rows if row.get("status") == account_status]
    if account_kind not in ("all", ""):
        rows = [row for row in rows if str(row.get("source_kind") or "") == account_kind]
    accounts_total_rows = len(rows)
    account_total_pages = max(1, math.ceil(accounts_total_rows / account_page_size))
    account_page = max(1, min(account_page, account_total_pages))
    page_start = (account_page - 1) * account_page_size
    page_end = page_start + account_page_size
    paged_accounts = rows[page_start:page_end]
    mailbox_records = load_mailbox_records()
    mailbox_page_size_options = [10, 20, 50, 100]
    try:
        mailbox_page_size = int(request.args.get("mail_page_size", "20"))
    except ValueError:
        mailbox_page_size = 20
    if mailbox_page_size not in mailbox_page_size_options:
        mailbox_page_size = 20
    try:
        mailbox_page = int(request.args.get("mail_page", "1"))
    except ValueError:
        mailbox_page = 1
    mailbox_page, mailbox_total_pages, paged_mailboxes = paginate_rows(
        mailbox_records,
        page=mailbox_page,
        page_size=mailbox_page_size,
    )
    return render_template_string(
        INDEX_HTML,
        base_dir=str(BASE_DIR),
        panel_auth=PANEL_AUTH,
        files=[],
        account_rows=paged_accounts,
        accounts_total_files=len(list_account_files()),
        accounts_total_rows=accounts_total_rows,
        account_page=account_page,
        account_page_size=account_page_size,
        account_total_pages=account_total_pages,
        account_query=account_query,
        account_status=account_status,
        account_kind=account_kind,
        page_size_options=page_size_options,
        mailbox_records=mailbox_records,
        paged_mailboxes=paged_mailboxes,
        mailbox_count=len(mailbox_records),
        mailbox_total_rows=len(mailbox_records),
        mailbox_page=mailbox_page,
        mailbox_page_size=mailbox_page_size,
        mailbox_total_pages=mailbox_total_pages,
        mailbox_page_size_options=mailbox_page_size_options,
        file_count=len(list_account_files()),
        account_count=total,
        cpa_files=len(list_cpa_files()),
        console_files=console_protocol_count(),
        protocol_sso_count=len(list_protocol_sso_values()),
        exportable_count=exportable_sso_count(),
    )


def safe_name(name: str) -> Optional[Path]:
    if not name or "/" in name or "\\" in name or ".." in name:
        return None
    if not re.fullmatch(r"accounts_[\w.-]+\.txt", name):
        return None
    path = (BASE_DIR / name).resolve()
    if path.parent != BASE_DIR or not path.exists():
        return None
    return path


@app.get("/preview/<name>")
def preview_file(name: str):
    need = require_login()
    if need:
        return need
    path = safe_name(name)
    if not path:
        return "文件不存在", 404
    return render_template_string(
        PREVIEW_HTML,
        name=path.name,
        content=path.read_text(encoding="utf-8", errors="replace"),
    )


@app.get("/download/<name>")
def download_file(name: str):
    need = require_login()
    if need:
        return need
    path = safe_name(name)
    if not path:
        return "文件不存在", 404
    return send_file(
        path,
        as_attachment=True,
        download_name=path.name,
        mimetype="text/plain; charset=utf-8",
    )


@app.get("/download/account.txt")
def download_account_row():
    need = require_login()
    if need:
        return need
    key = request.args.get("key") or request.args.get("email") or ""
    detail = get_account_row_detail(key)
    if not detail.get("ok"):
        return "账号不存在", 404
    row = detail.get("row") or {}
    body = str(row.get("raw") or "").strip()
    if not body:
        body = "\n".join(detail.get("logs") or [])
    if body and not body.endswith("\n"):
        body += "\n"
    email = safe_filename_part(row.get("email") or "account")
    return Response(
        body,
        mimetype="text/plain; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{email}.txt"'},
    )


@app.get("/api/account/log")
def api_account_log():
    need = require_login()
    if need:
        return need
    key = request.args.get("key") or request.args.get("email") or ""
    detail = get_account_row_detail(key)
    status = 200 if detail.get("ok") else 404
    return jsonify(detail), status


def _merged_account_infos() -> List[dict]:
    seen = set()
    items = []
    for _, line in collect_all_accounts():
        raw = str(line or "").strip()
        if not raw or raw in seen:
            continue
        seen.add(raw)
        parts = raw.split("----")
        if len(parts) >= 3:
            email = parts[0].strip()
            password = REPLACE_ME
            sso = "----".join(parts[2:]).strip()
        elif len(parts) == 2:
            email = parts[0].strip()
            password = ""
            sso = parts[1].strip()
        else:
            email = ""
            password = ""
            sso = raw
        items.append({"email": email, "password": password, "sso": sso, "raw": raw})
    return items


def _sso_export_key(info: dict) -> str:
    sso = normalize_sso(info.get("sso") or "")
    if sso:
        return sso_fingerprint(sso)
    raw = str(info.get("raw") or "").strip()
    if raw:
        return hashlib.sha256(("raw:" + raw).encode("utf-8")).hexdigest()
    return ""


def exportable_sso_infos() -> List[dict]:
    """Current export pool after excluding fingerprints already exported."""
    with _sso_export_lock:
        done = set(_sso_export_done)
    out = []
    for info in _merged_account_infos():
        fp = _sso_export_key(info)
        if fp and fp in done:
            continue
        info["fp"] = fp
        out.append(info)
    return out


def exportable_sso_count() -> int:
    return len(exportable_sso_infos())


def _normalize_sso_export_mode(value: str) -> str:
    mode = str(value or "").strip().lower()
    if mode in {"email_sso", "email-sso", "email+sso", "email"}:
        return "email_sso"
    if mode in {"sso", "tail", "raw"}:
        return "sso"
    return "full"


def _format_sso_export_line(info: dict, mode: str) -> str:
    email = str(info.get("email") or "").strip()
    password = REPLACE_ME"password") or "").strip()
    sso = str(info.get("sso") or "").strip()
    raw = str(info.get("raw") or "").strip()
    if mode == "sso":
        return sso or raw
    if mode == "email_sso":
        if email and sso:
            return f"{email}----{sso}"
        return sso or raw
    if email or password or sso:
        return f"{email}----{password}----{sso}"
    return raw


def _parse_export_count(value: Optional[str]) -> Optional[int]:
    try:
        if value is None:
            return None
        count = int(str(value).strip())
    except Exception:
        return None
    return count if count > 0 else None


def _bounded_export_count(value: Optional[str], default: int = MAX_EXPORT_COUNT) -> int:
    parsed = _parse_export_count(value)
    if parsed is None:
        parsed = default
    return max(1, min(parsed, MAX_EXPORT_COUNT))


@app.get("/download/sso.txt")
def download_sso_txt():
    """导出 SSO 账号包，支持按数量和格式筛选。"""
    need = require_login()
    if need:
        return need
    count = _bounded_export_count(request.args.get("count") or request.args.get("limit"))
    mode = _normalize_sso_export_mode(request.args.get("format") or request.args.get("mode"))
    with _sso_export_lock:
        pending = []
        for info in _merged_account_infos():
            fp = _sso_export_key(info)
            if fp and fp in _sso_export_done:
                continue
            info["fp"] = fp
            pending.append(info)
        if count is not None:
            pending = pending[:count]
        body_lines = [_format_sso_export_line(info, mode) for info in pending]
        exported_fps = [str(info.get("fp") or "") for info in pending if info.get("fp")]
        if exported_fps:
            stamp = datetime.now().isoformat(timespec="seconds")
            for fp in exported_fps:
                _sso_export_done.add(fp)
                save_export_index_item(
                    fp,
                    {
                        "at": stamp,
                        "mode": mode,
                        "count": len(body_lines),
                    },
                )
    body = "\n".join(body_lines) + ("\n" if body_lines else "")
    suffix = len(body_lines)
    fname = f"sso_{mode}_{suffix}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.txt"
    return Response(
        body,
        mimetype="text/plain; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


@app.get("/download/merged.txt")
def download_merged():
    """兼容旧链接 → 同 SSO txt"""
    return download_sso_txt()


def list_protocol_sso_values() -> List[str]:
    """Read the plain SSO copies emitted by protocol registration."""
    values: List[str] = []
    seen: Set[str] = set()
    for path in sorted(
        BASE_DIR.glob("sso_protocol_*.txt"),
        key=lambda p: p.stat().st_mtime,
    ):
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except Exception:
            continue
        for line in lines:
            token = REPLACE_ME or "").strip())
            if not token:
                REPLACE_ME
            fp = sso_fingerprint(token)
            if fp in seen:
                continue
            seen.add(fp)
            values.append(token)
    return values


@app.get("/download/sso-protocol.txt")
def download_protocol_sso_txt():
    """Download the original SSO copy produced by protocol registration."""
    need = require_login()
    if need:
        return need
    count = _bounded_export_count(request.args.get("count") or request.args.get("limit"))
    values = list_protocol_sso_values()[:count]
    body = "\n".join(values) + ("\n" if values else "")
    fname = f"sso_protocol_{len(values)}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.txt"
    return Response(
        body,
        mimetype="text/plain; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


@app.get("/download/all.zip")
def download_zip():
    need = require_login()
    if need:
        return need
    buf = io.BytesIO()
    files = list_account_files()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        if not files:
            zf.writestr("README.txt", "暂无 accounts_*.txt\n")
        for p in files:
            zf.write(p, arcname=p.name)
        seen = set()
        merged = []
        for _, line in collect_all_accounts():
            if line not in seen:
                seen.add(line)
                merged.append(line)
        zf.writestr(
            "accounts_merged_all.txt",
            "\n".join(merged) + ("\n" if merged else ""),
        )
    buf.seek(0)
    fname = f"accounts_all_{datetime.now().strftime('%Y%m%d_%H%M%S')}.zip"
    return send_file(
        buf, as_attachment=True, download_name=fname, mimetype="application/zip"
    )


@app.get("/download/accounts.json")
def download_accounts_json():
    """All accounts as one JSON array (email/password/sso)."""
    need = require_login()
    if need:
        return need
    accounts = unique_accounts()
    body = json.dumps(accounts, ensure_ascii=False, indent=2) + "\n"
    fname = f"accounts_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    return Response(
        body,
        mimetype="application/json; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


@app.get("/download/console.json")
def download_console_json():
    """grok2api Grok Console SSO import document for current panel accounts."""
    need = require_login()
    if need:
        return need
    count = _bounded_export_count(request.args.get("count") or request.args.get("limit"))
    accounts = load_console_protocol_accounts(active_only=True)[:count]
    body = json.dumps(
        {"provider": "grok_console", "accounts": accounts},
        ensure_ascii=False,
        indent=2,
    ) + "\n"
    fname = f"grok_console_{len(accounts)}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    return Response(
        body,
        mimetype="application/json; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


@app.get("/download/cpa.zip")
def download_cpa_zip():
    """主接口 2：当前面板账号对应的 CPA JSON（auth_kind=oauth）。"""
    need = require_login()
    if need:
        return need
    # 只打包面板当前账号对应的 CPA，删掉的不会再进包
    files = list_active_cpa_files()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        readme = (
            "Grok Register → 真 CPA (CLIProxyAPI) JSON\n"
            "====================================\n\n"
            "1) 每个 xai-*.json 是 OAuth 凭证（access_token + refresh_token）。\n"
            "2) auth_kind=oauth，可直接放进 CLIProxyAPI auth-dir。\n"
            "3) 仅包含当前面板账号列表中的号（删除后不会再进此包）。\n"
            "4) all.json 为全部账号数组。\n"
            "5) 若 zip 为空：先注册/上传，或点「补转未转换 CPA」。\n"
        )
        zf.writestr("README.txt", readme)
        all_entries = []
        for i, p in enumerate(files, 1):
            try:
                raw = p.read_text(encoding="utf-8")
                obj = json.loads(raw)
                all_entries.append(obj)
                # keep original filename
                zf.writestr(p.name, raw if raw.endswith("\n") else raw + "\n")
            except Exception as e:
                zf.writestr(f"BAD-{p.name}.txt", str(e))
        zf.writestr(
            "all.json",
            json.dumps(all_entries, ensure_ascii=False, indent=2) + "\n",
        )
        if not files:
            zf.writestr(
                "EMPTY.txt",
                "暂无当前面板账号的 CPA 文件。注册/上传成功后会自动转换，"
                "或点击面板「补转未转换 CPA」。\n",
            )
    buf.seek(0)
    fname = f"cpa_oauth_{datetime.now().strftime('%Y%m%d_%H%M%S')}.zip"
    return send_file(
        buf, as_attachment=True, download_name=fname, mimetype="application/zip"
    )


def _load_cpa_entries_for_sub2() -> Tuple[List[dict], List[str]]:
    """Read CPA JSON for current panel accounts only. No re-OAuth."""
    entries: List[dict] = []
    name_hints: List[str] = []
    for p in list_active_cpa_files():
        try:
            obj = json.loads(p.read_text(encoding="utf-8"))
            if not isinstance(obj, dict):
                continue
            entries.append(obj)
            # xai-email.json → email hint; strip optional -fingerprint suffix
            stem = p.stem
            hint = stem[4:] if stem.lower().startswith("xai-") else stem
            name_hints.append(hint or "")
        except Exception:
            continue
    return entries, name_hints


def _fallback_sub2_payload(cpa_entries: List[dict], name_hints: List[str]) -> dict:
    """If sso2cpa_core import failed, still build a minimal sub2api-data package."""
    accounts: List[dict] = []
    for i, cpa in enumerate(cpa_entries):
        if not isinstance(cpa, dict):
            continue
        access = str(cpa.get("access_token") or "").strip()
        refresh = str(cpa.get("refresh_token") or "").strip()
        if not access and not refresh:
            continue
        email = str(cpa.get("email") or "").strip()
        sub = str(cpa.get("sub") or "").strip()
        hint = name_hints[i] if i < len(name_hints) else ""
        name = hint or email or sub or "grok-oauth"
        expires_at = str(cpa.get("expires_at") or cpa.get("expired") or "").strip()
        if not expires_at:
            expires_at = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")
        creds = {
            "access_token": access,
            "expires_at": expires_at,
            "base_url": str(cpa.get("base_url") or "https://example.com").strip(),
        }
        if refresh:
            creds["refresh_token"] = refresh
        token_type = str(cpa.get("token_type") or "Bearer").strip()
        if token_type:
            creds["token_type"] = token_type
        for k in ("id_token", "email", "sub", "client_id", "scope"):
            v = str(cpa.get(k) or "").strip()
            if v:
                creds[k] = v
        accounts.append(
            {
                "name": name,
                "platform": "grok",
                "type": "oauth",
                "credentials": creds,
                "concurrency": 1,
                "priority": 50,
            }
        )
    return {
        "type": "sub2api-data",
        "version": 1,
        "exported_at": datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"),
        "proxies": [],
        "accounts": accounts,
    }


def _build_sub2_accounts(
    cpa_entries: List[dict], name_hints: List[str]
) -> List[dict]:
    """Map CPA entries → Sub2 DataAccount list (no re-OAuth)."""
    if build_sub2_payload is not None:
        payload = build_sub2_payload(cpa_entries, name_hints=name_hints)
        return list(payload.get("accounts") or [])
    payload = _fallback_sub2_payload(cpa_entries, name_hints)
    return list(payload.get("accounts") or [])


def _sub2_package(accounts: List[dict]) -> dict:
    """Official Sub2API import wrapper around account list."""
    if build_sub2_payload is not None:
        # reuse core helper for type/version/exported_at; pass empty CPA list
        # then inject accounts (avoids re-mapping)
        base = build_sub2_payload([])
        base["accounts"] = accounts
        return base
    return {
        "type": "sub2api-data",
        "version": 1,
        "exported_at": datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"),
        "proxies": [],
        "accounts": accounts,
    }


def _sub2_safe_arcname(name: str, used: Set[str]) -> str:
    """Unique zip member name: grok-{name}.json"""
    base = cpa_safe_filename(name or "grok-oauth")
    fname = f"grok-{base}.json"
    if fname not in used:
        used.add(fname)
        return fname
    i = 2
    while True:
        alt = f"grok-{base}-{i}.json"
        if alt not in used:
            used.add(alt)
            return alt
        i += 1


@app.get("/download/sub2.zip")
def download_sub2_zip():
    """主接口 3：Sub2API 官方导入包 ZIP（对齐 CPA zip 结构）。

    从已转换的 CPA JSON 现场映射，不重新注册/换票。

    zip 内容：
      README.txt
      grok-*.json     — 每个账号一份完整 sub2api-data（可单独导入）
      all.json        — 全部账号合集（推荐一键导入）
      EMPTY.txt       — 无账号时的说明
    """
    need = require_login()
    if need:
        return need
    cpa_entries, name_hints = _load_cpa_entries_for_sub2()
    accounts = _build_sub2_accounts(cpa_entries, name_hints)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        readme = (
            "Grok Register → Sub2API 官方导入包 (sub2api-data)\n"
            "================================================\n\n"
            "1) all.json：全部账号合集，推荐直接导入 Sub2API。\n"
            "   管理后台 → 账号 → 导入数据 → 上传 all.json\n"
            "2) grok-*.json：每个账号一份完整 sub2api-data（也可单独导入）。\n"
            "3) type=sub2api-data / version=1 / platform=grok / type=oauth\n"
            "4) 仅映射当前面板账号对应的 CPA，删除后不会再进此包。\n"
            "5) proxies 为空；导入后请在 Sub2API 里绑定分组/代理。\n"
            "6) 若 zip 为空：先注册/上传并等待 CPA 转换完成。\n"
        )
        zf.writestr("README.txt", readme)

        used_names: Set[str] = set()
        for acc in accounts:
            try:
                single = _sub2_package([acc])
                raw = json.dumps(single, ensure_ascii=False, indent=2) + "\n"
                arc = _sub2_safe_arcname(str(acc.get("name") or ""), used_names)
                zf.writestr(arc, raw)
            except Exception as e:
                bad = _sub2_safe_arcname(
                    f"BAD-{acc.get('name') or 'unknown'}", used_names
                )
                zf.writestr(bad.replace(".json", ".txt"), str(e))

        all_pkg = _sub2_package(accounts)
        zf.writestr(
            "all.json",
            json.dumps(all_pkg, ensure_ascii=False, indent=2) + "\n",
        )

        if not accounts:
            zf.writestr(
                "EMPTY.txt",
                "暂无当前面板账号的 CPA。注册/上传成功并转换后，再点「下载 Sub2」。\n",
            )

    buf.seek(0)
    fname = f"sub2api_data_{datetime.now().strftime('%Y%m%d_%H%M%S')}.zip"
    return send_file(
        buf, as_attachment=True, download_name=fname, mimetype="application/zip"
    )


@app.get("/download/sub2.json")
def download_sub2_json():
    """兼容旧链接：返回 all 合集 JSON（等同 zip 内 all.json）。"""
    need = require_login()
    if need:
        return need
    cpa_entries, name_hints = _load_cpa_entries_for_sub2()
    accounts = _build_sub2_accounts(cpa_entries, name_hints)
    payload = _sub2_package(accounts)
    body = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    fname = f"sub2api_data_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    return Response(
        body,
        mimetype="application/json; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


@app.get("/download/grok2api.json")
def download_grok2api_json():
    need = require_login()
    if need:
        return need
    body = (
        json.dumps(to_grok2api_pool(unique_accounts()), ensure_ascii=False, indent=2)
        + "\n"
    )
    fname = f"grok2api_pool_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    return Response(
        body,
        mimetype="application/json; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


@app.get("/api/accounts")
def api_accounts():
    need = require_login()
    if need:
        return need
    data = []
    for source, line in collect_all_accounts():
        info = parse_line(line)
        info["source"] = source
        data.append(info)
    return jsonify(
        {
            "count": len(data),
            "files": [p.name for p in list_account_files()],
            "accounts": data,
        }
    )


@app.get("/api/nodes")
def api_nodes():
    need = require_login()
    if need:
        return need
    return jsonify(clash_list_nodes())


@app.post("/api/nodes/select")
def api_nodes_select():
    need = require_login()
    if need:
        return need
    data = request.get_json(force=True, silent=True) or {}
    node = str(data.get("node") or "").strip()
    if not node:
        return jsonify({"ok": False, "error": "node required"}), 400
    ok, msg = clash_set_node(node)
    if not ok:
        return jsonify({"ok": False, "error": msg}), 400
    return jsonify({"ok": True, "message": msg, "exit": clash_exit_ip()})


@app.get("/api/clash/status")
def api_clash_status():
    need = require_login()
    if need:
        return need
    return jsonify(clash_status_payload())


@app.post("/api/clash/settings")
def api_clash_settings():
    need = require_login()
    if need:
        return need
    data = request.get_json(force=True, silent=True) or {}
    try:
        mixed = data.get("mixed_port")
        mixed_port = int(mixed) if mixed not in (None, "") else None
    except Exception:
        return jsonify({"ok": False, "error": "mixed_port invalid"}), 400
    try:
        st = save_clash_settings(
            subscription=data.get("subscription") if "subscription" in data else None,
            api=data.get("api") if "api" in data else None,
            secret=REPLACE_ME"secret") if "secret" in data else None,
            mixed_port=mixed_port,
            use_embedded=data.get("use_embedded") if "use_embedded" in data else None,
        )
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 400
    payload = clash_status_payload()
    payload["message"] = "Clash 设置已保存"
    payload["settings"].update(
        {
            "subscription": st["subscription"],
            "api": st["api"],
            "secret": st["secret"],
            "mixed_port": st["mixed_port"],
            "proxy": st["proxy"],
            "use_embedded": st["use_embedded"],
        }
    )
    return jsonify(payload)


@app.post("/api/clash/update")
def api_clash_update():
    """Save subscription, start embedded mihomo if needed, force provider refresh."""
    need = require_login()
    if need:
        return need
    data = request.get_json(force=True, silent=True) or {}
    sub = str(data.get("subscription") or "").strip()
    if not sub:
        sub = clash_settings().get("subscription") or ""
    if not sub:
        return jsonify({"ok": False, "error": "请先填写订阅链接"}), 400

    try:
        mixed = data.get("mixed_port")
        mixed_port = int(mixed) if mixed not in (None, "") else None
    except Exception:
        mixed_port = None

    try:
        st = save_clash_settings(
            subscription=sub,
            api=data.get("api") if data.get("api") else None,
            secret=REPLACE_ME"secret") if "secret" in data else None,
            mixed_port=mixed_port,
            use_embedded=data.get("use_embedded") if "use_embedded" in data else None,
        )
    except Exception as e:
        return jsonify({"ok": False, "error": f"保存设置失败: {e}"}), 400

    log_line(f"[Clash] 更新订阅… embedded={st['use_embedded']} api={st['api']}")

    if not _CLASH_MGR_OK or _clash_mgr is None:
        return jsonify(
            {
                "ok": False,
                "error": f"clash_manager 不可用: {_CLASH_MGR_ERR}",
                "hint": "请确认 lib/clash_manager.py 与 PyYAML 已安装",
            }
        ), 500

    try:
        result = _clash_mgr.update_subscription(
            st["subscription"],
            api=st["api"],
            secret=st["secret"],
            mixed_port=st["mixed_port"],
            use_embedded=bool(st["use_embedded"]),
        )
    except Exception as e:
        log_line(f"[Clash] 更新失败: {e}")
        return jsonify({"ok": False, "error": str(e)}), 500

    if result.get("ok"):
        try:
            proxy = f"http://127.0.0.1:{st['mixed_port']}"
            save_clash_settings(proxy=proxy)
            os.environ["GROK_PROXY"] = proxy
        except Exception:
            pass
        log_line(result.get("message") or "[Clash] 订阅已更新")
        if result.get("nodes", {}).get("count"):
            log_line(f"[Clash] 节点数: {result['nodes']['count']}")
    else:
        log_line(f"[Clash] 更新失败: {result.get('error')}")

    payload = clash_status_payload()
    payload["ok"] = bool(result.get("ok"))
    payload["message"] = result.get("message") or result.get("error") or ""
    payload["updated_providers"] = result.get("updated_providers") or []
    payload["provider_errors"] = result.get("provider_errors") or []
    payload["started"] = result.get("started")
    if result.get("nodes"):
        payload["nodes"] = result["nodes"]
    if not result.get("ok"):
        payload["error"] = result.get("error") or "更新失败"
        return jsonify(payload), 400
    return jsonify(payload)


@app.get("/api/clash/exit")
def api_clash_exit():
    need = require_login()
    if need:
        return need
    return jsonify({"ok": True, "exit": clash_exit_ip(), "proxy": clash_settings().get("proxy")})


@app.post("/api/clash/delay")
def api_clash_delay():
    """Batch or single-node delay test."""
    need = require_login()
    if need:
        return need
    if not _CLASH_MGR_OK or _clash_mgr is None:
        return jsonify({"ok": False, "error": f"clash_manager 不可用: {_CLASH_MGR_ERR}"}), 500
    data = request.get_json(force=True, silent=True) or {}
    st = clash_settings()
    name = str(data.get("node") or data.get("name") or "").strip()
    names = data.get("names") or data.get("nodes") or None
    if isinstance(names, str):
        names = [names]
    try:
        timeout_ms = int(data.get("timeout") or data.get("timeout_ms") or 4000)
    except Exception:
        timeout_ms = 4000
    timeout_ms = max(1000, min(timeout_ms, 15000))

    log_line("[Clash] 开始延迟测试…")
    try:
        if name and not names:
            one = _clash_mgr.test_node_delay(
                name, api=st["api"], secret=st["secret"], timeout_ms=timeout_ms
            )
            nodes = _clash_mgr.list_nodes(api=st["api"], secret=st["secret"])
            for n in nodes.get("nodes") or []:
                if n.get("name") == name:
                    n["delay"] = int(one.get("delay") or 0)
            payload = clash_status_payload()
            payload["nodes"] = nodes
            payload["result"] = one
            payload["ok"] = True
            payload["message"] = f"{name}: {one.get('message') or one.get('delay')}"
            log_line(f"[Clash] 延迟 {name}: {one.get('delay')}ms")
            return jsonify(payload)

        result = _clash_mgr.test_nodes_delay(
            names,
            api=st["api"],
            secret=st["secret"],
            timeout_ms=timeout_ms,
            prefer_provider_health=not bool(names),
        )
    except Exception as e:
        log_line(f"[Clash] 延迟测试失败: {e}")
        return jsonify({"ok": False, "error": str(e)}), 500

    payload = clash_status_payload()
    if result.get("nodes"):
        payload["nodes"] = result["nodes"]
    payload["ok"] = bool(result.get("ok"))
    payload["message"] = result.get("message") or result.get("error") or ""
    payload["alive"] = result.get("alive")
    payload["dead"] = result.get("dead")
    payload["results"] = result.get("results") or []
    log_line(payload["message"] or "[Clash] 延迟测试结束")
    if not result.get("ok"):
        payload["error"] = result.get("error") or "测试失败"
        return jsonify(payload), 400
    return jsonify(payload)


@app.get("/api/clash/nodes")
def api_clash_nodes():
    need = require_login()
    if need:
        return need
    return jsonify(clash_list_nodes())


@app.post("/api/clash/start")
def api_clash_start():
    need = require_login()
    if need:
        return need
    if not _CLASH_MGR_OK or _clash_mgr is None:
        return jsonify({"ok": False, "error": f"clash_manager 不可用: {_CLASH_MGR_ERR}"}), 500
    st = clash_settings()
    result = _clash_mgr.start_embedded(
        st.get("subscription") or "",
        mixed_port=st["mixed_port"],
        api=st["api"],
        secret=st["secret"],
        force_restart=bool((request.get_json(force=True, silent=True) or {}).get("force")),
    )
    if result.get("ok"):
        log_line(f"[Clash] {result.get('message')}")
        try:
            save_clash_settings(proxy=f"http://127.0.0.1:{st['mixed_port']}")
        except Exception:
            pass
    payload = clash_status_payload()
    payload.update(result)
    return jsonify(payload), (200 if result.get("ok") else 400)


@app.post("/api/clash/stop")
def api_clash_stop():
    need = require_login()
    if need:
        return need
    if not _CLASH_MGR_OK or _clash_mgr is None:
        return jsonify({"ok": False, "error": f"clash_manager 不可用: {_CLASH_MGR_ERR}"}), 500
    msg = _clash_mgr.stop_embedded()
    log_line(f"[Clash] {msg}")
    return jsonify({"ok": True, "message": msg, **clash_status_payload()})




@app.post("/api/accounts/delete")
def api_accounts_delete():
    """Delete selected account rows or whole accounts_*.txt files."""
    need = require_login()
    if need:
        return need
    data = request.get_json(force=True, silent=True) or {}
    rows = data.get("rows") or data.get("accounts") or []
    if isinstance(rows, dict):
        rows = [rows]
    if isinstance(rows, list) and rows:
        deleted_rows = 0
        touched_files: Set[str] = set()
        errors: List[str] = []
        for item in rows:
            if not isinstance(item, dict):
                continue
            source = str(item.get("source_file") or item.get("source") or "").strip()
            raw = str(item.get("raw") or "").strip()
            email = str(item.get("email") or "").strip().lower()
            path = safe_name(source)
            if not path:
                errors.append(f"{source or email}: 来源文件不存在")
                continue
            lines = read_account_lines(path)
            if not lines:
                errors.append(f"{source}: 文件为空")
                continue
            kept = []
            removed = 0
            for line in lines:
                parsed = parse_line(line)
                line_email = str(parsed.get("email") or "").strip().lower()
                if (raw and line == raw) or (email and line_email == email):
                    removed += 1
                    continue
                kept.append(line)
            if not removed:
                errors.append(f"{source}: 未找到 {email or raw[:32]}")
                continue
            try:
                if kept:
                    path.write_text("\n".join(kept) + "\n", encoding="utf-8")
                else:
                    path.unlink()
                deleted_rows += removed
                touched_files.add(path.name)
                log_line(f"[*] 已删除账号行: {email or raw[:32]} ({path.name})")
            except Exception as e:
                errors.append(f"{source}: {e}")

        pruned = prune_orphan_cpa() if deleted_rows else 0
        return jsonify(
            {
                "ok": deleted_rows > 0,
                "deleted_rows": deleted_rows,
                "touched_files": sorted(touched_files),
                "errors": errors,
                "cpa_pruned": pruned,
                "message": f"已删除 {deleted_rows} 条账号"
                + (f"，清理 CPA {pruned}" if pruned else "")
                + (f"，错误 {len(errors)}" if errors else ""),
            }
        ), (200 if deleted_rows > 0 else 400)

    names = data.get("files") or data.get("names") or []
    if isinstance(names, str):
        names = [names]
    if not isinstance(names, list) or not names:
        return jsonify({"ok": False, "error": "files required"}), 400

    deleted = []
    missing = []
    errors = []
    for name in names:
        name = str(name or "").strip()
        path = safe_name(name)
        if not path:
            missing.append(name)
            continue
        try:
            path.unlink()
            deleted.append(path.name)
            log_line(f"[*] 已删除账号文件: {path.name}")
        except Exception as e:
            errors.append(f"{name}: {e}")

    pruned = 0
    if deleted:
        # 同步清掉已不在面板里的 CPA，保证下载数量 = 面板当前数量
        pruned = prune_orphan_cpa()
        if pruned:
            log_line(f"[*] 已清理无主账号的 CPA 文件: {pruned} 个")

    if not deleted and errors:
        return jsonify({"ok": False, "error": "; ".join(errors)}), 400
    return jsonify(
        {
            "ok": True,
            "deleted": deleted,
            "missing": missing,
            "errors": errors,
            "cpa_pruned": pruned,
            "message": f"已删除 {len(deleted)} 个账号文件"
            + (f"，清理 CPA {pruned}" if pruned else "")
            + (f"，跳过 {len(missing)}" if missing else ""),
        }
    )


@app.get("/api/config/email")
def api_get_email_config():
    need = require_login()
    if need:
        return need
    return jsonify({"ok": True, "email": email_config_public()})


@app.post("/api/config/email")
def api_set_email_config():
    need = require_login()
    if need:
        return need
    data = request.get_json(force=True, silent=True) or {}
    try:
        email = apply_email_config_from_ui(data)
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 400
    return jsonify({"ok": True, "message": "邮箱设置已保存", "email": email})


@app.get("/api/mailboxes")
def api_mailboxes():
    need = require_login()
    if need:
        return need
    all_records = _load_all_mailbox_records()
    mailbox_page_size_options = [10, 20, 50, 100]
    try:
        page_size = int(request.args.get("mail_page_size", "20"))
    except (TypeError, ValueError):
        page_size = 20
    if page_size not in mailbox_page_size_options:
        page_size = 20
    try:
        page = int(request.args.get("mail_page", "1"))
    except (TypeError, ValueError):
        page = 1
    page, total_pages, records = paginate_rows(
        all_records,
        page=page,
        page_size=page_size,
    )
    with _icloud_check_lock:
        icloud_check = dict(_icloud_check_job)
    with _microsoft_check_lock:
        microsoft_check = dict(_microsoft_check_job)
    return jsonify(
        {
            "ok": True,
            "records": records,
            "total": len(all_records),
            "page": page,
            "page_size": page_size,
            "total_pages": total_pages,
            "check": {
                "icloud": icloud_check,
                "microsoft": microsoft_check,
            },
        }
    )


@app.post("/api/mailboxes/import")
def api_mailboxes_import():
    need = require_login()
    if need:
        return need
    if _ICloudMailbox is None or _MicrosoftMailbox is None:
        return jsonify(
            {
                "ok": False,
                "error": f"邮箱模块不可用: iCloud={_ICLOUD_IMPORT_ERR}; Microsoft={_MICROSOFT_IMPORT_ERR}",
            }
        ), 500
    upload = request.files.get("file")
    if upload is None:
        return jsonify({"ok": False, "error": "请上传 txt 或 csv 邮箱池文件"}), 400
    raw = upload.read()
    if not raw:
        return jsonify({"ok": False, "error": "文件为空"}), 400
    if len(raw) > 30 * 1024 * 1024:
        return jsonify({"ok": False, "error": "文件过大（最大 30MB）"}), 400

    microsoft: List[dict] = []
    icloud: List[dict] = []
    invalid = 0
    seen = set()
    for line in raw.decode("utf-8-sig", errors="replace").splitlines():
        raw_line = str(line or "").strip()
        if not raw_line or raw_line.startswith("#"):
            continue
        record = _MicrosoftMailbox.parse_pool_line(raw_line)
        provider = "microsoft" if record else ""
        if not record:
            record = _ICloudMailbox.parse_pool_line(raw_line)
            if record and _mailbox_provider_from_email(record.get("email")) == "icloud":
                provider = "icloud"
            else:
                record = None
        if not record:
            invalid += 1
            continue
        key = str(record.get("email") or "").strip().lower()
        if not key or key in seen:
            continue
        seen.add(key)
        record["provider_id"] = provider
        (microsoft if provider == "microsoft" else icloud).append(record)

    if not microsoft and not icloud:
        return jsonify(
            {
                "ok": False,
                "error": "没有解析到有效邮箱。Microsoft 使用 email----password----client_id----refresh_token；iCloud 使用 email----App专用密码 或三段格式",
                "invalid": invalid,
            }
        ), 400

    now = _format_beijing_time(datetime.now(timezone.utc))
    imported_counts = {"microsoft": 0, "icloud": 0}
    duplicate_counts = {"microsoft": 0, "icloud": 0}

    microsoft_registry = _load_microsoft_registry()
    microsoft_by_email = {
        str(item.get("email") or "").strip().lower(): item
        for item in microsoft_registry
    }
    microsoft_lines = []
    for record in microsoft:
        key = record["email"].lower()
        microsoft_lines.append(
            "----".join(
                [
                    record["email"],
                    record["password"],
                    record["client_id"],
                    record["refresh_token"],
                ]
            )
        )
        item = microsoft_by_email.get(key)
        if item is None:
            item = {
                "id": hashlib.sha256(key.encode("utf-8")).hexdigest()[:16],
                "email": record["email"],
                "password": record["password"],
                "client_id": record["client_id"],
                "refresh_token": record["refresh_token"],
                "status": "pending",
                "message_count": 0,
                "imported_at": now,
                "last_check": "",
                "last_error": "",
                "last_message_at": "",
            }
            microsoft_registry.append(item)
            microsoft_by_email[key] = item
            imported_counts["microsoft"] += 1
        else:
            duplicate_counts["microsoft"] += 1
            item.update(
                {
                    "password": record["password"],
                    "client_id": record["client_id"],
                    "refresh_token": record["refresh_token"],
                    "status": "pending",
                    "last_error": "",
                }
            )
    if microsoft_lines:
        _append_pool_lines(
            Path(_microsoft_config()["pool_file"]).expanduser().resolve(),
            microsoft_lines,
        )
    _save_microsoft_registry(microsoft_registry)

    icloud_registry = _load_icloud_registry()
    icloud_by_email = {
        str(item.get("email") or "").strip().lower(): item
        for item in icloud_registry
    }
    icloud_lines = []
    for record in icloud:
        key = record["email"].lower()
        imap_user = record.get("imap_user") or record["email"]
        icloud_lines.append(
            f"{record['email']}----{record['password']}"
            + (f"----{imap_user}" if imap_user != record["email"] else "")
        )
        item = icloud_by_email.get(key)
        if item is None:
            item = {
                "id": hashlib.sha256(key.encode("utf-8")).hexdigest()[:16],
                "email": record["email"],
                "password": record["password"],
                "imap_user": imap_user,
                "status": "pending",
                "message_count": 0,
                "imported_at": now,
                "last_check": "",
                "last_error": "",
                "last_message_at": "",
            }
            icloud_registry.append(item)
            icloud_by_email[key] = item
            imported_counts["icloud"] += 1
        else:
            duplicate_counts["icloud"] += 1
            item.update(
                {
                    "password": record["password"],
                    "imap_user": imap_user,
                    "status": "pending",
                    "last_error": "",
                }
            )
    if icloud_lines:
        _append_pool_lines(
            Path(_icloud_config()["pool_file"]).expanduser().resolve(),
            icloud_lines,
        )
    _save_icloud_registry(icloud_registry)

    microsoft_emails = [item["email"] for item in microsoft]
    icloud_emails = [item["email"] for item in icloud]
    if microsoft_emails:
        _start_mailbox_check("microsoft", microsoft_emails)
    if icloud_emails:
        _start_mailbox_check("icloud", icloud_emails)

    total_imported = imported_counts["microsoft"] + imported_counts["icloud"]
    return jsonify(
        {
            "ok": True,
            "parsed": len(microsoft) + len(icloud),
            "imported": total_imported,
            "duplicates": duplicate_counts["microsoft"] + duplicate_counts["icloud"],
            "invalid": invalid,
            "by_provider": {
                "microsoft": {
                    "parsed": len(microsoft),
                    "imported": imported_counts["microsoft"],
                    "duplicates": duplicate_counts["microsoft"],
                },
                "icloud": {
                    "parsed": len(icloud),
                    "imported": imported_counts["icloud"],
                    "duplicates": duplicate_counts["icloud"],
                },
            },
            "message": (
                f"已识别 Microsoft {len(microsoft)} 个、iCloud {len(icloud)} 个；"
                f"新增 {total_imported} 个，正在分别检测"
            ),
        }
    )


@app.post("/api/mailboxes/check")
def api_mailboxes_check():
    need = require_login()
    if need:
        return need
    data = request.get_json(force=True, silent=True) or {}
    provider = str(data.get("provider") or "").strip().lower()
    emails = data.get("emails") or []
    if isinstance(emails, str):
        emails = [emails]
    if not isinstance(emails, list):
        emails = []
    targets = [provider] if provider in {"microsoft", "icloud"} else ["microsoft", "icloud"]
    started = []
    for target in targets:
        records = _load_microsoft_registry() if target == "microsoft" else _load_icloud_registry()
        known = {
            str(item.get("email") or "").strip().lower()
            for item in records
            if str(item.get("email") or "").strip()
        }
        requested = [
            str(email or "").strip()
            for email in emails
            if str(email or "").strip().lower() in known
        ]
        if emails and not requested:
            continue
        if not requested:
            requested = [
                str(item.get("email") or "").strip()
                for item in records
                if str(item.get("email") or "").strip()
            ]
        if not requested:
            continue
        lock = _microsoft_check_lock if target == "microsoft" else _icloud_check_lock
        job = _microsoft_check_job if target == "microsoft" else _icloud_check_job
        with lock:
            if job.get("running"):
                continue
        _start_mailbox_check(target, requested)
        started.append(f"{target}:{len(requested)}")
    if not started:
        return jsonify({"ok": False, "error": "没有可启动的邮箱检测任务"}), 409
    return jsonify({"ok": True, "message": "已开始检测 " + "、".join(started)})


@app.get("/api/mailboxes/messages")
def api_mailboxes_messages():
    need = require_login()
    if need:
        return need
    provider = str(request.args.get("provider") or "").strip().lower()
    email = str(request.args.get("email") or "").strip()
    try:
        limit = max(1, min(int(request.args.get("limit", "20")), 100))
    except (TypeError, ValueError):
        limit = 20
    summary_only = str(request.args.get("summary") or "").strip().lower() not in {
        "0",
        "false",
        "no",
    }
    message_id = str(request.args.get("message_id") or "").strip()
    if message_id:
        summary_only = False
        limit = 1
    if provider == "microsoft":
        record = _microsoft_record_for_email(email)
        if record is None:
            return jsonify({"ok": False, "error": "邮箱不存在于 Microsoft 邮箱池"}), 404
        try:
            messages = _microsoft_mailbox().list_record_messages(
                record,
                limit=limit,
                summary_only=summary_only,
                message_id=message_id,
            )
        except Exception as exc:
            _microsoft_update_record(
                email,
                status="invalid",
                last_error=f"取件失败: {exc}",
                last_check=_format_beijing_time(datetime.now(timezone.utc)),
            )
            return jsonify({"ok": False, "error": str(exc)}), 400
        _microsoft_update_record(
            email,
            status="available",
            message_count=len(messages),
            last_check=_format_beijing_time(datetime.now(timezone.utc)),
            last_error="",
        )
        return jsonify(
            {
                "ok": True,
                "email": email,
                "messages": messages,
                "summary": summary_only,
                "detail": bool(message_id),
            }
        )
    record = _icloud_record_for_email(email)
    if record is None:
        return jsonify({"ok": False, "error": "邮箱不存在于 iCloud 邮箱池"}), 404
    try:
        messages = _icloud_mailbox().list_record_messages(record, limit=limit)
    except Exception as exc:
        _icloud_update_record(
            email,
            status="invalid",
            last_error=f"取件失败: {exc}",
            last_check=_format_beijing_time(datetime.now(timezone.utc)),
        )
        return jsonify({"ok": False, "error": str(exc)}), 400
    _icloud_update_record(
        email,
        status="available",
        message_count=len(messages),
        last_check=_format_beijing_time(datetime.now(timezone.utc)),
        last_error="",
    )
    return jsonify({"ok": True, "email": email, "messages": messages})


@app.get("/api/icloud/mailboxes")
def api_icloud_mailboxes():
    need = require_login()
    if need:
        return need
    return jsonify(
        {
            "ok": True,
            "records": [_icloud_public_record(item) for item in _load_icloud_registry()],
            "check": dict(_icloud_check_job),
        }
    )


@app.post("/api/icloud/import")
def api_icloud_import():
    need = require_login()
    if need:
        return need
    if not _ICLOUD_IMPORT_OK or _ICloudMailbox is None:
        return jsonify({"ok": False, "error": f"iCloud 模块不可用: {_ICLOUD_IMPORT_ERR}"}), 500

    upload = request.files.get("file")
    if upload is None:
        return jsonify({"ok": False, "error": "请上传 txt 或 csv 邮箱池文件"}), 400
    raw = upload.read()
    if not raw:
        return jsonify({"ok": False, "error": "文件为空"}), 400
    if len(raw) > 30 * 1024 * 1024:
        return jsonify({"ok": False, "error": "文件过大（最大 30MB）"}), 400

    text = raw.decode("utf-8-sig", errors="replace")
    parsed: List[dict] = []
    invalid = 0
    seen = set()
    for line in text.splitlines():
        raw_line = str(line or "").strip()
        microsoft_record = (
            _MicrosoftMailbox.parse_pool_line(raw_line)
            if _MicrosoftMailbox is not None
            else None
        )
        if microsoft_record:
            invalid += 1
            continue
        record = _ICloudMailbox.parse_pool_line(raw_line)
        if record and _mailbox_provider_from_email(record.get("email")) != "icloud":
            record = None
        if not record:
            if raw_line and not raw_line.startswith("#"):
                invalid += 1
            continue
        key = record["email"].lower()
        if key in seen:
            continue
        seen.add(key)
        parsed.append(record)
    if not parsed:
        return jsonify(
            {
                "ok": False,
                "error": "没有解析到有效邮箱。格式应为 email----App专用密码 或 email----App专用密码----AppleID登录邮箱",
                "invalid": invalid,
            }
        ), 400

    settings = _icloud_config()
    pool_path = Path(settings["pool_file"]).expanduser().resolve()
    pool_path.parent.mkdir(parents=True, exist_ok=True)
    existing_lines = []
    if pool_path.exists():
        existing_lines = pool_path.read_text(
            encoding="utf-8-sig",
            errors="replace",
        ).splitlines()
    existing_emails = {
        item["email"].lower()
        for item in (
            _ICloudMailbox.parse_pool_line(line) for line in existing_lines
        )
        if item
    }
    append_lines = []
    for record in parsed:
        if record["email"].lower() in existing_emails:
            continue
        if record.get("imap_user") and record["imap_user"] != record["email"]:
            append_lines.append(
                f"{record['email']}----{record['password']}----{record['imap_user']}"
            )
        else:
            append_lines.append(f"{record['email']}----{record['password']}")
    if append_lines:
        with pool_path.open("a", encoding="utf-8", newline="\n") as handle:
            if pool_path.stat().st_size:
                handle.write("\n")
            handle.write("\n".join(append_lines) + "\n")

    now = _format_beijing_time(datetime.now(timezone.utc))
    registry = _load_icloud_registry()
    registry_by_email = {
        str(item.get("email") or "").strip().lower(): item for item in registry
    }
    imported = 0
    for record in parsed:
        key = record["email"].lower()
        item = registry_by_email.get(key)
        if item is None:
            item = {
                "id": hashlib.sha256(key.encode("utf-8")).hexdigest()[:16],
                "email": record["email"],
                "password": record["password"],
                "imap_user": record.get("imap_user") or record["email"],
                "status": "pending",
                "message_count": 0,
                "imported_at": now,
                "last_check": "",
                "last_error": "",
                "last_message_at": "",
            }
            registry.append(item)
            registry_by_email[key] = item
            imported += 1
        else:
            item["password"] = record["password"]
            item["imap_user"] = record.get("imap_user") or record["email"]
            item["status"] = "pending"
            item["last_error"] = ""
    _save_icloud_registry(registry)

    emails = [record["email"] for record in parsed]
    with _icloud_check_lock:
        already_running = bool(_icloud_check_job.get("running"))
    if not already_running:
        threading.Thread(
            target=_icloud_run_check,
            args=(emails,),
            name="icloud-import-check",
            daemon=True,
        ).start()

    return jsonify(
        {
            "ok": True,
            "imported": imported,
            "parsed": len(parsed),
            "duplicates": len(parsed) - imported,
            "invalid": invalid,
            "message": f"已导入 {imported} 个 iCloud 邮箱，正在自动检测",
        }
    )


@app.post("/api/icloud/check")
def api_icloud_check():
    need = require_login()
    if need:
        return need
    data = request.get_json(force=True, silent=True) or {}
    emails = data.get("emails") or []
    if isinstance(emails, str):
        emails = [emails]
    if not isinstance(emails, list):
        emails = []
    records = _load_icloud_registry()
    known = {
        str(item.get("email") or "").strip().lower()
        for item in records
        if str(item.get("email") or "").strip()
    }
    requested = [
        str(email or "").strip()
        for email in emails
        if str(email or "").strip().lower() in known
    ]
    if not requested:
        requested = [
            str(item.get("email") or "").strip()
            for item in records
            if str(item.get("email") or "").strip()
        ]
    with _icloud_check_lock:
        if _icloud_check_job.get("running"):
            return jsonify({"ok": False, "error": "检测任务正在进行中"}), 409
    if not requested:
        return jsonify({"ok": False, "error": "邮箱池为空"}), 400
    threading.Thread(
        target=_icloud_run_check,
        args=(requested,),
        name="icloud-manual-check",
        daemon=True,
    ).start()
    return jsonify(
        {
            "ok": True,
            "count": len(requested),
            "message": f"已开始检测 {len(requested)} 个邮箱",
        }
    )


@app.get("/api/icloud/check")
def api_icloud_check_status():
    need = require_login()
    if need:
        return need
    with _icloud_check_lock:
        return jsonify({"ok": True, "check": dict(_icloud_check_job)})


@app.get("/api/icloud/messages")
def api_icloud_messages():
    need = require_login()
    if need:
        return need
    email = str(request.args.get("email") or "").strip()
    record = _icloud_record_for_email(email)
    if record is None:
        return jsonify({"ok": False, "error": "邮箱不存在于 iCloud 邮箱池"}), 404
    try:
        limit = max(1, min(int(request.args.get("limit", "20")), 100))
    except (TypeError, ValueError):
        limit = 20
    try:
        mailbox = _icloud_mailbox()
        messages = mailbox.list_record_messages(record, limit=limit)
    except Exception as exc:
        _icloud_update_record(
            email,
            status="invalid",
            last_error=f"取件失败: {exc}",
            last_check=_format_beijing_time(datetime.now(timezone.utc)),
        )
        return jsonify({"ok": False, "error": str(exc)}), 400
    _icloud_update_record(
        email,
        status="available",
        message_count=len(messages),
        last_check=_format_beijing_time(datetime.now(timezone.utc)),
        last_error="",
    )
    return jsonify({"ok": True, "email": email, "messages": messages})


@app.get("/api/config/protocol")
def api_get_protocol_config():
    need = require_login()
    if need:
        return need
    return jsonify({"ok": True, "protocol": protocol_config_public()})


@app.post("/api/config/protocol")
def api_set_protocol_config():
    need = require_login()
    if need:
        return need
    data = request.get_json(force=True, silent=True) or {}
    try:
        protocol = apply_protocol_config_from_ui(data)
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 400
    return jsonify({"ok": True, "message": "协议配置已保存", "protocol": protocol})


@app.get("/api/config/console-push")
def api_get_console_push_config():
    need = require_login()
    if need:
        return need
    return jsonify({"ok": True, "console_push": console_push_config_public()})


@app.post("/api/config/console-push")
def api_set_console_push_config():
    need = require_login()
    if need:
        return need
    data = request.get_json(force=True, silent=True) or {}
    try:
        console_push = apply_console_push_config_from_ui(data)
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 400
    return jsonify({"ok": True, "message": "Console 自动推送设置已保存", "console_push": console_push})


@app.get("/api/job/status")
def api_job_status():
    need = require_login()
    if need:
        return need
    with _job_lock:
        job = dict(_job)
    if not job.get("running"):
        cfg = load_config()
        requested = resolve_register_concurrency(cfg.get("register_concurrency", 1))
        mode = normalize_register_mode(cfg.get("register_mode") or "browser")
        job["concurrency"] = requested
        job["requested_concurrency"] = requested
        job["effective_concurrency"] = resolve_effective_register_concurrency(
            requested, cfg, mode
        )
        job["register_mode"] = mode
    return jsonify(
        {
            "ok": True,
            "job": job,
            "logs": list(_logs)[-LOG_RESPONSE_LIMIT:],
            "cpa": cpa_stats(),
            "workspace": workspace_stats(),
            "accounts": len(unique_accounts()),
        }
    )


@app.get("/api/cpa/status")
def api_cpa_status():
    need = require_login()
    if need:
        return need
    return jsonify({"ok": True, "cpa": cpa_stats(), "workspace": workspace_stats()})


@app.post("/api/cpa/backfill")
def api_cpa_backfill():
    need = require_login()
    if need:
        return need
    data = request.get_json(force=True, silent=True) or {}
    try:
        limit = int(data.get("limit") or 200)
    except Exception:
        limit = 200
    limit = max(1, min(limit, 1000))
    if not _CPA_CORE_OK:
        return jsonify({"ok": False, "error": f"core unavailable: {_CPA_CORE_ERR}"}), 500
    n = enqueue_missing_accounts(limit=limit)
    log_line(f"[CPA] 手动补转入队: {n}")
    return jsonify({"ok": True, "queued": n, "message": f"已入队 {n} 个待转换 SSO"})


@app.post("/api/sso/upload-convert")
def api_sso_upload_convert():
    """Upload SSO txt/json → whole-batch replace workspace → queue CPA convert.

    Download buttons keep using current workspace only.
    """
    need = require_login()
    if need:
        return need
    if not _CPA_CORE_OK or convert_one is None or parse_uploaded_records is None:
        return jsonify({"ok": False, "error": f"core unavailable: {_CPA_CORE_ERR}"}), 500
    if bool(_job.get("running")):
        return jsonify({"ok": False, "error": "注册任务进行中，请先停止再上传"}), 400

    f = request.files.get("file") or request.files.get("sso")
    if f is None:
        return jsonify({"ok": False, "error": "请上传 file 字段（txt/json）"}), 400
    filename = (f.filename or "upload.txt").strip()
    raw = f.read()
    if not raw:
        return jsonify({"ok": False, "error": "文件为空"}), 400
    if len(raw) > 30 * 1024 * 1024:
        return jsonify({"ok": False, "error": "文件过大（>30MB）"}), 400

    try:
        records = parse_upload_file_bytes(raw, filename=filename)
    except Exception as e:
        return jsonify({"ok": False, "error": f"解析失败: {e}"}), 400
    if not records:
        return jsonify({"ok": False, "error": "未解析到有效 SSO"}), 400

    meta = reset_workspace_for_upload(source_name=filename, total=len(records))
    out_path = write_upload_accounts_file(records, source_name=filename)

    queued = 0
    for rec in records:
        ok, _ = enqueue_cpa_convert(
            email=rec.get("email") or "",
            sso=rec.get("sso") or "",
            password=REPLACE_ME"password") or "",
            source=out_path.name,
            force=True,
        )
        if ok:
            queued += 1

    _workspace_meta["queued"] = queued
    _workspace_meta["accounts_file"] = out_path.name
    log_line(
        f"[UPLOAD] {filename} → {len(records)} SSO，入队 {queued}，"
        f"工作区文件 {out_path.name}（旧数据已归档）"
    )
    return jsonify(
        {
            "ok": True,
            "message": f"已替换工作区：解析 {len(records)}，入队 {queued}。请等 CPA 队列转完后下载。",
            "parsed": len(records),
            "queued": queued,
            "accounts_file": out_path.name,
            "workspace": workspace_stats(),
            "archived": meta.get("archived") or "",
        }
    )


def _normalize_browser_engine(value: str) -> str:
    # 服务器发行版：仅 Camoufox 无头
    return "camoufox"


@app.get("/api/config/browser")
def api_get_browser_config():
    need = require_login()
    if need:
        return need
    cfg = load_config()
    return jsonify(
        {
            "ok": True,
            "browser_engine": _normalize_browser_engine(cfg.get("browser_engine") or (
                "camoufox" if (sys.platform != "win32" and not str(os.environ.get("DISPLAY") or "").strip()) else "chromium"
            )),
        }
    )


@app.post("/api/config/browser")
def api_set_browser_config():
    need = require_login()
    if need:
        return need
    data = request.get_json(force=True, silent=True) or {}
    eng = _normalize_browser_engine(data.get("browser_engine") or "chromium")
    cfg = load_config()
    cfg["browser_engine"] = eng
    save_config(cfg)
    label = "Camoufox 无头" if eng == "camoufox" else "Chromium 有头"
    return jsonify(
        {
            "ok": True,
            "browser_engine": eng,
            "message": f"浏览器引擎已保存: {label}",
        }
    )


@app.get("/api/config/job")
def api_get_job_config():
    need = require_login()
    if need:
        return need
    cfg = load_config()
    mode = normalize_register_mode(cfg.get("register_mode") or "browser")
    requested = resolve_register_concurrency(cfg.get("register_concurrency", 1))
    return jsonify(
        {
            "ok": True,
            "job": {
                "register_mode": mode,
                "register_concurrency": requested,
                "register_concurrency_effective": resolve_effective_register_concurrency(
                    requested, cfg, mode
                ),
            },
        }
    )


@app.post("/api/config/job")
def api_set_job_config():
    need = require_login()
    if need:
        return need
    data = request.get_json(force=True, silent=True) or {}
    cfg = load_config()
    if "register_mode" in data:
        cfg["register_mode"] = normalize_register_mode(data.get("register_mode"))
    if "register_concurrency" in data:
        cfg["register_concurrency"] = resolve_register_concurrency(data.get("register_concurrency"))
    mode = normalize_register_mode(cfg.get("register_mode") or "browser")
    requested = resolve_register_concurrency(cfg.get("register_concurrency", 1))
    cfg["register_concurrency_effective"] = resolve_effective_register_concurrency(
        requested, cfg, mode
    )
    save_config(cfg)
    return jsonify(
        {
            "ok": True,
            "message": f"注册路径已保存: {mode}",
            "job": {
                "register_mode": mode,
                "register_concurrency": requested,
                "register_concurrency_effective": cfg["register_concurrency_effective"],
            },
        }
    )


@app.post("/api/job/start")
def api_job_start():
    need = require_login()
    if need:
        return need
    data = request.get_json(force=True, silent=True) or {}
    try:
        count = int(data.get("count") or 1)
    except Exception:
        count = 1
    concurrency = resolve_register_concurrency(data.get("concurrency"))
    register_mode = normalize_register_mode(data.get("register_mode") or load_config().get("register_mode") or "browser")
    if "browser_engine" in data:
        eng = _normalize_browser_engine(data.get("browser_engine"))
        cfg = load_config()
        cfg["browser_engine"] = eng
        save_config(cfg)
    cfg = load_config()
    cfg["register_mode"] = register_mode
    cfg["register_concurrency"] = concurrency
    cfg["register_concurrency_effective"] = resolve_effective_register_concurrency(
        concurrency, cfg, register_mode
    )
    save_config(cfg)
    # 从上传模式切到注册：整批归档清空，避免和注册号混在一起
    if _workspace_mode == "upload":
        _drain_cpa_queue()
        arch = _archive_current_workspace("register-start")
        with _cpa_lock:
            _cpa_done.clear()
            _cpa_inflight.clear()
            _cpa_state["pending"] = 0
            _cpa_state["ok"] = 0
            _cpa_state["fail"] = 0
            _cpa_state["last_error"] = ""
            _cpa_state["last_ok_email"] = ""
        clear_export_index()
        set_workspace_register_mode("register-start")
        log_line(
            f"[WORKSPACE] 开始注册 → 已归档上传批次"
            + (f" ({arch})" if arch else "")
            + "，工作区清空后重新注册"
        )
    ok, msg = start_job(count, concurrency=concurrency, register_mode=register_mode)
    if not ok:
        return jsonify({"ok": False, "error": msg}), 400
    return jsonify({"ok": True, "message": msg, "workspace": workspace_stats()})


@app.post("/api/job/stop")
def api_job_stop():
    need = require_login()
    if need:
        return need
    ok, msg = stop_job()
    if not ok:
        return jsonify({"ok": False, "error": msg}), 400
    return jsonify({"ok": True, "message": msg})


@app.get("/health")
def health():
    return jsonify(
        {
            "ok": True,
            "base_dir": str(BASE_DIR),
            "files": len(list_account_files()),
            "running": bool(_job.get("running")),
            "cpa": cpa_stats(),
        }
    )


# start background CPA worker when module loads (systemd imports/runs this file)
start_cpa_worker()


if __name__ == "__main__":
    print(f"Grok Register Panel -> https://example.com")
    print(f"CPA auto-convert dir -> {CPA_DIR} core={_CPA_CORE_OK}")
    app.run(host=HOST, port=PORT, debug=False, threaded=True)
