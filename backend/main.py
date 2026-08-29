"""
Actor Streaming Finder — FastAPI app (Phase 1 + Phase 2)

Wraps the same TMDb lookup logic used by cli.py behind HTTP endpoints, per
the architecture in docs/spec.md:

    /search/actor        -> TMDb search/person
    /actor/{id}/works     -> TMDb combined_credits + watch/providers (grouped)
    /actor/{id}/chat      -> build prompt -> Gemini API -> return recommendations

Run locally:
    uvicorn main:app --reload
"""

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware

from cached_lookup import get_actor_works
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

    # Flatten by_provider + not_streaming into one deduped list (by name) —
    # the recommender doesn't care which platform a title is on, just what
    # exists in the filmography.
    seen = set()
    all_titles = []
    for titles in [*works["by_provider"].values(), works["not_streaming"]]:
        for t in titles:
            if t["name"] not in seen:
                seen.add(t["name"])
                all_titles.append(t)

    if not all_titles:
        raise HTTPException(status_code=404, detail="No titles found for this actor to recommend from")

    try:
        recommendations = recommend_titles(person["name"], all_titles, query)
    except GeminiConfigError as e:
        raise HTTPException(status_code=500, detail=str(e))
    except RateLimitError as e:
        raise HTTPException(status_code=429, detail=str(e))

    return {"person": {"id": person["id"], "name": person["name"]}, "query": query, "recommendations": recommendations}


@app.get("/")
def root():
    return {"status": "ok", "docs": "/docs"}
