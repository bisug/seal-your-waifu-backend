from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException

from backend.core.cache import invalidate_user_cache
from backend.core.utils import get_now_utc, get_user_id_query, normalize_user_id
from backend.database import pokemon_catalog_collection, user_collection
from backend.modules.progression.quests import (
    PASS_MISSIONS,
    QUEST_POOL,
    WEEKLY_POOL,
    add_xp,
    get_user_quests,
)
from backend.services.eggs import find_egg, get_incubating_count, get_incubation_wait_minutes
from backend.services.leaderboard import sync_user_to_cache
from backend.services.pass_config import (
    apply_pass_incubation_bonus,
    get_active_pass_type,
    get_pass_incubation_slots,
)
from backend.services.pokemon import (
    XP_PER_LEVEL,
    get_catalog_pokemon,
    next_evolve_level,
    set_active_pokemon,
)
from backend.services.waifu import normalize_character_doc
from backend.webapp.auth import CurrentUser, CurrentUserData
from backend.webapp.schemas import QuestsResponse

router = APIRouter()

_IST = ZoneInfo("Asia/Kolkata")


def _hatch_deadline(value) -> datetime | None:
    if not value:
        return None
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            raise HTTPException(status_code=400, detail="Egg still incubating") from None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(_IST)


@router.post("/pokemon/set_active")
async def pokemon_set_active(
    payload: dict,
    user: CurrentUserData,
):

    try:
        dex = int(payload.get("dex", 0))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="Invalid dex") from None
    user_id = normalize_user_id(user["id"])
    ok = await set_active_pokemon(user_id, dex)
    if not ok:
        raise HTTPException(status_code=400, detail="Pokémon not owned")
    await invalidate_user_cache(user_id)
    return {"ok": True, "dex": dex}


@router.get("/pokemon/{dex}")
async def pokemon_detail(dex: int, user: CurrentUserData):

    cat = await get_catalog_pokemon(dex)
    if not cat:
        raise HTTPException(status_code=404, detail="Pokémon not found")
    cat.pop("_id", None)

    chain = cat.get("evolution_chain") or []
    line_docs = (
        await pokemon_catalog_collection.find(
            {"dex": {"$in": chain}}, {"_id": 0, "dex": 1, "name": 1, "img": 1, "types": 1}
        ).to_list(length=None)
        if chain
        else []
    )
    line_map = {d["dex"]: d for d in line_docs}
    successor_docs = await pokemon_catalog_collection.find(
        {"evolves_from": int(dex), "enabled": {"$ne": False}},
        {"_id": 0, "dex": 1, "name": 1, "img": 1, "types": 1},
    ).to_list(length=None)
    user_id = normalize_user_id(user["id"])
    owned_dexes = set()
    user_mon_entry = None
    is_active = False
    if user_id:
        user_doc = await user_collection.find_one(
            get_user_id_query(user_id), {"pokemon": 1, "current_pokemon": 1}
        )
        if user_doc:
            user_mon_list = user_doc.get("pokemon") or []
            owned_dexes = {int(p.get("dex", -1)) for p in user_mon_list}
            user_mon_entry = next(
                (p for p in user_mon_list if int(p.get("dex", -1)) == int(dex)), None
            )
            try:
                is_active = (
                    user_doc.get("current_pokemon") is not None
                    and int(user_doc.get("current_pokemon")) == int(dex)
                )
            except (TypeError, ValueError):
                is_active = False
    cat["evolution_line"] = [
        {
            "dex": d,
            "name": line_map.get(d, {}).get("name", f"#{d}"),
            "img": line_map.get(d, {}).get("img", ""),
            "types": line_map.get(d, {}).get("types", []),
            "owned": d in owned_dexes,
            "is_current": d == int(dex),
        }
        for d in chain
    ]
    cat["next_evolutions"] = [
        {
            "dex": d["dex"],
            "name": d.get("name", f"#{d['dex']}"),
            "img": d.get("img", ""),
            "types": d.get("types", []),
            "owned": int(d["dex"]) in owned_dexes,
        }
        for d in successor_docs
    ]
    cat["evolve_level"] = next_evolve_level(cat) if successor_docs else None
    cat["owned"] = int(dex) in owned_dexes
    if user_mon_entry:
        cat["level"] = int(user_mon_entry.get("level", 1))
        cat["xp"] = int(user_mon_entry.get("xp", 0))
        cat["xp_needed"] = cat["level"] * XP_PER_LEVEL
        cat["is_active"] = is_active
    else:
        cat["is_active"] = False
    return cat


