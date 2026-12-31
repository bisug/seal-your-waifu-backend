import time

from pyrogram import filters

StartTime = time.time()


def _sudo_check(_, __, message):
    if not message.from_user:
        return False
    from backend.services.roles import moderator

    return moderator(message.from_user.id)


sudo_filter = filters.create(_sudo_check)


def _uploader_check(_, __, message):
    if not message.from_user:
        return False
    from backend.services.roles import can_upload

    return can_upload(message.from_user.id)


uploader_filter = filters.create(_uploader_check)
