"""
Phase 3 — "break out of the filter bubble" discovery, as a LangGraph
pipeline (per docs/spec.md Phase 3 + the "Future ideas" sketch on the
Notion project page).

Given an actor and an optional free-text query, this picks one of the
actor's titles as a "seed" and recommends OTHER people's work — reached by
bridging through either shared keywords or the seed's director — rather
than more of this same actor's own filmography. That's the actual "break
out of the bubble" part: Phase 2's chat feature already covers "recommend
more from this actor's own catalogue."

Pipeline:
    intent_node          -> Gemini parses the free-text query into a seed
                             hint + mood keywords (skipped if query is empty)
    select_seed_node     -> picks the actual seed title, fetches its keywords
    retrieve_keyword_node       -\\  run in parallel (LangGraph superstep):
    retrieve_collaborator_node  -/   keyword-overlap candidates via TMDb
                                      /discover, and the seed director's
                                      other work
    rank_node             -> real MMR: Jaccard keyword similarity for
                              relevance, diversity penalty against
                              already-picked results
    validate_node         -> confirms no candidate is already in the
                              actor's own filmography (data-integrity gate),
                              fetches real watch/provider availability

No persistent caching for the new TMDb calls this needs (keywords/credits/
discover) — unlike /works, discovery is an occasional on-demand action, not
something hit on every page load, so re-fetching per-request is an
acceptable simplicity tradeoff for v1.
"""

from operator import add
from typing import Annotated, TypedDict

from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, Field

import gemini_client
import tmdb_client

MMR_LAMBDA = 0.7  # weight on relevance vs. diversity; higher = favor relevance
CANDIDATE_POOL_LIMIT = 15  # cap how many candidates get a keyword fetch (bounds API calls)
FINAL_COUNT = 5


class DiscoveryState(TypedDict):
    actor_name: str
    actor_titles: list[dict]  # this actor's own filmography — id/media_type/name/vote_average at minimum
    region: str
    query: str

    seed_title_hint: str | None
    mood_keywords: list[str]

    seed_title: dict
    seed_keywords: list[dict]  # [{"id": ..., "name": ...}]

    # Annotated + add: these two nodes run in the same superstep (parallel
    # fan-out from select_seed_node), so their list updates need a reducer
    # to merge rather than overwrite each other. rank_node reads from these
    # but writes its own output to a *different* key ("ranked") — reusing
    # an accumulating key for a "final" value double-applies the reducer
    # (verified this the hard way with a throwaway smoke test before
    # relying on it in real code).
    keyword_candidates: Annotated[list[dict], add]
    collaborator_candidates: Annotated[list[dict], add]

    ranked: list[dict]
    final: list[dict]


class IntentResult(BaseModel):
    seed_title_hint: str | None = Field(
        description="If the user's request names or clearly implies one specific title from the "
        "filmography, that title's exact name copied from the list; otherwise null."
    )
    mood_keywords: list[str] = Field(
        description="2-4 short words/phrases capturing the vibe or theme of the request "
        "(e.g. ['heist', 'con artist', 'ensemble cast']). Empty list if the request is just "
        "'surprise me' with no specific angle."
    )


def _log(label: str, body: str = "") -> None:
    """Printed (not logging.*), same reasoning as gemini_client.py: shows up
    with zero config in whatever terminal runs uvicorn. A debug aid for
    seeing what a 6-node pipeline actually did at each step, not meant as
    production logging."""
    print(f"[discover] {label}" + (f"\n{body}" if body else ""))


def intent_node(state: DiscoveryState) -> dict:
    query = state["query"].strip()
    if not query:
        _log("intent: empty query, skipping the Gemini call (no info to extract)")
        return {"seed_title_hint": None, "mood_keywords": []}

    titles_list = "\n".join(f"- {t['name']}" for t in state["actor_titles"])
    prompt = (
        f"{state['actor_name']}'s filmography:\n{titles_list}\n\n"
        f'User request: "{query}"\n\n'
        "Does this request name/imply one specific title from the list above? "
        "And what 2-4 short keywords capture the mood/theme they're after?"
    )
    _log("intent: prompt sent to Gemini", prompt)

    client = gemini_client._get_client()
    interaction = client.interactions.create(
        model=gemini_client.GEMINI_MODEL,
        input=prompt,
        response_format={
            "type": "text",
            "mime_type": "application/json",
            "schema": IntentResult.model_json_schema(),
        },
    )
    _log("intent: raw Gemini response", interaction.output_text)

    parsed = IntentResult.model_validate_json(interaction.output_text)
    return {"seed_title_hint": parsed.seed_title_hint, "mood_keywords": parsed.mood_keywords}


