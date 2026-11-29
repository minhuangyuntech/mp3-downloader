#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MP3 下載器 v2（PyQt6 圖形介面版）

功能
  1. 下載：輸入一個網址 → 預覽（封面、標題、長度、上傳者、線上試聽）→ 下載成 MP3
  2. 檔案管理：列出資料夾內的 MP3，可播放、重新命名、編輯標籤、刪除（移到資源回收筒）
  3. 長度剪輯：設定開始／結束時間、預覽片段、淡入淡出，另存新檔或覆蓋原檔

核心使用 GitHub 開源專案 yt-dlp（https://github.com/yt-dlp/yt-dlp），
支援 YouTube、SoundCloud、Bilibili、Bandcamp、Vimeo 等上千個網站，
以及直接指向音訊／影片檔的網址。

安裝：
    pip install -U PyQt6 "yt-dlp[default]"
    另需 FFmpeg（轉檔與剪輯用）：
      Windows : winget install Gyan.FFmpeg
      macOS   : brew install ffmpeg
      Linux   : sudo apt install ffmpeg
    下載 YouTube 需 JavaScript 執行環境（Deno / Node.js / Bun 任一）：
      Windows : winget install DenoLand.Deno
      macOS   : brew install deno

執行：
    python mp3_downloader_gui.py

注意：請僅下載您擁有權利或網站條款允許下載的內容。
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import signal
import ssl
import subprocess
import sys
import threading
import traceback
import urllib.parse
import urllib.request
from array import array
from datetime import datetime
from pathlib import Path

# 隱藏 Qt 內建 FFmpeg 播放器的除錯訊息（Input #0…、MFT… 等，屬正常資訊並非錯誤）
os.environ.setdefault("QT_LOGGING_RULES", "qt.multimedia.ffmpeg*=false")

from PyQt6.QtCore import (
    QCoreApplication, QFile, QLineF, QObject, QPointF, QProcess, QRectF, QSettings, Qt,
    QThread, QTime, QTimer, QUrl, pyqtSignal,
)
from PyQt6.QtGui import (
    QColor, QDesktopServices, QFont, QGuiApplication, QKeySequence, QPainter, QPen,
    QPixmap, QPolygonF, QShortcut,
)
from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer
from PyQt6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog,
    QDialogButtonBox, QDoubleSpinBox, QFileDialog, QFormLayout, QFrame,
    QGridLayout, QGroupBox, QHBoxLayout, QHeaderView, QInputDialog, QLabel,
    QLineEdit, QMainWindow, QMessageBox, QPlainTextEdit, QProgressBar,
    QPushButton, QSlider, QSplitter, QStyle, QTableWidget, QTableWidgetItem, QTabWidget, QTimeEdit,
    QVBoxLayout, QWidget,
)

try:  # 內嵌瀏覽器（抖音解析用，選用）：pip install PyQt6-WebEngine
    from PyQt6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile, QWebEngineScript
    from PyQt6.QtWebEngineWidgets import QWebEngineView
    HAS_WEBENGINE = True
except ImportError:
    HAS_WEBENGINE = False

try:
    import yt_dlp
    from yt_dlp.utils import DownloadCancelled, DownloadError
except ImportError:
    _app = QApplication(sys.argv)
    QMessageBox.critical(None, "缺少套件", '找不到 yt-dlp，請先執行：\npip install -U "yt-dlp[default]"')
    sys.exit(1)

try:  # mutagen 隨 yt-dlp[default] 一起安裝，用來讀取長度、位元率、標籤
    import mutagen
    from mutagen.easyid3 import EasyID3
    from mutagen.id3 import ID3, ID3NoHeaderError
except ImportError:
    mutagen = None


APP_NAME = "MP3 下載器"
APP_VERSION = "2.4"
ERROR_LOG = Path(__file__).with_name("mp3_downloader_error.log")
BITRATES = [("128 kbps", "128"), ("192 kbps（推薦）", "192"),
            ("256 kbps", "256"), ("320 kbps", "320"), ("最佳品質 VBR", "0")]
BROWSERS = [("不使用", None), ("Chrome", "chrome"), ("Edge", "edge"),
            ("Firefox", "firefox"), ("Brave", "brave"), ("Safari", "safari")]
INVALID_CHARS = '<>:"/\\|?*'
SORT_ROLE = Qt.ItemDataRole.UserRole + 1


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------
def find_ffmpeg() -> str | None:
    return shutil.which("ffmpeg")


def detect_js_runtimes() -> dict:
    """偵測系統上可用的 JS 執行環境（YouTube 解碼需要）。"""
    found = {name: {} for name in ("deno", "node", "bun") if shutil.which(name)}
    return found or {"deno": {}}


def fmt_ms(ms) -> str:
    if ms is None or ms < 0:
        return "--:--"
    s = int(ms // 1000)
    h, rem = divmod(s, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def fmt_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return str(n)


def ms_to_qtime(ms: int) -> QTime:
    return QTime(0, 0).addMSecs(int(max(0, ms)))


def qtime_to_ms(t: QTime) -> int:
    return QTime(0, 0).msecsTo(t)


def same_path(a, b) -> bool:
    return os.path.normcase(os.path.abspath(str(a))) == os.path.normcase(os.path.abspath(str(b)))


def unique_path(p: Path) -> Path:
    if not p.exists():
        return p
    i = 2
    while True:
        cand = p.with_name(f"{p.stem} ({i}){p.suffix}")
        if not cand.exists():
            return cand
        i += 1


def clean_error(e: Exception) -> str:
    msg = re.sub(r"\x1b\[[0-9;]*m", "", str(e))
    return msg.replace("ERROR: ", "").strip()


def read_mp3_info(path: Path) -> dict:
    """讀取 MP3 長度（毫秒）、位元率、標籤。"""
    info = {"duration": None, "bitrate": None, "title": "", "artist": ""}
    if mutagen is None:
        return info
    try:
        f = mutagen.File(str(path), easy=True)
        if f is not None:
            info["duration"] = int(f.info.length * 1000)
            info["bitrate"] = int(getattr(f.info, "bitrate", 0) / 1000) or None
            if f.tags:
                info["title"] = (f.tags.get("title") or [""])[0]
                info["artist"] = (f.tags.get("artist") or [""])[0]
    except Exception:
        pass
    return info


def read_cover(path: str) -> bytes | None:
    """讀取 MP3 內嵌的封面圖。"""
    if mutagen is None:
        return None
    try:
        pics = ID3(path).getall("APIC")
        return pics[0].data if pics else None
    except Exception:
        return None


def mp3_source_url(path) -> str | None:
    """讀取 MP3 標籤中記錄的來源網址（下載時由 FFmpegMetadata 寫入）。"""
    if mutagen is None:
        return None
    try:
        tags = ID3(str(path))
        for fr in tags.getall("TXXX"):
            if fr.desc.lower() == "purl" and fr.text:
                return str(fr.text[0])
        for fr in tags.getall("COMM"):
            if fr.text and str(fr.text[0]).startswith("http"):
                return str(fr.text[0])
    except Exception:
        pass
    return None


def pick_thumbnail(info: dict) -> str | None:
    """優先選擇 jpg 縮圖（相容性最好）。"""
    thumbs = info.get("thumbnails") or []
    for t in reversed(thumbs):
        u = t.get("url") or ""
        if u.split("?")[0].lower().endswith((".jpg", ".jpeg", ".png")):
            return u
    return info.get("thumbnail")


def reveal_in_explorer(path: str) -> None:
    if sys.platform.startswith("win"):
        subprocess.Popen(f'explorer /select,"{os.path.normpath(path)}"')
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-R", path])
    else:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(path).parent)))


# ---------------------------------------------------------------------------
# yt-dlp 背景工作
# ---------------------------------------------------------------------------
class QtLogger:
    """把 yt-dlp 的訊息轉送到 GUI 日誌。"""

    def __init__(self, emit):
        self.emit = emit

    def debug(self, msg: str) -> None:
        if not msg.startswith("[debug] "):
            self.info(msg)

    def info(self, msg: str) -> None:
        if not msg.startswith("[download]") or "Destination" in msg:
            self.emit(msg)

    def warning(self, msg: str) -> None:
        self.emit(f"⚠ {msg}")

    def error(self, msg: str) -> None:
        self.emit(f"✘ {clean_error(Exception(msg))}")


def base_ydl_opts(opt: dict, log_emit) -> dict:
    o = {
        "format": "bestaudio/best",
        "noplaylist": True,          # 一次只下載一個
        "playlist_items": "1",       # 若貼上的是播放清單網址，只取第一首
        "js_runtimes": detect_js_runtimes(),
        "logger": QtLogger(log_emit),
        "noprogress": True,
        "retries": 10,
        "fragment_retries": 10,
    }
    if opt.get("browser"):
        o["cookiesfrombrowser"] = (opt["browser"],)
    return o


def first_entry(info: dict) -> tuple[dict, bool]:
    """若為播放清單，回傳第一個項目。"""
    if info.get("_type") == "playlist" or "entries" in info:
        entries = [e for e in (info.get("entries") or []) if e]
        if not entries:
            raise ValueError("播放清單中沒有可下載的項目")
        return entries[0], True
    return info, False


def build_preview(ydl, info: dict, is_playlist: bool) -> dict:
    stream = info.get("url")
    if not stream and info.get("requested_formats"):
        stream = info["requested_formats"][0].get("url")
    thumb = None
    turl = pick_thumbnail(info)
    if turl:
        try:
            thumb = ydl.urlopen(turl).read()
        except Exception:
            thumb = None
    up = info.get("upload_date")
    return {
        "title": info.get("title") or "(無標題)",
        "uploader": info.get("uploader") or info.get("channel") or info.get("artist") or "-",
        "duration": info.get("duration"),
        "site": info.get("extractor_key") or info.get("extractor") or "-",
        "upload_date": f"{up[:4]}-{up[4:6]}-{up[6:]}" if up and len(up) == 8 else "-",
        "webpage_url": info.get("webpage_url") or info.get("original_url"),
        "stream_url": stream,
        "thumbnail": thumb,
        "is_playlist": is_playlist,
    }


class PreviewWorker(QObject):
    log = pyqtSignal(str)
    done = pyqtSignal(dict)
    failed = pyqtSignal(str)
    finished = pyqtSignal()

    def __init__(self, url: str, opt: dict, prepared: dict | None = None):
        super().__init__()
        self.url, self.opt, self.prepared = url, opt, prepared

    def run(self) -> None:
        try:
            with yt_dlp.YoutubeDL(base_ydl_opts(self.opt, self.log.emit)) as ydl:
                if self.prepared:              # 已由其他解析器（例如抖音）取得的資訊
                    info, is_pl = dict(self.prepared), False
                elif is_douyin(self.url):      # yt-dlp 內建的抖音解析器已失效，不使用
                    raise ValueError("抖音連結需由程式內建的抖音解析處理")
                else:
                    info = ydl.extract_info(self.url, download=False)
                    info, is_pl = first_entry(info)
                data = build_preview(ydl, info, is_pl)
            data["url"] = self.url
            self.done.emit(data)
        except Exception as e:
            self.failed.emit(clean_error(e))
        finally:
            self.finished.emit()


class DownloadWorker(QObject):
    log = pyqtSignal(str)
    meta = pyqtSignal(dict)          # 下載前取得的預覽資訊
    progress = pyqtSignal(int, str)  # 百分比(-1=忙碌), 說明
    done = pyqtSignal(str)
    failed = pyqtSignal(str)
    cancelled = pyqtSignal()
    finished = pyqtSignal()

    def __init__(self, url: str, opt: dict, need_meta: bool, prepared: dict | None = None):
        super().__init__()
        self.url, self.opt, self.need_meta, self.prepared = url, opt, need_meta, prepared
        self._cancel = False
        self._final: str | None = None

    def cancel(self) -> None:
        self._cancel = True

    def _progress_hook(self, d: dict) -> None:
        if self._cancel:
            raise DownloadCancelled("使用者已取消")
        if d["status"] == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate")
            done = d.get("downloaded_bytes") or 0
            speed = d.get("speed")
            pct = int(done / total * 100) if total else -1
            spd = f"{speed / 1048576:.2f} MB/s" if speed else "-- MB/s"
            size = (f"{done / 1048576:.1f} / {total / 1048576:.1f} MB" if total
                    else f"{done / 1048576:.1f} MB")
            self.progress.emit(pct, f"下載中　{size}　{spd}")
        elif d["status"] == "finished":
            self.progress.emit(100, "下載完成")

    def _pp_hook(self, d: dict) -> None:
        pp = d.get("postprocessor")
        if d["status"] == "started" and pp == "ExtractAudio":
            self.progress.emit(-1, "轉檔為 MP3 中…")
        elif d["status"] == "started" and pp == "EmbedThumbnail":
            self.progress.emit(-1, "嵌入封面中…")
        elif d["status"] == "finished" and pp == "MoveFiles":
            self._final = (d.get("info_dict") or {}).get("filepath")

    def run(self) -> None:
        o = self.opt
        try:
            out = Path(o["output_dir"]).expanduser().resolve()
            out.mkdir(parents=True, exist_ok=True)
            pps = [
                {"key": "FFmpegExtractAudio", "preferredcodec": "mp3",
                 "preferredquality": o["bitrate"]},
                {"key": "FFmpegMetadata", "add_metadata": True},
            ]
            if o["thumbnail"]:
                pps.append({"key": "EmbedThumbnail"})
            opts = base_ydl_opts(o, self.log.emit) | {
                "paths": {"home": str(out)},
                "outtmpl": "%(title).150B.%(ext)s",
                "postprocessors": pps,
                "writethumbnail": o["thumbnail"],
                "ffmpeg_location": o["ffmpeg"],
                "concurrent_fragment_downloads": 4,
                "progress_hooks": [self._progress_hook],
                "postprocessor_hooks": [self._pp_hook],
            }
            self.progress.emit(-1, "解析網址中…")
            with yt_dlp.YoutubeDL(opts) as ydl:
                if self.prepared:
                    info, is_pl = dict(self.prepared), False
                elif is_douyin(self.url):
                    raise ValueError("抖音連結需由程式內建的抖音解析處理")
                else:
                    info = ydl.extract_info(self.url, download=False)
                    info, is_pl = first_entry(info)
                if self.need_meta:
                    self.meta.emit(build_preview(ydl, info, is_pl) | {"url": self.url})
                if self._cancel:
                    raise DownloadCancelled("使用者已取消")
                # 避免覆蓋「同名但來源不同」的既有檔案（例如兩支標題相同的抖音影片）
                target = Path(ydl.prepare_filename(info)).with_suffix(".mp3")
                if target.exists() and mp3_source_url(target) != info.get("webpage_url"):
                    ydl.params["outtmpl"]["default"] = "%(title).140B (%(id)s).%(ext)s"
                    self.log.emit(f"已有同名檔案「{target.name}」，新檔名會加上影片 ID")
                result = ydl.process_ie_result(info, download=True)
            path = self._final
            if not path:
                reqs = (result or {}).get("requested_downloads") or []
                path = reqs[0].get("filepath") if reqs else None
            if path and Path(path).exists():
                self.done.emit(path)
            else:
                self.failed.emit("下載完成但找不到輸出檔案")
        except DownloadCancelled:
            self.cancelled.emit()
        except Exception as e:
            self.failed.emit(clean_error(e))
        finally:
            self.finished.emit()


