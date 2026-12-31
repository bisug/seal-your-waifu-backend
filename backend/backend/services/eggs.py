import random

from backend.core.constants import EGG_TIERS

EGG_TIER_ORDER = ("common", "gold", "void", "rare", "legendary", "celestial")
_NEXT_EGG_TIER = frozendict(
    {EGG_TIER_ORDER[i]: EGG_TIER_ORDER[i + 1] for i in range(len(EGG_TIER_ORDER) - 1)}
)


EGG_SELL_PRICES = frozendict(
    {
        "common": 50,
        "gold": 200,
        "void": 800,
        "rare": 2500,
        "legendary": 8000,
        "celestial": 25000,
    }
)


EGG_PURIFY_PRICES = frozendict(
    {
        "common": 500,
        "gold": 1000,
        "void": 2000,
        "rare": 3000,
        "legendary": 4000,
        "celestial": 5000,
    }
)

TIER_MAP = frozendict(
    {
        "1": "gold",
        "2": "void",
        "3": "rare",
        "4": "legendary",
        "5": "celestial",
    }
)


def normalize_egg_tier(raw_tier) -> str:
    tier = str(raw_tier or "common").lower()
    tier = TIER_MAP.get(tier, tier)
    return tier if tier in EGG_TIERS else "common"


def get_egg_tier_info(raw_tier) -> tuple[str, dict]:

    tier = normalize_egg_tier(raw_tier)
    return tier, EGG_TIERS[tier]


def get_incubation_wait_minutes(raw_tier) -> int:

    return EGG_TIERS[normalize_egg_tier(raw_tier)]["wait_min"]


def roll_egg_tier(luck_multiplier: float = 0.0, quality_bonus: float = 0.0) -> str:

    luck_multiplier = max(0.0, float(luck_multiplier or 0.0))
    quality_bonus = max(0.0, float(quality_bonus or 0.0))

    weights = []
    for idx, tier in enumerate(EGG_TIER_ORDER):
        tier_info = EGG_TIERS[tier]
        base = float(tier_info.get("chance", 0.0))
        if tier == "common":
            weight = base * max(0.30, 1.0 - quality_bonus)
        else:
            luck_boost = 1.0 + luck_multiplier + (quality_bonus * (idx + 1))
            weight = base * luck_boost
        weights.append(max(0.0, weight))

    if not any(weights):
        return "common"
    return random.choices(EGG_TIER_ORDER, weights=weights, k=1)[0]


def get_incubating_count(eggs: list) -> int:

    return sum(1 for egg in eggs if isinstance(egg, dict) and egg.get("status") == "incubating")


def find_egg(eggs: list, egg_id: str) -> dict | None:

    return next((e for e in eggs if isinstance(e, dict) and e.get("id") == egg_id), None)


def get_egg_sell_price(raw_tier) -> int:

    return EGG_SELL_PRICES[normalize_egg_tier(raw_tier)]


def get_egg_purify_price(raw_tier) -> int:

    return EGG_PURIFY_PRICES[normalize_egg_tier(raw_tier)]


def get_next_egg_tier(raw_tier) -> str | None:

    return _NEXT_EGG_TIER.get(normalize_egg_tier(raw_tier))
