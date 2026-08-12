#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Embedded mihomo (Clash Meta) helper + subscription/node control for the panel."""

from __future__ import annotations

import gzip
import json
import os
import platform
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

try:
    import yaml  # type: ignore
except Exception:  # pragma: no cover
    yaml = None  # type: ignore

ROOT = Path(__file__).resolve().parent.parent
BIN_DIR = ROOT / "bin"
CLASH_DATA = ROOT / "data" / "clash"
PROVIDER_DIR = CLASH_DATA / "providers"
CONFIG_PATH = CLASH_DATA / "config.yaml"
PID_PATH = CLASH_DATA / "mihomo.pid"
LOG_PATH = CLASH_DATA / "mihomo.log"
SUB_CACHE = PROVIDER_DIR / "subscription.yaml"

DEFAULT_MIXED_PORT = 7897
DEFAULT_API = "http://127.0.0.1:9090"
DEFAULT_SECRET = ""
MIHOMO_VERSION = "v1.19.28"
MIHOMO_RELEASE = f"https://github.com/MetaCubeX/mihomo/releases/download/{MIHOMO_VERSION}"

# Prefer non-HK leaves when sorting for the panel dropdown.
HK_RE = __import__("re").compile(r"(香港|Hong\s*Kong|\bHK\b|🇭🇰)", __import__("re").I)


def _log(msg: str) -> None:
    print(f"[clash] {msg}", flush=True)


def ensure_dirs() -> None:
    BIN_DIR.mkdir(parents=True, exist_ok=True)
    PROVIDER_DIR.mkdir(parents=True, exist_ok=True)
    CLASH_DATA.mkdir(parents=True, exist_ok=True)


def open_port(host: str, port: int, timeout: float = 0.4) -> bool:
    try:
        s = socket.create_connection((host, port), timeout=timeout)
        s.close()
        return True
    except Exception:
        return False


def parse_api(url: str) -> Tuple[str, int]:
    u = urllib.parse.urlparse(url if "://" in url else "http://" + url)
    return u.hostname or "127.0.0.1", int(u.port or 9090)


def mihomo_bin_name() -> str:
    system = platform.system().lower()
    machine = platform.machine().lower()
    if machine in ("x86_64", "amd64"):
        arch = "amd64"
    elif machine in ("aarch64", "arm64"):
        arch = "arm64"
    else:
        arch = "amd64"
    if system.startswith("win"):
        return f"mihomo-windows-{arch}.exe"
    if system == "darwin":
        return f"mihomo-darwin-{arch}"
    return f"mihomo-linux-{arch}"


def mihomo_path() -> Path:
    name = mihomo_bin_name()
    # local short names
    for candidate in (
        BIN_DIR / ("mihomo.exe" if sys.platform == "win32" else "mihomo"),
        BIN_DIR / name,
        BIN_DIR / f"{name.replace('.exe', '')}",
    ):
        if candidate.exists():
            return candidate
    return BIN_DIR / ("mihomo.exe" if sys.platform == "win32" else "mihomo")