def select_seed_node(state: DiscoveryState) -> dict:
    titles = state["actor_titles"]
    hint = state.get("seed_title_hint")
    mood_keywords = [m.lower() for m in state.get("mood_keywords", [])]

    seed = None
    if hint:
        seed = next((t for t in titles if t["name"].lower() == hint.lower()), None)

    if seed is None and mood_keywords:
        # No specific title named, but there IS a mood/theme — pick the
        # title that best matches it using data we already have cached
        # (overview + genres, no extra API calls), rather than falling
        # straight to "highest rated overall" and ignoring the query
        # entirely. Found this the hard way: without this, "a heist movie"
        # picked a SpongeBob documentary as the seed just because it had
        # the actor's single highest rating — completely deaf to the
        # actual request, which then cascaded into 5 irrelevant results.
        def mood_match_score(t):
            text = f"{t.get('overview', '')} {' '.join(t.get('genres', []))}".lower()
            return sum(1 for kw in mood_keywords if kw in text)

        # Tie-break deterministically (found this the hard way too: the
        # underlying SQL query has no ORDER BY, so actor_titles' order
        # — and thus which tied candidate max() picks — silently varied
        # between otherwise-identical calls). Prefer higher rating, then
        # name, so re-running the exact same query always seeds the same.
        def sort_key(t):
            return (mood_match_score(t), t.get("vote_average") or 0, t["name"])

        best_title = max(titles, key=sort_key)
        if mood_match_score(best_title) > 0:
            seed = best_title

    if seed is None:
        # Still nothing — either no mood keywords at all, or none of them
        # textually matched anything. Fall back to this actor's
        # highest-rated title as a reasonable default seed. Tie-break on
        # name for the same determinism reason as above.
        rated = [t for t in titles if t.get("vote_average")]
        seed = max(rated, key=lambda t: (t["vote_average"], t["name"])) if rated else titles[0]

    keywords = tmdb_client.get_keywords(seed["media_type"], seed["id"])
    _log(
        f"select_seed: picked {seed['name']!r} "
        f"(hint={hint!r}, mood_keywords={state.get('mood_keywords', [])}), "
        f"{len(keywords)} TMDb keywords fetched"
    )
    return {"seed_title": seed, "seed_keywords": keywords}


def retrieve_keyword_node(state: DiscoveryState) -> dict:
    seed = state["seed_title"]
    own_ids = {(t["id"], t["media_type"]) for t in state["actor_titles"]}

    candidates: dict[tuple, dict] = {}
    for kw in state["seed_keywords"][:3]:  # top 3 keywords is enough signal without excessive calls
        for item in tmdb_client.discover_by_keyword(seed["media_type"], kw["id"]):
            key = (item["id"], seed["media_type"])
            if key in own_ids or key == (seed["id"], seed["media_type"]):
                continue
            candidates.setdefault(
                key,
                {
                    "id": item["id"],
                    "media_type": seed["media_type"],
                    "name": item.get("title") or item.get("name", "Unknown"),
                    "poster_path": item.get("poster_path"),
                    "overview": item.get("overview"),
                    "vote_average": item.get("vote_average"),
                    "via": "keyword",
                },
            )

    result = list(candidates.values())[:CANDIDATE_POOL_LIMIT]
    kw_names = [k["name"] for k in state["seed_keywords"][:3]]
    _log(f"retrieve_keyword: {len(result)} candidates from top keywords {kw_names}")
    return {"keyword_candidates": result}


def retrieve_collaborator_node(state: DiscoveryState) -> dict:
    seed = state["seed_title"]
    own_ids = {(t["id"], t["media_type"]) for t in state["actor_titles"]}

    director = tmdb_client.get_director(seed["media_type"], seed["id"])
    if director is None:
        _log(f"retrieve_collaborator: no credited director found for {seed['name']!r}, skipping this channel")
        return {"collaborator_candidates": []}  # not every title has a single credited director — fine, just no bridge here

    candidates = []
    for item in tmdb_client.get_person_directing_credits(director["id"]):
        key = (item["id"], item["media_type"])
        if key in own_ids or key == (seed["id"], seed["media_type"]):
            continue
        candidates.append(
            {
                "id": item["id"],
                "media_type": item["media_type"],
                "name": item.get("title") or item.get("name", "Unknown"),
                "poster_path": item.get("poster_path"),
                "overview": item.get("overview"),
                "vote_average": item.get("vote_average"),
                "via": "collaborator",
                "collaborator_name": director["name"],
            }
        )
    result = candidates[:CANDIDATE_POOL_LIMIT]
    _log(f"retrieve_collaborator: director {director['name']!r} ({seed['name']!r}) -> {len(result)} candidates")
    return {"collaborator_candidates": result}


