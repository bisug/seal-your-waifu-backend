import random

from cachetools import TTLCache

from backend.core.cache import invalidate_user_cache
from backend.core.logging import get_logger
from backend.core.utils import get_now_utc
from backend.database import pokemon_catalog_collection, user_collection

LOGGER = get_logger(__name__)

XP_PER_LEVEL = 100
MAX_POKEMON_LEVEL = 100


EVOLVE_LEVELS = (16, 32)


def normalize_pokemon(entry: dict, catalog: dict | None = None) -> dict:

    cat = catalog or {}
    level = int(entry.get("level", 1))
    return {
        "dex": int(entry.get("dex", cat.get("dex", 0))),
        "name": cat.get("name", f"Pokemon #{entry.get('dex', '?')}"),
        "types": cat.get("types", []),
        "img": cat.get("img", ""),
        "shiny_img": cat.get("shiny_img"),
        "cry": cat.get("cry"),
        "base_stats": cat.get("base_stats", {}),
        "base_total": cat.get("base_total", 0),
        "height_dm": cat.get("height_dm"),
        "weight_hg": cat.get("weight_hg"),
        "abilities": cat.get("abilities", []),
        "moves": cat.get("moves", []),
        "desc": cat.get("desc"),
        "flavor_text": cat.get("flavor_text"),
        "growth_rate": cat.get("growth_rate"),
        "gender_rate": cat.get("gender_rate"),
        "capture_rate": cat.get("capture_rate"),
        "base_happiness": cat.get("base_happiness"),
        "egg_groups": cat.get("egg_groups", []),
        "evolves_from": cat.get("evolves_from"),
        "evolution_chain": cat.get("evolution_chain", []),
        "is_legendary": cat.get("is_legendary", False),
        "is_mythical": cat.get("is_mythical", False),
        "generation": cat.get("generation"),
        "level": level,
        "xp": int(entry.get("xp", 0)),
        "xp_needed": level * XP_PER_LEVEL,
        "is_active": False,
    }


_CATALOG_CACHE: TTLCache[int, dict] = TTLCache(maxsize=1024, ttl=600)


async def get_catalog_pokemon(dex: int) -> dict | None:
    try:
        dex_int = int(dex)
    except (TypeError, ValueError):
        return None
    if dex_int in _CATALOG_CACHE:
        # Return a shallow copy: callers (notably the WebApp /pokemon/{dex}
        # route) mutate the returned dict (pop _id, inject evolution_line /
        # owned / level / is_active). Without a copy, those mutations leak
        # into the cached doc and poison every later consumer in this process
        # — including bots and spawns sharing the same module-level cache.
        return dict(_CATALOG_CACHE[dex_int])
    doc = await pokemon_catalog_collection.find_one({"dex": dex_int})
    if doc:
        _CATALOG_CACHE[dex_int] = doc
        return dict(doc)
    return None


async def list_catalog_pokemon(enabled_only: bool = True, limit: int = 0) -> list[dict]:
    # {enabled: {$ne: False}} matches true OR missing (excludes only explicit false),
    # so catalog docs that lack the field (data drift) still resolve instead of a
    # hard {enabled: True} gate silently returning an empty catalog everywhere.
    query = {"enabled": {"$ne": False}} if enabled_only else {}
    cursor = pokemon_catalog_collection.find(query, {"_id": 0}).sort("sort_order", 1)
    if limit:
        cursor = cursor.limit(limit)
    return await cursor.to_list(length=None)


async def ensure_user_pokemon_state(user_id: int, user: dict | None = None) -> dict:

    if user is None:
        user = (
            await user_collection.find_one(
                {"id": int(user_id)},
                {"pokemon": 1, "current_pokemon": 1, "id": 1, "first_name": 1, "username": 1},
            )
            or {}
        )
    if "pokemon" in user and "current_pokemon" in user:
        return user

    patch = {}
    if "pokemon" not in user:
        patch["pokemon"] = []
    if "current_pokemon" not in user:
        patch["current_pokemon"] = None
    if patch:
        await user_collection.update_one({"id": int(user_id)}, {"$set": patch})
    user.setdefault("pokemon", [])
    user.setdefault("current_pokemon", None)
    return user


def find_pokemon(owned: list[dict], ref) -> dict | None:

    try:
        dex = int(ref)
    except (TypeError, ValueError):
        return None
    return next((p for p in owned if int(p.get("dex", -1)) == dex), None)


async def get_active_pokemon(user_id: int, user: dict | None = None) -> dict | None:

    user = await ensure_user_pokemon_state(user_id, user)
    current = user.get("current_pokemon")
    if current is None:
        return None
    entry = find_pokemon(user.get("pokemon", []), current)
    if not entry:
        return None
    catalog = await get_catalog_pokemon(entry["dex"])
    return normalize_pokemon(entry, catalog)


async def set_active_pokemon(user_id: int, dex: int) -> bool:
    user = await ensure_user_pokemon_state(user_id)
    if not find_pokemon(user.get("pokemon", []), dex):
        return False
    await user_collection.update_one(
        {"id": int(user_id)},
        {"$set": {"current_pokemon": int(dex)}},
    )
    await invalidate_user_cache(int(user_id))
    return True


async def grant_pokemon(user_id: int, dex: int, level: int = 1) -> bool:

    dex = int(dex)
    catalog = await get_catalog_pokemon(dex)
    if not catalog:
        return False
    res = await user_collection.update_one(
        {"id": int(user_id), "pokemon.dex": {"$ne": dex}},
        {
            "$push": {
                "pokemon": {"dex": dex, "level": int(level), "xp": 0, "obtained_at": get_now_utc()}
            }
        },
    )
    if res.modified_count > 0:
        await user_collection.update_one(
            {"id": int(user_id), "current_pokemon": None},
            {"$set": {"current_pokemon": dex}},
        )
        await invalidate_user_cache(int(user_id))
        return True
    return False


