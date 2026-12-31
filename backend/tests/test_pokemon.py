import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import backend.services.pokemon as poke


class _UpdateResult:
    def __init__(self, matched_count=0, modified_count=0):
        self.matched_count = matched_count
        self.modified_count = modified_count


PIKA_CATALOG = {
    "dex": 25,
    "name": "Pikachu",
    "types": ["electric"],
    "img": "https://example.com/pikachu.png",
    "base_stats": {"hp": 35, "atk": 55, "def": 40, "spatk": 50, "spdef": 50, "spd": 90},
    "base_total": 320,
    "sort_order": 25,
    "enabled": True,
}


def test_normalize_merges_catalog():
    out = poke.normalize_pokemon({"dex": 25, "level": 3, "xp": 40}, PIKA_CATALOG)
    assert out["name"] == "Pikachu"
    assert out["types"] == ["electric"]
    assert out["level"] == 3
    assert out["xp_needed"] == 3 * poke.XP_PER_LEVEL
    assert out["is_active"] is False


def test_normalize_without_catalog_falls_back():
    out = poke.normalize_pokemon({"dex": 999, "level": 1, "xp": 0}, None)
    assert out["name"] == "Pokemon #999"
    assert out["types"] == []


def test_find_pokemon_by_int_and_str():
    owned = [{"dex": 25, "level": 1, "xp": 0}]
    assert poke.find_pokemon(owned, 25) is owned[0]
    assert poke.find_pokemon(owned, "25") is owned[0]
    assert poke.find_pokemon(owned, 26) is None
    assert poke.find_pokemon(owned, "nope") is None


def test_grant_pokemon_atomic_guard_rejects_duplicate():

    with (
        patch.object(poke, "user_collection") as uc,
        patch.object(poke, "get_catalog_pokemon", new=AsyncMock(return_value=PIKA_CATALOG)),
    ):
        uc.update_one = AsyncMock(return_value=_UpdateResult(0, 0))
        ok = asyncio.run(poke.grant_pokemon(111, 25))
        assert ok is False
        filt = uc.update_one.call_args.args[0]
        assert filt["pokemon.dex"] == {"$ne": 25}


def test_grant_pokemon_pushes_new_entry():
    with (
        patch.object(poke, "user_collection") as uc,
        patch.object(poke, "get_catalog_pokemon", new=AsyncMock(return_value=PIKA_CATALOG)),
    ):
        uc.update_one = AsyncMock(return_value=_UpdateResult(1, 1))
        ok = asyncio.run(poke.grant_pokemon(111, 25, level=5))
        assert ok is True
        push = uc.update_one.call_args_list[0].args[1]["$push"]["pokemon"]
        assert push["dex"] == 25 and push["level"] == 5 and push["xp"] == 0

        active_set = uc.update_one.call_args_list[1].args[1]["$set"]
        assert active_set["current_pokemon"] == 25


def test_set_active_requires_ownership():
    with patch.object(poke, "user_collection") as uc:
        uc.find_one = AsyncMock(
            return_value={"id": 111, "pokemon": [{"dex": 25}], "current_pokemon": None}
        )
        uc.update_one = AsyncMock(return_value=_UpdateResult(1, 1))
        assert asyncio.run(poke.set_active_pokemon(111, 25)) is True

        assert asyncio.run(poke.set_active_pokemon(111, 26)) is False


def test_add_pokemon_xp_levels_up():

    user_doc = {"id": 111, "pokemon": [{"dex": 25, "level": 2, "xp": 0}], "current_pokemon": 25}
    with (
        patch.object(poke, "user_collection") as uc,
        patch.object(poke, "get_catalog_pokemon", new=AsyncMock(return_value=PIKA_CATALOG)),
        patch.object(poke, "evolve_pokemon", new=AsyncMock(return_value=None)),
    ):
        uc.find_one = AsyncMock(return_value=user_doc)
        uc.update_one = AsyncMock(return_value=_UpdateResult(1, 1))
        level, evo = asyncio.run(poke.add_pokemon_xp(111, 250))
        assert level == 3
        assert evo is None
        set_op = uc.update_one.call_args.args[1]["$set"]
        assert set_op["pokemon.$.level"] == 3
        assert set_op["pokemon.$.xp"] == 50


