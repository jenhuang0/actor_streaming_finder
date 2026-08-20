# Actor Streaming Finder

Enter an actor's name → list all their titles (movies + TV) → group them by
which streaming platform has it → decide whether it's worth subscribing to a
platform just to watch that actor's work.

Full spec: see `docs/spec.md`.

## Status

Phase 1, step 1 — standalone script to confirm TMDb data is fetchable and the
response format makes sense. No database, no API server yet.

## Setup

Uses [pyenv](https://github.com/pyenv/pyenv) + [pyenv-virtualenv](https://github.com/pyenv/pyenv-virtualenv) (env name: `movie_venv`, Python 3.12.0). This repo's `.python-version` file auto-selects it if pyenv is initialized in your shell; otherwise activate manually:

```bash
pyenv virtualenv 3.12.0 movie_venv   # one-time, if you don't already have it
pyenv activate movie_venv
pip install -r requirements.txt
cp .env.example .env   # then fill in your TMDb API key / read access token
```

Get a TMDb API key/token at https://www.themoviedb.org/settings/api (free,
no monthly fee).

## Usage

```bash
python find_actor_titles.py "Tom Hanks"
python find_actor_titles.py "Tom Hanks" --region TW
python find_actor_titles.py --id 31
```

## Roadmap

1. ✅ Standalone script — input actor name, print titles grouped by platform
2. Wrap the script as a FastAPI endpoint
3. Add a database caching layer (SQLite → Postgres)
4. Simple frontend table (React/Next.js), polish UI later
5. Feature 1 (LLM chat recommendations) and Feature 2 (filter-bubble-breaking
   discovery) once the core lookup is stable
