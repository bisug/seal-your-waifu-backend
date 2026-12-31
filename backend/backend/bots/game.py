from backend.bots.base import SealClient
from config import config

game_bot = SealClient(
    name="GameBot",
    bot_token=config.SUB_TOKEN,
    module_pkg="backend.gamebot",
    module_list_attr="GAMEBOT_MODULES",
)
