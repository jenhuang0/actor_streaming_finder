# Actor Streaming Finder — Technical Spec v0.1

## One-line summary
Enter an actor's name → list all their titles (movies + TV) → group them by "which streaming platform has it" → help the user decide whether it's worth subscribing to a platform just to watch that actor's work. Adds an LLM chat recommendation feature, plus a "serendipity" feature that deliberately steps outside the algorithm's filter bubble.

---

## 1. API Selection

| Purpose | Choice | Notes |
|---|---|---|
| Actor search + title list | **TMDb API** (free) | `search/person` to find the actor ID, `person/{id}/combined_credits` to get all movies + TV shows |
| Streaming availability (basic) | **TMDb watch/providers** (free) | `movie/{id}/watch/providers`, `tv/{id}/watch/providers`, data licensed from JustWatch |
| Streaming availability (advanced, with deep link) | **Watchmode API** (free tier: 2,500 calls/month) | Only needed if we want "click to jump straight to the subscribe page" — can skip for MVP |
| Subscription pricing | **Self-maintained table, manual updates** | No API provides real-time pricing; need to maintain a table manually, updated quarterly |

**MVP only integrates TMDb; Watchmode is deferred to v2.**

### Open-source packages used (Python)
- `themoviedb` (async wrapper, pairs well with FastAPI) or `tmdbv3api` (lighter, synchronous)
- Caching layer: SQLite (MVP) → Redis (if higher concurrency is needed later)

---

## 2. Database Schema (MVP version, works with SQLite or Postgres)

```sql
-- Actors
CREATE TABLE actors (
    id INTEGER PRIMARY KEY,         -- TMDb person id
    name TEXT NOT NULL,
    profile_path TEXT,
    last_synced_at TIMESTAMP
);

-- Titles (movie or TV show)
CREATE TABLE titles (
    id INTEGER PRIMARY KEY,         -- TMDb movie/tv id
    media_type TEXT CHECK(media_type IN ('movie','tv')),
    name TEXT NOT NULL,
    overview TEXT,
    genres TEXT,                    -- comma-separated or JSON array
    keywords TEXT,                  -- JSON array, used for the serendipity feature
    release_date TEXT,
    poster_path TEXT
);

-- Actor <-> Title (many-to-many, since titles can repeat across actor lookups)
CREATE TABLE actor_titles (
    actor_id INTEGER REFERENCES actors(id),
    title_id INTEGER REFERENCES titles(id),
    character_name TEXT,
    PRIMARY KEY (actor_id, title_id)
);

-- Which platforms a title is available on (by region; MVP does a single region, TW or US)
CREATE TABLE title_providers (
    title_id INTEGER REFERENCES titles(id),
    provider_name TEXT NOT NULL,    -- e.g. 'Netflix'
    provider_type TEXT CHECK(provider_type IN ('flatrate','rent','buy')),
    region TEXT DEFAULT 'US',
    last_checked_at TIMESTAMP,
    PRIMARY KEY (title_id, provider_name, provider_type, region)
);

-- Manually maintained subscription pricing table
CREATE TABLE provider_pricing (
    provider_name TEXT PRIMARY KEY,
    monthly_price_usd REAL,
    region TEXT DEFAULT 'US',
    updated_at DATE
);
```

**Design note**: `title_providers` and `provider_pricing` are kept as separate tables because one changes frequently and comes from the API, while the other is manually maintained and rarely changes — this way re-syncing API data later won't touch the manually maintained pricing table.

---

## 3. MVP Feature Scope (just this much is enough to demo)

### Phase 1 — Core lookup (build this first; a working version of just this is already a complete little project)
- [ ] Enter actor name → search → pick the correct person (disambiguate same names)
- [ ] Fetch all titles, group and display by platform (e.g., Netflix has 8 titles, Disney+ has 3)
- [ ] Cross-reference `provider_pricing` to compute "subscribing to this platform for a month gets you how many of their titles"
- [ ] Add local caching, don't re-hit the API for the same actor within 24 hours

### Phase 2 — LLM chat recommendations (Feature 1)
- [ ] Feed that actor's titles' `overview` + `genres` into the Claude API context
- [ ] User asks in natural language (e.g., "I want something darkly comedic") → return the 1-3 best-matching titles with a reason
- [ ] No vector DB needed — the title count usually fits directly in the prompt (a single actor usually has <100 titles)

### Phase 3 — Filter-bubble-breaking recommendations (Feature 2)
- [ ] Use `keywords` for "partial overlap" matching instead of "exact overlap"
- [ ] Or use "frequent collaborating directors/other actors" as a stepping stone to recommend related-but-not-directly-same-genre titles
- [ ] Could later look into MMR (Maximal Marginal Relevance) ranking to make "related but different" recommendations more meaningful

### v2 (nice-to-have, if there's time)
- [ ] Integrate Watchmode, add real clickable deep links
- [ ] Support switching between multiple regions
- [ ] User accounts + watchlists

---

## 4. Architecture Overview

```
[Frontend React/Next.js]
        |  search actor name
        v
[Backend FastAPI]
   |- /search/actor        -> TMDb search/person
   |- /actor/{id}/works     -> TMDb combined_credits + watch/providers (cached)
   |- /actor/{id}/chat      -> build prompt -> Claude API -> return recommendations
   `- /actor/{id}/discover  -> keyword partial-overlap logic -> return "filter-bubble-breaking" list
        |
        v
[SQLite/Postgres]  <- caches TMDb responses, manually maintained pricing table
```

---

## 5. Next Steps

1. Write a standalone script first: input actor name → print all titles + platforms (no database yet, just confirm the data can be fetched and the format makes sense)
2. Wrap the script as a FastAPI endpoint
3. Add a database caching layer
4. Frontend starts with the simplest possible table display; polish the UI later
5. Save Features 1 and 2 for after the core lookup flow is stable

---

*Original spec drafted in Chinese, translated to English 2026-08-19 per project convention: repo content stays in English.*
