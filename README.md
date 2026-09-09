# Actor Streaming Finder

Enter an actor's name → list all their titles (movies + TV) → group them by
which streaming platform has it → decide whether it's worth subscribing to a
platform just to watch that actor's work.

Full spec: see `docs/spec.md`.

## Status

Phase 1 (script → API → cache → frontend), Phase 2 (LLM chat
recommendations, Gemini), and Phase 3 (filter-bubble-breaking discovery,
LangGraph) are all in.

## Project structure

```
backend/
├── tmdb_client.py    # TMDb API calls only (no caching, no CLI/HTTP-specific code)
├── db.py              # SQLite schema + CRUD (schema matches docs/spec.md section 2)
├── cached_lookup.py   # cache-aware wrapper: serves from db.py on a hit,
│                       # calls tmdb_client + persists on a miss
├── gemini_client.py     # Gemini API (Phase 2 chat recommendations)
├── discovery_graph.py    # Phase 3 — LangGraph pipeline (see below)
├── cli.py                 # terminal script, built on cached_lookup + tmdb_client
└── main.py                # FastAPI app — cached_lookup + tmdb_client + gemini_client + discovery_graph
frontend/
└── index.html          # plain HTML/JS, calls the API directly (no build step yet)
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

Get a free Gemini API key at https://aistudio.google.com/apikey (no billing
required) for the chat recommendation feature.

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
- `GET /actor/{id}/chat?query=...&region=US` — natural-language
  recommendation from that actor's filmography (Gemini, structured JSON
  output). Latency is inconsistent on the free tier — a few seconds to
  2+ minutes observed in testing, especially under rapid repeated requests.
- `GET /actor/{id}/discover?query=...&region=US` — "break out of the
  bubble": recommends OTHER people's work, not this actor's, bridged via
  shared keywords or the seed title's director. `query` is optional —
  empty means pick the actor's highest-rated title as the seed with no
  specific angle. Slower than the other endpoints (own fresh TMDb calls
  for keywords/credits/discover, not cached) — see Phase 3 below.
- Interactive docs at `http://127.0.0.1:8000/docs`

### Frontend

Plain HTML/JS for now (no Node/build step) — good enough for "simplest
possible table display" per the spec; a Next.js rewrite can come later once
there's an actual UI to polish. Needs the API running (above).

```bash
cd frontend
python3 -m http.server 5500
```

Then open `http://127.0.0.1:5500/`. The title/search bar float over a
full-bleed hero banner (Netflix-style — the banner reaches the true top of
the page rather than sitting below a separate header). Search box → picks an
exact match automatically, shows a "did you mean" / disambiguation list
otherwise → once an actor is loaded, their photo + name fill the hero, and
results render below as a Netflix-style poster grid, grouped by platform
(major platforms — Netflix, Disney+, HBO, Amazon Prime Video, Hulu, Apple TV,
Paramount+, Peacock — pinned first, rest sorted by title count). Hover a
poster for genre/rating/synopsis, shown as an overlay on the card itself;
click it to open a detail modal with the full synopsis (the hover overlay
clamps to 4 lines). A first-time (uncached) lookup for a prolific actor can
take 20-30s — a spinner + status text says so after a few seconds rather than
looking frozen. Titles without a poster fall back to the actor's own photo
rather than a broken image. The hero banner only expands to its full height
once an actor is actually loaded — the search bar/title stay compact
otherwise (initial state, or mid-disambiguation) instead of leaving a big
empty gap above the candidate list. Once an actor is loaded, a chat box
("ask, e.g. 'something darkly comedic'") appears above the grid — Gemini
picks 1-3 titles from that actor's filmography with a reason each, poster
thumbnail included where available. Handles slow/rate-limited requests with
a "still thinking" notice after 6s, and a request-token guard so a slow
response from an earlier question can never overwrite a newer one's result
(found and fixed during testing — this was a real race condition, not
hypothetical). The exact prompt sent to Gemini, and its raw response, print
to the terminal running `uvicorn` on every request — useful for seeing
what's actually happening, not meant as production logging.

Once an actor is loaded, a "🔀 More Like This — From Other Actors & Directors"
section (Phase 3)
appears below the chat box — an optional query (or blank for "surprise me")
runs a 6-node LangGraph pipeline and shows the seed title it branched from
plus up to 5 recommendations, each with a real reason ("shares themes with
X: sniper, gangster" or "directed by Y, who also directed X"), provider
availability, and a click-to-open detail modal (same modal as everywhere
else). Has its own "still exploring" slow notice and stale-response guard,
same pattern as chat.

### Cache

`backend/cache.db` (SQLite, gitignored, created automatically on first run).
An actor's titles + providers are reused for 24h per region — e.g. `TW` and
`US` are cached separately for the same actor. Delete the file to force a
full refresh: `rm backend/cache.db`. Phase 3's extra TMDb calls (keywords/
credits/discover) are NOT persisted here — discovery is an occasional
action, not hit on every page load, so re-fetching per-request was an
acceptable simplicity tradeoff for v1.

