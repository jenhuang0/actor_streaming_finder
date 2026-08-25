"""
Actor Streaming Finder — Phase 1, Step 1 (standalone script)

Input an actor's name -> print all their titles (movies + TV), grouped by
which streaming platform (flatrate/subscription) carries them.

No database yet. This is just to confirm the TMDb data is fetchable and the
response format makes sense, per the project spec's "Next Steps" section.

Usage:
    python find_actor_titles.py "Tom Hanks"
    python find_actor_titles.py "Tom Hanks" --region TW
    python find_actor_titles.py --id 31          # skip search, use a known TMDb person id
"""

import argparse
import difflib
import os
import sys
from collections import defaultdict

import requests
from dotenv import load_dotenv

load_dotenv()

TMDB_BASE_URL = "https://api.themoviedb.org/3"
TMDB_TOKEN = os.getenv("TMDB_READ_ACCESS_TOKEN")

if not TMDB_TOKEN:
    sys.exit(
        "Missing TMDB_READ_ACCESS_TOKEN. Copy .env.example to .env and fill in your token."
    )

SESSION = requests.Session()
SESSION.headers.update(
    {
        "Authorization": f"Bearer {TMDB_TOKEN}",
        "accept": "application/json",
    }
)


def tmdb_get(path: str, params: dict | None = None) -> dict:
    resp = SESSION.get(f"{TMDB_BASE_URL}{path}", params=params or {})
    resp.raise_for_status()
    return resp.json()


def suggest_people(query: str, limit: int = 3, cutoff: float = 0.4) -> list[dict]:
    """When an exact search finds nothing, TMDb has no spellcheck endpoint —
    so search each word of the query individually (a single misspelled word
    in "ton hanks" still lets "hanks" surface real candidates), then rank
    everything found by string similarity to the original query.

    This won't catch every typo (if every word is misspelled badly enough
    that even the per-word search misses, there's nothing to rank), but it
    catches the common "one wrong word" case for free."""
    candidates: dict[int, dict] = {}
    for word in query.split():
        if len(word) < 3:
            continue
        data = tmdb_get("/search/person", {"query": word})
        for person in data.get("results", []):
            candidates[person["id"]] = person

    scored = [
        (difflib.SequenceMatcher(None, query.lower(), person["name"].lower()).ratio(), person)
        for person in candidates.values()
    ]
    scored = [(score, person) for score, person in scored if score >= cutoff]
    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [person for _, person in scored[:limit]]


def search_person(name: str, max_attempts: int = 3) -> dict:
    """Search for a person by name; if there's more than one match, ask the
    user to disambiguate. If there's no match (e.g. a typo), offer "did you
    mean" suggestions, then give the user a chance to retype instead of
    failing outright."""
    for attempt in range(1, max_attempts + 1):
        data = tmdb_get("/search/person", {"query": name})
        results = data.get("results", [])

        if results:
            break

        print(f'No person found for "{name}".')

        suggestions = suggest_people(name)
        if suggestions:
            print("Did you mean:")
            for i, person in enumerate(suggestions, start=1):
                print(f"  [{i}] {person['name']} (id={person['id']})")
            choice = input(
                "Pick a number, or press Enter to try a different spelling: "
            ).strip()
            if choice.isdigit() and 1 <= int(choice) <= len(suggestions):
                return suggestions[int(choice) - 1]

        if attempt == max_attempts:
            sys.exit("Giving up — check the spelling and try again.")
        name = input("Try a different spelling (or press Enter to give up): ").strip()
        if not name:
            sys.exit("No name given.")

    if len(results) == 1:
        return results[0]

    print(f'Multiple matches for "{name}":\n')
    for i, person in enumerate(results[:5], start=1):
        known_for = ", ".join(
            k.get("title") or k.get("name", "") for k in person.get("known_for", [])
        )
        print(
            f"  [{i}] {person['name']} (id={person['id']}, "
            f"popularity={person['popularity']:.1f}) — known for: {known_for}"
        )

    choice = input("\nPick a number (default 1): ").strip()
    idx = int(choice) - 1 if choice else 0
    return results[idx]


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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name", nargs="?", help="Actor name to search for")
    parser.add_argument("--id", type=int, help="Skip search, use a known TMDb person id")
    parser.add_argument("--region", default="US", help="Region code, e.g. US, TW (default: US)")
    args = parser.parse_args()

    if not args.id and not args.name:
        parser.error("Provide an actor name or --id")

    if args.id:
        person = tmdb_get(f"/person/{args.id}")
    else:
        person = search_person(args.name)

    print(f"\n== {person['name']} (TMDb id {person['id']}) ==\n")

    titles = get_combined_credits(person["id"])
    print(f"Found {len(titles)} titles. Checking availability in region '{args.region}'...\n")

    by_provider = defaultdict(list)
    no_provider = []

    for title in titles:
        name = title.get("title") or title.get("name", "Unknown")
        providers = get_flatrate_providers(title["media_type"], title["id"], args.region)
        if providers:
            for p in providers:
                by_provider[p].append(name)
        else:
            no_provider.append(name)

    for provider, provider_titles in sorted(
        by_provider.items(), key=lambda kv: len(kv[1]), reverse=True
    ):
        print(f"{provider} ({len(provider_titles)}):")
        for t in sorted(provider_titles):
            print(f"  - {t}")
        print()

    if no_provider:
        print(f"Not currently streaming (flatrate) in {args.region} ({len(no_provider)}):")
        for t in sorted(no_provider):
            print(f"  - {t}")


if __name__ == "__main__":
    main()
