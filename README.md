# Actor Streaming Finder

Enter an actor's name → list all their titles (movies + TV) → group them by
which streaming platform has it → decide whether it's worth subscribing to a
platform just to watch that actor's work.

Full spec: see `docs/spec.md`.

## Status

Phase 1, step 3 — SQLite caches an actor's titles/providers for 24h (per
region) so repeat lookups don't re-hit TMDb. Postgres migration not needed
yet at this scale.

## Project structure

```
backend/
├── tmdb_client.py    # TMDb API calls only (no caching, no CLI/HTTP-specific code)
├── db.py              # SQLite schema + CRUD (schema matches docs/spec.md section 2)
├── cached_lookup.py   # cache-aware wrapper: serves from db.py on a hit,
│                       # calls tmdb_client + persists on a miss
├── cli.py              # terminal script, built on cached_lookup + tmdb_client
└── main.py             # FastAPI app, built on cached_lookup + tmdb_client
frontend/             # not started yet
docs/
└── spec.md
```

Backend and frontend live in this one repo (monorepo) rather than split
across repos — solo project, both sides change together often, no need for
independent deploy lifecycles yet.

## Setup

Requires Python 3.10+. Use whatever virtualenv tool you like.

```bash
pip install -r requirements.txt
cp .env.example .env   # then fill in your TMDb API key / read access token
```

Get a TMDb API key/token at https://www.themoviedb.org/settings/api (free,
no monthly fee).

## Usage

### CLI

```bash
cd backend
python cli.py "Tom Hanks"
python cli.py "Tom Hanks" --region TW
python cli.py --id 31
```

### API

```bash
cd backend
uvicorn main:app --reload
```

- `GET /search/actor?name=Tom+Hanks` — search for an actor; returns "did you
  mean" suggestions if there's no exact match
- `GET /actor/{id}/works?region=US` — that actor's titles grouped by
  streaming platform. Response includes `"from_cache": true/false`.
- Interactive docs at `http://127.0.0.1:8000/docs`

### Cache

`backend/cache.db` (SQLite, gitignored, created automatically on first run).
An actor's titles + providers are reused for 24h per region — e.g. `TW` and
`US` are cached separately for the same actor. Delete the file to force a
full refresh: `rm backend/cache.db`.

## Roadmap

1. ✅ Standalone script — input actor name, print titles grouped by platform
2. ✅ FastAPI endpoints (`/search/actor`, `/actor/{id}/works`)
3. ✅ SQLite caching layer (24h TTL, per region)
4. Simple frontend table (React/Next.js), polish UI later
5. Feature 1 (LLM chat recommendations) and Feature 2 (filter-bubble-breaking
   discovery) once the core lookup is stable
