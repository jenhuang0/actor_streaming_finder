# 演員跨平台串流查詢工具 — 技術規格 v0.1

## 一句話說明
輸入一個演員名字 → 列出他/她所有作品 → 依「哪個串流平台看得到」分組 → 幫使用者判斷要不要為了看某演員的作品去訂某個平台。額外加上 LLM 聊天推薦，以及一個刻意跳脫演算法同溫層的「意外發現」功能。

---

## 1. API 選型

| 用途 | 選擇 | 說明 |
|---|---|---|
| 演員搜尋 + 作品清單 | **TMDb API**（免費） | `search/person` 找演員 ID，`person/{id}/combined_credits` 拿全部電影+影集 |
| 串流平台可用性（基礎版） | **TMDb watch/providers**（免費） | `movie/{id}/watch/providers`、`tv/{id}/watch/providers`，資料來自 JustWatch 授權 |
| 串流平台可用性（進階版，含 deep link） | **Watchmode API**（免費額度 2,500 次/月） | 若要「點了直接跳轉訂閱頁」再接這個，MVP 階段可以先不接 |
| 訂閱價格 | **自建資料表，手動維護** | 沒有任何 API 提供即時價格，需自己整理一張表，每季手動更新 |

**MVP 先只接 TMDb，Watchmode 留到 v2。**

### 使用的開源套件（Python）
- `themoviedb`（async wrapper，跟 FastAPI 搭配佳）或 `tmdbv3api`（更輕量、同步）
- 快取層：SQLite（MVP）→ Redis（如果之後要處理更高併發）

---

## 2. 資料表設計（MVP 版，SQLite/Postgres 皆可）

```sql
-- 演員
CREATE TABLE actors (
    id INTEGER PRIMARY KEY,         -- TMDb person id
    name TEXT NOT NULL,
    profile_path TEXT,
    last_synced_at TIMESTAMP
);

-- 作品（電影或影集）
CREATE TABLE titles (
    id INTEGER PRIMARY KEY,         -- TMDb movie/tv id
    media_type TEXT CHECK(media_type IN ('movie','tv')),
    name TEXT NOT NULL,
    overview TEXT,
    genres TEXT,                    -- 逗號分隔或 JSON array
    keywords TEXT,                  -- JSON array，給 serendipity 功能用
    release_date TEXT,
    poster_path TEXT
);

-- 演員 ↔ 作品（多對多，因為之後可能查其他演員時作品會重複）
CREATE TABLE actor_titles (
    actor_id INTEGER REFERENCES actors(id),
    title_id INTEGER REFERENCES titles(id),
    character_name TEXT,
    PRIMARY KEY (actor_id, title_id)
);

-- 作品在哪些平台可看（依國家區分，先只做 TW 或 US 單一地區）
CREATE TABLE title_providers (
    title_id INTEGER REFERENCES titles(id),
    provider_name TEXT NOT NULL,    -- e.g. 'Netflix'
    provider_type TEXT CHECK(provider_type IN ('flatrate','rent','buy')),
    region TEXT DEFAULT 'US',
    last_checked_at TIMESTAMP,
    PRIMARY KEY (title_id, provider_name, provider_type, region)
);

-- 手動維護的訂閱價格表
CREATE TABLE provider_pricing (
    provider_name TEXT PRIMARY KEY,
    monthly_price_usd REAL,
    region TEXT DEFAULT 'US',
    updated_at DATE
);
```

**設計重點**：`title_providers` 跟 `provider_pricing` 分開存，因為一個是「會頻繁變動、來自 API」，一個是「手動維護、不常變」——這樣之後要重新同步 API 資料時不會動到手動維護的價格表。

---

## 3. MVP Feature 範圍（先做這些就夠展示）

### Phase 1 — 核心查詢（先做這個，能跑通就是一個完整的小作品）
- [ ] 輸入演員名字 → 搜尋 → 選定正確的人（同名處理）
- [ ] 抓取全部作品，依「平台」分組顯示（例如：Netflix 有 8 部、Disney+ 有 3 部）
- [ ] 對照 `provider_pricing`，算出「訂閱這個平台一個月，可以看到幾部他的作品」
- [ ] 加入本地快取，同一演員 24 小時內不重打 API

### Phase 2 — LLM 聊天推薦（Feature 1）
- [ ] 把該演員作品的 `overview` + `genres` 塞進 Claude API context
- [ ] 使用者自然語言問（例如：「我想看黑色幽默的」）→ 回傳最符合的 1-3 部作品，附推薦理由
- [ ] 不需要 vector DB，作品數量通常一次塞進 prompt 內即可（單一演員通常 <100 部作品）

### Phase 3 — 跳脫同溫層推薦（Feature 2）
- [ ] 用 `keywords` 做「部分重疊」而非「完全重疊」的比對邏輯
- [ ] 或用「常合作的導演/其他演員」當跳板，推薦關聯但非直接同類型的作品
- [ ] 可以之後研究 MMR（Maximal Marginal Relevance）排序法讓推薦更有意義的「相關但不同」

### v2（有餘力再做）
- [ ] 接 Watchmode，加上真的能點擊跳轉的 deep link
- [ ] 支援多國地區切換
- [ ] 使用者帳號 + 收藏清單

---

## 4. 架構總覽

```
[前端 React/Next.js]
        │  搜尋演員名字
        ▼
[後端 FastAPI]
   ├─ /search/actor        → TMDb search/person
   ├─ /actor/{id}/works     → TMDb combined_credits + watch/providers（含快取）
   ├─ /actor/{id}/chat      → 組 prompt → Claude API → 回傳推薦
   └─ /actor/{id}/discover  → keyword 部分重疊邏輯 → 回傳「跳脫同溫層」清單
        │
        ▼
[SQLite/Postgres]  ← 快取 TMDb 回應、手動維護價格表
```

---

## 5. 下一步

1. 先寫一個獨立小 script：輸入演員名字 → 印出所有作品 + 平台（不接資料庫，先確認資料抓得到、格式看得懂）
2. 把 script 包成 FastAPI 的一個 endpoint
3. 加資料庫快取層
4. 前端先用最簡單的表格顯示，UI 之後再美化
5. Feature 1、2 留到核心查詢穩定之後再加

這份文件之後如果規格有調整，直接跟我說要改哪一塊就好。