# ---------------------------------------------------------------------------
# 抖音（Douyin）
#   yt-dlp 內建的 Douyin 解析器目前因抖音的簽章保護（a_bogus）而無法使用，
#   因此改用抖音行動版分享頁：
#     1. 從分享文字擷取網址 → 短連結轉址 → 19 位數作品 ID
#     2. 快速路徑：匿名 ttwid cookie ＋ 行動版分享頁，解析 window._ROUTER_DATA
#     3. 備援路徑：內嵌瀏覽器（QtWebEngine）開啟 m.douyin.com 分享頁，
#        讀取頁面資料或攔截頁面自己的 /aweme/v1/ 請求（需要驗證時會顯示視窗讓使用者完成）
#     4. 取 video.play_addr，把 playwm 換成 play（無浮水印、無片尾），交給 yt-dlp 下載並轉 MP3
#   （2026-11-29 實測：m.douyin.com/share/video/<id>/ 的 _ROUTER_DATA 內含 play_addr）
# ---------------------------------------------------------------------------
DOUYIN_MOBILE_UA = ("Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/134.0.0.0 Mobile Safari/537.36")
DOUYIN_IPHONE_UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_5 like Mac OS X) AppleWebKit/605.1.15 "
                    "(KHTML, like Gecko) Version/18.5 Mobile/15E148 Safari/604.1")
DOUYIN_TTWID_URL = "https://ttwid.bytedance.com/ttwid/union/register/"
DOUYIN_SHARE_URLS = ["https://www.iesdouyin.com/share/video/{id}/",
                     "https://m.douyin.com/share/video/{id}/"]
DOUYIN_WEB_URL = "https://m.douyin.com/share/video/{id}/"
DOUYIN_PLAY_URL = "https://aweme.snssdk.com/aweme/v1/play/?video_id={uri}&ratio=720p&line=0"

_URL_RE = re.compile(r"https?://[^\s<>\"'，。！？、；：（）【】《》「」]+", re.I)
_DOUYIN_HOST_RE = re.compile(r"(^|\.)(douyin\.com|iesdouyin\.com)$", re.I)
_DOUYIN_ID_RES = [
    re.compile(r"/(?:share/)?(?:video|note|slides)/(\d{15,21})"),
    re.compile(r"[?&#](?:modal_id|aweme_id|item_ids|vid)=(\d{15,21})"),
]


def extract_url(text: str) -> str | None:
    """從一段文字（例如抖音分享口令）中擷取第一個網址。"""
    m = _URL_RE.search(text or "")
    return m.group(0).rstrip(".,;!?)]}") if m else None


def is_douyin(url: str) -> bool:
    try:
        host = urllib.parse.urlparse(url).hostname or ""
    except ValueError:
        return False
    return bool(_DOUYIN_HOST_RE.search(host))


def douyin_id_from_url(url: str) -> str | None:
    for rx in _DOUYIN_ID_RES:
        m = rx.search(url or "")
        if m:
            return m.group(1)
    return None


def _ssl_context():
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def _http(url: str, headers: dict, data: bytes | None = None, timeout: int = 15):
    req = urllib.request.Request(url, data=data, headers=headers)
    opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=_ssl_context()))
    return opener.open(req, timeout=timeout)


def resolve_douyin_id(url: str) -> str:
    """作品網址或短連結（v.douyin.com）→ 作品 ID。"""
    aid = douyin_id_from_url(url)
    if aid:
        return aid
    with _http(url, {"User-Agent": DOUYIN_MOBILE_UA}) as r:
        final = r.geturl()
    aid = douyin_id_from_url(final)
    if not aid:
        raise ValueError("無法從連結取得作品 ID（作品可能已刪除或連結已失效）")
    return aid


def register_ttwid() -> str:
    """向字節跳動註冊匿名 ttwid cookie（不需登入，約一年有效）。"""
    body = json.dumps({"region": "cn", "aid": 1768, "needFid": False, "service": "www.ixigua.com",
                       "migrate_info": {"ticket": "", "source": "node"},
                       "cbUrlProtocol": "https", "union": True}).encode()
    with _http(DOUYIN_TTWID_URL, {"User-Agent": DOUYIN_MOBILE_UA,
                                  "Content-Type": "application/json"}, data=body) as r:
        for h in r.headers.get_all("Set-Cookie") or []:
            m = re.match(r"\s*ttwid=([^;]+)", h)
            if m:
                return m.group(1)
    raise RuntimeError("無法取得 ttwid")


def parse_douyin_page(html: str) -> list:
    """取出頁面內嵌的 JSON 資料（_ROUTER_DATA 或 RENDER_DATA）。"""
    found = []
    m = re.search(r"_ROUTER_DATA\s*=\s*(\{.*?\})\s*;?\s*</script>", html, re.S)
    if m:
        try:
            found.append(json.loads(m.group(1)))
        except ValueError:
            pass
    m = re.search(r'<script[^>]+id="RENDER_DATA"[^>]*>(.*?)</script>', html, re.S)
    if m:
        try:
            found.append(json.loads(urllib.parse.unquote(m.group(1))))
        except ValueError:
            pass
    return found


def find_douyin_item(obj, aweme_id: str | None, depth: int = 0):
    """在 JSON 中遞迴尋找含 video.play_addr 的作品資料（不寫死路徑，較能承受改版）。"""
    if depth > 14:
        return None
    if isinstance(obj, dict):
        v = obj.get("video")
        if obj.get("aweme_id") and isinstance(v, dict) and v.get("play_addr") and \
                (not aweme_id or str(obj["aweme_id"]) == str(aweme_id)):
            return obj
        children = obj.values()
    elif isinstance(obj, list):
        children = obj
    else:
        return None
    for c in children:
        r = find_douyin_item(c, aweme_id, depth + 1)
        if r is not None:
            return r
    return None


def douyin_http_item(aweme_id: str, ttwid: str) -> dict | None:
    """快速路徑：帶 ttwid 請求行動版分享頁並解析。"""
    for tpl in DOUYIN_SHARE_URLS:
        try:
            with _http(tpl.format(id=aweme_id), {"User-Agent": DOUYIN_IPHONE_UA,
                                                 "Cookie": f"ttwid={ttwid}",
                                                 "Accept-Language": "zh-CN,zh;q=0.9"}) as r:
                html = r.read().decode("utf-8", errors="ignore")
        except Exception:
            continue
        for data in parse_douyin_page(html):
            item = find_douyin_item(data, aweme_id)
            if item:
                return item
    return None


def douyin_item_to_info(item: dict, aweme_id: str) -> dict:
    """把抖音作品資料轉成 yt-dlp 的資訊格式，沿用既有的下載／轉檔／封面流程。"""
    if item.get("no_video"):
        raise ValueError("這是圖文作品，沒有可下載的影片音訊")
    v = item.get("video") or {}
    pa = v.get("play_addr") or {}
    urls = []
    for u in pa.get("url_list") or []:
        u = u.replace("/playwm/", "/play/")
        u = re.sub(r"([?&])logo_name=[^&]*&?", r"\1", u).rstrip("&?")
        urls.append(u)
    uri = pa.get("uri") or ""
    if uri and not uri.startswith("http"):
        urls.append(DOUYIN_PLAY_URL.format(uri=urllib.parse.quote(uri)))
    urls = list(dict.fromkeys(urls))
    if not urls:
        raise ValueError("這是圖文作品，沒有可下載的影片音訊" if item.get("images")
                         else "找不到播放位址")
    desc = (item.get("desc") or "").strip()
    title = re.sub(r"#\S+", "", desc.splitlines()[0] if desc else "").strip(" ，,。")
    music = item.get("music") or {}
    title = (title or music.get("title") or f"抖音_{aweme_id}")[:80]
    dur = v.get("duration") or item.get("duration") or 0
    dur = dur / 1000 if dur > 1000 else dur
    cover = None
    for key in ("cover", "origin_cover", "dynamic_cover"):
        lst = (v.get(key) or {}).get("url_list") or []
        if lst:
            cover = lst[0]
            break
    ct = item.get("create_time")
    return {
        "id": str(aweme_id),
        "title": title,
        "description": desc,
        "url": urls[0],
        "ext": "mp4",
        "http_headers": {"User-Agent": DOUYIN_MOBILE_UA, "Referer": "https://m.douyin.com/"},
        "uploader": (item.get("author") or {}).get("nickname"),
        "duration": dur or None,
        "thumbnail": cover,
        "upload_date": datetime.fromtimestamp(int(ct)).strftime("%Y%m%d") if ct else None,
        "webpage_url": f"https://www.douyin.com/video/{aweme_id}",
        "webpage_url_basename": str(aweme_id),
        "webpage_url_domain": "douyin.com",
        "extractor": "douyin",
        "extractor_key": "Douyin",
    }


# 注入頁面：攔截頁面自己發出的 /aweme/v1/ 請求（新版頁面改由前端取資料時使用）
_DY_CAPTURE_JS = r"""
(function () {
  if (window.__dyHooked) return; window.__dyHooked = true; window.__dyCapture = [];
  var keep = function (u, t) { try { if (/\/aweme\/v1\//.test(u)) { window.__dyCapture.push(JSON.parse(t));
      if (window.__dyCapture.length > 30) window.__dyCapture.shift(); } } catch (e) {} };
  var of = window.fetch;
  if (of) window.fetch = function () { var a = arguments; return of.apply(this, a).then(function (r) {
      try { var u = (a[0] && a[0].url) || String(a[0]); if (/\/aweme\/v1\//.test(u)) r.clone().text().then(function (t) { keep(u, t); }); } catch (e) {}
      return r; }); };
  var oo = XMLHttpRequest.prototype.open, os = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.open = function (m, u) { this.__dyUrl = u; return oo.apply(this, arguments); };
  XMLHttpRequest.prototype.send = function () { var x = this; x.addEventListener('load', function () {
      try { if (!x.responseType || x.responseType === 'text') keep(String(x.__dyUrl), x.responseText);
            else if (x.responseType === 'json' && /\/aweme\/v1\//.test(String(x.__dyUrl))) window.__dyCapture.push(x.response); } catch (e) {} });
    return os.apply(this, arguments); };
})();
"""

# 在頁面資料中找作品；找到含 play_addr 的作品回傳精簡 JSON，圖文作品回傳 no_video
_DY_FIND_JS = r"""
(function (tid) {
  function find(o, d, needVideo) { if (!o || typeof o !== 'object' || d > 14) return null;
    if (o.aweme_id && String(o.aweme_id) === tid && (!needVideo || (o.video && o.video.play_addr))) return o;
    for (var k in o) { var r = null; try { r = find(o[k], d + 1, needVideo); } catch (e) {} if (r) return r; } return null; }
  var srcs = [window._ROUTER_DATA, window.__dyCapture];
  try { var el = document.getElementById('RENDER_DATA'); if (el) srcs.push(JSON.parse(decodeURIComponent(el.textContent))); } catch (e) {}
  for (var i = 0; i < srcs.length; i++) { var it = find(srcs[i], 0, true); if (it) {
    return JSON.stringify({aweme_id: String(it.aweme_id), desc: it.desc, create_time: it.create_time,
      author: {nickname: it.author && it.author.nickname},
      music: it.music ? {title: it.music.title, author: it.music.author} : null,
      video: {play_addr: it.video.play_addr, cover: it.video.cover, origin_cover: it.video.origin_cover,
              duration: it.video.duration}, duration: it.duration}); } }
  for (var j = 0; j < srcs.length; j++) { var p = find(srcs[j], 0, false);
    if (p && p.images && p.images.length) return JSON.stringify({aweme_id: String(p.aweme_id), no_video: true}); }
  var cap = document.querySelector('iframe[src*="captcha" i], iframe[src*="verify" i], [id*="captcha" i], ' +
    '[class*="captcha" i], [id*="verify-bar" i], [class*="verify-bar" i], [class*="secsdk-captcha" i]');
  if (cap && cap.getBoundingClientRect().width > 0) return JSON.stringify({state: 'captcha'});
  return null;
})("%s")
"""