def test_add_pokemon_xp_retries_after_conflict():
    user_doc = {"id": 111, "pokemon": [{"dex": 25, "level": 2, "xp": 0}], "current_pokemon": 25}
    with (
        patch.object(poke, "user_collection") as uc,
        patch.object(poke, "evolve_pokemon", new=AsyncMock(return_value=None)),
    ):
        uc.find_one = AsyncMock(return_value=user_doc)
        uc.update_one = AsyncMock(side_effect=[_UpdateResult(0, 0), _UpdateResult(1, 1)])
        level, evolution = asyncio.run(poke.add_pokemon_xp(111, 50))
        assert level == 2
        assert evolution is None
        assert uc.update_one.await_count == 2


def test_add_pokemon_xp_targeted_dex():

    user_doc = {
        "id": 111,
        "pokemon": [{"dex": 25, "level": 2, "xp": 0}, {"dex": 133, "level": 1, "xp": 0}],
        "current_pokemon": 25,
    }
    with (
        patch.object(poke, "user_collection") as uc,
        patch.object(poke, "evolve_pokemon", new=AsyncMock(return_value=None)),
    ):
        uc.find_one = AsyncMock(return_value=user_doc)
        uc.update_one = AsyncMock(return_value=_UpdateResult(1, 1))
        level, evo = asyncio.run(poke.add_pokemon_xp(111, 120, dex=133))
        assert level == 2
        assert evo is None
        filt = uc.update_one.call_args.args[0]
        assert filt["pokemon"] == {"$elemMatch": {"dex": 133, "level": 1, "xp": 0}}
        set_op = uc.update_one.call_args.args[1]["$set"]
        assert set_op["pokemon.$.level"] == 2
        assert set_op["pokemon.$.xp"] == 20


def test_battle_stats_scale_with_level():
    stats = poke.battle_stats(
        poke.normalize_pokemon(
            {"dex": 25, "level": 10, "xp": 0},
            {**PIKA_CATALOG, "base_stats": PIKA_CATALOG["base_stats"]},
        )
    )
    assert stats["name"] == "Pikachu"
    assert stats["types"] == ["electric"]
    assert stats["hp"] == 35 + 10 * 5
    assert stats["atk"] == (55 + 50) // 2 + 10 * 2
    assert stats["defense"] == (40 + 50) // 2 + 10 * 2
    assert stats["spd"] == 90 + 10
    assert stats["max_hp"] == stats["hp"]


RAI_CATALOG = {**PIKA_CATALOG, "dex": 26, "name": "Raichu", "evolves_from": 25}


def test_evolve_pokemon_threshold_not_met():

    user_doc = {"id": 111, "pokemon": [{"dex": 25, "level": 10, "xp": 0}], "current_pokemon": 25}
    with (
        patch.object(poke, "user_collection") as uc,
        patch.object(poke, "get_catalog_pokemon", new=AsyncMock(return_value=PIKA_CATALOG)),
        patch.object(poke, "pokemon_catalog_collection") as pcc,
    ):
        pcc.find = MagicMock(
            return_value=MagicMock(to_list=AsyncMock(return_value=[{"dex": 26, "name": "Raichu"}]))
        )
        uc.find_one = AsyncMock(return_value=user_doc)
        assert asyncio.run(poke.evolve_pokemon(111, 25)) is None
        uc.update_one.assert_not_called()


def test_evolve_pokemon_evolves_and_updates_active():

    user_doc = {"id": 111, "pokemon": [{"dex": 25, "level": 16, "xp": 0}], "current_pokemon": 25}
    with (
        patch.object(poke, "user_collection") as uc,
        patch.object(poke, "get_catalog_pokemon", new=AsyncMock(return_value=PIKA_CATALOG)),
        patch.object(poke, "pokemon_catalog_collection") as pcc,
    ):
        pcc.find = MagicMock(
            return_value=MagicMock(to_list=AsyncMock(return_value=[{"dex": 26, "name": "Raichu"}]))
        )
        uc.find_one = AsyncMock(return_value=user_doc)
        uc.update_one = AsyncMock(return_value=_UpdateResult(1, 1))
        evo = asyncio.run(poke.evolve_pokemon(111, 25))
        assert evo == {"from": 25, "to": 26, "from_name": "Pikachu", "to_name": "Raichu"}

        first = uc.update_one.call_args_list[0]
        assert first.args[0]["id"] == 111
        assert first.args[0]["pokemon.dex"] == 25
        assert first.args[0]["pokemon"] == {"$not": {"$elemMatch": {"dex": 26}}}
        assert isinstance(first.args[1], list)
        assert first.args[1][0]["$set"]["current_pokemon"] == {
            "$cond": [{"$eq": ["$current_pokemon", 25]}, 26, "$current_pokemon"]
        }


