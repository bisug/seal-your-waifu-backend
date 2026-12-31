from backend.core.utils import normalize_user_id, parse_user_id
from backend.services.global_bans import _normalize_id
from backend.services.roles import _coerce_user_id


def test_parse_user_id_returns_none_for_invalid_values():
    assert parse_user_id("42") == 42
    assert parse_user_id(-100) == -100
    assert parse_user_id("") is None
    assert parse_user_id(None) is None
    assert parse_user_id(["ignored"]) is None


def test_existing_wrappers_keep_their_invalid_and_zero_semantics():
    assert normalize_user_id("42") == 42
    assert normalize_user_id(["42", "99"]) == 42
    assert normalize_user_id([]) == 0
    assert normalize_user_id("bad") == 0

    assert _coerce_user_id("42") == 42
    assert _coerce_user_id(None) is None

    assert _normalize_id("42") == 42
    assert _normalize_id(0) is None
    assert _normalize_id("bad") is None
