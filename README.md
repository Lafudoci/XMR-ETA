# <img src="app/static/img/logo.svg" alt="XMR-ETA" width="36" height="36" align="absmiddle" /> XMR-ETA v2

門羅幣（Monero / XMR）即時交易確認時間預估與自架圖表視覺化服務，為 [Monero 台灣正體中文站 (`xmr-tw.org/xmr-eta/`)](https://xmr-tw.org/xmr-eta/) 打造。

## v2 翻修亮點

1. **純直連本地 `monerod` 全節點（零外部 API 依賴）**：
   - 直接連線本地 `monerod` RPC（透過 `MONEROD_RPC_URL` 設定），延遲低、無限流，不依賴外部區塊瀏覽器或 ThingSpeak。
   - 優先使用輕量 `get_txpool_backlog`，同時相容 Restricted RPC（必要時自動降級至 `/get_transaction_pool_stats` 維持運作）。
2. **貼合現代 Monero 共識的交易確認預估引擎**：
   - 移除 2017 年過時的 `ring_size >= 5` 條件（相容現行 Ring Size 16 及未來 **FCMP++** 升級）。
   - 模擬礦工真實 `fill_block_template` 打包經濟模型：依 `fee/weight` 排序、套用無懲罰基準 $M = \max(300\text{ kB}, M_{100})$ 與二次方區塊獎勵懲罰 $R \times (W/M - 1)^2$、並跨區塊滾動更新 $M_{100}$。
   - 針對四種現代手續費等級（**Slow / Normal / Fast / Fastest**，依節點 `get_fee_estimate` 即時倍數如 `1× / 4× / 16× / 200×`）分別計算預估區塊數，並以 **Poisson / Erlang 分佈**輸出中位數（P50）與 90% 信心時間（P90）。
3. **本地 SQLite（WAL）多層時間序列資料庫**：
   - 單檔儲存於 `/data/xmr_eta.db`，內建三層自動降採樣：`raw`（1 分鐘，保留 7 天）→ `15m`（保留 30 天）→ `1h`（長期保留），資料庫體積長期維持輕量。
   - 內附歷史回補腳本，可從本地 `monerod` 或 ThingSpeak CSV 匯入歷史曲線。
4. **自建互動圖表 + 無痛取代 ThingSpeak `<iframe>`**：
   - 內建本地打包的 **Apache ECharts**（無外部 CDN 追蹤），同時提供完整儀表板（`/`）、獨立圖表嵌入頁（`/embed/{chart}`）、REST JSON API（`/api/v1/*`）與即時 SVG 狀態徽章（`/api/v1/badge/eta.svg`）。

---

## 快速部署（Docker）

### 1. 設定環境變數

複製範例設定檔並依環境調整（如 `MONEROD_RPC_URL`、`PUBLIC_BASE_URL`、`CORS_ORIGINS`、`HOST` / `PORT` 等）：

```bash
cp .env.example .env
```

### 2. 建置並啟動容器

```bash
docker build -t xmr-eta:latest .

mkdir -p ./data
docker run -d \
  --name xmr-eta \
  --restart unless-stopped \
  --env-file .env \
  -v "$(pwd)/data:/data" \
  xmr-eta:latest
```

或使用 Docker Compose 啟動：

```bash
docker compose up -d
```

- 容器啟動時會自動檢查 `/data` 掛載目錄權限並降權為非 root 使用者執行。
- Docker Compose 使用獨立的 bridge 網路：`HOST` / `PORT` 是主機端的監聽位址，主機上的 `monerod` 以 `host.docker.internal` 連線（RPC 不能只綁在主機的 `127.0.0.1`），`FORWARDED_ALLOW_IPS` 預設信任該網路的閘道 `172.31.213.1`。從舊版 host 網路升級時，請把 `.env` 內 `MONEROD_RPC_URL` 的 `127.0.0.1` 改成 `host.docker.internal`（埠號照舊），並移除指向 `127.0.0.1` 的 `FORWARDED_ALLOW_IPS`。
- 交易池的逐筆資料需要非限制 RPC：若 `monerod` 的 `18081` 是 restricted RPC，請把 `MONEROD_RPC_URL` 指向非限制埠（例如 `http://host.docker.internal:18083`），否則只能讀到交易池總量，ETA 會較不準。非限制埠切勿對外網開放。
- 應用程式預設僅監聽本機回環介面（`127.0.0.1`），建議於前端搭配反向代理或 Cloudflare Tunnel 對外提供 HTTPS 服務，並正確設定 `PUBLIC_BASE_URL`、`DASHBOARD_FRAME_ANCESTORS` 與 `FORWARDED_ALLOW_IPS`（切勿設為 `*`，避免客戶端偽造 `X-Forwarded-For` 繞過限流；若為 Cloudflare → 本機 Nginx → XMR-ETA 多跳架構，Nginx 端亦須設定 `set_real_ip_from` 還原真實客戶端 IP，否則同邊緣節點流量會共用 `API_RATE_LIMIT_RPM` 配額）。同時建議在 Cloudflare / 反向代理層額外啟用 **HSTS** 與邊緣端每 IP 請求上限。

---

## 嵌入圖表至網站

支援兩種嵌入模式：

1. **完整儀表板無縫嵌入（推薦，`xmr-tw.org/xmr-eta/` 採用）**：
   - 使用 `https://eta.xmr-tw.org/?embedded=1&theme=light&lang=zh-TW`。
   - 會自動隱藏重複外框並透過 `window.parent.postMessage({ type: "xmr-eta:resize", height, theme }, targetOrigin)` 即時回報內容高度，由父頁面同步更新 `<iframe>` 高度以消除雙重捲軸。
2. **單一圖表獨立嵌入（`/embed/{chart}`）**：
   - 所有 `/embed/{chart}` 路由皆為無邊框自適應設計，可直接取代原本的 ThingSpeak `<iframe>`（儀表板右上角也內建「**嵌入圖表**」一鍵複製產生器）：

| 路由 | 說明 | 建議高度 |
| --- | --- | --- |
| `/embed/summary` | 即時網路狀態、手續費建議與四級 ETA 卡片 | `230px` |
| `/embed/wait-time` | 分級預估等待時間趨勢（Slow / Normal / Fast） | `340px` |
| `/embed/block-usage` | 動態區塊負載率（%）與 100% 擴容警戒線 | `340px` |
| `/embed/block-size` | 近 30 塊平均 vs `M100` vs `2×M100` 硬上限 | `340px` |
| `/embed/mempool` | Mempool 總容量（kB）與待確認筆數 | `340px` |
| `/embed/mempool-tiers` | Mempool 手續費優先級堆疊分佈 | `340px` |
| `/embed/tph` | 每小時交易量（TPH）與真實出塊間隔 | `340px` |

支援的查詢參數：`?range=6h|24h|7d|30d|90d|1y&theme=dark|light&lang=zh-TW|en&refresh=60`

範例：

```html
<iframe
  src="https://eta.xmr-tw.org/embed/summary?theme=dark&lang=zh-TW"
  width="100%" height="230"
  style="border:0;border-radius:12px;overflow:hidden;"
  loading="lazy" title="XMR-ETA Summary">
</iframe>

<iframe
  src="https://eta.xmr-tw.org/embed/block-usage?range=24h&theme=dark&lang=zh-TW"
  width="100%" height="340"
  style="border:0;border-radius:12px;overflow:hidden;"
  loading="lazy" title="XMR-ETA Block Usage">
</iframe>
```

---

## REST API 一覽

- `GET /api/v1/status` — 最新區塊、Mempool、四級 ETA 與節點健康狀態
- `GET /api/v1/history?range=24h` — 歷史時間序列（`6h / 24h / 7d / 30d / 90d / 1y / all`）
- `GET /api/v1/blocks?limit=30` — 最近區塊明細
- `GET /api/v1/nodes` — 公共遠端節點即時在線狀態與區塊高度
- `GET /api/v1/badge/eta.svg?lang=zh-TW` — 動態 SVG 狀態徽章
- `GET /health` — 容器健康檢查端點

---

## 匯入歷史資料（選用）

支援從舊 ThingSpeak 公開頻道（Channel `321751`）自動分頁回補歷史，並可搭配本地 `monerod` 區塊標頭回算鏈上指標（使用 `INSERT OR IGNORE` 不覆蓋既有新版資料）：

```bash
# 快速回補近 1 年（含近 7 天原始、近 30 天 15 分鐘、近 1 年每小時）
docker exec -i xmr-eta python scripts/fetch_thingspeak.py --db /data/xmr_eta.db --days 365

# 完整回補自 2017 年起全部小時級歷史
docker exec -i xmr-eta python scripts/fetch_thingspeak.py --db /data/xmr_eta.db --all

# 使用本地 monerod 區塊標頭回算精準的鏈上高度、動態負載、TPH 與真實出塊間隔
docker exec -i xmr-eta python scripts/backfill_from_monerod.py --db /data/xmr_eta.db --since 2017-08-24
```

若已有手動匯出的 `feeds.csv`，也可使用離線匯入：

```bash
docker exec -i xmr-eta python scripts/import_thingspeak.py --csv /data/feeds.csv --db /data/xmr_eta.db
```

---

## 本地開發與測試

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
pytest -v

# 啟動本地開發伺服器（若本地尚未下載 echarts.min.js，可先下載一次至 app/static/vendor/）
MONEROD_RPC_URL=http://127.0.0.1:18081 DB_PATH=./data/dev.db uvicorn app.main:create_app --factory --reload --port 8000
```