async def add_pokemon_xp(
    user_id: int, xp: int, source: str = "activity", dex: int | None = None
) -> tuple[int | None, dict | None]:

    user_id = int(user_id)
    xp = int(xp)
    target_dex = dex
    if target_dex is None:
        user = await ensure_user_pokemon_state(user_id)
        target_dex = user.get("current_pokemon")
    if target_dex is None:
        return None, None
    try:
        target_dex = int(target_dex)
    except (TypeError, ValueError):
        return None, None

    for _ in range(3):
        user = await ensure_user_pokemon_state(user_id)
        entry = find_pokemon(user.get("pokemon", []), target_dex)
        if not entry:
            return None, None

        previous_level = int(entry.get("level", 1))
        previous_xp = int(entry.get("xp", 0))
        if previous_level >= MAX_POKEMON_LEVEL:
            return MAX_POKEMON_LEVEL, None

        level = previous_level
        xp_now = previous_xp + xp
        while xp_now >= level * XP_PER_LEVEL and level < MAX_POKEMON_LEVEL:
            xp_now -= level * XP_PER_LEVEL
            level += 1
        if level >= MAX_POKEMON_LEVEL:
            xp_now = 0

        result = await user_collection.update_one(
            {
                "id": user_id,
                "pokemon": {
                    "$elemMatch": {"dex": target_dex, "level": previous_level, "xp": previous_xp}
                },
            },
            {"$set": {"pokemon.$.level": level, "pokemon.$.xp": xp_now}},
        )
        if result.modified_count == 0:
            continue

        await invalidate_user_cache(user_id)
        LOGGER.debug(
            "pokemon xp: user=%s dex=%s +%s -> lvl %s (%s)", user_id, target_dex, xp, level, source
        )
        evolution = await evolve_pokemon(user_id, target_dex)
        return level, evolution

    LOGGER.warning("pokemon xp update conflict: user=%s dex=%s", user_id, target_dex)
    return None, None


def _evolve_threshold(chain: list[int], dex: int) -> int:

    idx = chain.index(dex) if dex in chain else 0
    return EVOLVE_LEVELS[min(idx, len(EVOLVE_LEVELS) - 1)]


def next_evolve_level(catalog: dict) -> int:
    chain = [int(d) for d in (catalog.get("evolution_chain") or [])]
    return _evolve_threshold(chain, int(catalog.get("dex", 0) or 0))


async def evolve_pokemon(user_id: int, dex: int) -> dict | None:

    dex = int(dex)
    catalog = await get_catalog_pokemon(dex)
    if not catalog:
        return None
    successors = await pokemon_catalog_collection.find(
        {"evolves_from": dex, "enabled": {"$ne": False}}, {"_id": 0, "dex": 1, "name": 1}
    ).to_list(length=None)
    if not successors:
        return None
    user = await user_collection.find_one(
        {"id": int(user_id), "pokemon.dex": dex}, {"pokemon": 1, "current_pokemon": 1}
    )
    if not user:
        return None
    entry = find_pokemon(user.get("pokemon", []), dex)
    if not entry or int(entry.get("level", 1)) < _evolve_threshold(
        catalog.get("evolution_chain") or [], dex
    ):
        return None
    owned_dexes = {int(p.get("dex", -1)) for p in user.get("pokemon", [])}
    candidates = [s for s in successors if s["dex"] not in owned_dexes]
    if not candidates:
        return None
    target = random.choice(candidates)
    result = await user_collection.update_one(
        {
            "id": int(user_id),
            "pokemon.dex": dex,
            "pokemon": {"$not": {"$elemMatch": {"dex": target["dex"]}}},
        },
        [
            {
                "$set": {
                    "pokemon": {
                        "$map": {
                            "input": "$pokemon",
                            "as": "entry",
                            "in": {
                                "$cond": [
                                    {"$eq": ["$$entry.dex", dex]},
                                    {"$mergeObjects": ["$$entry", {"dex": target["dex"]}]},
                                    "$$entry",
                                ]
                            },
                        }
                    },
                    "current_pokemon": {
                        "$cond": [
                            {"$eq": ["$current_pokemon", dex]},
                            target["dex"],
                            "$current_pokemon",
                        ]
                    },
                }
            }
        ],
    )
    if result.modified_count == 0:
        return None
    await invalidate_user_cache(int(user_id))
    LOGGER.info("pokemon evolve: user=%s %s -> %s", user_id, dex, target["dex"])
    return {
        "from": dex,
        "to": target["dex"],
        "from_name": catalog["name"],
        "to_name": target["name"],
    }


def battle_stats(pokemon: dict) -> dict:

    level = int(pokemon.get("level", 1))
    base = pokemon.get("base_stats") or {}
    hp = int(base.get("hp", 50)) + level * 5
    atk = int((int(base.get("atk", 50)) + int(base.get("spatk", 50))) / 2) + level * 2
    defense = int((int(base.get("def", 50)) + int(base.get("spdef", 50))) / 2) + level * 2
    spd = int(base.get("spd", 50)) + level * 1
    return {
        "name": pokemon["name"],
        "types": pokemon.get("types", []),
        "img": pokemon.get("img"),
        "hp": hp,
        "atk": atk,
        "defense": defense,
        "spd": spd,
        "luck": 0.05,
        "level": level,
        "max_hp": hp,
    }
