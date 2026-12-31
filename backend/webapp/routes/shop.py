import re
import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query

from core.cache import invalidate_user_cache
from core.constants import (
    LEVEL_BUY_SHARD_COST,
    SHOP_CHARACTER_PRICE,
    SHOP_LIMIT,
)
from core.logging import get_logger
from core.utils import get_user_id_query, normalize_user_id, safe_numeric_id
from database import client, collection, pokemon_catalog_collection, user_collection
from modules.economy.shop import get_daily_shop_characters
from services.eggs import get_egg_tier_info, normalize_egg_tier
from services.leaderboard import sync_user_to_cache
from services.pass_config import (
    CURRENT_PASS_SEASON,
    MAX_PASS_LEVEL,
    PASS_BENEFITS,
    PASS_MILESTONES,
    PASS_SEASON_NAME,
    PASS_STAR_PRICES,
    PASS_TIER_META,
    PASS_TRACKS,
    calculate_pass_upgrade_price,
    get_active_pass_type,
    get_pass_bank,
    get_pass_bank_field,
    get_pass_claims_field,
    get_pass_rank,
)
from services.pass_payments import PassPaymentError, create_pass_invoice
from services.progression import get_user_progress, purchase_pass_levels
from services.roles import apply_role_discount
from services.waifu import normalize_character_doc
from webapp.auth import CurrentUser, CurrentUserData
from webapp.schemas import PokemonCatalogResponse

LOGGER = get_logger(__name__)

router = APIRouter()


def _daily_shop_timing():
    now = datetime.now(UTC)
    reset_at = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return {
        "rotation_date": now.strftime("%Y-%m-%d"),
        "reset_at": reset_at.isoformat().replace("+00:00", "Z"),
    }


@router.get("/shop/hub")
async def get_shop_hub(user: CurrentUserData):
    timing = _daily_shop_timing()
    return {
        "balance": user.get("balance", 0),
        "pass_type": get_active_pass_type(user),
        "rotation_date": timing["rotation_date"],
        "reset_at": timing["reset_at"],
    }


@router.get("/shop/characters")
async def get_shop_characters(user: CurrentUserData):
    chars = await get_daily_shop_characters()
    uid_int = normalize_user_id(user["id"])
    owned_ids = {
        str(c.get("id")) for c in (user.get("characters") or []) if c.get("id") is not None
    }

    response = []
    for c in chars:
        char_dict = {key: value for key, value in c.items() if key != "_id"}
        normalize_character_doc(char_dict)
        char_dict["owned"] = str(c["id"]) in owned_ids
        stock_limit = SHOP_LIMIT
        sold_count = max(0, int(char_dict.get("sold_count") or 0))
        stock_remaining = max(0, stock_limit - sold_count)
        char_dict["stock_limit"] = stock_limit
        char_dict["sold_count"] = sold_count
        char_dict["stock_remaining"] = stock_remaining
        char_dict["sold_out"] = stock_remaining <= 0
        base_price = SHOP_CHARACTER_PRICE
        price, discount = apply_role_discount(uid_int, base_price)
        char_dict["base_price"] = base_price
        char_dict["price"] = price
        char_dict["staff_discount"] = discount
        response.append(char_dict)
    return response


@router.get("/shop/pokemon", response_model=PokemonCatalogResponse)
async def get_pokemon_catalog(
    user: CurrentUserData,
    page: Annotated[int, Query(ge=1)] = 1,
    limit: Annotated[int, Query(ge=1, le=120)] = 60,
    type: Annotated[str | None, Query()] = None,
    search: Annotated[str | None, Query(max_length=200)] = None,
):

    query = {"enabled": {"$ne": False}}
    if type:
        query["types"] = {"$elemMatch": {"$regex": f"^{re.escape(type.lower())}$", "$options": "i"}}
    if search and search.strip():
        term = search.strip()
        term_dex = safe_numeric_id(term)
        if term_dex is not None:
            query["dex"] = term_dex
        else:
            query["name"] = {"$regex": re.escape(term), "$options": "i"}
    catalog_browse_fields = {
        "_id": 0,
        "dex": 1,
        "name": 1,
        "types": 1,
        "img": 1,
        "shiny_img": 1,
        "is_legendary": 1,
        "is_mythical": 1,
        "generation": 1,
    }
    cursor = pokemon_catalog_collection.find(query, catalog_browse_fields).sort("sort_order", 1)
    total = await pokemon_catalog_collection.count_documents(query)
    items = await cursor.skip((page - 1) * limit).limit(limit).to_list(length=limit)
    return {"total": total, "page": page, "items": items}


