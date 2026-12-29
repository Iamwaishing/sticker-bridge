# Sticker Bridge

手機優先（Mobile-first PWA）嘅跨平台貼圖轉換與上架工具。  
目前內建 **KakaoTalk Emoticon Store（`e.kakao.com` 動圖／靜態預覽）** 同 **手機相簿／本地資料夾** 來源，一鍵轉換到 **WhatsApp、Telegram、Signal**，並且採用可插拔架構，日後可以輕鬆擴充 LINE、WeChat、OGQ 等來源平台。

## 功能一覽

- **手機直接操作（PWA）**：支援 iOS Safari / Android Chrome「加入主畫面」，單手貼網址、預覽 24 張動圖、點選貼圖、一鍵下載或跳轉 App 加入。
- **WhatsApp**：自動轉成 `512×512` 動態 WebP（`≤ 500 KB`、`≤ 10 秒`）或靜態 WebP（`≤ 100 KB`）+ `96×96` Tray Icon，自動分包（每包最多 30 張）打包成 **`.wastickers`**，手機下載後用 Sticker Maker / Sticker.ly 點開即可匯入。
- **Telegram**：自動用 `ffmpeg` 轉成 `512px` 透明 **VP9 `.webm`** 動態貼圖（`≤ 256 KB`、`≤ 3 秒`、無音軌），除咗離線 ZIP 外，仲支援 **Bot API 一鍵建包**，直接出 `https://t.me/addstickers/...` 連結。
- **Signal**：自動用 `pngquant` + `APNG` 階梯壓縮成 `512×512` 動態 **APNG（`≤ 300 KiB`、`≤ 3 秒`）**，除咗離線 ZIP 外，仲支援 **原生 AES-256-CBC + HMAC 加密上傳 Signal CDN**，直接出 `https://signal.art/addstickers/...` 同 `sgnl://` 手機直開連結。
- **雙介面**：Web App（手機／桌面）+ Python CLI（`sticker-bridge`）。

---

## 點樣喺手機隨時用？

### 方法 A：一鍵免費部署到雲端（最方便，出街用 4G/5G 都轉到）
呢個專案已經附帶 `Dockerfile` 同 `render.yaml`：
1. 去 [Render](https://render.com) / [Zeabur](https://zeabur.com) / [Railway](https://railway.app) / [Fly.io](https://fly.io) 連接呢個 GitHub repo。
2. 選擇 **Docker** 部署（Render 會自動讀 `render.yaml`）。
3. 部署完攞到 HTTPS 網址，喺 iPhone Safari／Android Chrome 打開，按「分享 → 加入主畫面」就變手機 App！

### 方法 B：屋企電腦／NAS 用 Docker 啟動（同 Wi-Fi 或 Tailscale 連）
```bash
git clone https://github.com/Iamwaishing/sticker-bridge.git
cd sticker-bridge
docker compose up -d --build
```
喺手機瀏覽器打開 `http://<你部電腦嘅區域網 IP>:8000` 即可。

### 方法 C：本機 Python 安裝（Mac / Windows / Linux）
需要系統已安裝 `ffmpeg`（必備，用於 Telegram VP9）及 `pngquant`（建議，用於 Signal APNG 壓縮）：
```bash
# macOS
brew install ffmpeg webp pngquant

# Ubuntu / Debian
sudo apt-get install -y ffmpeg webp pngquant
```

安裝並啟動：
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e .

# 啟動手機網頁介面
sticker-bridge serve --host 0.0.0.0 --port 8000
```

---

## CLI 指令用法

```bash
# 查看貼圖包資訊
sticker-bridge info "https://e.kakao.com/t/mangomee-meme-collection?t_obj=search"

# 一次過轉晒 WhatsApp + Telegram + Signal 檔案
sticker-bridge convert "https://e.kakao.com/t/mangomee-meme-collection" --to whatsapp telegram signal -o ./output

# 只轉第 1 至 10 張，並透過 Telegram Bot 自動上架
sticker-bridge convert "https://e.kakao.com/t/mangomee-meme-collection" \
  --to telegram \
  --select 1-10 \
  --tg-upload --tg-token "$TELEGRAM_BOT_TOKEN" --tg-user-id "$TELEGRAM_USER_ID"

# 加密自動上傳到 Signal（輸出 signal.art 連結）
sticker-bridge convert "https://e.kakao.com/t/mangomee-meme-collection" \
  --to signal \
  --signal-upload --signal-uuid "$SIGNAL_UUID" --signal-password "$SIGNAL_PASSWORD"
```

---

## 自動上架憑證點樣攞？

> **注意**：如果只係下載 `.wastickers`（WhatsApp）或 `.zip`（Telegram / Signal），**完全唔需要填任何憑證**。

### Telegram Bot API（免費、1 分鐘搞掂）
1. 喺 Telegram 搵 `@BotFather` 輸入 `/newbot` 建立一個自己嘅 Bot，複製 **Bot Token**。
2. 搵 `@userinfobot` 拎你嘅數字 **User ID**。
3. 喺網頁右上角「上架設定」貼入一次即可（只儲喺你手機瀏覽器 `localStorage`）。

### Signal 自動上傳
1. 用 `--enable-dev-tools` 參數啟動電腦版 Signal Desktop。
2. 打開 DevTools Console，將執行環境切換去 **Electron Isolated Context**。
3. 分別執行 `window.reduxStore.getState().items.uuid_id` 同 `window.reduxStore.getState().items.password` 取得 UUID 及 Password。
4. 貼入網頁「上架設定」（或 `.env`），以後手機就可以直接生成 `signal.art` 同 `sgnl://` 連結一鍵安裝！

---

## 日後點樣擴充新來源平台（例如 LINE / WeChat / OGQ）？

專案將來源（Source）與目標（Target）完全解耦：
1. 在 [`sticker_bridge/sources/`](sticker_bridge/sources/) 新增一個檔案，繼承 [`BaseSource`](sticker_bridge/sources/base.py) 並實作 `can_handle(query)` 與 `fetch_pack(query, client)`。
2. 在 [`sticker_bridge/registry.py`](sticker_bridge/registry.py) 呼叫 `register_source(YourNewSource())`。
3. 網頁介面、API、CLI、WhatsApp／Telegram／Signal 轉檔與上架功能會**自動支援新來源**，唔使改其他程式碼。

## 聲明

本工具僅作技術研究與個人跨平台格式轉換之用，請尊重原作者與貼圖創作者之版權，勿作商業用途或未經授權之公開散佈。
