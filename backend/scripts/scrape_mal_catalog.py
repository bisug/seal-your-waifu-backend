"""Scrape MyAnimeList anime character lists into mal_catalog, then import them.

MyAnimeList's public sitemap enumerates every anime page. Each anime page
carries its character table, so this scrapes one page per anime. Recent seasons
are added on top because the sitemap lags behind new releases.

Progress lives in mal_catalog, so a dyno restart resumes where it stopped.

Run on the server:

    python backend/scripts/scrape_mal_catalog.py
"""

import asyncio
import html
import re
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pymongo import UpdateOne
lazy import httpx

MAL_BASE_URL = "https://myanimelist.net"
SITEMAP_INDEX_URL = f"{MAL_BASE_URL}/sitemap/index.xml"
REQUEST_INTERVAL_SECONDS = 1.0
MAX_RETRIES = 5
BATCH_SIZE = 500
SEASONAL_START_YEAR = 2022

CHARACTER_LINK_RE = re.compile(
    r'<a href="https://myanimelist\.net/character/(\d+)/[^"]*"[^>]*>\s*<img([^>]*)>',
    re.IGNORECASE,
)
IMG_ALT_RE = re.compile(r'alt="([^"]*)"', re.IGNORECASE)
IMG_SRC_RE = re.compile(r'(?:data-src|src)="([^"]+)"', re.IGNORECASE)
TITLE_RE = re.compile(
    r'<h1 class="title-name h1_bold_none"><strong>([^<]+)</strong></h1>', re.IGNORECASE
)
THUMBNAIL_RE = re.compile(r"/r/\d+x\d+/images/")


class MalError(RuntimeError):
    pass


class MalNotFound(MalError):
    pass


_last_request_at = 0.0
_throttle_lock = asyncio.Lock()


async def _throttle() -> None:
    global _last_request_at
    async with _throttle_lock:
        wait = REQUEST_INTERVAL_SECONDS - (time.monotonic() - _last_request_at)
        if wait > 0:
            await asyncio.sleep(wait)
        _last_request_at = time.monotonic()


async def _get_text(client, url: str) -> str:
    for attempt in range(MAX_RETRIES):
        await _throttle()
        try:
            response = await client.get(url)
        except httpx.HTTPError as exc:
            if attempt == MAX_RETRIES - 1:
                raise MalError(f"{url}: {exc}") from exc
            await asyncio.sleep(min(30, 2**attempt))
            continue

        if response.status_code == 404:
            raise MalNotFound(url)
        if response.status_code == 429 or response.status_code >= 500:
            retry_after = response.headers.get("Retry-After")
            try:
                delay = float(retry_after) if retry_after else min(60, 2**attempt)
            except ValueError:
                delay = min(60, 2**attempt)
            print(f"{url}: HTTP {response.status_code}, retry in {delay:.0f}s", flush=True)
            await asyncio.sleep(delay)
            continue
        if response.status_code != 200:
            raise MalError(f"{url}: HTTP {response.status_code}")
        return response.text
    raise MalError(f"{url}: retries exhausted")


def _full_image_url(url: str) -> str:
    return THUMBNAIL_RE.sub("/images/", url.split("?", 1)[0])


def parse_anime_page(text: str) -> tuple[str, list[dict]]:
    title_match = TITLE_RE.search(text)
    title = html.unescape(title_match.group(1)).strip() if title_match else ""

    marker_match = re.search(r"Characters (?:&amp;|&) Voice Actors", text)
    if not marker_match:
        return title, []
    marker = marker_match.start()
    next_heading = text.find("<h2", marker + 10)
    section = text[marker : next_heading if next_heading > marker else len(text)]

    characters = []
    seen = set()
    for match in CHARACTER_LINK_RE.finditer(section):
        mal_id = match.group(1)
        if mal_id in seen:
            continue
        attrs = match.group(2)
        alt = IMG_ALT_RE.search(attrs)
        src = IMG_SRC_RE.search(attrs)
        if not alt or not src:
            continue
        image = _full_image_url(html.unescape(src.group(1)))
        name = html.unescape(alt.group(1)).strip()
        if not name or not image:
            continue
        seen.add(mal_id)
        characters.append({"mal_id": mal_id, "name": name, "image": image})
    return title, characters


async def _store_anime_ids(catalog, anime_ids: set[int], *, source: str) -> int:
    if not anime_ids:
        return 0
    operations = [
        UpdateOne(
            {"mal_anime_id": mal_id},
            {
                "$setOnInsert": {
                    "title": "",
                    "mal_title": "",
                    "characters": [],
                    "scrape_status": "pending",
                    "discovered_from": source,
                }
            },
            upsert=True,
        )
        for mal_id in sorted(anime_ids)
    ]
    stored = 0
    for start in range(0, len(operations), BATCH_SIZE):
        result = await catalog.bulk_write(operations[start : start + BATCH_SIZE], ordered=False)
        stored += int(result.upserted_count)
    return stored