# 隱藏抖音的登入面板／「打開 App」引導，避免擋住頁面（只隱藏畫面，不影響資料讀取）
_DY_NOLOGIN_JS = r"""
(function () {
  if (window.__dyNoLogin) return; window.__dyNoLogin = true;
  var css = '[id^="login-full-panel"],#login-panel-new,#douyin-login-new-id,.douyin_login_new_class,' +
    '[id^="douyin_login_comp"],[id^="douyin_login_landing"],.login-mask,[class*="login-guide" i],' +
    '[class*="loginGuide"],[class*="open-app-banner" i]{display:none !important;}' +
    'html,body{overflow:auto !important;}';
  function addStyle() { if (document.getElementById('__dy_nologin')) return;
    var root = document.head || document.documentElement; if (!root) return;
    var st = document.createElement('style'); st.id = '__dy_nologin'; st.textContent = css; root.appendChild(st); }
  function sweep() { addStyle(); var els = document.querySelectorAll('div,section,article,aside');
    for (var i = 0; i < els.length; i++) { var e = els[i], cs = getComputedStyle(e);
      if (cs.position !== 'fixed' || (parseInt(cs.zIndex) || 0) < 100 || cs.display === 'none') continue;
      var t = e.innerText || '';
      if (/登录|登入|扫码|手机号/.test(t) && !/安全验证|拖动|滑块|请完成下列验证/.test(t))
        e.style.setProperty('display', 'none', 'important'); } }
  sweep();
  new MutationObserver(function () { clearTimeout(window.__dyT); window.__dyT = setTimeout(sweep, 200); })
    .observe(document, {childList: true, subtree: true});
})();
"""

_DY_PROFILE = None


def douyin_profile():
    """內嵌瀏覽器使用獨立、可保存 cookie 的設定檔（第二次之後會更快）。"""
    global _DY_PROFILE
    if _DY_PROFILE is None:
        p = QWebEngineProfile("MP3Downloader-Douyin", QApplication.instance())
        p.setHttpUserAgent(DOUYIN_MOBILE_UA)
        p.setHttpAcceptLanguage("zh-CN,zh;q=0.9")
        p.setPersistentCookiesPolicy(QWebEngineProfile.PersistentCookiesPolicy.AllowPersistentCookies)
        s = QWebEngineScript()
        s.setName("dy-capture")
        s.setSourceCode(_DY_CAPTURE_JS)
        s.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentCreation)
        s.setWorldId(QWebEngineScript.ScriptWorldId.MainWorld)
        s.setRunsOnSubFrames(False)
        p.scripts().insert(s)
        s2 = QWebEngineScript()
        s2.setName("dy-nologin")
        s2.setSourceCode(_DY_NOLOGIN_JS)
        s2.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentReady)
        s2.setWorldId(QWebEngineScript.ScriptWorldId.MainWorld)
        s2.setRunsOnSubFrames(False)
        p.scripts().insert(s2)
        _DY_PROFILE = p
    return _DY_PROFILE


class DouyinWebResolver(QObject):
    """用內嵌瀏覽器開啟抖音行動版分享頁並讀取作品資料。"""
    done = pyqtSignal(str, dict)
    failed = pyqtSignal(str)
    status = pyqtSignal(str)
    RELOAD_AT, RELOAD2_AT, SHOW_AT, TIMEOUT = 7.0, 18.0, 35.0, 90.0

    def __init__(self, aweme_id: str | None, src_url: str, parent_widget: QWidget):
        super().__init__(parent_widget)
        self.aid, self.src_url = aweme_id, src_url
        self.elapsed, self.closed = 0.0, False
        self.reloads, self.bounces = 0, 0
        self.dialog = QDialog(parent_widget)
        self.dialog.setWindowTitle("抖音解析")
        self.dialog.resize(420, 780)
        lay = QVBoxLayout(self.dialog)
        self.note = QLabel("正在讀取抖音作品…\n若出現驗證（例如滑塊），請在下方完成，完成後會自動繼續。")
        self.note.setWordWrap(True)
        lay.addWidget(self.note)
        self.view = QWebEngineView(self.dialog)
        self.page = QWebEnginePage(douyin_profile(), self.view)
        self.view.setPage(self.page)
        lay.addWidget(self.view, 1)
        self.page.urlChanged.connect(self._on_url)
        self.dialog.rejected.connect(lambda: self._fail("已取消抖音解析"))
        self.timer = QTimer(self)
        self.timer.setInterval(600)
        self.timer.timeout.connect(self._poll)

    def start(self) -> None:
        target = DOUYIN_WEB_URL.format(id=self.aid) if self.aid else self.src_url
        self.page.load(QUrl(target))
        self.timer.start()

    def cancel(self) -> None:
        self._fail("已取消抖音解析")

    def _on_url(self, qurl: QUrl) -> None:
        url = qurl.toString()
        if not self.aid:
            aid = douyin_id_from_url(url)
            if aid:
                self.aid = aid
                self.page.load(QUrl(DOUYIN_WEB_URL.format(id=aid)))
            return
        # 被導向桌面版／登入頁／精選頁（會出現登入畫面或其他影片）→ 導回行動版分享頁
        share = DOUYIN_WEB_URL.format(id=self.aid)
        if url.rstrip("/") != share.rstrip("/") and self.bounces < 3 and (
                "www.douyin.com" in url or re.search(r"passport|/login|jingxuan|modal_id=", url)):
            self.bounces += 1
            self.page.load(QUrl(share))

    def _poll(self) -> None:
        if self.closed:
            return
        self.elapsed += self.timer.interval() / 1000
        if self.aid:
            self.page.runJavaScript(_DY_FIND_JS % self.aid, 0, self._on_js)
        # 第一次載入時抖音才設定 cookie，重新整理後即有資料
        for at, n in ((self.RELOAD_AT, 0), (self.RELOAD2_AT, 1)):
            if self.elapsed >= at and self.reloads == n:
                self.reloads += 1
                self.page.load(QUrl(DOUYIN_WEB_URL.format(id=self.aid)) if self.aid else QUrl(self.src_url))
        if self.elapsed >= self.SHOW_AT:          # 最後手段：讓使用者看看頁面狀況（登入面板已自動隱藏）
            self._show_dialog("抖音回應較慢，請確認視窗中的頁面是否正常顯示…")
        if self.elapsed >= self.TIMEOUT:
            self._fail("抖音解析逾時，請稍後再試，或確認網址可在瀏覽器中開啟")

    def _show_dialog(self, msg: str) -> None:
        if not self.dialog.isVisible():
            self.status.emit(msg)
            self.dialog.show()

    def _on_js(self, result) -> None:
        if self.closed or not result:
            return
        try:
            item = json.loads(result)
        except (TypeError, ValueError):
            return
        if item.get("state") == "captcha":        # 只有真的出現驗證碼才顯示視窗
            self._show_dialog("抖音要求安全驗證，請在跳出的視窗中完成，完成後會自動繼續…")
            return
        self._cleanup()
        self.done.emit(self.aid, item)

    def _fail(self, msg: str) -> None:
        if self.closed:
            return
        self._cleanup()
        self.failed.emit(msg)

    def _cleanup(self) -> None:
        self.closed = True
        self.timer.stop()
        self.dialog.blockSignals(True)
        self.dialog.hide()
        self.page.triggerAction(QWebEnginePage.WebAction.Stop)
        self.view.setPage(None)
        self.page.deleteLater()
        self.dialog.deleteLater()


class DouyinResolver(QObject):
    """抖音網址 → yt-dlp 資訊：先試快速 HTTP 路徑，失敗再用內嵌瀏覽器。"""
    done = pyqtSignal(dict)
    failed = pyqtSignal(str)
    status = pyqtSignal(str)
    _http_result = pyqtSignal(object, object, str, str)

    def __init__(self, url: str, ttwid: str, parent_widget: QWidget):
        super().__init__(parent_widget)
        self.url, self.ttwid, self.parent_widget = url, ttwid or "", parent_widget
        self.web: DouyinWebResolver | None = None
        self.cancelled = False
        self._http_result.connect(self._on_http)

    def start(self) -> None:
        self.status.emit("解析抖音作品中…")
        threading.Thread(target=self._http_work, daemon=True).start()

    def cancel(self) -> None:
        self.cancelled = True
        if self.web:
            self.web.cancel()
        else:
            self.failed.emit("已取消抖音解析")

    def _http_work(self) -> None:
        aid, item, err = None, None, ""
        try:
            aid = resolve_douyin_id(self.url)
            if not self.ttwid:
                self.ttwid = register_ttwid()
            item = douyin_http_item(aid, self.ttwid)
        except Exception as e:
            err = str(e)
        self._http_result.emit(aid, item, self.ttwid, err)

    def _on_http(self, aid, item, ttwid, err) -> None:
        if self.cancelled:
            return
        self.ttwid = ttwid
        if item:
            self._finish(aid, item)
            return
        if not aid and err.startswith("無法從連結取得作品 ID"):
            self.failed.emit(err)          # 連結已失效／作品已刪除，不必再試瀏覽器
            return
        if not HAS_WEBENGINE:
            self.failed.emit("抖音需要內嵌瀏覽器元件才能解析，請先執行：\n"
                             "pip install PyQt6-WebEngine\n然後重新開啟程式。"
                             + (f"\n（快速路徑：{err}）" if err else ""))
            return
        self.status.emit("使用內嵌瀏覽器解析抖音作品中…")
        self.web = DouyinWebResolver(aid, self.url, self.parent_widget)
        self.web.done.connect(self._finish)
        self.web.failed.connect(self.failed.emit)
        self.web.status.connect(self.status.emit)
        self.web.start()

    def _finish(self, aid: str, item: dict) -> None:
        try:
            self.done.emit(douyin_item_to_info(item, aid))
        except Exception as e:
            self.failed.emit(str(e))