def _jaccard(a: set, b: set) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def rank_node(state: DiscoveryState) -> dict:
    seed_kw = {k["name"] for k in state["seed_keywords"]}

    merged: dict[tuple, dict] = {}
    for c in [*state["keyword_candidates"], *state["collaborator_candidates"]]:
        merged.setdefault((c["id"], c["media_type"]), c)
    pool = list(merged.values())[:CANDIDATE_POOL_LIMIT]

    # Fetch keywords for the whole pool so every candidate — whether it
    # came from the keyword channel or the collaborator channel — gets
    # scored on the same basis (real Jaccard similarity, not a guess).
    for c in pool:
        try:
            c["keywords"] = {k["name"] for k in tmdb_client.get_keywords(c["media_type"], c["id"])}
        except Exception:
            c["keywords"] = set()
        c["relevance"] = _jaccard(seed_kw, c["keywords"])
        if c.get("via") == "collaborator":
            c["relevance"] = min(1.0, c["relevance"] + 0.15)  # small bonus: "same director" is itself a real signal

    # Greedy MMR: repeatedly pick the candidate maximizing
    # relevance-to-seed minus similarity-to-what's-already-picked, so the
    # final list isn't just "5 things all similar to each other."
    selected: list[dict] = []
    remaining = pool[:]
    while remaining and len(selected) < FINAL_COUNT:
        def mmr_score(c):
            diversity_penalty = max((_jaccard(c["keywords"], s["keywords"]) for s in selected), default=0.0)
            return MMR_LAMBDA * c["relevance"] - (1 - MMR_LAMBDA) * diversity_penalty

        best = max(remaining, key=mmr_score)
        selected.append(best)
        remaining.remove(best)

    _log(
        f"rank: merged pool of {len(pool)} candidates "
        f"({len(state['keyword_candidates'])} keyword + {len(state['collaborator_candidates'])} collaborator) "
        f"-> MMR-selected {len(selected)}:\n"
        + "\n".join(f"  - {c['name']!r} (via={c['via']}, relevance={c['relevance']:.2f})" for c in selected)
    )
    return {"ranked": selected}


def validate_node(state: DiscoveryState) -> dict:
    own_ids = {(t["id"], t["media_type"]) for t in state["actor_titles"]}
    seed = state["seed_title"]
    genre_map = tmdb_client.get_genre_map()

    final = []
    for c in state["ranked"]:
        # Data-integrity gate — the actual point of a validator node.
        # Should already be guaranteed by the retrieval nodes' own
        # filtering, but re-checking here is the whole reason this is its
        # own pipeline stage rather than trusting upstream nodes blindly.
        if (c["id"], c["media_type"]) in own_ids:
            continue

        if c.get("via") == "collaborator":
            reason = f"Directed by {c['collaborator_name']}, who also directed {seed['name']}"
        else:
            shared = sorted(c["keywords"] & {k["name"] for k in state["seed_keywords"]})
            reason = f"Shares themes with {seed['name']}" + (f": {', '.join(shared[:3])}" if shared else "")

        providers = tmdb_client.get_flatrate_providers(c["media_type"], c["id"], state["region"])

        final.append(
            {
                "name": c["name"],
                "media_type": c["media_type"],
                "poster_path": c["poster_path"],
                "overview": c["overview"],
                "vote_average": c["vote_average"],
                "reason": reason,
                "via": c["via"],
                "providers": providers,
            }
        )

    dropped = len(state["ranked"]) - len(final)
    _log(
        f"validate: {len(final)} final recommendations"
        + (f" ({dropped} dropped by the own-filmography re-check)" if dropped else "")
    )
    return {"final": final}


def build_graph():
    builder = StateGraph(DiscoveryState)
    builder.add_node("intent", intent_node)
    builder.add_node("select_seed", select_seed_node)
    builder.add_node("retrieve_keyword", retrieve_keyword_node)
    builder.add_node("retrieve_collaborator", retrieve_collaborator_node)
    builder.add_node("rank", rank_node)
    builder.add_node("validate", validate_node)

    builder.add_edge(START, "intent")
    builder.add_edge("intent", "select_seed")
    builder.add_edge("select_seed", "retrieve_keyword")
    builder.add_edge("select_seed", "retrieve_collaborator")
    builder.add_edge("retrieve_keyword", "rank")
    builder.add_edge("retrieve_collaborator", "rank")
    builder.add_edge("rank", "validate")
    builder.add_edge("validate", END)

    return builder.compile()


_GRAPH = None


def discover(actor_name: str, actor_titles: list[dict], region: str, query: str) -> dict:
    """Entry point main.py calls. Returns {"seed": {...}, "recommendations": [...]}."""
    global _GRAPH
    if _GRAPH is None:
        _GRAPH = build_graph()

    result = _GRAPH.invoke(
        {
            "actor_name": actor_name,
            "actor_titles": actor_titles,
            "region": region,
            "query": query,
            "seed_title_hint": None,
            "mood_keywords": [],
            "seed_title": {},
            "seed_keywords": [],
            "keyword_candidates": [],
            "collaborator_candidates": [],
            "ranked": [],
            "final": [],
        }
    )
    return {"seed": result["seed_title"], "recommendations": result["final"]}
