from __future__ import annotations

import ipaddress
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ALLOW = {"vip.yman.cc", "yman.cc", "github.com", "img.shields.io", "www.python.org", "opensource.org", "example.com"}
TEXT_EXT = {".py", ".md", ".txt", ".json", ".yml", ".yaml", ".sh", ".bat", ".html", ".css", ".js", ".gitignore"}
RULES = {
    "email": re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),
    "ip": re.compile(r"(?<![0-9])(?:[0-9]{1,3}\.){3}[0-9]{1,3}(?![0-9])"),
    "domain": re.compile(r"\b(?:[A-Za-z0-9-]+\.)+(?:cc|xyz|com|net|org|ai|io|cloud)\b"),
    "url": re.compile(r"https?://[^\s\"'<>]+"),
    "proxy": re.compile(r"(?i)\b(?:socks5|http|https)://(?:[^@\s\"'<>]+@)?[^\s\"'<>]+"),
    "secret_literal": re.compile(
        r"(?i)(api[_-]?key|client[_-]?key|secret|token|password|passwd|authorization|bearer|cookie)"
        r"\s*[:=]\s*([\"'])(?!REPLACE_ME|CHANGE_ME)[^\"']{12,}\2"
    ),
}

def public_ip(value: str) -> bool:
    try:
        ip = ipaddress.ip_address(value)
    except ValueError:
        return False
    return not (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_unspecified)

def allowed_url(value: str) -> bool:
    lower = value.lower()
    return (
        "127.0.0.1" in lower
        or "localhost" in lower
        or any(domain in lower for domain in ALLOW)
    )

issues = []
for path in ROOT.rglob("*"):
    if not path.is_file() or path.suffix.lower() not in TEXT_EXT or path.stat().st_size > 1_000_000:
        continue
    text = path.read_text(encoding="utf-8", errors="replace")
    for lineno, line in enumerate(text.splitlines(), 1):
        for name, rx in RULES.items():
            for match in rx.finditer(line):
                value = match.group(0)
                lower = value.lower()
                if name == "domain" and (lower in ALLOW or lower.endswith("github.com") or lower.endswith("python.org") or lower.endswith("shields.io")):
                    continue
                if name in {"url", "proxy"} and allowed_url(value):
                    continue
                if name == "email" and lower == "user@example.com":
                    continue
                if name == "ip" and not public_ip(value):
                    continue
                if name == "ip" and value == "203.0.113.10":
                    continue
                if "REPLACE_ME" in value or "CHANGE_ME" in value:
                    continue
                issues.append((path.relative_to(ROOT), lineno, name, value[:140]))

for item in issues:
    print(f"{item[0]}:{item[1]} [{item[2]}] {item[3]}")
raise SystemExit(1 if issues else 0)
