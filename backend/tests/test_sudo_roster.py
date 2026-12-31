import asyncio
from unittest.mock import AsyncMock, patch

import backend.services.roles as roles_mod


def _run_get_sudo_records(db_sudos, sudo_users=None):
    with (
        patch.object(roles_mod, "sudo_collection") as sc,
        patch.object(roles_mod.config, "SUDO_USERS", sudo_users or []),
    ):
        sc.find.return_value.to_list = AsyncMock(return_value=db_sudos)
        return asyncio.run(roles_mod.get_sudo_records())


def test_owner_config_and_db_sources_are_merged_once():
    records = _run_get_sudo_records(
        [{"user_id": 300, "role": "uploader"}, {"user_id": "bad"}, {"user_id": 350}],
        sudo_users=[200, roles_mod.config.OWNER_ID],
    )

    by_id = {r["user_id"]: r for r in records}
    assert len(records) == 4
    # Owner is listed once even though they also appear in SUDO_USERS.
    assert by_id[roles_mod.config.OWNER_ID] == {
        "user_id": roles_mod.config.OWNER_ID,
        "role": roles_mod.OWNER_ROLE,
        "source": "owner",
        "is_owner": True,
    }
    assert by_id[200]["source"] == "config"
    assert by_id[300] == {
        "user_id": 300,
        "role": roles_mod.UPLOADER_ROLE,
        "source": "database",
        "is_owner": False,
    }
    # Unparseable user_id is dropped; missing role falls back to moderator.
    assert by_id[350] == {
        "user_id": 350,
        "role": roles_mod.MODERATOR_ROLE,
        "source": "database",
        "is_owner": False,
    }


def test_db_row_overrides_config_entry_for_same_user():
    records = _run_get_sudo_records([{"user_id": 200, "role": "uploader"}], sudo_users=[200])

    by_id = {r["user_id"]: r for r in records}
    assert by_id[200] == {
        "user_id": 200,
        "role": roles_mod.UPLOADER_ROLE,
        "source": "database",
        "is_owner": False,
    }


def test_records_are_sorted_by_role_rank_then_user_id():
    records = _run_get_sudo_records(
        [{"user_id": 500, "role": "uploader"}, {"user_id": 400, "role": None}],
        sudo_users=[300],
    )

    assert [(r["user_id"], r["role"]) for r in records] == [
        (roles_mod.config.OWNER_ID, roles_mod.OWNER_ROLE),
        (300, roles_mod.MODERATOR_ROLE),
        (400, roles_mod.MODERATOR_ROLE),
        (500, roles_mod.UPLOADER_ROLE),
    ]