def test_evolve_pokemon_skips_owned_target():

    user_doc = {
        "id": 111,
        "pokemon": [{"dex": 25, "level": 16, "xp": 0}, {"dex": 26, "level": 1, "xp": 0}],
        "current_pokemon": 25,
    }
    with (
        patch.object(poke, "user_collection") as uc,
        patch.object(poke, "get_catalog_pokemon", new=AsyncMock(return_value=PIKA_CATALOG)),
        patch.object(poke, "pokemon_catalog_collection") as pcc,
    ):
        pcc.find = MagicMock(
            return_value=MagicMock(to_list=AsyncMock(return_value=[{"dex": 26, "name": "Raichu"}]))
        )
        uc.find_one = AsyncMock(return_value=user_doc)
        assert asyncio.run(poke.evolve_pokemon(111, 25)) is None
        uc.update_one.assert_not_called()


def test_evolve_pokemon_branch_picks_available():

    eevee_cat = {"dex": 133, "name": "Eevee", "evolution_chain": [133, 134, 135, 136]}
    user_doc = {
        "id": 111,
        "pokemon": [{"dex": 133, "level": 16, "xp": 0}, {"dex": 134, "level": 1, "xp": 0}],
        "current_pokemon": 133,
    }
    branches = [{"dex": 134, "name": "Jolteon"}, {"dex": 135, "name": "Flareon"}]
    with (
        patch.object(poke, "user_collection") as uc,
        patch.object(poke, "get_catalog_pokemon", new=AsyncMock(return_value=eevee_cat)),
        patch.object(poke, "pokemon_catalog_collection") as pcc,
    ):
        pcc.find = MagicMock(return_value=MagicMock(to_list=AsyncMock(return_value=branches)))
        uc.find_one = AsyncMock(return_value=user_doc)
        uc.update_one = AsyncMock(return_value=_UpdateResult(1, 1))
        evo = asyncio.run(poke.evolve_pokemon(111, 133))
        assert evo is not None
        assert evo["to"] == 135
        assert evo["to_name"] == "Flareon"


def test_evolve_threshold_scales_with_stage():
    chain = [1, 2, 3]
    assert poke._evolve_threshold(chain, 1) == poke.EVOLVE_LEVELS[0]
    assert poke._evolve_threshold(chain, 2) == poke.EVOLVE_LEVELS[1]
    assert poke._evolve_threshold(chain, 3) == poke.EVOLVE_LEVELS[1]


def test_next_evolve_level_uses_catalog_chain_position():
    assert poke.next_evolve_level({"dex": 1, "evolution_chain": [1, 2, 3]}) == 16
    assert poke.next_evolve_level({"dex": 2, "evolution_chain": [1, 2, 3]}) == 32
    assert poke.next_evolve_level({"dex": 3, "evolution_chain": [1, 2, 3]}) == 32


def test_list_catalog_pokemon_uses_enabled_ne_false_filter():

    with patch.object(poke, "pokemon_catalog_collection") as pcc:
        pcc.find = MagicMock(
            return_value=MagicMock(
                sort=MagicMock(return_value=MagicMock(to_list=AsyncMock(return_value=[])))
            )
        )
        asyncio.run(poke.list_catalog_pokemon(enabled_only=True))
        query = pcc.find.call_args.args[0]
        # Must match true OR missing — not just explicit `true`, so catalog docs
        # missing the field (data drift) still resolve instead of an empty catalog.
        assert query == {"enabled": {"$ne": False}}

        # enabled_only=False must not filter at all.
        asyncio.run(poke.list_catalog_pokemon(enabled_only=False))
        assert pcc.find.call_args.args[0] == {}


def test_evolve_pokemon_successors_use_enabled_ne_false_filter():

    user_doc = {"id": 111, "pokemon": [{"dex": 25, "level": 16, "xp": 0}], "current_pokemon": 25}
    with (
        patch.object(poke, "user_collection") as uc,
        patch.object(poke, "get_catalog_pokemon", new=AsyncMock(return_value=PIKA_CATALOG)),
        patch.object(poke, "pokemon_catalog_collection") as pcc,
    ):
        pcc.find = MagicMock(
            return_value=MagicMock(to_list=AsyncMock(return_value=[{"dex": 26, "name": "Raichu"}]))
        )
        uc.find_one = AsyncMock(return_value=user_doc)
        uc.update_one = AsyncMock(return_value=_UpdateResult(1, 1))
        asyncio.run(poke.evolve_pokemon(111, 25))
        filt = pcc.find.call_args.args[0]
        assert filt["enabled"] == {"$ne": False}
