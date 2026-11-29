# MP3 下載器（PyQt6 + yt-dlp）

輸入任意網址就能下載音訊並轉成 MP3 的桌面程式，內建預覽試聽、MP3 檔案管理、波形圖與長度剪輯，並支援抖音分享連結。

核心使用 GitHub 開源專案 [yt-dlp](https://github.com/yt-dlp/yt-dlp)（支援 YouTube、SoundCloud、Bilibili、Bandcamp、Vimeo 等上千個網站），介面使用 PyQt6，轉檔與剪輯使用 FFmpeg。

| 下載與預覽 | 檔案管理、波形圖與剪輯 |
|---|---|
| ![下載分頁](docs/screenshots/download.png) | ![檔案管理與剪輯分頁](docs/screenshots/waveform.png) |

## 功能

- **下載**：一次一個網址 → 預覽（封面、標題、長度、上傳者）→ 線上試聽 → 下載成 MP3（128／192／256／320 kbps 或最佳品質 VBR），自動寫入標題、演出者與封面
- **抖音**：可直接貼上抖音 App 的整段分享文字（例如「7.43 复制打开抖音… https://v.douyin.com/xxx/ …」）或瀏覽器網址；不需登入、不會出現登入畫面
- **檔案管理**：列出資料夾內的 MP3（長度、大小、位元率、演出者、修改時間），可搜尋、排序、播放、重新命名（F2）、編輯 ID3 標籤、刪除到資源回收筒（Del）、在檔案總管中顯示
- **波形圖**：背景解析並顯示整首歌的音量起伏，標示剪輯範圍、淡入淡出與播放位置；可點擊跳轉、拖曳選取、縮放平移
- **長度剪輯**：設定開始／結束時間、預覽片段、淡入淡出，另存新檔或覆蓋原檔；未設淡入淡出時為無損剪輯（不重新編碼），並保留封面與標籤
- **穩定性**：同名但來源不同的檔案不會被覆蓋；未預期錯誤會記錄到 `mp3_downloader_error.log` 而不閃退；在終端機按 Ctrl+C 會正常關閉

## 安裝

需要 Python 3.10 以上與 FFmpeg。

### Windows（建議使用 conda）

```powershell
winget install Gyan.FFmpeg
winget install DenoLand.Deno        # 下載 YouTube 需要 JavaScript 執行環境（也可用 Node.js）
# 安裝後請關閉並重新開啟終端機

conda create -n mp3dl python=3.12 -y
conda activate mp3dl
pip install -U -r requirements.txt
```

### macOS / Linux

```bash
brew install ffmpeg deno            # Linux：sudo apt install ffmpeg，並另行安裝 Deno 或 Node.js
python3 -m venv .venv && source .venv/bin/activate
pip install -U -r requirements.txt
```

`PyQt6-WebEngine` 是抖音解析用的內嵌瀏覽器（選用但建議安裝）。它的版本號與 PyQt6 不同（例如 6.140.x）屬正常現象，pip 會自動選擇相容版本。

## 使用

```bash
python mp3_downloader_gui.py
```

1. 在「下載」分頁貼上網址或抖音分享文字，按「預覽」可看封面與資訊並線上試聽，按「下載 MP3」開始下載。
2. 在「檔案管理與剪輯」分頁選擇檔案，即可播放、改名、編輯標籤或刪除。
3. 在波形圖上拖曳選取要保留的片段，視需要設定淡入淡出，按「預覽片段」確認後再按「儲存剪輯」。

視窗標題會顯示版本號，最下方狀態列會顯示 yt-dlp 版本、FFmpeg 與抖音解析元件的狀態。

### 波形圖操作

| 操作 | 功能 |
|---|---|
| 點擊 | 跳到該位置播放 |
| 拖曳 | 選取剪輯範圍（同步到開始／結束時間欄位） |
| 拖曳藍色邊線 | 微調開始／結束 |
| 滾輪 / Shift+滾輪 | 以游標為中心縮放 / 左右平移 |
| 雙擊 | 顯示全部 |
| 空白鍵 | 播放／暫停 |
| I / O | 以目前播放位置設為開始 / 結束 |

## 抖音解析原理（2026 年 11 月）

yt-dlp 內建的 Douyin 解析器目前無法使用：抖音網頁 API 受簽章（a_bogus）保護，錯誤訊息「Fresh cookies (not necessarily logged in) are needed」並非 cookies 問題（參見 yt-dlp issues [#16803](https://github.com/yt-dlp/yt-dlp/issues/16803)、[#16831](https://github.com/yt-dlp/yt-dlp/issues/16831)）。此外，桌面版 `www.douyin.com/video/<id>` 對未登入者會先跳出登入面板，有時還會被導向其他影片。

因此本程式不把抖音連結交給 yt-dlp 解析，而是改讀不需登入的行動版分享頁：

1. 從分享文字擷取網址 → 短連結轉址 → 19 位數作品 ID（支援 `/video/`、`/note/`、`modal_id=` 等格式）
2. **快速路徑**：註冊匿名 ttwid cookie，帶行動版 UA 請求分享頁並解析頁面內嵌的 `window._ROUTER_DATA`
3. **備援路徑**（需 PyQt6-WebEngine）：內嵌瀏覽器開啟 `m.douyin.com/share/video/<id>/`，讀取頁面資料或攔截頁面自己的 `/aweme/v1/` 請求；自動隱藏登入面板，被導向桌面版／登入頁時自動導回；只有出現驗證碼時才會跳出視窗讓使用者完成
4. 取 `video.play_addr`，把 `/playwm/` 換成 `/play/`（無浮水印、無片尾，長度與原片一致），再交給 yt-dlp 下載並轉成 MP3

抖音回傳的音樂資料沒有下載網址，因此音訊取自影片原音；圖文作品沒有影片音訊，會提示無法下載。抖音經常改版，若突然全部失敗，相關程式集中在原始碼的「抖音（Douyin）」區段，網址常數為 `DOUYIN_*`。

## 疑難排解

| 症狀 | 原因 | 解法 |
|---|---|---|
| `ImportError: DLL load failed while importing QtCore: 找不到指定的程序` | venv 建立在舊版 Anaconda base 上，其舊版 `msvcp140.dll` 不相容 PyQt6 6.7+ | 改用新的 conda 環境（見安裝步驟） |
| 狀態列顯示 FFmpeg「未安裝」 | winget 安裝後終端機尚未重新開啟 | 關閉並重新開啟終端機 |
| 抖音出現 `[Douyin] … Fresh cookies … are needed` | 執行的是 v2.3 以前的版本 | 確認視窗標題顯示 v2.4；新版日誌會顯示「解析抖音作品中…」 |
| 抖音：「需要內嵌瀏覽器元件」 | 未安裝 PyQt6-WebEngine，且快速路徑失敗 | `pip install PyQt6-WebEngine` 後重新開啟程式 |
| 抖音：跳出「抖音解析」視窗 | 抖音要求安全驗證（例如滑塊） | 在視窗中完成驗證後會自動繼續，或按「取消」 |
| 抖音：「無法從連結取得作品 ID」 | 短連結失效或作品已刪除 | 在抖音 App 重新複製分享連結 |
| 終端機出現 `Traceback … KeyboardInterrupt` | 在終端機按了 Ctrl+C | v2.1 起會正常關閉；從終端機複製文字請先選取再複製 |
| 某網站突然無法下載 | 網站改版 | `pip install -U "yt-dlp[default]"` |
| 其他未預期錯誤 | — | 程式不會閃退，詳細內容記錄在程式旁的 `mp3_downloader_error.log` |

## 版本紀錄

- **v2.4**：避開抖音登入畫面（自動隱藏登入面板、被導向桌面版／登入頁時導回分享頁、只在出現驗證碼時顯示視窗）；抖音連結一律不交給 yt-dlp；視窗標題與日誌顯示版本號
- **v2.3**：支援抖音（分享文字擷取網址、短連結、快速路徑與內嵌瀏覽器備援、無浮水印位址）；同名不同來源的檔案不再被覆蓋
- **v2.2**：波形圖（點擊跳轉、拖曳選取、縮放平移、淡入淡出與播放位置顯示、I/O 快捷鍵）
- **v2.1**：Ctrl+C 正常關閉、全域錯誤記錄、隱藏 Qt FFmpeg 除錯訊息、剪輯進度條
- **v2**：單一網址下載與預覽／試聽、檔案管理、長度剪輯、共用播放列
- **v1**：批次網址下載（PyQt6 介面）

## 注意事項

請僅下載您擁有權利或網站服務條款允許下載的內容，並遵守當地著作權法規。

## 致謝

- [yt-dlp](https://github.com/yt-dlp/yt-dlp)：影音下載核心
- [PyQt6](https://www.riverbankcomputing.com/software/pyqt/) / Qt：圖形介面、播放器與內嵌瀏覽器
- [FFmpeg](https://ffmpeg.org/)：轉檔、剪輯與波形解析
- [mutagen](https://github.com/quodlibet/mutagen)：MP3 標籤讀寫
