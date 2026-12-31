from backend.modules.economy.hunt import _hunt_context, _roll_hunt_rewards
from backend.services.pass_config import PASS_BENEFITS


def make_ctx():
    return _hunt_context()


def test_egg_ids_unique_across_rapid_hunts():
    ctx = make_ctx()
    user = {"pass_type": "free"}
    ids = []
    for _ in range(200):
        ids.extend(e["id"] for e in _roll_hunt_rewards(ctx, user)[2])

    assert len(ids) == len(set(ids))


def test_bonus_egg_rolls_at_full_luck():

    from backend.core.constants import EGG_TIERS
    from backend.services.eggs import roll_egg_tier

    full = [EGG_TIERS[roll_egg_tier(0.764, 0)]["rank"] for _ in range(3000)]
    half = [EGG_TIERS[roll_egg_tier(0.382, 0)]["rank"] for _ in range(3000)]
    avg_full = sum(full) / len(full)
    avg_half = sum(half) / len(half)

    assert avg_full > avg_half + 0.03, (
        f"bonus egg distribution collapsed: full={avg_full:.3f} half={avg_half:.3f}"
    )


def test_pass_bonus_text_matches_multiplier():
    for tier in ("premium", "elite"):
        user = {"pass_type": tier}
        ctx = make_ctx()
        mult = PASS_BENEFITS[tier]["hunt_multiplier"]
        expected_pct = int((mult - 1.0) * 100)

        for _ in range(10):
            _, _, _, bonus = _roll_hunt_rewards(ctx, user)
            if f"+{expected_pct}% {tier.capitalize()} Coins!" in bonus:
                break
        else:
            raise AssertionError(f"{tier} bonus text missing for multiplier {mult}")