@router.get("/quests", response_model=QuestsResponse)
async def get_quests(user_id: CurrentUser):
    quests_data = await get_user_quests(user_id)

    user = await user_collection.find_one(get_user_id_query(user_id)) or {}
    pass_type = get_active_pass_type(user)
    response = {"daily": [], "weekly": [], "pass": [], "pass_type": pass_type}

    for qid, qdata in quests_data.items():
        if qid in QUEST_POOL:
            info = QUEST_POOL[qid].copy()
            info["id"] = qid
            info.update(qdata)
            response["daily"].append(info)
        elif qid in WEEKLY_POOL:
            info = WEEKLY_POOL[qid].copy()
            info["id"] = qid
            info.update(qdata)
            response["weekly"].append(info)
        elif qid in PASS_MISSIONS:
            info = PASS_MISSIONS[qid].copy()
            info["id"] = qid
            info["locked"] = pass_type == "free"
            info.update(qdata)
            response["pass"].append(info)

    return response


@router.post("/quests/claim/{quest_id}")
async def claim_quest(quest_id: str, user_id: CurrentUser):
    quests = await get_user_quests(user_id)
    if quest_id not in quests:
        raise HTTPException(status_code=404, detail="Quest not found")

    qdata = quests[quest_id]
    if qdata.get("claimed"):
        raise HTTPException(status_code=400, detail="Already claimed")

    info = QUEST_POOL.get(quest_id) or WEEKLY_POOL.get(quest_id) or PASS_MISSIONS.get(quest_id)
    if not info:
        raise HTTPException(status_code=404, detail="Quest not found")

    reward_xp = int(info.get("reward_xp", 0) or 0)
    if reward_xp < 0:
        raise HTTPException(status_code=400, detail="Quest configured with invalid XP reward")
    reward_shards = int(info.get("reward_shards", 0) or 0)
    if reward_shards < 0:
        raise HTTPException(status_code=400, detail="Quest configured with invalid shard reward")
    if quest_id in PASS_MISSIONS:
        user = await user_collection.find_one(get_user_id_query(user_id)) or {}
        if get_active_pass_type(user) == "free":
            raise HTTPException(
                status_code=400, detail="This mission requires Premium or Elite Pass"
            )
    if qdata.get("progress", 0) < info["target"]:
        raise HTTPException(status_code=400, detail="Quest not completed")

    q = get_user_id_query(user_id)
    q[f"quests.{quest_id}.claimed"] = {"$ne": True}

    result = await user_collection.update_one(q, {"$set": {f"quests.{quest_id}.claimed": True}})

    if result.modified_count == 0:
        raise HTTPException(status_code=400, detail="Already claimed or processing")

    await add_xp(user_id, reward_xp, f"quest_{quest_id}")
    if reward_shards > 0:
        await user_collection.update_one(
            get_user_id_query(user_id), {"$inc": {"balance": reward_shards}}
        )

    await sync_user_to_cache(user_id)
    await invalidate_user_cache(user_id)

    return {"success": True, "reward_xp": reward_xp, "reward_shards": reward_shards}


