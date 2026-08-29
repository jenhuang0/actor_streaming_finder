"""
Gemini API client for Phase 2's chat recommendation feature.

Uses Gemini (free tier — no billing needed) instead of Claude, purely for
cost: this app's prompt (an actor's full filmography as context) runs
$0.01-0.06/query on Claude at this size, vs. free on Gemini for the same
task. See the "Gemini API" row in the Notion tracker for the decision.

Kept separate from tmdb_client.py — different service, different auth, no
reason to share a module.
"""

import os
from typing import List

from dotenv import find_dotenv, load_dotenv
from google import genai
from pydantic import BaseModel, Field

load_dotenv(find_dotenv())

# gemini-3.7-flash turned out to have a 20-requests/day free-tier quota
# (found the hard way: burned through it during Phase 2 development). The
# "flash-lite" tier is explicitly positioned by Google for high-throughput/
# cost-efficient use — verified the same structured-output recommendation
# flow still works correctly on it before switching (see the Notion work
# log for both live tests). No 3.7 "flash-lite" variant exists yet
# (checked the model list docs), so this is the current generation's lite
# option, not a downgrade to an old generation.
GEMINI_MODEL = "gemini-3.5-flash-lite"


class ConfigError(Exception):
    """Raised when required config (e.g. the API key) is missing."""


class RateLimitError(Exception):
    """Raised when the free tier's request quota is exhausted.

    The SDK's actual exception for this (client.interactions.create's error
    path) lives under google.genai._gaos.lib.compat_errors — a private,
    underscore-prefixed module with no public alias as of this SDK version.
    Importing a private module directly is fragile (no compatibility
    guarantee across SDK releases), so instead we catch broadly and duck-type
    on the documented `status_code` attribute rather than the class itself."""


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

    # Printed (not logging.*) so it shows up in the uvicorn terminal by
    # default with zero config — this is a dev/debug aid to answer "what did
    # we actually send Gemini, and what did it say back", not a production
    # log. Fine for a personal side project; would want a proper logger
    # (with levels, and NOT dumping the full prompt) before any real deploy.
    print(f"\n{'=' * 60}\n[Gemini] Prompt sent for {actor_name!r} / query={user_query!r}:\n{'-' * 60}\n{prompt}\n{'=' * 60}")

    try:
        interaction = client.interactions.create(
            model=GEMINI_MODEL,
            input=prompt,
            response_format={
                "type": "text",
                "mime_type": "application/json",
                "schema": RecommendationList.model_json_schema(),
            },
        )
    except Exception as e:
        status_code = getattr(e, "status_code", None) or getattr(e, "code", None)
        print(f"[Gemini] Request failed (status_code={status_code}): {e}\n{'=' * 60}\n")
        if status_code == 429:
            raise RateLimitError(
                f"Gemini free-tier quota exceeded for {GEMINI_MODEL}. "
                "Wait for it to reset, or check https://ai.dev/rate-limit for your current usage."
            ) from e
        raise

    print(f"[Gemini] Raw response:\n{'-' * 60}\n{interaction.output_text}\n{'=' * 60}\n")

    parsed = RecommendationList.model_validate_json(interaction.output_text)
    return [r.model_dump() for r in parsed.recommendations]
