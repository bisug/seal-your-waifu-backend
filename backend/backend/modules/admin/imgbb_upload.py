from pyrogram import enums, filters, types

from backend import uploader_filter
from backend.bots.main import app
from backend.core.logging import get_logger
from backend.core.utils import handle_errors, reply_media_dynamic
from backend.services.uploads import remove_temp_file, temp_download_dir
from backend.services.waifu import upload_media_safely

LOGGER = get_logger(__name__)


@app.on_message(filters.command("tgm") & uploader_filter)
@handle_errors
async def tgm_cmd(_, message: types.Message) -> None:
    target_msg = message.reply_to_message if message.reply_to_message else message
    if not (
        target_msg.photo
        or getattr(target_msg, "video", None)
        or getattr(target_msg, "animation", None)
        or getattr(target_msg, "document", None)
    ):
        await message.reply_text(
            "❌ <b>Please send or reply to an image or video with this command.</b>",
            parse_mode=enums.ParseMode.HTML,
        )
        return
    status_msg = await message.reply_text(
        "⏳ <b>Uploading media...</b>", parse_mode=enums.ParseMode.HTML
    )
    file_path = None
    try:
        file_path = await target_msg.download(file_name=temp_download_dir("tgm") + "/")
        remote_url = await upload_media_safely(file_path)
        if remote_url:
            await status_msg.delete()
            await reply_media_dynamic(
                message,
                remote_url,
                caption=f"✅ <b>Media uploaded.</b>\n🔗 <code>{remote_url}</code>",
                parse_mode=enums.ParseMode.HTML,
            )
        else:
            await status_msg.edit_text(
                "❌ <b>Failed to securely host the media on Catbox or ImgBB.</b>",
                parse_mode=enums.ParseMode.HTML,
            )
    except Exception as e:
        LOGGER.error(f"Error in tgm_cmd: {e}")
        await status_msg.edit_text(
            "❌ <b>An error occurred during upload.</b>", parse_mode=enums.ParseMode.HTML
        )
    finally:
        remove_temp_file(file_path)