### Phase 3: discovery pipeline

`backend/discovery_graph.py` — a 6-node LangGraph pipeline:

1. **intent** (Gemini) — parses the free-text query into a seed-title hint
   + 2-4 mood keywords. Skipped entirely if the query is empty (no LLM
   call spent on nothing).
2. **select_seed** — picks the actual seed title: the hinted title if it
   matches one in the filmography; otherwise the title whose
   overview+genres best match the mood keywords (using data already
   cached, no extra API calls); otherwise the actor's highest-rated title.
3. **retrieve_keyword** + **retrieve_collaborator** (parallel, deterministic)
   — keyword-overlap candidates via TMDb `/discover`, and the seed
   director's other work via `/person/{id}/combined_credits`, both
   excluding anything already in the actor's own filmography.
4. **rank** — real MMR: Jaccard keyword-set similarity to the seed for
   relevance, a diversity penalty against already-picked results, greedy
   selection for the top 5.
5. **validate** — re-confirms no result is in the actor's own filmography
   (the actual point of a separate validator stage, even though upstream
   filtering should already guarantee it), fetches real watch/provider
   availability for the final picks.

Two real bugs found and fixed while testing against live data (not
hypothetical): seed selection originally ignored the query's mood keywords
entirely (picked the single highest-rated title regardless of relevance —
"a heist movie" query picked a SpongeBob documentary as the seed); and a
non-deterministic tie-break (the underlying SQL query has no `ORDER BY`,
so which of two equally-scored candidate seeds "won" varied between
identical calls) — fixed with an explicit rating-then-name tie-break.

## Roadmap

Each step exists to answer one specific question before moving on — building
in this order means every layer sits on something already proven to work,
instead of debugging the API, the caching, and the UI all at once.

1. ✅ **Standalone script** — input actor name, print titles grouped by platform.
   *Why:* before writing a web app, backend, or database around TMDb's data,
   confirm it's actually fetchable and shaped the way the spec assumes
   (`combined_credits` + `watch/providers` really do give you what you need).
   No point building three layers on top of an assumption you haven't checked.

2. ✅ **FastAPI endpoints** (`/search/actor`, `/actor/{id}/works`).
   *Why:* the CLI only a person at a terminal can use. Wrapping the same
   logic in HTTP endpoints is what lets a browser-based frontend (or Postman,
   curl, anything) call it. This is also the point where "did you mean"
   typo suggestions became reusable — a frontend can render them as a
   dropdown instead of a terminal prompt.

3. ✅ **SQLite caching layer** (24h TTL, per region).
   *Why:* looking up one actor's full filmography is 100+ TMDb calls (one
   `watch/providers` call per title). Without caching, every repeat search
   for the same actor re-does all of that — slow for the user, and
   pointlessly hammers TMDb for data (what's streaming where) that doesn't
   change minute to minute. Caching solves both: sub-second repeat lookups,
   and being a reasonable API citizen.

4. ✅ **Simple frontend table** (plain HTML/JS for now; React/Next.js can come
   later once there's an actual UI worth polishing).
   *Why:* this is the actual point of the project — right now, using it
   requires a terminal and knowing Python. A frontend is what makes it
   something you could actually hand to a non-technical friend and have
   them use to decide "is it worth subscribing to Netflix for this actor?"

5. ✅ **Feature 1 (LLM chat recommendations)** — uses **Gemini** (`gemini-3.5-flash-lite`,
   free tier) instead of the spec's original Claude choice, purely for cost:
   Claude runs ~$0.01-0.06/query at this prompt size (a ~100-title
   filmography as context), Gemini's free tier avoids that for the same task.
   Started on `gemini-3.7-flash`, switched to the Lite tier after burning
   through its 20-requests/day quota during development — Lite is explicitly
   positioned by Google for high-throughput/cost-efficient use, and testing
   confirmed the same structured-output recommendation flow works correctly
   on it.
   *Why this feature at all:* steps 1–4 only answer "where can I watch
   everything this actor's been in." Feature 1 narrows "everything" down to
   what fits your mood right now.

6. ✅ **Feature 2 (filter-bubble-breaking discovery)** — a 6-node **LangGraph**
   pipeline (see "Phase 3: discovery pipeline" above). Deliberately
   recommends OTHER people's work — not this actor's — bridged via shared
   keywords or a shared director, so the tool does more than replicate a
   streaming platform's own "more like this" algorithm (which would just
   suggest more of the same actor/genre). Real MMR ranking (Jaccard keyword
   similarity + diversity penalty), not a keyword-count heuristic dressed up
   as MMR.
