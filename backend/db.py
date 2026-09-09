"""
SQLite caching layer (Phase 1, step 3).

Schema matches docs/spec.md section 2. `title_providers` (from the API, changes
often) and `provider_pricing` (manually maintained, changes rarely) are kept
as separate tables on purpose — re-syncing API data never touches the
manually maintained pricing table.
"""

import sqlite3
from pathlib import Path

DB_PATH = Path(__file__).parent / "cache.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS actors (
    id INTEGER PRIMARY KEY,         -- TMDb person id
    name TEXT NOT NULL,
    profile_path TEXT,
    last_synced_at TIMESTAMP
);

CREATE TABLE IF NOT EXISTS titles (
    id INTEGER PRIMARY KEY,         -- TMDb movie/tv id
    media_type TEXT CHECK(media_type IN ('movie','tv')),
    name TEXT NOT NULL,
    overview TEXT,
    genres TEXT,                    -- comma-separated names, e.g. "Comedy,Drama"
    keywords TEXT,
    release_date TEXT,
    poster_path TEXT,
    vote_average REAL
);

CREATE TABLE IF NOT EXISTS actor_titles (
    actor_id INTEGER REFERENCES actors(id),
    title_id INTEGER REFERENCES titles(id),
    character_name TEXT,
    PRIMARY KEY (actor_id, title_id)
);

CREATE TABLE IF NOT EXISTS title_providers (
    title_id INTEGER REFERENCES titles(id),
    provider_name TEXT NOT NULL,
    provider_type TEXT CHECK(provider_type IN ('flatrate','rent','buy')),
    region TEXT DEFAULT 'US',
    last_checked_at TIMESTAMP,
    PRIMARY KEY (title_id, provider_name, provider_type, region)
);

CREATE TABLE IF NOT EXISTS provider_pricing (
    provider_name TEXT PRIMARY KEY,
    monthly_price_usd REAL,
    region TEXT DEFAULT 'US',
    updated_at DATE
);
"""


def get_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    # Migration for cache.db files created before vote_average existed.
    # CREATE TABLE IF NOT EXISTS doesn't add columns to an existing table.
    try:
        conn.execute("ALTER TABLE titles ADD COLUMN vote_average REAL")
    except sqlite3.OperationalError:
        pass  # column already exists
    conn.commit()


def get_actor(conn: sqlite3.Connection, actor_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM actors WHERE id = ?", (actor_id,)).fetchone()


def has_fresh_region_data(conn: sqlite3.Connection, actor_id: int, region: str) -> bool:
    """We only know a region's provider data is up to date if we've actually
    synced this actor for that region before (last_checked_at is set on
    title_providers rows, scoped per region)."""
    row = conn.execute(
        """
        SELECT 1 FROM actor_titles at
        JOIN title_providers tp ON tp.title_id = at.title_id AND tp.region = ?
        WHERE at.actor_id = ?
        LIMIT 1
        """,
        (region, actor_id),
    ).fetchone()
    return row is not None


def upsert_actor(conn: sqlite3.Connection, actor_id: int, name: str, profile_path: str | None) -> None:
    conn.execute(
        """
        INSERT INTO actors (id, name, profile_path, last_synced_at)
        VALUES (?, ?, ?, CURRENT_TIMESTAMP)
        ON CONFLICT(id) DO UPDATE SET
            name = excluded.name,
            profile_path = excluded.profile_path,
            last_synced_at = CURRENT_TIMESTAMP
        """,
        (actor_id, name, profile_path),
    )


def upsert_title(conn: sqlite3.Connection, actor_id: int, title: dict, genre_names: list[str]) -> None:
    conn.execute(
        """
        INSERT INTO titles (id, media_type, name, overview, genres, release_date, poster_path, vote_average)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET
            media_type = excluded.media_type,
            name = excluded.name,
            overview = excluded.overview,
            genres = excluded.genres,
            release_date = excluded.release_date,
            poster_path = excluded.poster_path,
            vote_average = excluded.vote_average
        """,
        (
            title["id"],
            title["media_type"],
            title.get("title") or title.get("name", "Unknown"),
            title.get("overview"),
            ",".join(genre_names),
            title.get("release_date") or title.get("first_air_date"),
            title.get("poster_path"),
            title.get("vote_average"),
        ),
    )
    conn.execute(
        """
        INSERT OR IGNORE INTO actor_titles (actor_id, title_id, character_name)
        VALUES (?, ?, ?)
        """,
        (actor_id, title["id"], title.get("character")),
    )


def upsert_providers(conn: sqlite3.Connection, title_id: int, provider_names: list[str], region: str) -> None:
    for provider_name in provider_names:
        conn.execute(
            """
            INSERT INTO title_providers (title_id, provider_name, provider_type, region, last_checked_at)
            VALUES (?, ?, 'flatrate', ?, CURRENT_TIMESTAMP)
            ON CONFLICT(title_id, provider_name, provider_type, region) DO UPDATE SET
                last_checked_at = CURRENT_TIMESTAMP
            """,
            (title_id, provider_name, region),
        )


def _title_card(row: sqlite3.Row) -> dict:
    """Shape used everywhere a title is shown with its poster/rating/genres —
    the frontend's card grid, not just a plain name string. id/media_type
    are included (even though the original card grid UI doesn't need them)
    because Phase 3 (discovery) needs a real TMDb id to fetch keywords/
    credits for a title — additive fields, doesn't break anything reading
    only the fields it already knew about."""
    return {
        "id": row["id"],
        "media_type": row["media_type"],
        "name": row["name"],
        "poster_path": row["poster_path"],
        "overview": row["overview"],
        "vote_average": row["vote_average"],
        "genres": [g for g in (row["genres"] or "").split(",") if g],
    }


def get_cached_works(conn: sqlite3.Connection, actor_id: int, region: str) -> dict:
    """Rebuild the same shape cached_lookup.get_actor_works() returns, from
    the local cache instead of TMDb."""
    titles = conn.execute(
        """
        SELECT t.id, t.media_type, t.name, t.poster_path, t.overview, t.vote_average, t.genres
        FROM titles t
        JOIN actor_titles at ON at.title_id = t.id
        WHERE at.actor_id = ?
        """,
        (actor_id,),
    ).fetchall()

    providers_by_title: dict[int, list[str]] = {}
    for row in conn.execute(
        """
        SELECT tp.title_id, tp.provider_name FROM title_providers tp
        JOIN actor_titles at ON at.title_id = tp.title_id
        WHERE at.actor_id = ? AND tp.region = ?
        """,
        (actor_id, region),
    ):
        providers_by_title.setdefault(row["title_id"], []).append(row["provider_name"])

    by_provider: dict[str, list[dict]] = {}
    not_streaming: list[dict] = []
    for title in titles:
        providers = providers_by_title.get(title["id"], [])
        card = _title_card(title)
        if providers:
            for p in providers:
                by_provider.setdefault(p, []).append(card)
        else:
            not_streaming.append(card)

    def _sorted(cards: list[dict]) -> list[dict]:
        return sorted(cards, key=lambda c: c["name"])

    return {
        "total_titles": len(titles),
        "region": region,
        "by_provider": {p: _sorted(cards) for p, cards in by_provider.items()},
        "not_streaming": _sorted(not_streaming),
    }
