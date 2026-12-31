"""Check which catalog hosts this dyno can reach. Prints status only."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

lazy import httpx

URLS = [
    "https://api.jikan.moe/v4/anime?page=1&limit=1",
    "https://myanimelist.net/anime/21",
    "https://api.myanimelist.net/v2/anime?q=naruto&limit=1",
    "https://graphql.anilist.co",
]


async def main() -> None:
    async with httpx.AsyncClient(
        timeout=20.0,
        follow_redirects=True,
        headers={"User-Agent": "SEAL-bot/1.0"},
    ) as client:
        for url in URLS:
            try:
                response = await client.get(url)
                print(
                    f"{url} -> HTTP {response.status_code} bytes={len(response.content)}",
                    flush=True,
                )
            except Exception as exc:
                print(f"{url} -> {type(exc).__name__}: {str(exc)[:120]}", flush=True)


if __name__ == "__main__":
    from core.event_loop import run_with_uvloop

    run_with_uvloop(main())
