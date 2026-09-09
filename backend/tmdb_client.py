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


_AD_TIER_SUFFIXES = (
    " Standard with Ads",
    " with Ads",
)


def _normalize_provider_name(name: str) -> str:
    """TMDb lists ad-supported tiers as separate provider names (e.g.
    "Netflix Standard with Ads" next to plain "Netflix", or "Amazon Prime
    Video with Ads" next to "Amazon Prime Video") even though it's the same
    underlying subscription from a "which platform has this" point of
    view — fold them back into the base brand so titles don't get
    fragmented across near-duplicate provider rows."""
    for suffix in _AD_TIER_SUFFIXES:
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return name


def get_flatrate_providers(media_type: str, title_id: int, region: str) -> list[str]:
    """Which platforms this title is available on as a flatrate (subscription)
    offering in the given region."""
    data = tmdb_get(f"/{media_type}/{title_id}/watch/providers")
    region_data = data.get("results", {}).get(region, {})
    names = [_normalize_provider_name(p["provider_name"]) for p in region_data.get("flatrate", [])]

    # Dedupe while preserving order — normalizing can make two originally-
    # distinct TMDb entries (e.g. "Netflix" and "Netflix Standard with Ads")
    # collide into the same name.
    seen: set[str] = set()
    result = []
    for n in names:
        if n not in seen:
            seen.add(n)
            result.append(n)
    return result


def get_keywords(media_type: str, title_id: int) -> list[dict]:
    """Returns [{"id": ..., "name": ...}, ...] — the id is needed for
    discover_by_keyword(), the name for display/overlap scoring. TMDb keys
    this differently for movie vs tv (verified live, not assumed) — movie:
    {"keywords": [...]}, tv: {"results": [...]}."""
    data = tmdb_get(f"/{media_type}/{title_id}/keywords")
    items = data.get("keywords") if media_type == "movie" else data.get("results")
    return items or []


def get_director(media_type: str, title_id: int) -> dict | None:
    """The first credited director for a title, or None if none listed
    (some TV entries have no single 'Director' job — e.g. showrunner-style
    credits — which is a legitimate case to skip, not an error)."""
    data = tmdb_get(f"/{media_type}/{title_id}/credits")
    for person in data.get("crew", []):
        if person.get("job") == "Director":
            return {"id": person["id"], "name": person["name"]}
    return None


def get_person_directing_credits(person_id: int) -> list[dict]:
    """A person's directing credits specifically (combined_credits' crew
    list, filtered) — used to bridge from a seed title's director to their
    other work. Distinct from get_combined_credits(), which reads 'cast'
    (an actor's own on-screen roles) — a director's own work lives under
    'crew', a different list entirely (verified live: J.J. Abrams has 61
    cast credits from cameos/interviews but his directing work is only in
    crew)."""
    data = tmdb_get(f"/person/{person_id}/combined_credits")
    seen = set()
    titles = []
    for item in data.get("crew", []):
        if item.get("job") != "Director":
            continue
        key = (item["id"], item["media_type"])
        if key in seen:
            continue
        seen.add(key)
        titles.append(item)
    return titles


def discover_by_keyword(media_type: str, keyword_id: int) -> list[dict]:
    """Titles TMDb's own server-side filter has tagged with this keyword —
    used as a candidate pool, then re-ranked client-side against the seed's
    *full* keyword set (see discovery_graph.py) rather than trusting a
    single keyword match as sufficient on its own."""
    data = tmdb_get(f"/discover/{media_type}", {"with_keywords": keyword_id})
    return data.get("results", [])


_GENRE_MAP: dict[int, str] | None = None


def get_genre_map() -> dict[int, str]:
    """Movie + TV genre id -> name. TMDb's genre_ids on a title are just
    numbers; this is the only extra call needed to turn them into
    human-readable names ("Comedy", "Drama"). The list is effectively
    static, so fetch once per process and cache in memory."""
    global _GENRE_MAP
    if _GENRE_MAP is not None:
        return _GENRE_MAP

    genre_map: dict[int, str] = {}
    for path in ("/genre/movie/list", "/genre/tv/list"):
        data = tmdb_get(path)
        for genre in data.get("genres", []):
            genre_map[genre["id"]] = genre["name"]

    _GENRE_MAP = genre_map
    return genre_map