@router.post("/eggs/incubate/{egg_id}")
async def incubate_egg(egg_id: str, user: CurrentUserData):
    uid_int = normalize_user_id(user["id"])

    fresh_user = await user_collection.find_one(get_user_id_query(uid_int))
    if not fresh_user:
        raise HTTPException(status_code=404, detail="User not found")

    eggs = fresh_user.get("eggs", [])
    egg = find_egg(eggs, egg_id)
    if not egg:
        raise HTTPException(status_code=404, detail="Egg not found")

    if egg.get("status") != "fresh":
        raise HTTPException(status_code=400, detail="Egg already incubating or hatched")
    active_incubations = get_incubating_count(eggs)
    slots = get_pass_incubation_slots(fresh_user)
    if active_incubations >= slots:
        raise HTTPException(
            status_code=400, detail=f"All incubators are busy ({active_incubations}/{slots})"
        )

    base_wait_min = get_incubation_wait_minutes(egg.get("tier", "common"))
    wait_min = apply_pass_incubation_bonus(base_wait_min, fresh_user)

    ready_time = get_now_utc() + timedelta(minutes=wait_min)

    q = get_user_id_query(uid_int)

    q["eggs"] = {"$elemMatch": {"id": egg_id, "status": "fresh"}}

    q["$expr"] = {
        "$lt": [
            {
                "$size": {
                    "$filter": {
                        "input": {"$ifNull": ["$eggs", []]},
                        "as": "e",
                        "cond": {"$eq": ["$$e.status", "incubating"]},
                    }
                }
            },
            slots,
        ]
    }
    res = await user_collection.update_one(
        q,
        {
            "$set": {
                "eggs.$.status": "incubating",
                "eggs.$.hatch_time": ready_time,
                "eggs.$.incubation_started_at": get_now_utc(),
                "eggs.$.incubation_base_minutes": base_wait_min,
                "eggs.$.incubation_minutes": wait_min,
                "eggs.$.incubation_pass_type": get_active_pass_type(fresh_user),
            }
        },
    )
    if res.modified_count == 0:
        raise HTTPException(
            status_code=400, detail="Egg status changed concurrently. Please refresh."
        )

    await invalidate_user_cache(uid_int)
    await sync_user_to_cache(uid_int)

    return {
        "status": "success",
        "ready_at": ready_time.isoformat(),
        "wait_min": wait_min,
        "base_wait_min": base_wait_min,
        "incubation_slots": slots,
        "active_incubations": active_incubations + 1,
    }


@router.post("/eggs/hatch/{egg_id}")
async def hatch_egg(egg_id: str, user: CurrentUserData):
    from backend.modules.economy.hunt import process_egg_hatch

    uid_int = normalize_user_id(user["id"])

    fresh_user = await user_collection.find_one(get_user_id_query(uid_int))
    if not fresh_user:
        raise HTTPException(status_code=404, detail="User not found")

    eggs = fresh_user.get("eggs", [])
    egg = find_egg(eggs, egg_id)

    if not egg or egg.get("status") != "incubating":
        raise HTTPException(status_code=400, detail="Egg not ready or not found")

    h_time = _hatch_deadline(egg.get("hatch_time"))
    if h_time and get_now_utc().astimezone(_IST) < h_time:
        raise HTTPException(status_code=400, detail="Egg still incubating")

    success, result = await process_egg_hatch(uid_int, egg)

    if not success:
        msg = result.replace("💥 ", "").replace("⚠️ ", "").replace("\n", " ")
        raise HTTPException(status_code=422, detail=msg)

    character = result
    normalize_character_doc(character)
    return {
        "status": "success",
        "character": {
            "id": character["id"],
            "name": character["name"],
            "anime": character["anime"],
            "img_url": character.get("img_url", ""),
        },
    }


@router.post("/eggs/sell/{egg_id}")
async def sell_egg(egg_id: str, user: CurrentUserData):
    from backend.modules.economy.hunt import process_egg_sell

    uid_int = normalize_user_id(user["id"])
    success, msg, price = await process_egg_sell(uid_int, egg_id)
    if not success:
        raise HTTPException(status_code=400, detail=msg)
    await invalidate_user_cache(uid_int)
    return {
        "status": "success",
        "price": price,
        "message": msg,
    }


@router.post("/eggs/purify/{egg_id}")
async def purify_egg(egg_id: str, user: CurrentUserData):
    from backend.modules.economy.hunt import process_egg_purify

    uid_int = normalize_user_id(user["id"])
    success, msg = await process_egg_purify(uid_int, egg_id)
    if not success:
        raise HTTPException(status_code=400, detail=msg)
    await invalidate_user_cache(uid_int)
    return {"status": "success", "message": msg}


@router.post("/eggs/fuse/{tier}")
async def fuse_eggs(tier: str, user: CurrentUserData):
    from backend.modules.economy.hunt import process_egg_fusion

    uid_int = normalize_user_id(user["id"])
    success, msg = await process_egg_fusion(uid_int, tier)
    if not success:
        raise HTTPException(status_code=400, detail=msg)
    await invalidate_user_cache(uid_int)
    return {"status": "success", "message": msg}