async def _shop_buy_core(char_id: str, user_id, session=None):
    user_raw = await user_collection.find_one(get_user_id_query(user_id), session=session)
    if not user_raw:
        raise HTTPException(status_code=404, detail="User not found")

    char_raw = await collection.find_one({"id": char_id}, session=session)
    if not char_raw:
        raise HTTPException(status_code=404, detail="Character not found")
    normalize_character_doc(char_raw)

    base_price = SHOP_CHARACTER_PRICE
    price, staff_discount = apply_role_discount(user_id, base_price)
    if user_raw.get("balance", 0) < price:
        LOGGER.info(
            "Shop Purchase Error: User %s has insufficient Coins (%s) for price %s",
            user_id,
            user_raw.get("balance", 0),
            price,
        )
        raise HTTPException(status_code=400, detail=f"Insufficient Coins (Need {price})")

    owned_ids = {
        str(c.get("id"))
        for c in user_raw.get("characters", [])
        if isinstance(c, dict) and c.get("id") is not None
    }
    if str(char_id) in owned_ids:
        LOGGER.info("Shop Purchase Error: User %s already owns character %s", user_id, char_id)
        raise HTTPException(status_code=400, detail="You already own this character")

    stock_limit = SHOP_LIMIT
    stock_update = await collection.update_one(
        {
            "id": char_id,
            "$or": [
                {"sold_count": {"$lt": stock_limit}},
                {"sold_count": {"$exists": False}},
            ],
        },
        {"$inc": {"sold_count": 1}},
        session=session,
    )
    if stock_update.modified_count == 0:
        LOGGER.info(
            "Shop Purchase Error: Character %s is SOLD OUT (Limit: %s)",
            char_id,
            stock_limit,
        )
        raise HTTPException(status_code=400, detail="Character is SOLD OUT")

    q = get_user_id_query(user_id)
    q["balance"] = {"$gte": price}
    numeric_id = safe_numeric_id(str(char_id))
    ids = [char_id] if numeric_id is None else [char_id, numeric_id]
    q["characters.id"] = {"$nin": ids}

    user_update = await user_collection.update_one(
        q,
        {
            "$inc": {"balance": -price, "char_count": 1, "version": 1},
            "$push": {
                "characters": {
                    "id": char_raw["id"],
                    "name": char_raw["name"],
                    "anime": char_raw["anime"],
                    "img_url": char_raw["img_url"],
                }
            },
        },
        session=session,
    )

    if user_update.modified_count == 0:
        if session is None:
            await collection.update_one({"id": char_id}, {"$inc": {"sold_count": -1}})
        raise HTTPException(status_code=400, detail="Purchase failed or character already owned.")

    return char_raw, price, base_price, staff_discount


