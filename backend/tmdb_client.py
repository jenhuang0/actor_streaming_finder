"""
Shared TMDb API client. Used by both the CLI (cli.py) and the FastAPI app
(main.py) — keep this module free of anything interactive (input()/print())
so it works the same in a terminal and behind an HTTP endpoint.
"""

import difflib
import os

import requests
from dotenv import find_dotenv, load_dotenv

load_dotenv(find_dotenv())

TMDB_BASE_URL = "https://api.themoviedb.org/3"
TMDB_TOKEN = os.getenv("TMDB_READ_ACCESS_TOKEN")


class ConfigError(Exception):
    """Raised when required config (e.g. the API token) is missing."""


def _session() -> requests.Session:
    if not TMDB_TOKEN:
        raise ConfigError(
            "Missing TMDB_READ_ACCESS_TOKEN. Copy .env.example to .env and fill in your token."
        )
    session = requests.Session()
    session.headers.update(
        {"Authorization": f"Bearer {TMDB_TOKEN}", "accept": "application/json"}
    )
    return session


SESSION = None  # lazily created so importing this module doesn't require a token to be set yet


def tmdb_get(path: str, params: dict | None = None) -> dict:
    global SESSION
    if SESSION is None:
        SESSION = _session()
    resp = SESSION.get(f"{TMDB_BASE_URL}{path}", params=params or {})
    resp.raise_for_status()
    return resp.json()


def search_person(query: str) -> list[dict]:
    """Raw search results for a person name. Empty list if nothing matches."""
    data = tmdb_get("/search/person", {"query": query})
    return data.get("results", [])


def suggest_people(query: str, limit: int = 3, cutoff: float = 0.4) -> list[dict]:
    """"Did you mean" suggestions for a query that returned zero exact
    matches. TMDb has no spellcheck endpoint, so this searches each word of
    the query individually (a single misspelled word still lets the correctly
    spelled word surface real candidates), then ranks everything found by
    string similarity to the original query."""
    candidates: dict[int, dict] = {}
    for word in query.split():
        if len(word) < 3:
            continue
        for person in search_person(word):
            candidates[person["id"]] = person

    scored = [
        (difflib.SequenceMatcher(None, query.lower(), person["name"].lower()).ratio(), person)
        for person in candidates.values()
    ]
    scored = [(score, person) for score, person in scored if score >= cutoff]
    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [person for _, person in scored[:limit]]


def get_person(person_id: int) -> dict:
    return tmdb_get(f"/person/{person_id}")


def get_combined_credits(person_id: int) -> list[dict]:
    """All movie + TV titles this person acted in, deduped by (id, media_type)."""
    data = tmdb_get(f"/person/{person_id}/combined_credits")
    seen = set()
    titles = []
    for item in data.get("cast", []):
        key = (item["id"], item["media_type"])
        if key in seen:
            continue
        seen.add(key)
        titles.append(item)
    return titles


def get_flatrate_providers(media_type: str, title_id: int, region: str) -> list[str]:
    """Which platforms this title is available on as a flatrate (subscription)
    offering in the given region."""
    data = tmdb_get(f"/{media_type}/{title_id}/watch/providers")
    region_data = data.get("results", {}).get(region, {})
    return [p["provider_name"] for p in region_data.get("flatrate", [])]


def group_titles_by_provider(person_id: int, region: str = "US") -> dict:
    """The core lookup: all of a person's titles, grouped by streaming
    platform (flatrate) in the given region. Shared by the CLI and the API
    so they can never drift out of sync with each other."""
    titles = get_combined_credits(person_id)

    by_provider: dict[str, list[str]] = {}
    no_provider: list[str] = []

    for title in titles:
        name = title.get("title") or title.get("name", "Unknown")
        providers = get_flatrate_providers(title["media_type"], title["id"], region)
        if providers:
            for p in providers:
                by_provider.setdefault(p, []).append(name)
        else:
            no_provider.append(name)

    return {
        "total_titles": len(titles),
        "region": region,
        "by_provider": {
            provider: sorted(names) for provider, names in by_provider.items()
        },
        "not_streaming": sorted(no_provider),
    }
