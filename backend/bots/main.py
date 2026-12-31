from bots.base import SealClient
from config import config

app = SealClient(name="MainBot", bot_token=config.TOKEN)
