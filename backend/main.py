"""
Actor Streaming Finder — FastAPI app (Phase 1 + Phase 2 + Phase 3)

Wraps the same TMDb lookup logic used by cli.py behind HTTP endpoints, per
the architecture in docs/spec.md:

    /search/actor        -> TMDb search/person
    /actor/{id}/works     -> TMDb combined_credits + watch/providers (grouped)
    /actor/{id}/chat      -> build prompt -> Gemini API -> return recommendations
    /actor/{id}/discover  -> LangGraph pipeline -> break-out-of-the-bubble picks
                             (other people's work, bridged via shared keywords
                             or the seed title's director — see discovery_graph.py)

Run locally:
    uvicorn main:app --reload
"""

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware

from cached_lookup import get_actor_works
from discovery_graph import discover
from gemini_client import ConfigError as GeminiConfigError
from gemini_client import RateLimitError, recommend_titles
from tmdb_client import ConfigError, get_person, search_person, suggest_people

app = FastAPI(title="Actor Streaming Finder API")

# Wide open for now (MVP, local frontend dev). Tighten this before any real
# deployment — see docs/spec.md step 4 (frontend).
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET"],
    allow_headers=["*"],
)


def _flatten_titles(works: dict) -> list[dict]:
    """by_provider + not_streaming -> one deduped list (by name). Shared by
    /chat and /discover — neither cares which platform a title is on, just
    what exists in the filmography."""
    seen = set()
    all_titles = []
    for titles in [*works["by_provider"].values(), works["not_streaming"]]:
        for t in titles:
            if t["name"] not in seen:
                seen.add(t["name"])
                all_titles.append(t)
    return all_titles


def _slim_person(person: dict) -> dict:
    """The raw TMDb person object includes a fully nested 'known_for' list
    (posters, overviews, vote counts...) which is overkill for a search
    dropdown. Trim it to what a frontend actually needs."""
    return {
        "id": person["id"],
        "name": person["name"],
        "popularity": person.get("popularity"),
        "profile_path": person.get("profile_path"),
        "known_for": [
            k.get("title") or k.get("name", "") for k in person.get("known_for", [])
        ],
    }


@app.get("/search/actor")
def search_actor(name: str):
    """Search for an actor by name. If there's no exact match, returns
    'did you mean' suggestions instead so the frontend can offer them."""
    try:
        results = search_person(name)
    except ConfigError as e:
        raise HTTPException(status_code=500, detail=str(e))

    if results:
        return {"query": name, "results": [_slim_person(p) for p in results[:5]]}

    suggestions = suggest_people(name)
    return {
        "query": name,
        "results": [],
        "suggestions": [_slim_person(p) for p in suggestions],
    }


@app.get("/actor/{person_id}/works")
def actor_works(person_id: int, region: str = "US"):
    """All of an actor's titles, grouped by which streaming platform
    (flatrate) carries them in the given region."""
    try:
        person = get_person(person_id)
    except ConfigError as e:
        raise HTTPException(status_code=500, detail=str(e))
    except Exception:
        raise HTTPException(status_code=404, detail=f"No person with id {person_id}")

    result = get_actor_works(person_id, region)
    return {
        "person": {
            "id": person["id"],
            "name": person["name"],
            "profile_path": person.get("profile_path"),
        },
        **result,
    }


@app.get("/actor/{person_id}/chat")
def actor_chat(person_id: int, query: str, region: str = "US"):
    """Natural-language recommendation from this actor's filmography, e.g.
    "I want something darkly comedic" -> 1-3 titles + a reason each. Reuses
    the same cached works lookup as /works, so this is cheap on a warm cache."""
    try:
        person = get_person(person_id)
    except ConfigError as e:
        raise HTTPException(status_code=500, detail=str(e))
    except Exception:
        raise HTTPException(status_code=404, detail=f"No person with id {person_id}")

    works = get_actor_works(person_id, region)
    all_titles = _flatten_titles(works)

    if not all_titles:
        raise HTTPException(status_code=404, detail="No titles found for this actor to recommend from")

    try:
        recommendations = recommend_titles(person["name"], all_titles, query)
    except GeminiConfigError as e:
        raise HTTPException(status_code=500, detail=str(e))
    except RateLimitError as e:
        raise HTTPException(status_code=429, detail=str(e))

    return {"person": {"id": person["id"], "name": person["name"]}, "query": query, "recommendations": recommendations}


@app.get("/actor/{person_id}/discover")
def actor_discover(person_id: int, query: str = "", region: str = "US"):
    """'Break out of the filter bubble' — recommends OTHER people's work
    (not this actor's own), bridged via shared keywords or the seed
    title's director. Query is optional; empty means "surprise me" (picks
    the actor's highest-rated title as the seed with no specific angle).
    Slower than /works or /chat — runs a 6-node LangGraph pipeline with its
    own fresh TMDb calls (keywords/credits/discover aren't cached the way
    /works's data is, since this is an occasional action, not hit on every
    page load)."""
    try:
        person = get_person(person_id)
    except ConfigError as e:
        raise HTTPException(status_code=500, detail=str(e))
    except Exception:
        raise HTTPException(status_code=404, detail=f"No person with id {person_id}")

    works = get_actor_works(person_id, region)
    all_titles = _flatten_titles(works)

    if not all_titles:
        raise HTTPException(status_code=404, detail="No titles found for this actor to build recommendations from")

    try:
        result = discover(person["name"], all_titles, region, query)
    except GeminiConfigError as e:
        raise HTTPException(status_code=500, detail=str(e))
    except RateLimitError as e:
        raise HTTPException(status_code=429, detail=str(e))

    return {
        "person": {"id": person["id"], "name": person["name"]},
        "query": query,
        "seed": {"name": result["seed"]["name"], "id": result["seed"]["id"], "media_type": result["seed"]["media_type"]},
        "recommendations": result["recommendations"],
    }


@app.get("/")
def root():
    return {"status": "ok", "docs": "/docs"}
