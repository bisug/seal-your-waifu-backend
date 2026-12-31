from pyrogram import errors

PERMISSION_DENIED_ERRORS = (
    errors.Forbidden,
    errors.Unauthorized,
    errors.ChatWriteForbidden,
    errors.ChatAdminRequired,
    errors.ChannelPrivate,
)


MAX_FLOOD_WAIT_SECONDS = 60


LEVEL_BUY_SHARD_COST = 10_000
SHOP_LIMIT = 50
SHOP_CHARACTER_PRICE = 50_000
SELL_CHARACTER_PRICE = 50


CORRUPTED_EGG_CHANCE = 5
EGG_TIERS = frozendict(
    {
        "common": {
            "name": "Common Egg",
            "chance": 58.0,
            "wait_min": 4,
            "rank": 0,
        },
        "gold": {
            "name": "Golden Egg",
            "chance": 30.0,
            "wait_min": 20,
            "rank": 1,
        },
        "void": {
            "name": "Void Egg",
            "chance": 8.5,
            "wait_min": 75,
            "rank": 2,
        },
        "rare": {
            "name": "Rare Egg",
            "chance": 2.4,
            "wait_min": 120,
            "rank": 3,
        },
        "legendary": {
            "name": "Legendary Egg",
            "chance": 0.9,
            "wait_min": 240,
            "rank": 4,
        },
        "celestial": {
            "name": "Celestial Egg",
            "chance": 0.2,
            "wait_min": 420,
            "rank": 5,
        },
    }
)

METRIC_ORDER = ["harem", "shards", "level", "guesses", "games"]
METRICS = frozendict(
    {
        "harem": {"label": "Harem", "field": "char_count", "icon": "◈"},
        "shards": {"label": "Coins", "field": "balance", "icon": "🪙"},
        "level": {"label": "Level", "field": "xp", "icon": "◉"},
        "guesses": {"label": "Guesses", "field": "guess_count", "icon": "◎"},
        "games": {"label": "Game Wins", "field": "gamebot_wins", "icon": "🎮"},
    }
)
