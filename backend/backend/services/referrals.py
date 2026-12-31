from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from backend.core.cache import invalidate_user_cache
from backend.core.logging import get_logger
from backend.core.utils import get_now_utc
from backend.database import user_collection
from backend.modules.progression.achievements import check_achievements
from backend.services.balance import atomic_balance_update
from backend.services.progression import add_xp
from backend.services.user import get_user_filter, get_user_id

LOGGER = get_logger(__name__)

REFERRER_REWARD_SHARDS = 500
REFERRER_REWARD_XP = 50
REFERRED_REWARD_SHARDS = 2_500
MAX_REFERRAL_EVENTS = 100


MAX_REFERRAL_PAYOUTS = 50


@dataclass(frozen=True)
class ReferralClaimResult:
    status: str
    referrer_id: int = 0
    referrer_reward_shards: int = REFERRER_REWARD_SHARDS
    referrer_reward_xp: int = REFERRER_REWARD_XP
    referred_reward_shards: int = REFERRED_REWARD_SHARDS

    @property
    def applied(self) -> bool:
        return self.status == "applied"


def parse_referral_payload(payload: str | None) -> int:
    if not payload or not payload.startswith("ref_"):
        return 0
    return get_user_id(payload.split("_", 1)[1])


def normalize_referral_ids(raw_referrals: Any) -> list[int]:
    if not isinstance(raw_referrals, list):
        return []

    seen: set[int] = set()
    referral_ids: list[int] = []
    for raw_id in raw_referrals:
        referred_id = get_user_id(raw_id)
        if referred_id <= 0 or referred_id in seen:
            continue
        seen.add(referred_id)
        referral_ids.append(referred_id)
    return referral_ids


def get_referral_stats(user: dict | None) -> dict[str, int]:
    if not user:
        return {
            "invited_count": 0,
            "tracked_count": 0,
            "earned_shards": 0,
            "referrer_reward_shards": REFERRER_REWARD_SHARDS,
            "referrer_reward_xp": REFERRER_REWARD_XP,
            "referred_reward_shards": REFERRED_REWARD_SHARDS,
        }

    tracked_count = len(normalize_referral_ids(user.get("referrals", [])))
    stored_count = max(get_user_id(user.get("referrals_count")), 0)
    invited_count = max(stored_count, tracked_count)
    earned_shards = get_user_id(user.get("referrals_earned"))
    if earned_shards <= 0 and invited_count:
        earned_shards = invited_count * REFERRER_REWARD_SHARDS

    return {
        "invited_count": invited_count,
        "tracked_count": tracked_count,
        "earned_shards": max(earned_shards, 0),
        "referrer_reward_shards": REFERRER_REWARD_SHARDS,
        "referrer_reward_xp": REFERRER_REWARD_XP,
        "referred_reward_shards": REFERRED_REWARD_SHARDS,
    }


async def claim_referral_bonus(
    *,
    user_id: Any,
    referrer_id: Any,
    is_new_user: bool,
    first_name: str | None = None,
    username: str | None = None,
) -> ReferralClaimResult:
    referred_id = get_user_id(user_id)
    normalized_referrer_id = get_user_id(referrer_id)

    if not is_new_user:
        return ReferralClaimResult("not_new_user", normalized_referrer_id)
    if referred_id <= 0 or normalized_referrer_id <= 0:
        return ReferralClaimResult("invalid_payload", normalized_referrer_id)
    if referred_id == normalized_referrer_id:
        return ReferralClaimResult("self_referral", normalized_referrer_id)

    referrer = await user_collection.find_one(
        get_user_filter(normalized_referrer_id),
        {"id": 1, "referrals_count": 1},
    )
    if not referrer:
        return ReferralClaimResult("missing_referrer", normalized_referrer_id)

    if get_user_id(referrer.get("referrals_count")) >= MAX_REFERRAL_PAYOUTS:
        return ReferralClaimResult("referrer_capped", normalized_referrer_id)

    now = get_now_utc()
    claim_result = await atomic_balance_update(
        referred_id,
        REFERRED_REWARD_SHARDS,
        extra_filter={"referred_by": {"$exists": False}},
        extra_inc={"version": 1},
        extra_ops={
            "$set": {
                "referred_by": normalized_referrer_id,
                "referral_reward": {"shards": REFERRED_REWARD_SHARDS},
                "referral_rewarded_at": now,
            }
        },
        invalidate=False,
    )
    if claim_result.modified_count == 0:
        return ReferralClaimResult("already_claimed", normalized_referrer_id)

    await invalidate_user_cache(referred_id)

    referral_event = {
        "user_id": referred_id,
        "first_name": first_name or "User",
        "username": username,
        "reward_shards": REFERRER_REWARD_SHARDS,
        "reward_xp": REFERRER_REWARD_XP,
        "created_at": now,
    }
    referrer_result = await atomic_balance_update(
        normalized_referrer_id,
        REFERRER_REWARD_SHARDS,
        extra_filter={
            "$or": [
                {"referrals_count": {"$lt": MAX_REFERRAL_PAYOUTS}},
                {"referrals_count": {"$exists": False}},
            ]
        },
        extra_inc={
            "referrals_count": 1,
            "referrals_earned": REFERRER_REWARD_SHARDS,
            "version": 1,
        },
        extra_ops={
            "$addToSet": {"referrals": referred_id},
            "$push": {
                "referral_events": {
                    "$each": [referral_event],
                    "$slice": -MAX_REFERRAL_EVENTS,
                }
            },
        },
        invalidate=False,
    )
    if referrer_result.matched_count == 0:
        LOGGER.warning(
            "Referral claim for %s accepted, but referrer %s payout skipped (missing or at cap).",
            referred_id,
            normalized_referrer_id,
        )
        return ReferralClaimResult("missing_referrer_after_claim", normalized_referrer_id)

    await invalidate_user_cache(normalized_referrer_id)
    await add_xp(normalized_referrer_id, REFERRER_REWARD_XP, "referral")
    await check_achievements(normalized_referrer_id)
    return ReferralClaimResult("applied", normalized_referrer_id)