async def discover_from_sitemap(client, catalog) -> None:
    index_xml = await _get_text(client, SITEMAP_INDEX_URL)
    sitemap_urls = [
        url
        for url in re.findall(r"<loc>([^<]+)</loc>", index_xml)
        if "/sitemap/anime-" in url
    ]
    if not sitemap_urls:
        raise MalError("No anime sitemap found.")
    for sitemap_url in sitemap_urls:
        xml = await _get_text(client, sitemap_url)
        anime_ids = {
            int(match.group(1))
            for match in re.finditer(r"<loc>https://myanimelist\.net/anime/(\d+)/", xml)
        }
        added = await _store_anime_ids(catalog, anime_ids, source="sitemap")
        print(f"{sitemap_url}: anime={len(anime_ids)} new={added}", flush=True)


async def discover_recent_seasons(client, catalog) -> None:
    current_year = datetime.now(UTC).year
    for year in range(SEASONAL_START_YEAR, current_year + 1):
        for season in ("winter", "spring", "summer", "fall"):
            url = f"{MAL_BASE_URL}/anime/season/{year}/{season}"
            try:
                text = await _get_text(client, url)
            except MalNotFound:
                continue
            anime_ids = {
                int(match.group(1))
                for match in re.finditer(r"/anime/(\d+)/", text)
            }
            added = await _store_anime_ids(catalog, anime_ids, source=f"season:{year}:{season}")
            if anime_ids:
                print(
                    f"season {year} {season}: anime={len(anime_ids)} new={added}",
                    flush=True,
                )


async def scrape_characters(client, catalog, *, max_anime: int | None = None) -> int:
    await catalog.update_many(
        {"characters.0": {"$exists": True}, "scrape_status": {"$exists": False}},
        {"$set": {"scrape_status": "done"}},
    )
    processed = 0
    query = {"scrape_status": {"$in": ["pending", "error"]}}
    print(f"Pending anime to scrape: {await catalog.count_documents(query)}", flush=True)
    async for anime in catalog.find(query).sort("mal_anime_id", 1):
        if max_anime is not None and processed >= max_anime:
            break
        mal_anime_id = anime.get("mal_anime_id")
        if mal_anime_id is None:
            continue
        attempts = int(anime.get("attempts") or 0) + 1
        url = f"{MAL_BASE_URL}/anime/{int(mal_anime_id)}"
        try:
            text = await _get_text(client, url)
        except MalNotFound:
            await catalog.update_one(
                {"_id": anime["_id"]},
                {"$set": {"scrape_status": "not_found", "attempts": attempts}},
            )
            continue
        except MalError as exc:
            status = "failed" if attempts >= MAX_RETRIES else "error"
            await catalog.update_one(
                {"_id": anime["_id"]},
                {"$set": {"scrape_status": status, "attempts": attempts, "error": str(exc)}},
            )
            print(f"anime {mal_anime_id}: {exc} ({status})", flush=True)
            continue

        title, characters = parse_anime_page(text)
        await catalog.update_one(
            {"_id": anime["_id"]},
            {
                "$set": {
                    "title": title or anime.get("title") or "",
                    "mal_title": title or anime.get("mal_title") or "",
                    "characters": characters,
                    "scrape_status": "done",
                    "attempts": attempts,
                    "scraped_at": datetime.now(UTC),
                },
                "$unset": {"error": ""},
            },
        )
        processed += 1
        if processed % 25 == 0:
            print(f"Scraped {processed} anime.", flush=True)
    print(f"Character scrape batch finished: {processed} anime.", flush=True)
    return processed


async def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--skip-import", action="store_true")
    parser.add_argument("--skip-discovery", action="store_true")
    parser.add_argument("--max-anime", type=int, default=None)
    parser.add_argument("--discover-only", action="store_true")
    args = parser.parse_args()

    from backend.database import seal_db

    await seal_db.ping()
    catalog = seal_db.db["mal_catalog"]
    print("SCRAPE START", flush=True)

    async with httpx.AsyncClient(
        timeout=30.0,
        follow_redirects=True,
        headers={"User-Agent": "Mozilla/5.0 (compatible; SEAL-bot/1.0)"},
    ) as client:
        if not args.skip_discovery:
            await discover_from_sitemap(client, catalog)
            await discover_recent_seasons(client, catalog)
        if not args.discover_only:
            await scrape_characters(client, catalog, max_anime=args.max_anime)
            if not args.skip_import and args.max_anime is None:
                from import_mal_catalog import import_mal_catalog

                report = await import_mal_catalog()
                for key, value in report.items():
                    print(f"{key}: {value}", flush=True)
    print("SCRAPE JOB OK", flush=True)


if __name__ == "__main__":
    from backend.core.event_loop import run_with_uvloop

    run_with_uvloop(main())