# ---------------------------------------------------------------------------
# 播放器（下方播放列）
# ---------------------------------------------------------------------------
class PlayerBar(QFrame):
    error = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.player.setAudioOutput(self.audio)
        self._current: str | None = None
        self._kind: str | None = None        # "file" / "url"
        self._pending_seek: int | None = None
        self._stop_at: int | None = None
        self._dragging = False

        self.cover = QLabel()
        self.cover.setFixedSize(56, 56)
        self.cover.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.cover.setStyleSheet("background:#e4e4e4; border-radius:4px; color:#888;")
        self.cover.setText("♪")
        self._icon_play = self.style().standardIcon(QStyle.StandardPixmap.SP_MediaPlay)
        self._icon_pause = self.style().standardIcon(QStyle.StandardPixmap.SP_MediaPause)
        self.play_btn = QPushButton()
        self.play_btn.setIcon(self._icon_play)
        self.play_btn.setToolTip("播放／暫停")
        self.stop_btn = QPushButton()
        self.stop_btn.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_MediaStop))
        self.stop_btn.setToolTip("停止")
        for b in (self.play_btn, self.stop_btn):
            b.setFixedSize(40, 34)
        self.title = QLabel("未播放")
        self.title.setStyleSheet("font-weight:bold;")
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, 0)
        self.time_label = QLabel("0:00 / 0:00")
        self.time_label.setMinimumWidth(110)
        self.vol = QSlider(Qt.Orientation.Horizontal)
        self.vol.setRange(0, 100)
        self.vol.setFixedWidth(100)

        mid = QVBoxLayout()
        mid.addWidget(self.title)
        row = QHBoxLayout()
        row.addWidget(self.slider, 1)
        row.addWidget(self.time_label)
        mid.addLayout(row)
        lay = QHBoxLayout(self)
        lay.addWidget(self.cover)
        lay.addWidget(self.play_btn)
        lay.addWidget(self.stop_btn)
        lay.addLayout(mid, 1)
        lay.addWidget(QLabel("音量"))
        lay.addWidget(self.vol)

        self.play_btn.clicked.connect(self.toggle)
        self.stop_btn.clicked.connect(self.stop)
        self.vol.valueChanged.connect(lambda v: self.audio.setVolume(v / 100))
        self.slider.sliderPressed.connect(self._on_press)
        self.slider.sliderReleased.connect(self._on_release)
        self.slider.sliderMoved.connect(lambda v: self._update_time(v))
        self.player.positionChanged.connect(self._on_position)
        self.player.durationChanged.connect(self._on_duration)
        self.player.playbackStateChanged.connect(self._on_state)
        self.player.mediaStatusChanged.connect(self._on_status)
        self.player.errorOccurred.connect(self._on_error)
        self.vol.setValue(80)

    # ---- 外部呼叫 ----
    def play_file(self, path: str, start_ms: int | None = None, stop_ms: int | None = None) -> None:
        path = str(path)
        same = self._kind == "file" and self._current and same_path(self._current, path)
        if not same:
            self.player.stop()
            self.player.setSource(QUrl.fromLocalFile(path))
            self._current, self._kind = path, "file"
            self._set_title(Path(path).stem)
            data = read_cover(path)
            pm = QPixmap()
            self._set_cover(pm if data and pm.loadFromData(data) else None)
        self._stop_at = stop_ms
        if start_ms is not None:
            loaded = self.player.mediaStatus() in (
                QMediaPlayer.MediaStatus.LoadedMedia, QMediaPlayer.MediaStatus.BufferedMedia,
                QMediaPlayer.MediaStatus.BufferingMedia, QMediaPlayer.MediaStatus.EndOfMedia)
            if same and loaded:
                self.player.setPosition(start_ms)
            else:
                self._pending_seek = start_ms
        self.player.play()

    def play_url(self, url: str, title: str, cover: QPixmap | None) -> None:
        self.player.stop()
        self.player.setSource(QUrl(url))
        self._current, self._kind = url, "url"
        self._stop_at = None
        self._set_title(f"[試聽] {title}")
        self._set_cover(cover)
        self.player.play()

    def is_playing_file(self, path) -> bool:
        return self._kind == "file" and bool(self._current) and same_path(self._current, path)

    def position(self) -> int:
        return self.player.position()

    def release(self, path=None) -> None:
        """停止並釋放檔案（Windows 上被開啟的檔案無法改名或刪除）。"""
        if self._current is None:
            return
        if path is not None and not self.is_playing_file(path):
            return
        self.player.stop()
        self.player.setSource(QUrl())
        self._current = self._kind = None
        self._stop_at = self._pending_seek = None
        self._set_title("未播放")
        self._set_cover(None)
        self.slider.setRange(0, 0)
        self.time_label.setText("0:00 / 0:00")
        QCoreApplication.processEvents()

    def toggle(self) -> None:
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
        elif self._current:
            self._stop_at = None
            self.player.play()

    def stop(self) -> None:
        self._stop_at = None
        self.player.stop()

    def seek(self, ms: int) -> None:
        self._stop_at = None
        self.player.setPosition(int(ms))
        if self.player.playbackState() != QMediaPlayer.PlaybackState.PlayingState:
            self.player.play()

    # ---- 內部 ----
    def _set_title(self, text: str) -> None:
        fm = self.title.fontMetrics()
        self.title.setText(fm.elidedText(text, Qt.TextElideMode.ElideRight, 520))
        self.title.setToolTip(text)

    def _set_cover(self, pm: QPixmap | None) -> None:
        if pm and not pm.isNull():
            self.cover.setPixmap(pm.scaled(56, 56, Qt.AspectRatioMode.KeepAspectRatio,
                                           Qt.TransformationMode.SmoothTransformation))
        else:
            self.cover.setPixmap(QPixmap())
            self.cover.setText("♪")

    def _update_time(self, pos: int) -> None:
        self.time_label.setText(f"{fmt_ms(pos)} / {fmt_ms(self.player.duration())}")

    def _on_press(self) -> None:
        self._dragging = True

    def _on_release(self) -> None:
        self._dragging = False
        self._stop_at = None
        self.player.setPosition(self.slider.value())

    def _on_position(self, pos: int) -> None:
        if not self._dragging:
            self.slider.setValue(pos)
            self._update_time(pos)
        if self._stop_at is not None and pos >= self._stop_at:
            self._stop_at = None
            self.player.pause()

    def _on_duration(self, d: int) -> None:
        self.slider.setRange(0, d)
        self._update_time(self.player.position())

    def _on_state(self, state) -> None:
        self.play_btn.setIcon(self._icon_pause if state == QMediaPlayer.PlaybackState.PlayingState
                              else self._icon_play)

    def _on_status(self, status) -> None:
        if self._pending_seek is not None and status in (
                QMediaPlayer.MediaStatus.LoadedMedia, QMediaPlayer.MediaStatus.BufferedMedia):
            self.player.setPosition(self._pending_seek)
            self._pending_seek = None

    def _on_error(self, err, msg: str) -> None:
        if err != QMediaPlayer.Error.NoError:
            self.error.emit(msg or "無法播放")


# ---------------------------------------------------------------------------
# 編輯標籤對話框
# ---------------------------------------------------------------------------
class TagDialog(QDialog):
    FIELDS = [("title", "標題"), ("artist", "演出者"), ("album", "專輯"),
              ("date", "年份"), ("genre", "類型")]

    def __init__(self, path: str, parent=None):
        super().__init__(parent)
        self.path = path
        self.setWindowTitle(f"編輯標籤 - {Path(path).name}")
        self.setMinimumWidth(420)
        try:
            self.tags = EasyID3(path)
        except ID3NoHeaderError:
            self.tags = EasyID3()
        form = QFormLayout(self)
        self.edits: dict[str, QLineEdit] = {}
        for key, label in self.FIELDS:
            e = QLineEdit((self.tags.get(key) or [""])[0])
            self.edits[key] = e
            form.addRow(label + "：", e)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        form.addRow(bb)

    def save(self) -> None:
        for key, e in self.edits.items():
            v = e.text().strip()
            if v:
                self.tags[key] = v
            elif key in self.tags:
                del self.tags[key]
        self.tags.save(self.path, v2_version=3)


class SortItem(QTableWidgetItem):
    """顯示格式化文字，但依實際數值排序。"""

    def __init__(self, text: str, key):
        super().__init__(text)
        self.setData(SORT_ROLE, key)

    def __lt__(self, other) -> bool:
        a, b = self.data(SORT_ROLE), other.data(SORT_ROLE)
        if a is not None and b is not None:
            return a < b
        return super().__lt__(other)


# ---------------------------------------------------------------------------
# 波形圖
# ---------------------------------------------------------------------------
WAVE_RATE = 8000  # 解碼取樣率（只用於繪圖，不影響音質）


def fmt_ms_fine(ms) -> str:
    """精確到 0.1 秒的時間格式，例如 1:23.4"""
    ms = max(0, int(ms))
    s, rem = divmod(ms, 1000)
    h, s2 = divmod(s, 3600)
    m, s2 = divmod(s2, 60)
    return f"{h}:{m:02d}:{s2:02d}.{rem // 100}" if h else f"{m}:{s2:02d}.{rem // 100}"


