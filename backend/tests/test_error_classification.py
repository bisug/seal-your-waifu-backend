from pyrogram import errors

from backend.core.constants import PERMISSION_DENIED_ERRORS


def test_permission_denied_tuple_covers_write_denials():

    for name in ("ChatWriteForbidden", "ChatAdminRequired", "ChannelPrivate"):
        cls = getattr(errors, name)
        assert issubclass(cls, PERMISSION_DENIED_ERRORS), (
            f"{name} is no longer covered by PERMISSION_DENIED_ERRORS; "
            "it would fall through to the ERROR-level BadRequest handler"
        )


def test_permission_denied_tuple_covers_legacy_classes():
    for name in ("Forbidden", "Unauthorized"):
        cls = getattr(errors, name)
        assert issubclass(cls, PERMISSION_DENIED_ERRORS)


def test_permission_denied_tuple_is_not_broad():

    for name in ("BadRequest", "FloodWait", "SlowmodeWait", "MessageNotModified"):
        cls = getattr(errors, name)
        assert not issubclass(cls, PERMISSION_DENIED_ERRORS)


def test_message_ids_empty_is_bad_request():

    assert issubclass(errors.MessageIdsEmpty, errors.BadRequest)
