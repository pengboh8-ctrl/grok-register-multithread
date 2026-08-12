#!/usr/bin/env bash
# Linux launcher for grok-register-win (Windows 官方入口是 start.bat)
set -euo pipefail
cd "$(dirname "$0")"
ROOT="$(pwd)"
LOG="$ROOT/data/logs/start.log"
mkdir -p "$ROOT/data/logs" "$ROOT/data/cpa"

echo "===== $(date) start =====" >>"$LOG"
echo
echo " [Grok Register Win]"
echo " Folder: $ROOT"
echo

if [[ ! -x "$ROOT/.venv/bin/python" ]]; then
  echo "[..] Creating venv .venv ..."
  python3 -m venv "$ROOT/.venv"
fi
VPY="$ROOT/.venv/bin/python"
echo "[OK] Venv: $VPY"

if ! "$VPY" -c "import flask,DrissionPage,curl_cffi" 2>/dev/null; then
  echo "[..] Installing dependencies..."
  "$VPY" -m pip install -U pip >>"$LOG" 2>&1
  if ! "$VPY" -m pip install -r "$ROOT/requirements.txt" >>"$LOG" 2>&1; then
    echo "[..] Retry with Tsinghua mirror..."
    "$VPY" -m pip install -r "$ROOT/requirements.txt" -i https://example.com >>"$LOG" 2>&1
  fi
  if ! "$VPY" -c "import flask,DrissionPage,curl_cffi" 2>/dev/null; then
    echo "[ERROR] Dependency install failed. See data/logs/start.log"
    exit 1
  fi
  echo "[OK] Dependencies installed"
else
  echo "[OK] Dependencies already present"
fi

echo "[..] Applying Playwright patch..."
"$VPY" "$ROOT/lib/patch_playwright.py" >>"$LOG" 2>&1 || true

if [[ ! -f "$ROOT/config.json" ]]; then
  cp "$ROOT/config.example.json" "$ROOT/config.json"
  echo "[OK] Created config.json"
fi

echo
echo " Before register:"
echo "   1. Start Clash - HTTP/mixed port 7890/7897"
echo "   2. Pick a working node (JP often works better)"
echo "   3. Chromium headed needs Chrome/Edge; or use Camoufox headless in panel"
echo
echo " Panel:    http://127.0.0.1:8787"
echo " Log:      data/logs/start.log"
echo

exec "$VPY" "$ROOT/launcher.py"
