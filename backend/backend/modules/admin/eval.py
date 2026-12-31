import html
import io
import textwrap
import traceback
from contextlib import redirect_stdout

from cachetools import LRUCache
from pyrogram import enums, filters, types

from backend.bots.main import app
from backend.core.utils import handle_errors
from config import config

MAX_EVAL_NAMESPACES = 20
namespaces: LRUCache[int, dict] = LRUCache(maxsize=MAX_EVAL_NAMESPACES)
AUTHORIZED_USERS = [config.OWNER_ID]


def namespace_of(chat_id, message):
    if chat_id not in namespaces:
        namespaces[chat_id] = {
            "__builtins__": globals()["__builtins__"],
            "app": app,
            "config": config,
        }
    env = namespaces[chat_id]
    env["message"] = message
    env["user"] = message.from_user
    env["chat"] = message.chat
    return env


async def send_result(result, message: types.Message):
    if not result:
        return
    result = str(result)
    if len(result) > 2000:
        with io.BytesIO(str.encode(result)) as out_file:
            out_file.name = "output.txt"
            await message.reply_document(document=out_file)
    else:
        await message.reply_text(
            f'<pre language="python">{html.escape(result)}</pre>', parse_mode=enums.ParseMode.HTML
        )


def cleanup_code(code):
    if code.startswith("```") and code.endswith("```"):
        return "\n".join(code.split("\n")[1:-1])
    return code.strip("` \n")


@app.on_message(
    filters.command(["e", "ev", "eva", "eval", "x", "ex", "exe", "exec", "py"])
    & filters.user(AUTHORIZED_USERS)
)
@handle_errors
async def evaluate_or_execute(_, message: types.Message):

    from config import config as _cfg

    if _cfg.LOG_GROUP_ID and message.chat.id != _cfg.LOG_GROUP_ID:
        return await message.reply_text("❌ /eval is restricted to the log group.")
    content = message.text.split(None, 1)
    if len(content) < 2:
        return
    body = cleanup_code(content[1])
    env = namespace_of(message.chat.id, message)
    stdout = io.StringIO()
    to_compile = f"async def func():\n{textwrap.indent(body, '  ')}"
    from backend.services.audit import audit_record

    await audit_record(
        actor_id=message.from_user.id,
        action="eval.exec",
        target_type="chat",
        target_id=str(message.chat.id),
        summary="Owner executed /eval code",
        metadata={"code_len": len(body), "chat_id": message.chat.id},
        surface="bot",
    )
    try:
        exec(to_compile, env)
    except Exception as e:
        await send_result(f"{e.__class__.__name__}: {e}", message)
        return
    func = env["func"]
    try:
        with redirect_stdout(stdout):
            func_return = await func()
    except Exception:
        value = stdout.getvalue()
        await send_result(f"{value}{traceback.format_exc()}", message)
    else:
        value = stdout.getvalue()
        result = None
        if func_return is None:
            if value:
                result = f"{value}"
            else:
                try:
                    result = f"{eval(body, env)!r}"
                except Exception:
                    pass
        else:
            result = f"{value}{func_return}"
        if result:
            await send_result(result, message)
        elif value:
            await send_result(value, message)


@app.on_message(filters.command("clearlocals") & filters.user(AUTHORIZED_USERS))
@handle_errors
async def clear_locals(_, message: types.Message):
    global namespaces
    if message.chat.id in namespaces:
        del namespaces[message.chat.id]
    await message.reply_text("Cleared locals for this chat.", parse_mode=enums.ParseMode.HTML)
