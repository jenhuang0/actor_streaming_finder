"""
Gemini API client for Phase 2's chat recommendation feature.

Uses gemini-3.7-flash (free tier — no billing needed) instead of Claude,
purely for cost: this app's prompt (an actor's full filmography as context)
runs $0.01-0.06/query on Claude at this size, vs. free on Gemini for the
same task. See the "Gemini API" row in the Notion tracker for the decision.

Kept separate from tmdb_client.py — different service, different auth, no
reason to share a module.
"""

import os
from typing import List

from dotenv import find_dotenv, load_dotenv
from google import genai
from pydantic import BaseModel, Field

load_dotenv(find_dotenv())

GEMINI_MODEL = "gemini-3.7-flash"


class ConfigError(Exception):
    """Raised when required config (e.g. the API key) is missing."""


class Recommendation(BaseModel):
    title: str = Field(description="Exact title name, copied verbatim from the provided filmography list")
    reason: str = Field(description="One short sentence (under 25 words) explaining why this fits the request")


class RecommendationList(BaseModel):
    recommendations: List[Recommendation]


_client: genai.Client | None = None


def _get_client() -> genai.Client:
    global _client
    if _client is None:
        if not os.getenv("GEMINI_API_KEY"):
            raise ConfigError(
                "Missing GEMINI_API_KEY. Copy .env.example to .env and fill in your key "
                "(get one free at https://aistudio.google.com/apikey)."
            )
        _client = genai.Client()
    return _client


def _filmography_block(titles: List[dict]) -> str:
    """Compact text representation of an actor's titles for the prompt —
    name, genres, and a truncated overview (full overviews would blow up
    the prompt size for actors with 100+ credits for no benefit here)."""
    lines = []
    for t in titles:
        genres = ", ".join(t.get("genres") or [])
        overview = (t.get("overview") or "")[:200]
        lines.append(f"- {t['name']} [{genres}]: {overview}")
    return "\n".join(lines)


def recommend_titles(actor_name: str, titles: List[dict], user_query: str) -> List[dict]:
    """Ask Gemini to pick 1-3 titles from this actor's filmography matching
    the user's natural-language request. Returns a list of
    {"title": ..., "reason": ...} dicts. Raises ConfigError if no API key,
    lets any other Gemini API error propagate to the caller."""
    client = _get_client()

    prompt = (
        f"Here is {actor_name}'s filmography:\n\n"
        f"{_filmography_block(titles)}\n\n"
        f"User request: {user_query}\n\n"
        "Pick 1 to 3 titles from the list above that best match the request. "
        "Only recommend titles that appear in the list, using their exact name."
    )

    interaction = client.interactions.create(
        model=GEMINI_MODEL,
        input=prompt,
        response_format={
            "type": "text",
            "mime_type": "application/json",
            "schema": RecommendationList.model_json_schema(),
        },
    )

    parsed = RecommendationList.model_validate_json(interaction.output_text)
    return [r.model_dump() for r in parsed.recommendations]
