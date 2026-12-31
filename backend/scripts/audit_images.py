"""Audit every catalog image: reachability, dimensions, and duplicate content.

Run on a host that can reach the image CDNs (the Heroku one-off dyno can):
    cd backend && python scripts/audit_images.py

Results are upserted into the `image_audit` collection so they survive the
ephemeral dyno filesystem. Re-running is safe: each URL replaces its entry.
"""

import asyncio
import hashlib
import os
import struct
from collections import Counter, defaultdict

import httpx
from pymongo import AsyncMongoClient, ReplaceOne

MAX_BYTES = 15 * 1024 * 1024
CONCURRENCY = 8

SOF_MARKERS = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}


def image_size(data: bytes) -> tuple[int, int] | None:
    """Return (width, height) from the image header without decoding pixels."""
    if data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24:
        return struct.unpack(">II", data[16:24])
    if data[:6] in (b"GIF87a", b"GIF89a") and len(data) >= 10:
        return struct.unpack("<HH", data[6:10])
    if data[:2] == b"\xff\xd8":
        index = 2
        while index + 9 < len(data):
            if data[index] != 0xFF:
                index += 1
                continue
            marker = data[index + 1]
            if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
                index += 2
                continue
            length = int.from_bytes(data[index + 2 : index + 4], "big")
            if marker in SOF_MARKERS:
                height = int.from_bytes(data[index + 5 : index + 7], "big")
                width = int.from_bytes(data[index + 7 : index + 9], "big")
                return width, height
            index += 2 + length
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP" and len(data) >= 30:
        chunk = data[12:16]
        if chunk == b"VP8X":
            width = 1 + int.from_bytes(data[24:27], "little")
            height = 1 + int.from_bytes(data[27:30], "little")
            return width, height
        if chunk == b"VP8 ":
            width = int.from_bytes(data[26:28], "little") & 0x3FFF
            height = int.from_bytes(data[28:30], "little") & 0x3FFF
            return width, height
        if chunk == b"VP8L":
            bits = int.from_bytes(data[21:25], "little")
            return 1 + (bits & 0x3FFF), 1 + ((bits >> 14) & 0x3FFF)
    return None


async def fetch_curl(url: str) -> dict:
    """Fallback for hosts that throttle or reject httpx connections."""
    process = await asyncio.create_subprocess_exec(
        "curl",
        "-sL",
        "--max-time",
        "45",
        "--max-filesize",
        str(MAX_BYTES),
        url,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    payload, _ = await process.communicate()
    if process.returncode != 0 or not payload:
        return {"error": f"curl:{process.returncode}"}
    result = {"status": 200, "ctype": "curl", "bytes": len(payload)}
    result["sha"] = hashlib.sha256(payload).hexdigest()
    size = image_size(payload)
    if size:
        result["w"], result["h"] = size
    else:
        result["error"] = "unknown_format"
    return result


async def fetch(client: httpx.AsyncClient, sem: asyncio.Semaphore, url: str) -> dict:
    async with sem:
        for attempt in (1, 2, 3):
            try:
                async with client.stream("GET", url, follow_redirects=True) as response:
                    status = response.status_code
                    ctype = response.headers.get("content-type", "")
                    if status in (429, 500, 502, 503, 504) and attempt < 3:
                        await asyncio.sleep(2 * attempt)
                        continue
                    data = bytearray()
                    async for chunk in response.aiter_bytes():
                        data.extend(chunk)
                        if len(data) >= MAX_BYTES:
                            break
                payload = bytes(data)
                result = {"status": status, "ctype": ctype, "bytes": len(payload)}
                if status == 200 and payload:
                    result["sha"] = hashlib.sha256(payload).hexdigest()
                    size = image_size(payload)
                    if size:
                        result["w"], result["h"] = size
                    else:
                        result["error"] = "unknown_format"
                return result
            except Exception as error:
                if attempt < 3:
                    await asyncio.sleep(2 * attempt)
                    continue
                fallback = await fetch_curl(url)
                if "error" not in fallback:
                    return fallback
                return {"error": f"{type(error).__name__}: {error}"}
    return {"error": "unreachable"}


async def main() -> None:
    mongo = AsyncMongoClient(os.environ["MONGO_URL"])
    characters = mongo["sealyourwaifu"]["anime_characterss"]
    audit = mongo["sealyourwaifu"]["image_audit"]

    by_url: dict[str, list[dict]] = defaultdict(list)
    async for doc in characters.find({}, {"id": 1, "name": 1, "anime": 1, "img_url": 1}):
        url = str(doc.get("img_url") or "").strip()
        by_url[url].append(
            {
                "id": str(doc.get("id", "")),
                "name": doc.get("name", ""),
                "anime": doc.get("anime", ""),
            }
        )

    urls = [url for url in by_url if url]
    print(f"documents={sum(len(v) for v in by_url.values())} unique_urls={len(urls)}", flush=True)

    sem = asyncio.Semaphore(CONCURRENCY)
    limits = httpx.Limits(max_connections=CONCURRENCY, max_keepalive_connections=CONCURRENCY)
    headers = {"User-Agent": "Mozilla/5.0 SealCatalogAudit/1.0"}
    results: dict[str, dict] = {}
    pending = []
    async with httpx.AsyncClient(
        limits=limits, timeout=httpx.Timeout(30.0, connect=10.0), headers=headers
    ) as client:

        async def fetch_url(url: str) -> tuple[str, dict]:
            return url, await fetch(client, sem, url)

        tasks = [asyncio.create_task(fetch_url(url)) for url in urls]
        for index, task in enumerate(asyncio.as_completed(tasks), 1):
            url, result = await task
            results[url] = result
            pending.append(
                ReplaceOne(
                    {"_id": url},
                    {"_id": url, **result, "ids": by_url[url]},
                    upsert=True,
                )
            )
            if len(pending) >= 100:
                await audit.bulk_write(pending, ordered=False)
                pending = []
            if index % 250 == 0:
                print(f"checked {index}/{len(urls)}", flush=True)
    if pending:
        await audit.bulk_write(pending, ordered=False)

    errors = Counter()
    low = Counter()
    hashes: dict[str, list[str]] = defaultdict(list)
    for url, result in results.items():
        if result.get("error") or result.get("status") != 200 or "w" not in result:
            key = (
                result.get("error")
                or f"http:{result.get('status')}:{result.get('ctype', '').split(';')[0]}"
            )
            errors[key] += len(by_url[url])
            continue
        width, height = result["w"], result["h"]
        if min(width, height) < 300:
            low["under_300"] += len(by_url[url])
        elif min(width, height) < 500:
            low["under_500"] += len(by_url[url])
        hashes[result["sha"]].append(url)

    repeated = {sha: group for sha, group in hashes.items() if len(group) > 1}
    print("SUMMARY", flush=True)
    print(
        "ok_docs",
        sum(len(by_url[u]) for u in results if "w" in results[u] and not results[u].get("error")),
        flush=True,
    )
    print("error_docs", sum(errors.values()), "errors", errors.most_common(10), flush=True)
    print("low_res", dict(low), flush=True)
    print(
        "repeated_image_groups",
        len(repeated),
        "docs_involved",
        sum(len(by_url[u]) for group in repeated.values() for u in group),
        flush=True,
    )
    await mongo.close()


if __name__ == "__main__":
    asyncio.run(main())
