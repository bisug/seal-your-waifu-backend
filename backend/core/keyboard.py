from pyrogram import enums, types

from config import config


def make_button(
    text: str,
    callback_data: str | None = None,
    url: str | None = None,
    web_app: types.WebAppInfo | None = None,
    switch_inline_query_current_chat: str | None = None,
    style: enums.ButtonStyle = enums.ButtonStyle.DEFAULT,
) -> types.InlineKeyboardButton:
    return types.InlineKeyboardButton(
        text=text,
        callback_data=callback_data,
        url=url,
        web_app=web_app,
        switch_inline_query_current_chat=switch_inline_query_current_chat,
        style=style,
    )


class KeyboardBuilder:
    def __init__(self):
        self.keyboard = []

    def add_button(self, text: str, **kwargs):
        self.keyboard.append([make_button(text=text, **kwargs)])
        return self

    def add_row(self, *buttons: types.InlineKeyboardButton):

        self.keyboard.append(list(buttons))
        return self

    def build(self) -> types.InlineKeyboardMarkup:
        return types.InlineKeyboardMarkup(self.keyboard)


def get_webapp_button(
    is_private: bool = True, path: str | None = None
) -> types.InlineKeyboardButton:

    url = f"{config.WEB_APP_URL}{path}" if path else config.WEB_APP_URL
    if is_private:
        return make_button(
            "Open Mini App",
            web_app=types.WebAppInfo(url=url),
            style=enums.ButtonStyle.SUCCESS,
        )
    else:
        app_name = config.MINI_APP_SHORT_NAME
        bot_usr = config.BOT_USERNAME
        if bot_usr:
            app_link = f"https://t.me/{bot_usr}/{app_name}"
            if path:
                app_link += f"?startapp={path.replace('#', '')}"
            return make_button(
                "Open Mini App",
                url=app_link,
                style=enums.ButtonStyle.SUCCESS,
            )

        return make_button(
            "Open Mini App",
            url=url,
            style=enums.ButtonStyle.SUCCESS,
        )


def get_paginated_keyboard(
    page: int,
    total_pages: int,
    callback_prefix: str,
    user_id: int,
    is_private: bool = True,
    webapp_path: str | None = None,
) -> types.InlineKeyboardMarkup:

    builder = KeyboardBuilder()

    nav_row = []
    if total_pages > 1:
        if page > 0:
            nav_row.append(
                types.InlineKeyboardButton(
                    "⬅️ Prev", callback_data=f"{callback_prefix}:p:{page - 1}:{user_id}"
                )
            )
        if page < total_pages - 1:
            nav_row.append(
                types.InlineKeyboardButton(
                    "Next ➡️", callback_data=f"{callback_prefix}:n:{page + 1}:{user_id}"
                )
            )
    if nav_row:
        builder.add_row(*nav_row)

    builder.add_row(get_webapp_button(is_private, path=webapp_path))
    return builder.build()
