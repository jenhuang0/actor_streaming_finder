"""
Cache-aware wrapper around tmdb_client.group_titles_by_provider().

Per docs/spec.md Phase 1: "add local caching, don't re-hit the API for the
same actor within 24 hours." This is the only part of the lookup worth
caching — a single actor can mean 100+ underlying TMDb calls (one per title,
for watch/providers), while search itself is a single cheap call.
"""

import sqlite3
from datetime import datetime, timedelta, timezone

import db
import tmdb_client

CACHE_TTL = timedelta(hours=24)


def _is_fresh(actor_row: sqlite3.Row) -> bool:
    if actor_row["last_synced_at"] is None:
        return False
    synced_at = datetime.fromisoformat(actor_row["last_synced_at"]).replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - synced_at < CACHE_TTL


def get_actor_works(person_id: int, region: str = "US") -> dict:
    """Same return shape as tmdb_client.group_titles_by_provider(), plus a
    'from_cache' flag so callers/tests can see which path was taken."""
    conn = db.get_connection()
    db.init_db(conn)

    actor_row = db.get_actor(conn, person_id)
    if actor_row and _is_fresh(actor_row) and db.has_fresh_region_data(conn, person_id, region):
        result = db.get_cached_works(conn, person_id, region)
        result["from_cache"] = True
        conn.close()
        return result

    # Cache miss (or stale, or never synced for this region) -> hit TMDb,
    # then persist so the next call within 24h is free.
    person = tmdb_client.get_person(person_id)
    titles = tmdb_client.get_combined_credits(person_id)
    genre_map = tmdb_client.get_genre_map()

    db.upsert_actor(conn, person_id, person["name"], person.get("profile_path"))

    def _card(title: dict, genre_names: list[str]) -> dict:
        return {
            "id": title["id"],
            "media_type": title["media_type"],
            "name": title.get("title") or title.get("name", "Unknown"),
            "poster_path": title.get("poster_path"),
            "overview": title.get("overview"),
            "vote_average": title.get("vote_average"),
            "genres": genre_names,
        }

    by_provider: dict[str, list[dict]] = {}
    not_streaming: list[dict] = []

    for title in titles:
        genre_names = [genre_map[gid] for gid in title.get("genre_ids", []) if gid in genre_map]
        db.upsert_title(conn, person_id, title, genre_names)
        card = _card(title, genre_names)
        providers = tmdb_client.get_flatrate_providers(title["media_type"], title["id"], region)
        db.upsert_providers(conn, title["id"], providers, region)
        if providers:
            for p in providers:
                by_provider.setdefault(p, []).append(card)
        else:
            not_streaming.append(card)

    conn.commit()
    conn.close()

    def _sorted(cards: list[dict]) -> list[dict]:
        return sorted(cards, key=lambda c: c["name"])

    return {
        "total_titles": len(titles),
        "region": region,
        "by_provider": {p: _sorted(cards) for p, cards in by_provider.items()},
        "not_streaming": _sorted(not_streaming),
        "from_cache": False,
    }