@router.post("/shop/buy/character/{char_id}")
async def buy_character_api(char_id: str, user_id: CurrentUser):
    chars = await get_daily_shop_characters()
    shop_ids = [c["id"] for c in chars]

    if char_id not in shop_ids:
        raise HTTPException(status_code=404, detail="Character has rotated out of the shop")

    try:
        async with client.start_session() as mongo_session:
            async with await mongo_session.start_transaction():
                char_raw, price, base_price, staff_discount = await _shop_buy_core(
                    char_id, user_id, mongo_session
                )
    except HTTPException:
        raise
    except Exception as tx_err:
        msg = str(tx_err).lower()
        if not any(
            s in msg
            for s in ("transactions are not supported", "replica set", "transaction numbers")
        ):
            raise
        LOGGER.warning("Mongo transactions unavailable, using atomic fallback for web shop buy")
        char_raw, price, base_price, staff_discount = await _shop_buy_core(char_id, user_id, None)

    from modules.progression.achievements import check_achievements
    from modules.progression.quests import update_quest_progress

    try:
        await update_quest_progress(user_id, "big_spender", price)
        await check_achievements(user_id)
    except Exception:
        LOGGER.exception("Post-purchase progression update failed for user %s", user_id)
    try:
        await sync_user_to_cache(user_id)
        await invalidate_user_cache(user_id)
    except Exception:
        LOGGER.exception("Post-purchase cache sync failed for user %s", user_id)

    return {
        "status": "success",
        "char_name": char_raw["name"],
        "price": price,
        "base_price": base_price,
        "staff_discount": staff_discount,
    }


@router.post("/shop/pass_invoice/{tier}")
async def create_pass_invoice_api(tier: str, user_id: CurrentUser):
    try:
        return await create_pass_invoice(user_id, tier)
    except PassPaymentError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/pass_data")
async def get_pass_data(user: CurrentUserData):
    uid_int = normalize_user_id(user["id"])

    progress = await get_user_progress(uid_int, user_data=user)
    pass_type = get_active_pass_type(user)
    pass_bank = get_pass_bank(user)

    return {
        "level": progress["level"],
        "xp": progress["xp"],
        "xp_current": progress["xp_current"],
        "xp_needed": progress["xp_needed"],
        "season_id": CURRENT_PASS_SEASON,
        "season_name": PASS_SEASON_NAME,
        "pass_type": pass_type,
        "pass_bank": pass_bank,
        "pass_bank_total": int(pass_bank.get("shards", 0))
        + sum(int(v) for k, v in pass_bank.items() if str(k).startswith("eggs_t")),
        "claimed_levels": progress["claimed_levels"],
        "tracks": PASS_TRACKS,
        "milestones": PASS_MILESTONES,
        "max_level": MAX_PASS_LEVEL,
        "prices": PASS_STAR_PRICES,
        "currency": "XTR",
        "upgrade_prices": {
            tier: calculate_pass_upgrade_price(pass_type, tier) for tier in ("premium", "elite")
        },
        "level_buy_cost": LEVEL_BUY_SHARD_COST,
        "benefits": PASS_BENEFITS,
        "tiers": PASS_TIER_META,
    }


@router.post("/claim_bank")
async def claim_pass_bank(user_id: CurrentUser):
    user = await user_collection.find_one(get_user_id_query(user_id))
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    pass_type = get_active_pass_type(user)
    if pass_type == "free":
        raise HTTPException(status_code=400, detail="Must upgrade pass to claim bank.")

    pass_bank = get_pass_bank(user)
    if not pass_bank or not any(int(v or 0) > 0 for v in pass_bank.values()):
        return {"message": "Bank is empty."}

    shards = pass_bank.get("shards", 0)

    eggs_to_add = []
    for k, v in pass_bank.items():
        if k.startswith("eggs_t") and v > 0:
            tier_name = normalize_egg_tier(k.split("_t")[1])
            _, tier_info = get_egg_tier_info(tier_name)

            for _ in range(v):
                eggs_to_add.append(
                    {
                        "id": f"bk_{uuid.uuid4().hex[:8]}",
                        "tier": tier_name,
                        "name": tier_info["name"],
                        "status": "fresh",
                    }
                )

    updates = {}
    if shards > 0:
        updates["$inc"] = {"balance": shards}
    if eggs_to_add:
        updates["$push"] = {"eggs": {"$each": eggs_to_add}}

    bank_field = get_pass_bank_field()
    updates["$unset"] = {bank_field: "", "pass_bank": ""}

    q = get_user_id_query(user_id)
    if isinstance((user.get("pass_bank_by_season") or {}).get(CURRENT_PASS_SEASON), dict):
        q[bank_field] = pass_bank
    else:
        q["pass_bank"] = pass_bank
    res = await user_collection.update_one(q, updates)

    if res.modified_count == 0:
        raise HTTPException(status_code=400, detail="Bank already claimed or modified.")

    await sync_user_to_cache(user_id)
    await invalidate_user_cache(user_id)
    return {
        "message": f"Claimed {shards} Coins and {len(eggs_to_add)} Eggs!",
        "shards": shards,
        "eggs": len(eggs_to_add),
    }