def compute_peaks(path: str, ffmpeg: str, duration_ms: int = 0) -> dict:
    """用 FFmpeg 把音訊解碼成單聲道 PCM，計算每一小段的最小／最大值（峰值）。"""
    bucket_ms = 10 if duration_ms <= 20 * 60 * 1000 else 50   # 長檔案降低解析度以節省記憶體
    bs = WAVE_RATE * bucket_ms // 1000                         # 每段的樣本數
    cmd = [ffmpeg, "-v", "error", "-nostdin", "-i", path, "-map", "0:a:0", "-ac", "1",
           "-ar", str(WAVE_RATE), "-f", "s16le", "-acodec", "pcm_s16le", "-"]
    kw = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform.startswith("win") else {}
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **kw)
    lo, hi = array("h"), array("h")
    step = bs * 2
    swap = sys.byteorder == "big"
    buf, total = b"", 0
    try:
        while True:
            data = proc.stdout.read(step * 1000)
            if not data:
                break
            buf += data
            n = len(buf) // step * step
            if n:
                a = array("h")
                a.frombytes(buf[:n])
                buf = buf[n:]
                if swap:
                    a.byteswap()
                for i in range(0, len(a), bs):
                    seg = a[i:i + bs]
                    lo.append(min(seg))
                    hi.append(max(seg))
                total += len(a)
        if len(buf) >= 2:
            a = array("h")
            a.frombytes(buf[: len(buf) // 2 * 2])
            if swap:
                a.byteswap()
            lo.append(min(a))
            hi.append(max(a))
            total += len(a)
    finally:
        proc.stdout.close()
        rc = proc.wait()
    if rc != 0 or not lo:
        raise RuntimeError("FFmpeg 無法解析此音訊檔")
    return {"lo": lo, "hi": hi, "bucket_ms": bucket_ms,
            "duration": int(total * 1000 / WAVE_RATE),
            "peak": max(max(hi), -min(lo), 1)}


class WaveformLoader(QObject):
    """在背景執行緒計算波形，並快取結果（檔案內容改變時自動重算）。"""
    loaded = pyqtSignal(str, object)
    failed = pyqtSignal(str, str)
    _result = pyqtSignal(str, object, object, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._cache: dict = {}
        self._busy = False
        self._pending: tuple | None = None
        self._result.connect(self._on_result)

    @staticmethod
    def _key(path: str) -> tuple:
        st = os.stat(path)
        return (os.path.normcase(os.path.abspath(path)), st.st_mtime_ns, st.st_size)

    def request(self, path: str, ffmpeg: str, duration_ms: int = 0) -> None:
        try:
            key = self._key(path)
        except OSError as e:
            self.failed.emit(path, str(e))
            return
        if key in self._cache:
            self.loaded.emit(path, self._cache[key])
            return
        if self._busy:                      # 一次只算一個，只保留最新的請求
            self._pending = (path, ffmpeg, duration_ms)
            return
        self._busy = True
        threading.Thread(target=self._work, args=(path, ffmpeg, duration_ms, key), daemon=True).start()

    def _work(self, path, ffmpeg, duration_ms, key) -> None:
        try:
            self._result.emit(path, key, compute_peaks(path, ffmpeg, duration_ms), "")
        except Exception as e:
            self._result.emit(path, key, None, str(e) or "無法解析音訊")

    def _on_result(self, path, key, data, err) -> None:
        self._busy = False
        if data is not None:
            if len(self._cache) >= 30:
                self._cache.pop(next(iter(self._cache)))
            self._cache[key] = data
            self.loaded.emit(path, data)
        else:
            self.failed.emit(path, err)
        if self._pending:
            nxt, self._pending = self._pending, None
            self.request(*nxt)


class WaveformWidget(QWidget):
    """
    波形圖：顯示整首歌的音量起伏、剪輯範圍、淡入淡出與播放位置。
      點擊 → 跳到該位置播放　　拖曳 → 選取剪輯範圍　　拖曳藍色邊線 → 微調開始／結束
      滾輪 → 縮放　Shift+滾輪 → 平移　雙擊 → 顯示全部
      空白鍵 → 播放／暫停　I／O → 以目前播放位置設定開始／結束
    """
    seekRequested = pyqtSignal(int)
    rangeChanged = pyqtSignal(int, int)
    togglePlay = pyqtSignal()
    M, RULER, HANDLE, MIN_CLIP = 10, 20, 6, 100

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(150)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self._data: dict | None = None
        self._msg = "選擇檔案後顯示波形"
        self._dur = 1
        self._start = self._end = 0
        self._play = -1
        self._fi = self._fo = 0
        self._view = (0, 1)
        self._drag: str | None = None
        self._press_x = 0.0
        self._anchor = 0
        self._hover: float | None = None
        self._cols = None
        self._cols_key = None

    # ---- 公開方法 ----
    def set_message(self, msg: str) -> None:
        self._data, self._msg, self._play, self._cols = None, msg, -1, None
        self.update()

    def set_data(self, data: dict) -> None:
        self._data = data
        self._dur = max(1, data["duration"])
        self._view = (0, self._dur)
        self._cols = None
        if self._end <= self._start:
            self._start, self._end = 0, self._dur
        self.update()

    def set_range(self, start_ms: int, end_ms: int) -> None:
        if (start_ms, end_ms) != (self._start, self._end):
            self._start, self._end = start_ms, end_ms
            self.update()

    def set_fades(self, fade_in_ms: int, fade_out_ms: int) -> None:
        if (fade_in_ms, fade_out_ms) != (self._fi, self._fo):
            self._fi, self._fo = fade_in_ms, fade_out_ms
            self.update()

    def set_playhead(self, ms: int) -> None:
        if ms == self._play:
            return
        self._play = ms
        if self._data and ms >= 0 and self._drag is None:   # 放大檢視時自動跟隨播放位置
            v0, v1 = self._view
            span = v1 - v0
            if span < self._dur and not (v0 <= ms <= v1):
                self._set_view(ms - span * 0.1, span)
        self.update()

    def zoom_fit(self) -> None:
        if self._data:
            self._set_view(0, self._dur)

    # ---- 座標換算 ----
    def _rect(self) -> QRectF:
        return QRectF(self.M, 6, max(10, self.width() - 2 * self.M),
                      max(20, self.height() - self.RULER - 10))

    def _x(self, ms: float) -> float:
        r, (v0, v1) = self._rect(), self._view
        return r.left() + (ms - v0) / max(1, v1 - v0) * r.width()

    def _ms(self, x: float) -> int:
        r, (v0, v1) = self._rect(), self._view
        t = v0 + (x - r.left()) / r.width() * (v1 - v0)
        return int(max(0, min(self._dur, t)))

    def _set_view(self, start: float, span: float) -> None:
        span = max(min(1000, self._dur), min(self._dur, span))
        start = max(0, min(self._dur - span, start))
        self._view = (start, start + span)
        self._cols = None
        self.update()

    def _columns(self) -> list:
        """把峰值資料依目前寬度與縮放範圍彙整成每個像素一欄。"""
        r = self._rect()
        w = int(r.width())
        key = (w, self._view)
        if self._cols is not None and self._cols_key == key:
            return self._cols
        lo, hi, bms = self._data["lo"], self._data["hi"], self._data["bucket_ms"]
        n = len(lo)
        v0, v1 = self._view
        cols = []
        for i in range(w):
            a = int((v0 + (v1 - v0) * i / w) / bms)
            b = max(a + 1, int(math.ceil((v0 + (v1 - v0) * (i + 1) / w) / bms)))
            if a >= n:
                cols.append(None)
                continue
            b = min(b, n)
            cols.append((min(lo[a:b]), max(hi[a:b])))
        self._cols, self._cols_key = cols, key
        return cols

    # ---- 繪圖 ----
    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#f7f9fc"))
        r = self._rect()
        p.setPen(QColor("#d5dbe3"))
        p.drawRect(r)
        if not self._data:
            p.setPen(QColor("#888888"))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self._msg)
            return
        p.setClipRect(r.adjusted(-1, -1, 2, 2))
        cy, half = r.center().y(), r.height() / 2 - 2
        xs = max(r.left(), min(r.right(), self._x(self._start)))
        xe = max(r.left(), min(r.right(), self._x(min(self._end, self._dur))))

        p.fillRect(QRectF(xs, r.top(), xe - xs, r.height()), QColor(33, 118, 210, 30))
        p.setPen(QColor("#cfd6df"))
        p.drawLine(QPointF(r.left(), cy), QPointF(r.right(), cy))

        peak = self._data["peak"]
        inside, outside = [], []
        for i, c in enumerate(self._columns()):
            if c is None:
                continue
            x = r.left() + i + 0.5
            y1, y2 = cy - c[1] / peak * half, cy - c[0] / peak * half
            if y2 - y1 < 1:
                y2 = y1 + 1
            (inside if xs <= x <= xe else outside).append(QLineF(x, y1, x, y2))
        p.setPen(QPen(QColor("#1e88e5"), 1))
        p.drawLines(inside)
        p.setPen(QPen(QColor("#b0bac5"), 1))
        p.drawLines(outside)

        # 淡入淡出
        if self._fi > 0:
            self._draw_fade(p, r, cy, self._x(self._start),
                            self._x(min(self._end, self._start + self._fi)), rising=True)
        if self._fo > 0:
            self._draw_fade(p, r, cy, self._x(max(self._start, self._end - self._fo)),
                            self._x(self._end), rising=False)

        # 開始／結束把手（只畫在可視範圍內的）
        for ms in (self._start, min(self._end, self._dur)):
            x = self._x(ms)
            if not (r.left() - 1 <= x <= r.right() + 1):
                continue
            p.setPen(QPen(QColor("#1565c0"), 2))
            p.drawLine(QPointF(x, r.top()), QPointF(x, r.bottom()))
            p.fillRect(QRectF(x - 5, r.top(), 10, 10), QColor("#1565c0"))
            p.fillRect(QRectF(x - 5, r.bottom() - 10, 10, 10), QColor("#1565c0"))

        # 播放位置
        if 0 <= self._play <= self._dur:
            x = self._x(self._play)
            p.setPen(QPen(QColor("#e53935"), 2))
            p.drawLine(QPointF(x, r.top()), QPointF(x, r.bottom()))

        # 滑鼠位置時間
        if self._hover is not None:
            x = self._hover
            p.setPen(QPen(QColor(0, 0, 0, 100), 1, Qt.PenStyle.DashLine))
            p.drawLine(QPointF(x, r.top()), QPointF(x, r.bottom()))
            text = fmt_ms_fine(self._ms(x))
            fm = p.fontMetrics()
            tw = fm.horizontalAdvance(text) + 10
            bx = x + 6 if x + 6 + tw < r.right() else x - 6 - tw
            box = QRectF(bx, r.top() + 14, tw, fm.height() + 4)
            p.fillRect(box, QColor(40, 40, 40, 200))
            p.setPen(QColor("white"))
            p.drawText(box, Qt.AlignmentFlag.AlignCenter, text)

        p.setClipping(False)
        self._draw_ruler(p, r)

    def _draw_fade(self, p: QPainter, r: QRectF, cy: float, x1: float, x2: float, rising: bool) -> None:
        top, bot = r.top(), r.bottom()
        xz = x1 if rising else x2          # 音量為 0 的一端
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 170))
        p.drawPolygon(QPolygonF([QPointF(x1, top), QPointF(x2, top), QPointF(xz, cy)]))
        p.drawPolygon(QPolygonF([QPointF(x1, bot), QPointF(x2, bot), QPointF(xz, cy)]))
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(QPen(QColor("#fb8c00"), 1.5))
        xf = x2 if rising else x1          # 音量為滿的一端
        p.drawLine(QPointF(xz, cy), QPointF(xf, top))
        p.drawLine(QPointF(xz, cy), QPointF(xf, bot))
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        p.setBrush(Qt.BrushStyle.NoBrush)

    def _draw_ruler(self, p: QPainter, r: QRectF) -> None:
        v0, v1 = self._view
        span = max(1, v1 - v0)
        px_per_ms = r.width() / span
        steps = [100, 200, 500, 1000, 2000, 5000, 10000, 15000, 30000, 60000,
                 120000, 300000, 600000, 900000, 1800000, 3600000]
        step = next((s for s in steps if s * px_per_ms >= 70), steps[-1])
        f = p.font()
        f.setPointSizeF(max(7.0, f.pointSizeF() - 1.5))
        p.setFont(f)
        y = r.bottom() + 2
        p.setPen(QColor("#7a8696"))
        t = math.ceil(v0 / step) * step
        while t <= v1:
            x = self._x(t)
            p.drawLine(QPointF(x, y), QPointF(x, y + 4))
            p.drawText(QPointF(x + 3, y + 14), fmt_ms(t) if step >= 1000 else fmt_ms_fine(t))
            t += step
        if span < self._dur - 1:   # 放大中：在波形右上角顯示倍率
            text = f"放大 ×{self._dur / span:.1f}　雙擊顯示全部"
            tw = p.fontMetrics().horizontalAdvance(text) + 12
            box = QRectF(r.right() - tw - 4, r.top() + 4, tw, p.fontMetrics().height() + 4)
            p.fillRect(box, QColor(21, 101, 192, 220))
            p.setPen(QColor("white"))
            p.drawText(box, Qt.AlignmentFlag.AlignCenter, text)

    # ---- 滑鼠與鍵盤 ----
    def _near_handle(self, x: float) -> str | None:
        if not self._data:
            return None
        ds, de = abs(x - self._x(self._start)), abs(x - self._x(self._end))
        if min(ds, de) > self.HANDLE:
            return None
        return "start" if ds < de else "end"

    def mousePressEvent(self, e) -> None:
        if not self._data or e.button() != Qt.MouseButton.LeftButton:
            return
        x = e.position().x()
        self._drag = self._near_handle(x) or "pending"
        self._press_x, self._anchor = x, self._ms(x)

    def mouseMoveEvent(self, e) -> None:
        if not self._data:
            return
        x = e.position().x()
        self._hover = x
        self._drag_to(x)
        on_handle = self._drag in ("start", "end") or (self._drag is None and self._near_handle(x))
        self.setCursor(Qt.CursorShape.SizeHorCursor if on_handle else Qt.CursorShape.IBeamCursor)
        self.update()

    def _drag_to(self, x: float) -> None:
        if self._drag == "start":
            self._start = max(0, min(self._ms(x), self._end - self.MIN_CLIP))
            self.rangeChanged.emit(self._start, self._end)
        elif self._drag == "end":
            self._end = min(self._dur, max(self._ms(x), self._start + self.MIN_CLIP))
            self.rangeChanged.emit(self._start, self._end)
        elif self._drag == "pending" and abs(x - self._press_x) > 4:
            self._drag = "new"
        if self._drag == "new":
            a, b = sorted((self._anchor, self._ms(x)))
            if b - a >= self.MIN_CLIP:
                self._start, self._end = a, b
                self.rangeChanged.emit(a, b)

    def mouseReleaseEvent(self, e) -> None:
        if self._drag == "pending":
            self.seekRequested.emit(self._ms(e.position().x()))
        elif self._drag:
            self._drag_to(e.position().x())   # 以放開滑鼠的位置為準
        self._drag = None
        self.update()

    def mouseDoubleClickEvent(self, _e) -> None:
        self.zoom_fit()

    def leaveEvent(self, _e) -> None:
        self._hover = None
        self.update()

    def wheelEvent(self, e) -> None:
        if not self._data:
            return
        d = e.angleDelta()
        v0, v1 = self._view
        span = v1 - v0
        if e.modifiers() & Qt.KeyboardModifier.ShiftModifier or d.x():
            delta = d.y() or d.x()
            self._set_view(v0 - delta / 120 * span * 0.15, span)      # 平移
        elif d.y():
            new_span = span * (0.8 ** (d.y() / 120))                  # 以游標為中心縮放
            anchor = self._ms(e.position().x())
            self._set_view(anchor - (anchor - v0) / span * new_span, new_span)
        e.accept()

    def keyPressEvent(self, e) -> None:
        k = e.key()
        if k == Qt.Key.Key_Space:
            self.togglePlay.emit()
        elif k == Qt.Key.Key_I and self._data and self._play >= 0:
            self._start = max(0, min(self._play, self._end - self.MIN_CLIP))
            self.rangeChanged.emit(self._start, self._end)
            self.update()
        elif k == Qt.Key.Key_O and self._data and self._play >= 0:
            self._end = min(self._dur, max(self._play, self._start + self.MIN_CLIP))
            self.rangeChanged.emit(self._start, self._end)
            self.update()
        else:
            super().keyPressEvent(e)


