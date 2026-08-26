"""
Actor Streaming Finder — CLI

Input an actor's name -> print all their titles (movies + TV), grouped by
which streaming platform (flatrate/subscription) carries them.

Usage:
    python cli.py "Tom Hanks"
    python cli.py "Tom Hanks" --region TW
    python cli.py --id 31          # skip search, use a known TMDb person id
"""

import argparse
import sys

from tmdb_client import (
    ConfigError,
    get_person,
    group_titles_by_provider,
    search_person,
    suggest_people,
)


def choose_person(name: str, max_attempts: int = 3) -> dict:
    """Search for a person by name; if there's more than one match, ask the
    user to disambiguate. If there's no match (e.g. a typo), offer "did you
    mean" suggestions, then give the user a chance to retype instead of
    failing outright."""
    for attempt in range(1, max_attempts + 1):
        results = search_person(name)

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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name", nargs="?", help="Actor name to search for")
    parser.add_argument("--id", type=int, help="Skip search, use a known TMDb person id")
    parser.add_argument("--region", default="US", help="Region code, e.g. US, TW (default: US)")
    args = parser.parse_args()

    if not args.id and not args.name:
        parser.error("Provide an actor name or --id")

    try:
        person = get_person(args.id) if args.id else choose_person(args.name)
    except ConfigError as e:
        sys.exit(str(e))

    print(f"\n== {person['name']} (TMDb id {person['id']}) ==\n")

    result = group_titles_by_provider(person["id"], args.region)
    print(
        f"Found {result['total_titles']} titles. "
        f"Checking availability in region '{result['region']}'...\n"
    )

    for provider, titles in sorted(
        result["by_provider"].items(), key=lambda kv: len(kv[1]), reverse=True
    ):
        print(f"{provider} ({len(titles)}):")
        for t in titles:
            print(f"  - {t}")
        print()

    if result["not_streaming"]:
        print(
            f"Not currently streaming (flatrate) in {result['region']} "
            f"({len(result['not_streaming'])}):"
        )
        for t in result["not_streaming"]:
            print(f"  - {t}")


if __name__ == "__main__":
    main()
