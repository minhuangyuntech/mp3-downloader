#!/usr/bin/env bash
# ============================================================
#  MP3 下載器 - macOS / Linux 啟動檔
#  用法：./run.sh（第一次可能需要先 chmod +x run.sh），或 bash run.sh
#  第一次執行會建立虛擬環境（venv）並安裝 requirements.txt 的套件；
#  之後只有 requirements.txt 變更時才會重新安裝。
# ============================================================
set -euo pipefail
cd "$(dirname "$0")"

VENV="venv"
PY="$VENV/bin/python"
MARKER="$VENV/.requirements.installed"

find_python() {
    for c in python3.13 python3.12 python3.11 python3.10 python3 python; do
        if command -v "$c" >/dev/null 2>&1 &&
           "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' >/dev/null 2>&1; then
            echo "$c"
            return 0
        fi
    done
    return 1
}

if [ ! -x "$PY" ]; then
    echo "[1/3] 建立虛擬環境（venv）..."
    if ! BASE="$(find_python)"; then
        echo "找不到 Python 3.10 以上版本。"
        echo "  macOS：brew install python"
        echo "  Ubuntu／Debian：sudo apt install python3 python3-venv"
        exit 1
    fi
    if ! "$BASE" -m venv "$VENV"; then
        echo "建立虛擬環境失敗。Ubuntu／Debian 請先執行：sudo apt install python3-venv"
        exit 1
    fi
fi

if ! cmp -s requirements.txt "$MARKER"; then
    echo "[2/3] 安裝套件（第一次可能需要幾分鐘）..."
    "$PY" -m pip install --upgrade pip
    "$PY" -m pip install -r requirements.txt
    cp requirements.txt "$MARKER"
fi

if ! command -v ffmpeg >/dev/null 2>&1; then
    echo "[警告] 找不到 FFmpeg，無法轉成 MP3、合併影片或剪輯。"
    echo "  macOS：brew install ffmpeg"
    echo "  Ubuntu／Debian：sudo apt install ffmpeg"
fi
if ! command -v deno >/dev/null 2>&1 && ! command -v node >/dev/null 2>&1 && ! command -v bun >/dev/null 2>&1; then
    echo "[提示] 下載 YouTube 需要 JavaScript 執行環境（Deno、Node.js 或 Bun 任一）。"
    echo "  macOS：brew install deno　｜　Linux：curl -fsSL https://deno.land/install.sh | sh"
fi
if [ "$(uname -s)" = "Linux" ] && command -v ldconfig >/dev/null 2>&1 &&
   ! ldconfig -p 2>/dev/null | grep -q "libxcb-cursor"; then
    echo "[警告] Linux 上的 Qt 需要 libxcb-cursor0，若視窗無法開啟請執行：sudo apt install libxcb-cursor0"
fi

echo "[3/3] 啟動 MP3 下載器..."
exec "$PY" mp3_downloader_gui.py "$@"