def download_mihomo(force: bool = False) -> Path:
    """Download mihomo binary into bin/ if missing."""
    ensure_dirs()
    dest = mihomo_path()
    if dest.exists() and not force and dest.stat().st_size > 1_000_000:
        return dest

    system = platform.system().lower()
    machine = platform.machine().lower()
    if machine in ("x86_64", "amd64"):
        arch = "amd64"
    elif machine in ("aarch64", "arm64"):
        arch = "arm64"
    else:
        arch = "amd64"

    if system.startswith("win"):
        asset = f"mihomo-windows-{arch}-{MIHOMO_VERSION}.zip"
    elif system == "darwin":
        asset = f"mihomo-darwin-{arch}-{MIHOMO_VERSION}.gz"
    else:
        asset = f"mihomo-linux-{arch}-{MIHOMO_VERSION}.gz"

    url = f"{MIHOMO_RELEASE}/{asset}"
    tmp = BIN_DIR / asset
    _log(f"downloading {url}")
    req = urllib.request.Request(url, headers={"User-Agent": "grok-register-win"})
    with urllib.request.urlopen(req, timeout=120) as resp, open(tmp, "wb") as f:
        shutil.copyfileobj(resp, f)

    if asset.endswith(".gz"):
        with gzip.open(tmp, "rb") as gz, open(dest, "wb") as out:
            shutil.copyfileobj(gz, out)
        tmp.unlink(missing_ok=True)
    elif asset.endswith(".zip"):
        import zipfile

        with zipfile.ZipFile(tmp, "r") as zf:
            members = [m for m in zf.namelist() if "mihomo" in m.lower()]
            if not members:
                raise RuntimeError("mihomo zip has no binary")
            with zf.open(members[0]) as src, open(dest, "wb") as out:
                shutil.copyfileobj(src, out)
        tmp.unlink(missing_ok=True)
    else:
        shutil.move(str(tmp), str(dest))

    try:
        dest.chmod(0o755)
    except Exception:
        pass
    if not dest.exists() or dest.stat().st_size < 100_000:
        raise RuntimeError("mihomo download incomplete")
    _log(f"mihomo ready: {dest}")
    return dest


def build_config(
    subscription_url: str,
    *,
    mixed_port: int = DEFAULT_MIXED_PORT,
    api_host: str = "127.0.0.1",
    api_port: int = 9090,
    secret: str = "",
) -> str:
    """Minimal mihomo config using HTTP proxy-provider for subscription."""
    sub = (subscription_url or "").strip()
    # Use path relative to config home so restarts keep cache.
    cfg: Dict[str, Any] = {
        "mixed-port": int(mixed_port),
        "allow-lan": False,
        "bind-address": "*",
        "mode": "rule",
        "log-level": "info",
        "ipv6": True,
        "external-controller": f"{api_host}:{api_port}",
        "secret": secret or "",
        "find-process-mode": "off",
        "unified-delay": True,
        "tcp-concurrent": True,
        "profile": {"store-selected": True},
        "dns": {
            "enable": True,
            "listen": "0.0.0.0:1053",
            "enhanced-mode": "fake-ip",
            "nameserver": ["https://example.com", "https://example.com"],
            "fallback": ["203.0.113.10", "203.0.113.10"],
        },
        "proxy-providers": {
            "subscription": {
                "type": "http",
                "url": sub,
                "interval": 3600,
                "path": "./providers/subscription.yaml",
                "health-check": {
                    "enable": True,
                    "interval": 600,
                    "url": "https://example.com",
                    "timeout": 5000,
                },
                "override": {"skip-cert-verify": True},
            }
        },
        "proxy-groups": [
            {
                "name": "PROXY",
                "type": "load-balance",
                "use": ["subscription"],
                "strategy": "round-robin",
                "url": "https://example.com",
                "interval": 300,
                "lazy": True,
            },
            {
                "name": "GLOBAL",
                "type": "select",
                "use": ["subscription"],
                "proxies": ["DIRECT", "PROXY"],
            },
        ],
        "rules": [
            "GEOIP,CN,DIRECT",
            "MATCH,PROXY",
        ],
    }
    if not sub:
        # No subscription: empty groups so API still starts.
        cfg["proxy-providers"] = {}
        cfg["proxy-groups"] = [
            {"name": "PROXY", "type": "select", "proxies": ["DIRECT"]},
            {"name": "GLOBAL", "type": "select", "proxies": ["DIRECT", "PROXY"]},
        ]
    if yaml is None:
        # very rough fallback (only used if PyYAML missing)
        return json.dumps(cfg, ensure_ascii=False, indent=2)
    return yaml.safe_dump(cfg, allow_unicode=True, sort_keys=False)