@router.post("/claim_level/{level}")
async def claim_pass_level(level: int, user_id: CurrentUser):
    if level < 1 or level > MAX_PASS_LEVEL:
        raise HTTPException(status_code=400, detail="Invalid level")

    user = await user_collection.find_one(get_user_id_query(user_id))
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    progress = await get_user_progress(user_id, user_data=user)
    if progress["level"] < level:
        raise HTTPException(status_code=400, detail=f"Level {level} not reached yet")

    claimed = progress["claimed_levels"]
    if level in claimed:
        return {"status": "already_claimed", "shards": 0, "eggs": 0}

    reward_data = PASS_TRACKS.get(level)
    if not reward_data:
        raise HTTPException(status_code=404, detail="No rewards found for this level")

    pass_type = get_active_pass_type(user)

    shards = 0
    bank_shards = 0
    eggs = []
    bank_eggs: dict[str, int] = {}

    def collect(reward: dict, extra_shards: int = 0, *, bank: bool = False):
        nonlocal shards, bank_shards
        if bank:
            bank_shards += int(reward.get("amount", 0) or 0) + extra_shards
        else:
            shards += int(reward.get("amount", 0) or 0) + extra_shards
        if reward.get("type") == "egg":
            tier_id = int(reward.get("tier", 1))
            if bank:
                bank_eggs[str(tier_id)] = bank_eggs.get(str(tier_id), 0) + 1
            else:
                tier_name = normalize_egg_tier(tier_id)
                _, tier_info = get_egg_tier_info(tier_name)
                eggs.append(
                    {
                        "id": f"bp_{level}_{uuid.uuid4().hex[:8]}",
                        "tier": tier_name,
                        "name": tier_info["name"],
                        "status": "fresh",
                    }
                )

    collect(reward_data["free"])
    collect(
        reward_data["premium"],
        reward_data.get("premium_extra_amount", 0),
        bank=get_pass_rank(pass_type) < get_pass_rank("premium"),
    )
    collect(
        reward_data["elite"],
        reward_data.get("elite_extra_amount", 0),
        bank=get_pass_rank(pass_type) < get_pass_rank("elite"),
    )

    updates: dict = {
        "$addToSet": {
            get_pass_claims_field(): level,
            "claimed_levels": level,
        },
        "$inc": {"version": 1},
    }
    if eggs:
        updates["$push"] = {"eggs": {"$each": eggs}}
    increments = {}
    if shards:
        increments["balance"] = shards
    if bank_shards:
        increments[f"{get_pass_bank_field()}.shards"] = bank_shards
    for tier, count in bank_eggs.items():
        increments[f"{get_pass_bank_field()}.eggs_t{tier}"] = count
    if increments:
        updates["$inc"].update(increments)

    q = get_user_id_query(user_id)
    q[get_pass_claims_field()] = {"$ne": level}

    res = await user_collection.update_one(q, updates)
    if res.modified_count == 0:
        raise HTTPException(status_code=400, detail="Reward already claimed or modified.")

    await sync_user_to_cache(user_id)
    await invalidate_user_cache(user_id)
    return {"status": "success", "shards": shards, "eggs": len(eggs)}


@router.post("/buy_level")
async def api_buy_level(
    user_id: CurrentUser,
    levels: Annotated[int, Query(ge=1, le=50)] = 1,
):
    try:
        result = await purchase_pass_levels(user_id, levels)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    await sync_user_to_cache(user_id)
    return {
        "status": "success",
        "message": (
            f"Bought {result['level'] - result['previous_level']} level(s) "
            f"for {result['cost']} Coins!"
        ),
        **result,
    }
