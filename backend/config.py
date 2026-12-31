from __future__ import annotations

from pathlib import Path
from typing import Annotated

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

_ENV_FILE = Path(__file__).resolve().parent / ".env"


class Config(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=_ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",
    )

    TOKEN: str = ""
    SUB_TOKEN: str = ""
    BOT_USERNAME: str = "SealYourWaifuBot"
    BOT_ID: int | None = None
    BOT_NAME: str = "SEAL YOUR WAIFU"
    GAME_BOT_USERNAME: str | None = None

    API_ID: int = 0
    API_HASH: str = ""

    MONGO_URL: str = ""

    OWNER_ID: int = 0

    SUDO_USERS: Annotated[list[int], NoDecode] = Field(default_factory=list)

    MAIN_GROUP_ID: int = -1002429397912
    GALLERY_CHANNEL_ID: int = -1003925872981
    LOG_GROUP_ID: int = -1002913644675

    SUPPORT_CHAT: str = "TNJBotSupport"
    UPDATE_CHAT: str = "SEAL_UPDATE"

    PHOTO_URL: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["https://files.catbox.moe/2hsawz.jpg"]
    )

    IMGBB_API_KEY: str = ""
    CATBOX_UPLOAD_URL: str = "https://catbox.moe/user/api.php"
    IMGBB_UPLOAD_URL: str = "https://api.imgbb.com/1/upload"
    UPLOAD_TIMEOUT_SECONDS: float = Field(default=60.0, gt=0)
    UPLOAD_MAX_SIZE_MB: int = Field(default=10, gt=0)
    DMCA_CONTACT: str = ""

    WEB_APP_URL: str = ""
    MINI_APP_SHORT_NAME: str = "app"
    API_VERSION_PREFIX: str = "v1_7b82"

    # Telegram Login (OpenID Connect), credentials from BotFather's Login Widget section.
    TELEGRAM_LOGIN_CLIENT_ID: str = ""
    TELEGRAM_LOGIN_CLIENT_SECRET: str = ""
    TELEGRAM_LOGIN_REDIRECT_URI: str = ""

    LOG_LEVEL: str = "INFO"
    LOG_FORMAT: str = "text"
    # Ephemeral (self-expiring) per-user notices via Bot API 10.2 / kurigram
    # 2.2.26+. Disable to fall back to persistent replies everywhere.
    EPHEMERAL_MESSAGES: bool = True
    # Rich messages (structured blocks/tables, Bot API 10.2/10.3). Disable to
    # always use the plain HTML rendering.
    RICH_MESSAGES: bool = True
    LOG_DIR: str = "logs"
    LOG_FILE: str = "seal-bot.log"
    LOG_FILE_ENABLED: bool = False
    LOG_MAX_BYTES: int = 10 * 1024 * 1024
    LOG_BACKUP_COUNT: int = 5
    LOG_UTC: bool = True

    RESOURCE_MONITOR_ENABLED: bool = True
    RESOURCE_CHECK_INTERVAL_SECONDS: float = 60.0
    RESOURCE_MEMORY_SOFT_LIMIT_MB: int = 0
    RESOURCE_MEMORY_HARD_LIMIT_MB: int = 0
    RESOURCE_MIN_AVAILABLE_MB: int = 0
    RESOURCE_GC_COOLDOWN_SECONDS: float = 120.0
    RESOURCE_TASK_SOFT_LIMIT: int = 500
    RESOURCE_SHUTDOWN_TIMEOUT_SECONDS: float = 10.0
    RESOURCE_CACHE_PURGE_BATCH_SIZE: int = 100
    CACHE_OPERATION_TIMEOUT_SECONDS: float = Field(default=3.0, gt=0)

    @field_validator("SUDO_USERS", mode="before")
    @classmethod
    def _parse_sudo_users(cls, v):
        if isinstance(v, str):
            return [int(i.strip()) for i in v.split(",") if i.strip().isdigit()]
        return v

    @field_validator("PHOTO_URL", mode="before")
    @classmethod
    def _parse_photo_url(cls, v):
        if isinstance(v, str):
            return [url.strip() for url in v.split(",") if url.strip()]
        return v


config = Config()