def write_config(
    subscription_url: str,
    *,
    mixed_port: int = DEFAULT_MIXED_PORT,
    api: str = DEFAULT_API,
    secret: str = "",
) -> Path:
    ensure_dirs()
    host, port = parse_api(api or DEFAULT_API)
    text = build_config(
        subscription_url,
        mixed_port=mixed_port,
        api_host=host,
        api_port=port,
        secret=secret or "",
    )
    CONFIG_PATH.write_text(text, encoding="utf-8")
    return CONFIG_PATH


def _read_pid() -> Optional[int]:
    try:
        if not PID_PATH.exists():
            return None
        return int(PID_PATH.read_text(encoding="utf-8").strip())
    except Exception:
        return None


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        if sys.platform == "win32":
            import ctypes

            kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if not handle:
                return False
            kernel32.CloseHandle(handle)
            return True
        os.kill(pid, 0)
        return True
    except Exception:
        return False


def stop_embedded() -> str:
    pid = _read_pid()
    if pid and _pid_alive(pid):
        try:
            if sys.platform == "win32":
                subprocess.run(
                    ["taskkill", "/PID", str(pid), "/T", "/F"],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
            else:
                os.kill(pid, 15)
                for _ in range(20):
                    if not _pid_alive(pid):
                        break
                    time.sleep(0.15)
                if _pid_alive(pid):
                    os.kill(pid, 9)
        except Exception as e:
            return f"stop fail: {e}"
    try:
        PID_PATH.unlink(missing_ok=True)
    except Exception:
        pass
    return "stopped"


def start_embedded(
    subscription_url: str = "",
    *,
    mixed_port: int = DEFAULT_MIXED_PORT,
    api: str = DEFAULT_API,
    secret: str = "",
    force_restart: bool = False,
) -> Dict[str, Any]:
    """Start (or reuse) embedded mihomo. Returns status dict."""
    ensure_dirs()
    host, api_port = parse_api(api or DEFAULT_API)

    if force_restart:
        stop_embedded()
    else:
        pid = _read_pid()
        if pid and _pid_alive(pid) and open_port(host, api_port):
            return {
                "ok": True,
                "mode": "embedded",
                "pid": pid,
                "message": "mihomo already running",
                "api": api,
                "proxy": f"http://127.0.0.1:{mixed_port}",
            }

    # If something else already owns the API port, treat it as external.
    if open_port(host, api_port) and not (_read_pid() and _pid_alive(_read_pid() or 0)):
        return {
            "ok": True,
            "mode": "external",
            "message": f"检测到外部 Clash API {api}",
            "api": api,
            "proxy": f"http://127.0.0.1:{mixed_port}",
        }

    try:
        binary = download_mihomo()
    except Exception as e:
        return {"ok": False, "error": f"下载 mihomo 失败: {e}"}

    write_config(subscription_url, mixed_port=mixed_port, api=api, secret=secret)

    logf = open(LOG_PATH, "a", encoding="utf-8", errors="replace")
    try:
        creationflags = 0
        if sys.platform == "win32":
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(
                subprocess, "DETACHED_PROCESS", 0
            )
        proc = subprocess.Popen(
            [str(binary), "-d", str(CLASH_DATA), "-f", str(CONFIG_PATH)],
            cwd=str(CLASH_DATA),
            stdout=logf,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            creationflags=creationflags,
            start_new_session=(sys.platform != "win32"),
        )
    except Exception as e:
        logf.close()
        return {"ok": False, "error": f"启动 mihomo 失败: {e}"}

    PID_PATH.write_text(str(proc.pid), encoding="utf-8")

    # wait API
    deadline = time.time() + 12
    while time.time() < deadline:
        if open_port(host, api_port):
            return {
                "ok": True,
                "mode": "embedded",
                "pid": proc.pid,
                "message": "mihomo 已启动",
                "api": api,
                "proxy": f"http://127.0.0.1:{mixed_port}",
            }
        if proc.poll() is not None:
            tail = ""
            try:
                tail = LOG_PATH.read_text(encoding="utf-8", errors="replace")[-800:]
            except Exception:
                pass
            return {
                "ok": False,
                "error": f"mihomo 启动后退出 code={proc.returncode}",
                "log": tail,
            }
        time.sleep(0.25)

    return {
        "ok": False,
        "error": "mihomo API 未在超时内就绪",
        "pid": proc.pid,
    }


def api_request(
    method: str,
    path: str,
    data: Any = None,
    *,
    api: str = DEFAULT_API,
    secret: str = "",
    timeout: float = 20,
) -> Any:
    base = (api or DEFAULT_API).rstrip("/")
    url = base + path
    body = None if data is None else json.dumps(data).encode("utf-8")
    headers = {"Content-Type": "application/json", "User-Agent": "grok-register-win"}
    if secret:
        REPLACE_ME"Authorization"] = f"Bearer {secret}"
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            if not raw:
                return None
            return json.loads(raw.decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace") if e.fp else str(e)
        raise RuntimeError(f"HTTP {e.code}: {detail[:300]}") from e


def detect_status(
    *,
    api: str = DEFAULT_API,
    secret: str = "",
    mixed_port: int = DEFAULT_MIXED_PORT,
) -> Dict[str, Any]:
    host, port = parse_api(api or DEFAULT_API)
    api_up = open_port(host, port)
    proxy_up = open_port("127.0.0.1", int(mixed_port))
    # also probe common ports for proxy
    proxy_ports_open = [p for p in (mixed_port, 7897, 7890, 7891) if open_port("127.0.0.1", int(p))]
    pid = _read_pid()
    embedded = bool(pid and _pid_alive(pid))
    mode = "embedded" if embedded else ("external" if api_up else "offline")
    version = ""
    if api_up:
        try:
            v = api_request("GET", "/version", api=api, secret=secret, timeout=3)
            if isinstance(v, dict):
                version = str(v.get("version") or v.get("meta") or "")
        except Exception:
            version = ""
    return {
        "ok": api_up,
        "mode": mode,
        "api": api,
        "api_up": api_up,
        "proxy_up": proxy_up,
        "proxy_ports": proxy_ports_open,
        "mixed_port": mixed_port,
        "embedded_pid": pid if embedded else None,
        "binary": str(mihomo_path()) if mihomo_path().exists() else "",
        "version": version,
        "config": str(CONFIG_PATH) if CONFIG_PATH.exists() else "",
    }


# Proxy / group types that are not selectable leaf nodes.
_GROUP_TYPES = {
    "Selector",
    "URLTest",
    "Fallback",
    "LoadBalance",
    "Relay",
    "Direct",
    "Reject",
    "RejectDrop",
    "Compatible",
    "Pass",
    "PassRule",
    "Dns",
}
_SKIP_NAMES = {
    "DIRECT",
    "REJECT",
    "REJECT-DROP",
    "PASS",
    "PASS-RULE",
    "COMPATIBLE",
    "GLOBAL",
    "PROXY",
    "default",
}


def _is_info_node(name: str) -> bool:
    """Filter airport info / traffic / expire placeholder nodes."""
    n = (name or "").strip()
    if not n:
        return True
    keys = (
        "剩余流量",
        "距离下次",
        "套餐到期",
        "过期时间",
        "官网",
        "流量",
        "到期",
        "重置",
        "Expire",
        "Traffic",
        "VPN2.CC",
        "说明",
        "公告",
    )
    return any(k.lower() in n.lower() for k in keys)


def _delay_from_history(v: dict) -> Optional[int]:
    hist = v.get("history") or []
    if not hist:
        return None
    last = hist[-1] if isinstance(hist, list) else hist
    if not isinstance(last, dict):
        return None
    d = last.get("delay")
    try:
        d = int(d)
    except Exception:
        return None
    # 0 often means failed in clash history
    return d


def _collect_nodes_from_providers(
    *, api: str, secret: str
) -> Tuple[Dict[str, Dict[str, Any]], List[str]]:
    """Return {name: meta} from proxy-providers (best source for HTTP subscriptions)."""
    out: Dict[str, Dict[str, Any]] = {}
    provider_names: List[str] = []
    try:
        raw = api_request("GET", "/providers/proxies", api=api, secret=secret) or {}
    except Exception:
        return out, provider_names
    providers = raw.get("providers") or {}
    for pname, pv in providers.items():
        if not isinstance(pv, dict):
            continue
        # skip synthetic compatible groups
        vehicle = str(pv.get("vehicleType") or pv.get("vehicle") or "")
        ptype = str(pv.get("type") or "")
        if vehicle in ("Compatible",) and pname in ("default", "GLOBAL", "PROXY"):
            continue
        provider_names.append(pname)
        for item in pv.get("proxies") or []:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            t = str(item.get("type") or "")
            if not name or name in _SKIP_NAMES:
                continue
            if t in _GROUP_TYPES:
                continue
            if _is_info_node(name):
                continue
            delay = _delay_from_history(item)
            out[name] = {
                "name": name,
                "type": t,
                "udp": bool(item.get("udp")),
                "delay": delay,
                "provider": pname,
                "history": (item.get("history") or [{}])[-1]
                if item.get("history")
                else {},
            }
    return out, provider_names


def list_nodes(*, api: str = DEFAULT_API, secret: str = "") -> Dict[str, Any]:
    try:
        prox = api_request("GET", "/proxies", api=api, secret=REPLACE_ME"proxies"]
        cfg = api_request("GET", "/configs", api=api, secret=secret) or {}
    except Exception as e:
        return {
            "ok": False,
            "error": str(e),
            "nodes": [],
            "selectors": {},
            "hint": "Clash API 不可用。可填订阅链接后点「启动/更新」使用内置 mihomo。",
        }

    # 1) providers (HTTP subscription nodes live here in mihomo)
    by_name, provider_names = _collect_nodes_from_providers(api=api, secret=secret)

    # 2) top-level leaf proxies
    for name, v in prox.items():
        t = v.get("type") or ""
        if t in _GROUP_TYPES or name in _SKIP_NAMES or _is_info_node(name):
            continue
        delay = _delay_from_history(v)
        prev = by_name.get(name) or {}
        by_name[name] = {
            "name": name,
            "type": t,
            "udp": bool(v.get("udp")),
            "delay": delay if delay is not None else prev.get("delay"),
            "provider": prev.get("provider") or "",
            "history": (v.get("history") or [{}])[-1] if v.get("history") else prev.get("history") or {},
        }

    # 3) selector "all" lists — full-config subscriptions often only expose names here
    selectors: Dict[str, Any] = {}
    for name, v in prox.items():
        if v.get("type") == "Selector":
            selectors[name] = {"now": v.get("now"), "all": v.get("all") or []}

    for sel in selectors.values():
        for n in sel.get("all") or []:
            n = str(n or "").strip()
            if not n or n in _SKIP_NAMES or _is_info_node(n):
                continue
            # skip group names
            if n in prox and (prox[n].get("type") or "") in _GROUP_TYPES:
                continue
            if n not in by_name:
                meta = prox.get(n) or {}
                t = str(meta.get("type") or "Proxy")
                if t in _GROUP_TYPES:
                    continue
                by_name[n] = {
                    "name": n,
                    "type": t if t else "Proxy",
                    "udp": bool(meta.get("udp")),
                    "delay": _delay_from_history(meta),
                    "provider": "",
                    "history": (meta.get("history") or [{}])[-1] if meta.get("history") else {},
                }

    leaves: List[Dict[str, Any]] = list(by_name.values())

    pref = ["JP", "日本", "US", "SG", "TW", "MY", "TH", "UK", "KR", "HK"]

    def sort_key(n: Dict[str, Any]):
        name = n["name"]
        up = name.upper()
        # tested delay first among same region: lower delay better; untested last
        d = n.get("delay")
        delay_rank = d if isinstance(d, int) and d > 0 else 10_000_000
        for i, p in enumerate(pref):
            if p.upper() in up or p in name:
                return (0 if p in ("JP", "日本") else i, delay_rank, name)
        if HK_RE.search(name):
            return (50, delay_rank, name)
        return (99, delay_rank, name)

    leaves.sort(key=sort_key)

    current = ""
    for key in ("PROXY", "🚀 使用节点", "节点选择", "GLOBAL", "Proxy", "SELECT"):
        if key in selectors and selectors[key].get("now"):
            current = selectors[key]["now"]
            break
    if not current:
        for s in selectors.values():
            if s.get("now") and s["now"] not in ("DIRECT", "REJECT"):
                current = s["now"]
                break

    return {
        "ok": True,
        "mode": cfg.get("mode"),
        "nodes": leaves,
        "selectors": selectors,
        "current": current,
        "global_now": (selectors.get("GLOBAL") or {}).get("now"),
        "main_now": (selectors.get("PROXY") or selectors.get("🚀 使用节点") or {}).get("now"),
        "count": len(leaves),
        "providers": provider_names,
    }


def test_node_delay(
    name: str,
    *,
    api: str = DEFAULT_API,
    secret: str = "",
    timeout_ms: int = 5000,
    url: str = "https://example.com",
) -> Dict[str, Any]:
    """Test single node delay via Clash API. delay=0 means timeout/fail."""
    name = (name or "").strip()
    if not name:
        return {"ok": False, "name": name, "error": "node required"}
    q = urllib.parse.urlencode({"timeout": int(timeout_ms), "url": url})
    path = "/proxies/" + urllib.parse.quote(name, safe="") + "/delay?" + q
    try:
        data = api_request("GET", path, api=api, secret=secret, timeout=max(8, timeout_ms / 1000 + 3))
        delay = int((data or {}).get("delay") or 0)
        return {
            "ok": delay > 0,
            "name": name,
            "delay": delay,
            "message": f"{delay} ms" if delay > 0 else "超时/不可用",
        }
    except Exception as e:
        return {"ok": False, "name": name, "delay": 0, "error": str(e), "message": str(e)}


def test_provider_health(
    provider: str = "",
    *,
    api: str = DEFAULT_API,
    secret: str = "",
) -> Dict[str, Any]:
    """Trigger health-check on a proxy-provider (batch delay test)."""
    # discover providers if not specified
    providers: List[str] = []
    try:
        raw = api_request("GET", "/providers/proxies", api=api, secret=secret) or {}
        for pname, pv in (raw.get("providers") or {}).items():
            if not isinstance(pv, dict):
                continue
            vehicle = str(pv.get("vehicleType") or "")
            if vehicle in ("Compatible",) and pname in ("default", "GLOBAL", "PROXY"):
                continue
            if str(pv.get("vehicleType") or pv.get("type") or "") in ("HTTP", "File", "Inline") or (
                pv.get("proxies") and vehicle != "Compatible"
            ):
                providers.append(pname)
            elif pname == "subscription":
                providers.append(pname)
    except Exception as e:
        return {"ok": False, "error": f"list providers failed: {e}"}

    if provider:
        providers = [provider]
    if not providers:
        # fallback: try common name
        providers = ["subscription"]

    checked = []
    errors = []
    for pname in providers:
        try:
            api_request(
                "GET",
                "/providers/proxies/" + urllib.parse.quote(pname, safe="") + "/healthcheck",
                api=api,
                secret=secret,
                timeout=180,
            )
            checked.append(pname)
        except Exception as e1:
            # some builds use PUT
            try:
                api_request(
                    "PUT",
                    "/providers/proxies/" + urllib.parse.quote(pname, safe="") + "/healthcheck",
                    None,
                    api=api,
                    secret=secret,
                    timeout=180,
                )
                checked.append(pname)
            except Exception as e2:
                errors.append(f"{pname}: {e1} / {e2}")

    # re-read delays from providers
    nodes = list_nodes(api=api, secret=secret)
    alive = [n for n in nodes.get("nodes") or [] if isinstance(n.get("delay"), int) and n["delay"] > 0]
    dead = [n for n in nodes.get("nodes") or [] if n.get("delay") == 0]
    return {
        "ok": bool(checked) or bool(nodes.get("ok")),
        "checked_providers": checked,
        "errors": errors,
        "alive": len(alive),
        "dead": len(dead),
        "nodes": nodes,
        "message": f"延迟测试完成 · 可用 {len(alive)} / 超时 {len(dead)} · providers={checked}",
    }


def test_nodes_delay(
    names: Optional[List[str]] = None,
    *,
    api: str = DEFAULT_API,
    secret: str = "",
    timeout_ms: int = 4000,
    concurrency: int = 8,
    prefer_provider_health: bool = True,
) -> Dict[str, Any]:
    """
    Batch delay test.
    Prefer provider healthcheck (fast, native). Fallback: concurrent single-node delay API.
    """
    if prefer_provider_health and not names:
        result = test_provider_health(api=api, secret=secret)
        if result.get("ok") and (result.get("nodes") or {}).get("count"):
            return result

    # resolve name list
    if not names:
        nodes = list_nodes(api=api, secret=secret)
        names = [n["name"] for n in nodes.get("nodes") or []]
    names = [str(n).strip() for n in (names or []) if str(n).strip()]
    if not names:
        return {"ok": False, "error": "没有可测试的节点", "results": [], "nodes": list_nodes(api=api, secret=secret)}

    from concurrent.futures import ThreadPoolExecutor, as_completed

    results: List[Dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=max(1, min(int(concurrency), 20))) as ex:
        futs = {
            ex.submit(test_node_delay, n, api=api, secret=secret, timeout_ms=timeout_ms): n
            for n in names
        }
        for fut in as_completed(futs):
            try:
                results.append(fut.result())
            except Exception as e:
                results.append({"ok": False, "name": futs[fut], "delay": 0, "error": str(e)})

    delay_map = {r["name"]: int(r.get("delay") or 0) for r in results}
    nodes = list_nodes(api=api, secret=secret)
    for n in nodes.get("nodes") or []:
        if n["name"] in delay_map:
            n["delay"] = delay_map[n["name"]]
    # re-sort by delay after update
    def sk(n):
        d = n.get("delay")
        return (0 if isinstance(d, int) and d > 0 else 1, d if isinstance(d, int) and d > 0 else 999999, n["name"])

    nodes["nodes"] = sorted(nodes.get("nodes") or [], key=sk)
    alive = sum(1 for r in results if int(r.get("delay") or 0) > 0)
    return {
        "ok": True,
        "results": results,
        "alive": alive,
        "dead": len(results) - alive,
        "nodes": nodes,
        "message": f"延迟测试完成 · 可用 {alive} / 超时 {len(results) - alive}",
    }


def set_node(node: str, *, api: str = DEFAULT_API, secret: str = "") -> Tuple[bool, str]:
    node = (node or "").strip()
    if not node:
        return False, "未指定节点"
    try:
        try:
            api_request("PATCH", "/configs", {"mode": "global"}, api=api, secret=secret)
        except Exception:
            pass
        prox = api_request("GET", "/proxies", api=api, secret=REPLACE_ME"proxies"]
        set_count = 0
        for name, v in prox.items():
            if v.get("type") != "Selector":
                continue
            alln = v.get("all") or []
            if node not in alln:
                continue
            try:
                api_request(
                    "PUT",
                    "/proxies/" + urllib.parse.quote(name, safe=""),
                    {"name": node},
                    api=api,
                    secret=secret,
                )
                set_count += 1
            except Exception as e:
                _log(f"set {name} fail: {e}")
        if set_count == 0:
            return False, f"节点 {node} 不在任何选择器中"
        return True, f"已切换到 {node}（{set_count} 个选择器）"
    except Exception as e:
        return False, f"切换失败: {e}"


def update_subscription(
    subscription_url: str,
    *,
    api: str = DEFAULT_API,
    secret: str = "",
    mixed_port: int = DEFAULT_MIXED_PORT,
    use_embedded: bool = True,
) -> Dict[str, Any]:
    """Save subscription, (re)start embedded if needed, force provider refresh."""
    sub = (subscription_url or "").strip()
    if not sub:
        return {"ok": False, "error": "订阅链接不能为空"}

    st = detect_status(api=api, secret=secret, mixed_port=mixed_port)
    started = None

    if use_embedded and (not st["api_up"] or st["mode"] == "embedded"):
        started = start_embedded(
            sub,
            mixed_port=mixed_port,
            api=api,
            secret=secret,
            force_restart=True,
        )
        if not started.get("ok"):
            return started
        # wait providers settle (full-config HTTP subscriptions can take a few seconds)
        for _ in range(20):
            try:
                prov = api_request("GET", "/providers/proxies", api=api, secret=secret) or {}
                providers = prov.get("providers") or {}
                sub_p = providers.get("subscription") or {}
                n = len(sub_p.get("proxies") or [])
                if n > 0:
                    break
            except Exception:
                pass
            time.sleep(0.35)
    elif not st["api_up"]:
        return {
            "ok": False,
            "error": "Clash API 不可用，且未启用内置 mihomo",
            "hint": "请启动本机 Clash Verge 并开启 external-controller，或允许内置 mihomo",
        }
    else:
        # external: rewrite is not possible; try provider update endpoints if present
        write_config(sub, mixed_port=mixed_port, api=api, secret=secret)

    # Force provider update via Meta API
    provider_names: List[str] = []
    try:
        prov = api_request("GET", "/providers/proxies", api=api, secret=secret) or {}
        providers = prov.get("providers") or {}
        for name, pv in providers.items():
            vehicle = str((pv or {}).get("vehicleType") or "")
            if vehicle == "Compatible" and name in ("default", "GLOBAL", "PROXY"):
                continue
            provider_names.append(name)
    except Exception as e:
        provider_names = ["subscription"]
        _log(f"list providers: {e}")

    updated = []
    errors = []
    for name in provider_names:
        if name in ("default",):
            continue
        try:
            api_request(
                "PUT",
                "/providers/proxies/" + urllib.parse.quote(name, safe=""),
                None,
                api=api,
                secret=secret,
                timeout=90,
            )
            updated.append(name)
        except Exception as e:
            errors.append(f"{name}: {e}")

    # After update, wait a moment then list nodes (from providers + selectors)
    time.sleep(0.6)
    nodes = list_nodes(api=api, secret=secret)
    # one more refresh if still empty (provider still loading)
    if not (nodes.get("nodes") or []):
        time.sleep(1.5)
        nodes = list_nodes(api=api, secret=secret)

    count = int(nodes.get("count") or len(nodes.get("nodes") or []))
    return {
        "ok": True if nodes.get("ok") and count > 0 else bool(nodes.get("ok")),
        "message": f"订阅已更新 · {count} 个节点 · providers={updated or provider_names}",
        "updated_providers": updated,
        "provider_errors": errors,
        "started": started,
        "nodes": nodes,
        "status": detect_status(api=api, secret=secret, mixed_port=mixed_port),
        "error": None if (nodes.get("ok") and count > 0) else (nodes.get("error") or "未解析到节点"),
    }


def exit_ip(proxy_url: str = "http://127.0.0.1:7897") -> str:
    try:
        proxy_handler = urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url})
        opener = urllib.request.build_opener(proxy_handler)
        with opener.open(
            "https://example.com", timeout=12
        ) as resp:
            d = json.loads(resp.read().decode())
            return f"{d.get('query')} {d.get('country')}/{d.get('city')} ({d.get('isp')})"
    except Exception as e:
        return f"unknown ({e})"