# ===========================================================================
# 主視窗
# ===========================================================================
class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} v{APP_VERSION}")
        self.resize(960, 900)
        self.settings = QSettings("YunTech", "MP3Downloader")
        self.ffmpeg = find_ffmpeg()
        self._thread: QThread | None = None
        self._worker: QObject | None = None
        self._preview: dict | None = None
        self._last_download: str | None = None
        self._trim_proc: QProcess | None = None
        self._trim_job: dict | None = None
        self._trim_total_ms = 0
        self._dy_resolver: DouyinResolver | None = None
        self._dy_cache: dict = {}

        self.wave_loader = WaveformLoader(self)
        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_download_tab(), "⬇  下載")
        self.tabs.addTab(self._build_manager_tab(), "🎵  檔案管理與剪輯")
        self.player_bar = PlayerBar()
        self.player_bar.error.connect(lambda m: self.statusBar().showMessage(f"播放失敗：{m}", 8000))
        self.player_bar.player.positionChanged.connect(self._on_player_position)
        self.wave_loader.loaded.connect(self._on_wave_loaded)
        self.wave_loader.failed.connect(self._on_wave_failed)

        central = QWidget()
        root = QVBoxLayout(central)
        root.addWidget(self.tabs, 1)
        root.addWidget(self.player_bar)
        self.setCentralWidget(central)

        self._load_settings()
        self._update_env_status()
        self._log(f"{APP_NAME} v{APP_VERSION} 已啟動（抖音使用內建解析，不經 yt-dlp）")
        self.refresh_files()
        if not self.ffmpeg:
            self._warn_ffmpeg()

    # =======================================================================
    # 分頁一：下載
    # =======================================================================
    def _build_download_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setSpacing(10)

        # 網址列
        url_row = QHBoxLayout()
        url_row.addWidget(QLabel("網址："))
        self.url_edit = QLineEdit()
        self.url_edit.setPlaceholderText("貼上網址或抖音分享文字，例如 https://www.youtube.com/watch?v=… 或「复制打开抖音… https://v.douyin.com/…」")
        self.url_edit.setClearButtonEnabled(True)
        self.paste_btn = QPushButton("貼上")
        self.preview_btn = QPushButton("🔍 預覽")
        url_row.addWidget(self.url_edit, 1)
        url_row.addWidget(self.paste_btn)
        url_row.addWidget(self.preview_btn)
        lay.addLayout(url_row)

        # 預覽區
        pv = QGroupBox("預覽")
        ph = QHBoxLayout(pv)
        self.thumb_label = QLabel("尚未預覽")
        self.thumb_label.setFixedSize(320, 180)
        self.thumb_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.thumb_label.setStyleSheet("background:#eeeeee; color:#888; border-radius:6px;")
        ph.addWidget(self.thumb_label)
        info = QVBoxLayout()
        form = QFormLayout()
        self.pv_title = QLabel("-")
        self.pv_title.setWordWrap(True)
        self.pv_title.setStyleSheet("font-size:15px; font-weight:bold;")
        self.pv_uploader, self.pv_duration = QLabel("-"), QLabel("-")
        self.pv_site, self.pv_date = QLabel("-"), QLabel("-")
        for lbl in (self.pv_title, self.pv_uploader, self.pv_duration, self.pv_site, self.pv_date):
            lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        form.addRow("標題：", self.pv_title)
        form.addRow("上傳者：", self.pv_uploader)
        form.addRow("長度：", self.pv_duration)
        form.addRow("來源：", self.pv_site)
        form.addRow("上傳日期：", self.pv_date)
        info.addLayout(form)
        self.pv_note = QLabel("")
        self.pv_note.setStyleSheet("color:#b35c00;")
        self.pv_note.setWordWrap(True)
        info.addWidget(self.pv_note)
        info.addStretch()
        self.listen_btn = QPushButton("▶ 線上試聽")
        self.listen_btn.setEnabled(False)
        self.listen_btn.setToolTip("直接串流播放，不需先下載（部分網站可能不支援）")
        info.addWidget(self.listen_btn, alignment=Qt.AlignmentFlag.AlignLeft)
        ph.addLayout(info, 1)
        lay.addWidget(pv)

        # 設定
        opt = QGroupBox("下載設定")
        g = QGridLayout(opt)
        g.addWidget(QLabel("輸出資料夾："), 0, 0)
        self.dir_edit = QLineEdit()
        self.browse_btn = QPushButton("瀏覽…")
        g.addWidget(self.dir_edit, 0, 1, 1, 3)
        g.addWidget(self.browse_btn, 0, 4)
        g.addWidget(QLabel("MP3 品質："), 1, 0)
        self.bitrate_cb = QComboBox()
        for text, val in BITRATES:
            self.bitrate_cb.addItem(text, val)
        g.addWidget(self.bitrate_cb, 1, 1)
        g.addWidget(QLabel("瀏覽器 Cookies："), 1, 2)
        self.browser_cb = QComboBox()
        for text, val in BROWSERS:
            self.browser_cb.addItem(text, val)
        self.browser_cb.setToolTip("需登入或有年齡限制的內容，可借用瀏覽器的登入狀態")
        g.addWidget(self.browser_cb, 1, 3, 1, 2)
        self.thumb_chk = QCheckBox("嵌入封面圖")
        g.addWidget(self.thumb_chk, 2, 1)
        g.setColumnStretch(1, 1)
        g.setColumnStretch(3, 1)
        lay.addWidget(opt)

        # 按鈕
        ctrl = QHBoxLayout()
        self.download_btn = QPushButton("⬇  下載 MP3")
        self.download_btn.setMinimumHeight(40)
        self.download_btn.setStyleSheet("QPushButton{font-weight:bold; font-size:14px;}")
        self.cancel_btn = QPushButton("取消")
        self.cancel_btn.setMinimumHeight(40)
        self.cancel_btn.setEnabled(False)
        ctrl.addWidget(self.download_btn, 3)
        ctrl.addWidget(self.cancel_btn, 1)
        lay.addLayout(ctrl)

        # 進度
        self.dl_label = QLabel("準備就緒")
        self.dl_bar = QProgressBar()
        self.dl_bar.setRange(0, 100)
        self.dl_bar.setValue(0)
        lay.addWidget(self.dl_label)
        lay.addWidget(self.dl_bar)
        done_row = QHBoxLayout()
        self.play_dl_btn = QPushButton("▶ 播放剛下載的檔案")
        self.goto_mgr_btn = QPushButton("前往檔案管理與剪輯 →")
        for b in (self.play_dl_btn, self.goto_mgr_btn):
            b.setEnabled(False)
            done_row.addWidget(b)
        done_row.addStretch()
        lay.addLayout(done_row)

        # 日誌
        log_box = QGroupBox("日誌")
        lb = QVBoxLayout(log_box)
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(2000)
        mono = QFont("Consolas")
        mono.setStyleHint(QFont.StyleHint.Monospace)
        self.log_view.setFont(mono)
        lb.addWidget(self.log_view)
        lay.addWidget(log_box, 1)

        # 訊號
        self.url_edit.returnPressed.connect(self._preview_url)
        self.url_edit.textChanged.connect(self._on_url_changed)
        self.paste_btn.clicked.connect(self._paste)
        self.preview_btn.clicked.connect(self._preview_url)
        self.listen_btn.clicked.connect(self._listen)
        self.browse_btn.clicked.connect(self._browse)
        self.dir_edit.editingFinished.connect(self.refresh_files)
        self.download_btn.clicked.connect(self._download)
        self.cancel_btn.clicked.connect(self._cancel_download)
        self.play_dl_btn.clicked.connect(
            lambda: self._last_download and self.player_bar.play_file(self._last_download))
        self.goto_mgr_btn.clicked.connect(self._goto_last_in_manager)
        return w

    # ---- 下載分頁：動作 ----
    def _current_url(self) -> str | None:
        text = self.url_edit.text().strip()
        if not text:
            QMessageBox.information(self, APP_NAME, "請先輸入網址。")
            return None
        url = extract_url(text)          # 支援直接貼上抖音等 App 的整段分享文字
        if not url:
            QMessageBox.warning(self, APP_NAME, "找不到網址（需以 http:// 或 https:// 開頭）。")
            return None
        if url != text:
            self.url_edit.blockSignals(True)
            self.url_edit.setText(url)
            self.url_edit.blockSignals(False)
            self._log(f"已從分享文字擷取網址：{url}")
        return url

    def _paste(self) -> None:
        text = QGuiApplication.clipboard().text().strip()
        if text:
            self.url_edit.setText(extract_url(text) or text.splitlines()[0].strip())
            self._preview_url()

    def _on_url_changed(self, text: str) -> None:
        if self._preview and self._preview.get("url") != text.strip():
            self.listen_btn.setEnabled(False)

    def _busy(self) -> bool:
        if self._thread is not None or self._dy_resolver is not None:
            QMessageBox.information(self, APP_NAME, "目前有工作正在進行，請稍候。")
            return True
        return False

    def _start_worker(self, worker: QObject) -> None:
        self._thread = QThread(self)
        self._worker = worker
        worker.moveToThread(self._thread)
        self._thread.started.connect(worker.run)
        worker.log.connect(self._log)
        worker.finished.connect(self._thread.quit)
        worker.finished.connect(self._on_worker_finished)
        self._thread.finished.connect(worker.deleteLater)
        self._thread.finished.connect(self._thread.deleteLater)
        self._thread.start()

    def _on_worker_finished(self) -> None:
        self._thread = None
        self._worker = None
        self._set_dl_running(False)

    def _set_dl_running(self, running: bool) -> None:
        for wdg in (self.url_edit, self.paste_btn, self.preview_btn, self.download_btn,
                    self.dir_edit, self.browse_btn, self.bitrate_cb, self.browser_cb, self.thumb_chk):
            wdg.setEnabled(not running)
        self.cancel_btn.setEnabled(running and (isinstance(self._worker, DownloadWorker)
                                                or self._dy_resolver is not None))

    def _preview_url(self) -> None:
        url = self._current_url()
        if not url or self._busy():
            return
        self._clear_preview("讀取中…")
        self.dl_label.setText("正在讀取預覽資訊…")
        self.dl_bar.setRange(0, 0)
        if is_douyin(url):
            self._resolve_douyin(url, lambda info: self._start_preview(url, info))
        else:
            self._start_preview(url, None)

    def _start_preview(self, url: str, prepared: dict | None) -> None:
        self.dl_label.setText("正在讀取預覽資訊…")
        self.dl_bar.setRange(0, 0)
        worker = PreviewWorker(url, {"browser": self.browser_cb.currentData()}, prepared)
        worker.done.connect(self._show_preview)
        worker.failed.connect(self._on_preview_failed)
        self._start_worker(worker)
        self._set_dl_running(True)

    # ---- 抖音 ----
    def _resolve_douyin(self, url: str, cont) -> None:
        """先解析抖音作品，成功後呼叫 cont(info) 繼續預覽或下載。"""
        if url in self._dy_cache:
            cont(self._dy_cache[url])
            return
        r = DouyinResolver(url, self.settings.value("douyin_ttwid", "", type=str), self)
        self._dy_resolver = r

        def save_ttwid():
            if r.ttwid:
                self.settings.setValue("douyin_ttwid", r.ttwid)

        def ok(info: dict) -> None:
            self._dy_resolver = None
            save_ttwid()
            self._dy_cache[url] = info
            self._log(f"抖音作品：{info['title']}（ID {info['id']}）")
            self._set_dl_running(False)
            cont(info)

        def bad(msg: str) -> None:
            self._dy_resolver = None
            save_ttwid()
            self._set_dl_running(False)
            self.dl_bar.setRange(0, 100)
            self.dl_bar.setValue(0)
            cancelled = msg.startswith("已取消")
            self._clear_preview("已取消" if cancelled else "解析失敗")
            self.dl_label.setText("已取消" if cancelled else f"✘ 抖音解析失敗：{msg.splitlines()[0][:150]}")
            self._log(f"{'■' if cancelled else '✘'} {msg}")
            if "PyQt6-WebEngine" in msg:
                QMessageBox.information(self, APP_NAME, msg)

        r.status.connect(self.dl_label.setText)
        r.status.connect(self._log)
        r.done.connect(ok)
        r.failed.connect(bad)
        self._set_dl_running(True)
        self.dl_bar.setRange(0, 0)
        r.start()

    def _clear_preview(self, msg: str = "尚未預覽") -> None:
        self._preview = None
        self.thumb_label.setPixmap(QPixmap())
        self.thumb_label.setText(msg)
        for lbl in (self.pv_title, self.pv_uploader, self.pv_duration, self.pv_site, self.pv_date):
            lbl.setText("-")
        self.pv_note.setText("")
        self.listen_btn.setEnabled(False)

    def _show_preview(self, d: dict) -> None:
        self._preview = d
        pm = QPixmap()
        if d.get("thumbnail") and pm.loadFromData(d["thumbnail"]):
            self.thumb_label.setPixmap(pm.scaled(320, 180, Qt.AspectRatioMode.KeepAspectRatio,
                                                 Qt.TransformationMode.SmoothTransformation))
            d["pixmap"] = pm
        else:
            self.thumb_label.setPixmap(QPixmap())
            self.thumb_label.setText("（無封面）")
            d["pixmap"] = None
        self.pv_title.setText(d["title"])
        self.pv_uploader.setText(d["uploader"])
        dur = d.get("duration")
        self.pv_duration.setText(fmt_ms(dur * 1000) if dur else "未知")
        self.pv_site.setText("抖音 Douyin" if d["site"] == "Douyin" else d["site"])
        self.pv_date.setText(d["upload_date"])
        self.pv_note.setText("※ 這是播放清單網址，將只下載第一首。" if d.get("is_playlist") else "")
        self.listen_btn.setEnabled(bool(d.get("stream_url")))
        if self.dl_bar.maximum() == 0:
            self.dl_bar.setRange(0, 100)
            self.dl_bar.setValue(0)
            self.dl_label.setText("預覽完成，可按「線上試聽」或「下載 MP3」")

    def _on_preview_failed(self, msg: str) -> None:
        self._clear_preview("預覽失敗")
        self.dl_bar.setRange(0, 100)
        self.dl_bar.setValue(0)
        self.dl_label.setText(f"✘ 預覽失敗：{msg[:200]}")

    def _listen(self) -> None:
        if self._preview and self._preview.get("stream_url"):
            self.player_bar.play_url(self._preview["stream_url"], self._preview["title"],
                                     self._preview.get("pixmap"))

    def _download(self) -> None:
        url = self._current_url()
        if not url or self._busy():
            return
        self.ffmpeg = find_ffmpeg()
        if not self.ffmpeg:
            self._warn_ffmpeg()
            return
        self._save_settings()
        need_meta = not (self._preview and self._preview.get("url") == url)
        if need_meta:
            self._clear_preview("讀取中…")
        opt = {
            "output_dir": self.dir_edit.text().strip() or "downloads",
            "bitrate": self.bitrate_cb.currentData(),
            "browser": self.browser_cb.currentData(),
            "thumbnail": self.thumb_chk.isChecked(),
            "ffmpeg": self.ffmpeg,
        }
        self.play_dl_btn.setEnabled(False)
        self.goto_mgr_btn.setEnabled(False)
        if is_douyin(url):
            self._resolve_douyin(url, lambda info: self._start_download(url, opt, need_meta, info))
        else:
            self._start_download(url, opt, need_meta, None)

    def _start_download(self, url: str, opt: dict, need_meta: bool, prepared: dict | None) -> None:
        self._log(f"=== 開始下載：{url}")
        worker = DownloadWorker(url, opt, need_meta, prepared)
        worker.meta.connect(self._show_preview)
        worker.progress.connect(self._on_dl_progress)
        worker.done.connect(self._on_dl_done)
        worker.failed.connect(self._on_dl_failed)
        worker.cancelled.connect(self._on_dl_cancelled)
        self._start_worker(worker)
        self._set_dl_running(True)

    def _cancel_download(self) -> None:
        if self._dy_resolver is not None:
            self._dy_resolver.cancel()
            return
        if isinstance(self._worker, DownloadWorker):
            self._worker.cancel()
            self.cancel_btn.setEnabled(False)
            self.dl_label.setText("正在取消…")

    def _on_dl_progress(self, pct: int, text: str) -> None:
        if pct < 0:
            self.dl_bar.setRange(0, 0)
        else:
            self.dl_bar.setRange(0, 100)
            self.dl_bar.setValue(pct)
        self.dl_label.setText(text)

    def _on_dl_done(self, path: str) -> None:
        self._last_download = path
        self.dl_bar.setRange(0, 100)
        self.dl_bar.setValue(100)
        self.dl_label.setText(f"✔ 已下載：{Path(path).name}")
        self._log(f"=== 完成：{path}")
        self.play_dl_btn.setEnabled(True)
        self.goto_mgr_btn.setEnabled(True)
        self.refresh_files(select=path)

    def _on_dl_failed(self, msg: str) -> None:
        self.dl_bar.setRange(0, 100)
        self.dl_bar.setValue(0)
        self.dl_label.setText(f"✘ 下載失敗：{msg[:200]}")
        self._log(f"=== 失敗：{msg}")

    def _on_dl_cancelled(self) -> None:
        self.dl_bar.setRange(0, 100)
        self.dl_bar.setValue(0)
        self.dl_label.setText("已取消下載")
        self._log("=== 已取消")

    def _goto_last_in_manager(self) -> None:
        self.tabs.setCurrentIndex(1)
        if self._last_download:
            self.refresh_files(select=self._last_download)

    def _log(self, msg: str) -> None:
        self.log_view.appendPlainText(msg)

    # =======================================================================
    # 分頁二：檔案管理與剪輯
    # =======================================================================
    def _build_manager_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)

        top = QHBoxLayout()
        top.addWidget(QLabel("資料夾："))
        self.mgr_dir = QLabel()
        self.mgr_dir.setStyleSheet("color:#555;")
        self.mgr_dir.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        top.addWidget(self.mgr_dir, 1)
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("搜尋檔名／演出者…")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.setFixedWidth(220)
        self.change_dir_btn = QPushButton("變更…")
        self.refresh_btn = QPushButton("重新整理")
        self.open_dir_btn = QPushButton("開啟資料夾")
        for b in (self.search_edit, self.change_dir_btn, self.refresh_btn, self.open_dir_btn):
            top.addWidget(b)
        lay.addLayout(top)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["檔名", "長度", "大小", "位元率", "演出者", "修改時間"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for c in range(1, 6):
            hh.setSectionResizeMode(c, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setSortingEnabled(True)
        self.table.sortItems(5, Qt.SortOrder.DescendingOrder)
        top_pane = QWidget()
        tpl = QVBoxLayout(top_pane)
        tpl.setContentsMargins(0, 0, 0, 0)
        tpl.addWidget(self.table, 1)

        act = QHBoxLayout()
        self.count_label = QLabel()
        self.m_play_btn = QPushButton("▶ 播放")
        self.m_rename_btn = QPushButton("重新命名 (F2)")
        self.m_tag_btn = QPushButton("編輯標籤")
        self.m_delete_btn = QPushButton("刪除 (Del)")
        self.m_reveal_btn = QPushButton("在檔案總管中顯示")
        act.addWidget(self.count_label)
        act.addStretch()
        for b in (self.m_play_btn, self.m_rename_btn, self.m_tag_btn, self.m_delete_btn, self.m_reveal_btn):
            act.addWidget(b)
        tpl.addLayout(act)

        # 剪輯
        trim = QGroupBox("波形與長度剪輯")
        tv = QVBoxLayout(trim)
        self.waveform = WaveformWidget()
        tv.addWidget(self.waveform, 1)
        hint = QLabel("點擊：跳轉播放 ｜ 拖曳：選取範圍 ｜ 拖曳藍線：微調 ｜ 滾輪：縮放 ｜ Shift+滾輪：平移 ｜ "
                      "雙擊：顯示全部 ｜ 空白鍵：播放／暫停 ｜ I／O：播放位置設為開始／結束")
        hint.setWordWrap(True)
        hint.setStyleSheet("color:#7a8696; font-size:11px;")
        tv.addWidget(hint)
        tg = QGridLayout()
        tv.addLayout(tg)
        self.start_edit = QTimeEdit()
        self.end_edit = QTimeEdit()
        for e in (self.start_edit, self.end_edit):
            e.setDisplayFormat("HH:mm:ss.zzz")
            e.setMinimumWidth(130)
        self.set_start_btn = QPushButton("⇤ 設為目前播放位置")
        self.set_end_btn = QPushButton("設為目前播放位置 ⇥")
        tg.addWidget(QLabel("開始："), 0, 0)
        tg.addWidget(self.start_edit, 0, 1)
        tg.addWidget(self.set_start_btn, 0, 2)
        tg.addWidget(QLabel("結束："), 0, 3)
        tg.addWidget(self.end_edit, 0, 4)
        tg.addWidget(self.set_end_btn, 0, 5)

        self.fade_in = QDoubleSpinBox()
        self.fade_out = QDoubleSpinBox()
        for s in (self.fade_in, self.fade_out):
            s.setRange(0, 30)
            s.setSingleStep(0.5)
            s.setDecimals(1)
            s.setSuffix(" 秒")
        self.clip_len_label = QLabel("片段長度：-")
        self.clip_len_label.setStyleSheet("font-weight:bold;")
        tg.addWidget(QLabel("淡入："), 1, 0)
        tg.addWidget(self.fade_in, 1, 1)
        tg.addWidget(QLabel("淡出："), 1, 3)
        tg.addWidget(self.fade_out, 1, 4)
        tg.addWidget(self.clip_len_label, 1, 5)

        btns = QHBoxLayout()
        self.clip_preview_btn = QPushButton("▶ 預覽片段")
        self.clip_save_btn = QPushButton("✂ 儲存剪輯…")
        self.clip_save_btn.setStyleSheet("QPushButton{font-weight:bold;}")
        self.overwrite_chk = QCheckBox("直接覆蓋原檔")
        self.trim_note = QLabel("未設定淡入淡出時採無損剪輯（不重新編碼）")
        self.trim_note.setStyleSheet("color:#777;")
        btns.addWidget(self.clip_preview_btn)
        btns.addWidget(self.clip_save_btn)
        btns.addWidget(self.overwrite_chk)
        btns.addStretch()
        btns.addWidget(self.trim_note)
        tg.addLayout(btns, 2, 0, 1, 7)
        self.trim_bar = QProgressBar()
        self.trim_bar.setRange(0, 100)
        self.trim_bar.setFormat("剪輯中… %p%")
        self.trim_bar.setVisible(False)
        tg.addWidget(self.trim_bar, 3, 0, 1, 7)
        tg.setColumnStretch(6, 1)
        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.addWidget(top_pane)
        splitter.addWidget(trim)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 1)
        splitter.setChildrenCollapsible(False)
        splitter.setSizes([280, 380])
        lay.addWidget(splitter, 1)

        # 訊號
        self.search_edit.textChanged.connect(self._apply_filter)
        self.change_dir_btn.clicked.connect(self._browse)
        self.refresh_btn.clicked.connect(lambda: self.refresh_files(select=self._selected_path()))
        self.open_dir_btn.clicked.connect(self._open_dir)
        self.table.itemSelectionChanged.connect(self._on_file_selected)
        self.table.itemDoubleClicked.connect(lambda _: self._play_selected())
        self.m_play_btn.clicked.connect(self._play_selected)
        self.m_rename_btn.clicked.connect(self._rename)
        self.m_tag_btn.clicked.connect(self._edit_tags)
        self.m_delete_btn.clicked.connect(self._delete)
        self.m_reveal_btn.clicked.connect(self._reveal)
        QShortcut(QKeySequence(Qt.Key.Key_F2), self.table, self._rename,
                  context=Qt.ShortcutContext.WidgetShortcut)
        QShortcut(QKeySequence(QKeySequence.StandardKey.Delete), self.table, self._delete,
                  context=Qt.ShortcutContext.WidgetShortcut)
        self.start_edit.timeChanged.connect(self._update_clip_len)
        self.end_edit.timeChanged.connect(self._update_clip_len)
        self.fade_in.valueChanged.connect(self._update_clip_len)
        self.fade_out.valueChanged.connect(self._update_clip_len)
        self.set_start_btn.clicked.connect(lambda: self._set_from_player(self.start_edit))
        self.set_end_btn.clicked.connect(lambda: self._set_from_player(self.end_edit))
        self.clip_preview_btn.clicked.connect(self._preview_clip)
        self.clip_save_btn.clicked.connect(self._save_clip)
        self.waveform.seekRequested.connect(self._on_wave_seek)
        self.waveform.rangeChanged.connect(self._on_wave_range)
        self.waveform.togglePlay.connect(self._on_wave_toggle)
        self._set_file_actions(False)
        return w

    # ---- 檔案列表 ----
    def _folder(self) -> Path:
        return Path(self.dir_edit.text().strip() or "downloads").expanduser()

    def refresh_files(self, select: str | None = None) -> None:
        folder = self._folder()
        self.mgr_dir.setText(str(folder))
        sort_col = self.table.horizontalHeader().sortIndicatorSection()
        sort_ord = self.table.horizontalHeader().sortIndicatorOrder()
        self.table.setSortingEnabled(False)
        self.table.setRowCount(0)
        if not folder.exists():
            self.count_label.setText("資料夾不存在（下載後會自動建立）")
            self.table.setSortingEnabled(True)
            self._on_file_selected()
            return
        files = [p for p in folder.rglob("*.mp3") if p.is_file()][:3000]
        self.table.setRowCount(len(files))
        for r, p in enumerate(files):
            st = p.stat()
            meta = read_mp3_info(p)
            name = QTableWidgetItem(str(p.relative_to(folder)))
            name.setData(Qt.ItemDataRole.UserRole, str(p))
            name.setToolTip(str(p))
            dur = meta["duration"]
            br = meta["bitrate"]
            self.table.setItem(r, 0, name)
            self.table.setItem(r, 1, SortItem(fmt_ms(dur) if dur else "-", dur or 0))
            self.table.setItem(r, 2, SortItem(fmt_size(st.st_size), st.st_size))
            self.table.setItem(r, 3, SortItem(f"{br} kbps" if br else "-", br or 0))
            self.table.setItem(r, 4, QTableWidgetItem(meta["artist"]))
            mt = datetime.fromtimestamp(st.st_mtime)
            self.table.setItem(r, 5, SortItem(mt.strftime("%Y-%m-%d %H:%M"), st.st_mtime))
            for c in (1, 2, 3):
                self.table.item(r, c).setTextAlignment(
                    Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.table.setSortingEnabled(True)
        self.table.sortItems(sort_col, sort_ord)
        total = sum(p.stat().st_size for p in files)
        self.count_label.setText(f"共 {len(files)} 個 MP3，{fmt_size(total)}")
        self._apply_filter()
        if select:
            for r in range(self.table.rowCount()):
                if same_path(self.table.item(r, 0).data(Qt.ItemDataRole.UserRole), select):
                    self.table.selectRow(r)
                    self.table.scrollToItem(self.table.item(r, 0))
                    break
        self._on_file_selected()

    def _apply_filter(self) -> None:
        kw = self.search_edit.text().strip().lower()
        for r in range(self.table.rowCount()):
            text = (self.table.item(r, 0).text() + " " + self.table.item(r, 4).text()).lower()
            self.table.setRowHidden(r, bool(kw) and kw not in text)

    def _selected_row(self) -> int:
        rows = self.table.selectionModel().selectedRows()
        return rows[0].row() if rows else -1

    def _selected_path(self) -> str | None:
        r = self._selected_row()
        return self.table.item(r, 0).data(Qt.ItemDataRole.UserRole) if r >= 0 else None

    def _selected_duration(self) -> int:
        r = self._selected_row()
        return int(self.table.item(r, 1).data(SORT_ROLE) or 0) if r >= 0 else 0

    def _set_file_actions(self, on: bool) -> None:
        for b in (self.m_play_btn, self.m_rename_btn, self.m_tag_btn, self.m_delete_btn,
                  self.m_reveal_btn, self.start_edit, self.end_edit, self.set_start_btn,
                  self.set_end_btn, self.fade_in, self.fade_out, self.clip_preview_btn,
                  self.clip_save_btn, self.overwrite_chk):
            b.setEnabled(on)
        if mutagen is None:
            self.m_tag_btn.setEnabled(False)

    def _on_file_selected(self) -> None:
        path = self._selected_path()
        self._set_file_actions(bool(path) and self._trim_proc is None)
        if not path:
            self.clip_len_label.setText("片段長度：-")
            self.waveform.set_message("請在上方列表選擇一個 MP3 檔案")
            return
        dur = self._selected_duration()
        for e in (self.start_edit, self.end_edit):
            e.blockSignals(True)
            e.setMaximumTime(ms_to_qtime(dur) if dur else QTime(23, 59, 59, 999))
            e.blockSignals(False)
        self.start_edit.setTime(QTime(0, 0))
        self.end_edit.setTime(ms_to_qtime(dur))
        self.fade_in.setValue(0)
        self.fade_out.setValue(0)
        self._update_clip_len()
        self._load_waveform(path, dur)

    # ---- 波形 ----
    def _load_waveform(self, path: str, dur: int) -> None:
        self.ffmpeg = self.ffmpeg or find_ffmpeg()
        if not self.ffmpeg:
            self.waveform.set_message("需要 FFmpeg 才能顯示波形")
            return
        self.waveform.set_message("波形載入中…")
        self.wave_loader.request(path, self.ffmpeg, dur)

    def _on_wave_loaded(self, path: str, data: dict) -> None:
        sel = self._selected_path()
        if sel and same_path(path, sel):
            self.waveform.set_data(data)
            s, e = self._clip_range()
            self.waveform.set_range(s, e)
            if self.player_bar.is_playing_file(sel):
                self.waveform.set_playhead(self.player_bar.position())

    def _on_wave_failed(self, path: str, err: str) -> None:
        sel = self._selected_path()
        if sel and same_path(path, sel):
            self.waveform.set_message(f"無法顯示波形：{err}")

    def _on_wave_range(self, s: int, e: int) -> None:
        """波形上拖曳選取 → 同步到開始／結束時間欄位。"""
        for edit, v in ((self.start_edit, s), (self.end_edit, e)):
            edit.blockSignals(True)
            edit.setTime(ms_to_qtime(v))
            edit.blockSignals(False)
        self._update_clip_len()

    def _on_wave_seek(self, ms: int) -> None:
        path = self._selected_path()
        if not path:
            return
        if self.player_bar.is_playing_file(path):
            self.player_bar.seek(ms)
        else:
            self.player_bar.play_file(path, start_ms=ms)

    def _on_wave_toggle(self) -> None:
        path = self._selected_path()
        if path and self.player_bar.is_playing_file(path):
            self.player_bar.toggle()
        elif path:
            self.player_bar.play_file(path)

    def _on_player_position(self, pos: int) -> None:
        path = self._selected_path()
        self.waveform.set_playhead(pos if path and self.player_bar.is_playing_file(path) else -1)

    def _play_selected(self) -> None:
        path = self._selected_path()
        if path:
            self.player_bar.play_file(path)

    def _open_dir(self) -> None:
        folder = self._folder()
        folder.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def _reveal(self) -> None:
        path = self._selected_path()
        if path:
            reveal_in_explorer(path)

    def _rename(self) -> None:
        src = self._selected_path()
        if not src:
            return
        src = Path(src)
        new, ok = QInputDialog.getText(self, "重新命名", "新檔名（不含 .mp3）：", text=src.stem)
        new = new.strip()
        if not ok or not new or new == src.stem:
            return
        if new.lower().endswith(".mp3"):
            new = new[:-4].strip()
        if any(c in new for c in INVALID_CHARS) or new in (".", ".."):
            QMessageBox.warning(self, APP_NAME, f"檔名不能包含以下字元：{INVALID_CHARS}")
            return
        dst = src.with_name(new + ".mp3")
        if dst.exists() and not same_path(dst, src):
            QMessageBox.warning(self, APP_NAME, f"「{dst.name}」已存在，請換一個名稱。")
            return
        self.player_bar.release(src)
        try:
            src.rename(dst)
        except OSError as e:
            QMessageBox.warning(self, APP_NAME, f"重新命名失敗：{e}")
            return
        self.statusBar().showMessage(f"已重新命名為：{dst.name}", 5000)
        self.refresh_files(select=str(dst))

    def _edit_tags(self) -> None:
        path = self._selected_path()
        if not path or mutagen is None:
            return
        try:
            dlg = TagDialog(path, self)
        except Exception as e:
            QMessageBox.warning(self, APP_NAME, f"無法讀取標籤：{e}")
            return
        if dlg.exec() == QDialog.DialogCode.Accepted:
            try:
                self.player_bar.release(path)
                dlg.save()
            except Exception as e:
                QMessageBox.warning(self, APP_NAME, f"儲存標籤失敗：{e}")
                return
            self.statusBar().showMessage("標籤已更新", 5000)
            self.refresh_files(select=path)

    def _delete(self) -> None:
        path = self._selected_path()
        if not path:
            return
        name = Path(path).name
        r = QMessageBox.question(self, "刪除檔案", f"確定要將「{name}」移到資源回收筒嗎？")
        if r != QMessageBox.StandardButton.Yes:
            return
        self.player_bar.release(path)
        ok, _ = QFile.moveToTrash(path)
        if not ok:
            r = QMessageBox.question(self, "刪除檔案", "無法移到資源回收筒，要直接永久刪除嗎？")
            if r != QMessageBox.StandardButton.Yes:
                return
            try:
                os.remove(path)
            except OSError as e:
                QMessageBox.warning(self, APP_NAME, f"刪除失敗：{e}")
                return
        self.statusBar().showMessage(f"已刪除：{name}", 5000)
        self.refresh_files()

    # ---- 剪輯 ----
    def _clip_range(self) -> tuple[int, int]:
        return qtime_to_ms(self.start_edit.time()), qtime_to_ms(self.end_edit.time())

    def _update_clip_len(self, *_) -> None:
        s, e = self._clip_range()
        if e <= s:
            self.clip_len_label.setText("片段長度：⚠ 結束需晚於開始")
            self.clip_len_label.setStyleSheet("font-weight:bold; color:#c0392b;")
        else:
            self.clip_len_label.setText(f"片段長度：{fmt_ms(e - s)}（{(e - s) / 1000:.1f} 秒）")
            self.clip_len_label.setStyleSheet("font-weight:bold;")
        lossless = self.fade_in.value() == 0 and self.fade_out.value() == 0
        self.trim_note.setText("無損剪輯（不重新編碼）" if lossless
                               else "有淡入淡出：會以原位元率重新編碼")
        self.waveform.set_range(s, e)
        self.waveform.set_fades(int(self.fade_in.value() * 1000), int(self.fade_out.value() * 1000))

    def _set_from_player(self, edit: QTimeEdit) -> None:
        path = self._selected_path()
        if not path:
            return
        if not self.player_bar.is_playing_file(path):
            QMessageBox.information(self, APP_NAME, "請先播放此檔案，在想要的位置暫停後再按此按鈕。")
            return
        edit.setTime(ms_to_qtime(self.player_bar.position()))

    def _preview_clip(self) -> None:
        path = self._selected_path()
        s, e = self._clip_range()
        if path and e > s:
            self.player_bar.play_file(path, start_ms=s, stop_ms=e)

    def _save_clip(self) -> None:
        src = self._selected_path()
        if not src or self._trim_proc is not None:
            return
        self.ffmpeg = find_ffmpeg()
        if not self.ffmpeg:
            self._warn_ffmpeg()
            return
        src = Path(src)
        s, e = self._clip_range()
        if e - s < 100:
            QMessageBox.warning(self, APP_NAME, "結束時間需晚於開始時間。")
            return
        dur = (e - s) / 1000
        fi, fo = self.fade_in.value(), self.fade_out.value()
        if fi + fo > dur:
            QMessageBox.warning(self, APP_NAME, "淡入＋淡出的秒數不能超過片段長度。")
            return

        overwrite = self.overwrite_chk.isChecked()
        if overwrite:
            r = QMessageBox.question(self, "覆蓋原檔", f"確定要用剪輯結果覆蓋「{src.name}」嗎？\n此動作無法復原。")
            if r != QMessageBox.StandardButton.Yes:
                return
            final = src
        else:
            default = unique_path(src.with_name(f"{src.stem}_剪輯.mp3"))
            out, _ = QFileDialog.getSaveFileName(self, "儲存剪輯", str(default), "MP3 音訊 (*.mp3)")
            if not out:
                return
            final = Path(out if out.lower().endswith(".mp3") else out + ".mp3")
            overwrite = same_path(final, src)
        tmp = final.with_name(f"~trim_{os.getpid()}_{final.stem}.mp3")

        args = ["-hide_banner", "-nostdin", "-y", "-progress", "pipe:1", "-nostats", "-ss", f"{s / 1000:.3f}", "-i", str(src), "-t", f"{dur:.3f}",
                "-map", "0:a:0", "-map", "0:v?", "-map_metadata", "0", "-id3v2_version", "3"]
        if fi == 0 and fo == 0:
            args += ["-c", "copy"]  # 無損：直接複製音訊幀
        else:
            br = (read_mp3_info(src)["bitrate"] or 192)
            filters = []
            if fi:
                filters.append(f"afade=t=in:st=0:d={fi}")
            if fo:
                filters.append(f"afade=t=out:st={max(0.0, dur - fo):.3f}:d={fo}")
            args += ["-c:v", "copy", "-c:a", "libmp3lame", "-b:a", f"{br}k", "-af", ",".join(filters)]
        args.append(str(tmp))

        self._trim_job = {"src": str(src), "final": str(final), "tmp": str(tmp), "overwrite": overwrite}
        self._trim_proc = QProcess(self)
        self._trim_proc.setProgram(self.ffmpeg)
        self._trim_proc.setArguments(args)
        self._trim_proc.finished.connect(self._on_trim_finished)
        self._trim_proc.errorOccurred.connect(self._on_trim_error)
        self._trim_proc.readyReadStandardOutput.connect(self._on_trim_output)
        self._trim_total_ms = e - s
        self._set_file_actions(False)
        self.trim_bar.setValue(0)
        self.trim_bar.setVisible(True)
        self.statusBar().showMessage("剪輯中…")
        self._trim_proc.start()

    def _on_trim_output(self) -> None:
        """解析 ffmpeg -progress 輸出，更新剪輯進度條。"""
        if self._trim_proc is None:
            return
        data = bytes(self._trim_proc.readAllStandardOutput()).decode("ascii", errors="ignore")
        for line in data.splitlines():
            if line.startswith("out_time_us=") or line.startswith("out_time_ms="):
                try:
                    done_ms = int(line.split("=", 1)[1]) / 1000
                except ValueError:
                    continue
                if self._trim_total_ms > 0:
                    self.trim_bar.setValue(max(0, min(100, int(done_ms / self._trim_total_ms * 100))))

    def _on_trim_error(self, err) -> None:
        if err == QProcess.ProcessError.FailedToStart:
            self._on_trim_finished(-1, None)

    def _on_trim_finished(self, code: int, _status) -> None:
        proc, job = self._trim_proc, self._trim_job
        if proc is None or job is None:
            return
        err = bytes(proc.readAllStandardError()).decode("utf-8", errors="ignore")
        self._trim_proc = self._trim_job = None
        proc.deleteLater()
        self.trim_bar.setVisible(False)
        tmp, final = Path(job["tmp"]), Path(job["final"])
        if code != 0 or not tmp.exists():
            tmp.unlink(missing_ok=True)
            tail = "\n".join(err.strip().splitlines()[-6:])
            QMessageBox.warning(self, APP_NAME, f"剪輯失敗：\n{tail or 'FFmpeg 無法執行'}")
            self.statusBar().clearMessage()
            self._on_file_selected()
            return
        try:
            self.player_bar.release(final)
            os.replace(tmp, final)
        except OSError as e:
            tmp.unlink(missing_ok=True)
            QMessageBox.warning(self, APP_NAME, f"無法寫入檔案：{e}")
            self._on_file_selected()
            return
        self.statusBar().showMessage(f"✔ 剪輯完成：{final.name}", 8000)
        self.refresh_files(select=str(final))

    # =======================================================================
    # 共用
    # =======================================================================
    def _browse(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "選擇資料夾", str(self._folder()))
        if d:
            self.dir_edit.setText(d)
            self._save_settings()
            self.refresh_files()

    def _warn_ffmpeg(self) -> None:
        QMessageBox.warning(
            self, "找不到 FFmpeg",
            "需要 FFmpeg 才能轉成 MP3 與剪輯，請安裝後「重新開啟終端機」再執行程式：\n\n"
            "Windows：winget install Gyan.FFmpeg\n"
            "macOS：brew install ffmpeg\n"
            "Linux：sudo apt install ffmpeg")

    def _update_env_status(self) -> None:
        js = ", ".join(k for k in ("deno", "node", "bun") if shutil.which(k)) or "未偵測到"
        self.statusBar().showMessage(
            f"yt-dlp {yt_dlp.version.__version__}　|　FFmpeg：{'OK' if self.ffmpeg else '未安裝'}"
            f"　|　JS 執行環境：{js}"
            f"　|　抖音解析：{'完整' if HAS_WEBENGINE else '基本（建議安裝 PyQt6-WebEngine）'}")

    def _load_settings(self) -> None:
        s = self.settings
        default_dir = str(Path.home() / "Music" / "MP3 Downloads")
        self.dir_edit.setText(s.value("output_dir", default_dir))
        self.bitrate_cb.setCurrentIndex(int(s.value("bitrate_idx", 1)))
        self.browser_cb.setCurrentIndex(int(s.value("browser_idx", 0)))
        self.thumb_chk.setChecked(s.value("thumbnail", True, type=bool))
        self.player_bar.vol.setValue(int(s.value("volume", 80)))
        geo = s.value("geometry")
        if geo:
            self.restoreGeometry(geo)

    def _save_settings(self) -> None:
        s = self.settings
        s.setValue("output_dir", self.dir_edit.text())
        s.setValue("bitrate_idx", self.bitrate_cb.currentIndex())
        s.setValue("browser_idx", self.browser_cb.currentIndex())
        s.setValue("thumbnail", self.thumb_chk.isChecked())
        s.setValue("volume", self.player_bar.vol.value())
        s.setValue("geometry", self.saveGeometry())

    def closeEvent(self, event) -> None:
        if self._thread is not None or self._trim_proc is not None or self._dy_resolver is not None:
            r = QMessageBox.question(self, APP_NAME, "仍有工作進行中，確定要關閉嗎？")
            if r != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
        if self._dy_resolver is not None:
            self._dy_resolver.cancel()
        if isinstance(self._worker, DownloadWorker):
            self._worker.cancel()
        if self._thread is not None:
            self._thread.quit()
            self._thread.wait(5000)
        if self._trim_proc is not None:
            self._trim_proc.kill()
            self._trim_proc.waitForFinished(2000)
        self.player_bar.release()
        self._save_settings()
        event.accept()


def install_error_handlers(window: QMainWindow) -> QTimer:
    """
    1. 未預期的錯誤：寫入 mp3_downloader_error.log 並跳出提示，程式不會直接關閉。
    2. 在終端機按 Ctrl+C：正常關閉視窗（釋放檔案、儲存設定），不再噴出 KeyboardInterrupt。
    """
    showing = {"box": False}

    def excepthook(etype, value, tb):
        text = "".join(traceback.format_exception(etype, value, tb))
        try:
            with open(ERROR_LOG, "a", encoding="utf-8") as f:
                f.write(f"\n[{datetime.now():%Y-%m-%d %H:%M:%S}]\n{text}")
        except OSError:
            pass
        if sys.__stderr__:
            print(text, file=sys.__stderr__)
        if threading.current_thread() is threading.main_thread() and not showing["box"]:
            showing["box"] = True
            QMessageBox.critical(window, "發生錯誤",
                                 f"{etype.__name__}: {value}\n\n程式會繼續執行。詳細內容已記錄到：\n{ERROR_LOG}")
            showing["box"] = False

    sys.excepthook = excepthook
    threading.excepthook = lambda a: excepthook(a.exc_type, a.exc_value, a.exc_traceback)

    def on_sigint(*_):
        print("\n收到 Ctrl+C，正在關閉程式…", file=sys.__stderr__)
        QTimer.singleShot(0, window.close)

    signal.signal(signal.SIGINT, on_sigint)
    # Qt 事件迴圈執行時 Python 無法即時處理訊號，用計時器定期讓出控制權
    timer = QTimer(window)
    timer.timeout.connect(lambda: None)
    timer.start(250)
    return timer


def main() -> None:
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setStyle("Fusion")
    w = MainWindow()
    w._sig_timer = install_error_handlers(w)
    w.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
