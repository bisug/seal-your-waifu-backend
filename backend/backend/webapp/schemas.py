from pydantic import BaseModel, Field


class StatsModel(BaseModel):
    level: int = 0
    xp: int = 0
    xp_current: int = 0
    xp_needed: int = 100
    streak: int = 0
    points: int = 0
    badges: list[str] = Field(default_factory=list)
    total_characters: int = 0
    unique_characters: int = 0
    total_available_characters: int = 0
    collection_percent: float = 0.0
    rank: int = 0
    percentile: float = 0.0
    pass_type: str = "free"
    incubation_slots: int = 1
    active_incubations: int = 0


class EggModel(BaseModel):
    id: str | None = None
    tier: str
    name: str
    status: str
    is_corrupted: bool
    hatch_time: str | None = None
    remaining_mins: int | None = None
    base_wait_min: int | None = None
    wait_min: int | None = None
    incubation_pass_type: str | None = None
    sell_price: int | None = None
    purify_price: int | None = None


class AchievementModel(BaseModel):
    id: str
    name: str
    icon: str


class TitlesModel(BaseModel):
    current: str = "Rookie"
    all: list[str] = Field(default_factory=lambda: ["Rookie"])


class UserProfileResponse(BaseModel):
    id: int
    first_name: str = "User"
    last_name: str | None = None
    username: str | None = None
    avatar: str | None = None
    is_sudo: bool = False
    terms_accepted: bool = False
    role: str | None = None
    role_label: str | None = None
    role_tag: str | None = None
    role_symbol: str | None = None
    is_staff: bool = False
    can_upload: bool = False
    can_edit_character: bool = False
    upload_reward: dict[str, int] | None = None
    role_perks: dict[str, int] = Field(default_factory=dict)
    role_benefits: list[str] = Field(default_factory=list)
    balance: int = 0
    stats: StatsModel
    achievements: list[AchievementModel] = Field(default_factory=list)
    titles: TitlesModel
    eggs: list[EggModel] = Field(default_factory=list)
    pokemon: list[dict] = Field(default_factory=list)
    current_pokemon: dict | None = None


class PokemonCatalogItem(BaseModel):
    dex: int
    name: str
    types: list[str] = Field(default_factory=list)
    img: str | None = None
    shiny_img: str | None = None
    cry: str | None = None
    base_stats: dict = Field(default_factory=dict)
    base_total: int = 0
    height_dm: int | None = None
    weight_hg: int | None = None
    abilities: list[dict] = Field(default_factory=list)
    moves: list[str] = Field(default_factory=list)
    desc: str | None = None
    flavor_text: str | None = None
    growth_rate: str | None = None
    gender_rate: int | None = None
    capture_rate: int | None = None
    base_happiness: int | None = None
    egg_groups: list[str] = Field(default_factory=list)
    evolves_from: int | None = None
    evolution_chain: list[int] = Field(default_factory=list)
    is_legendary: bool = False
    is_mythical: bool = False
    generation: str | None = None


class PokemonCatalogResponse(BaseModel):
    total: int
    page: int
    items: list[PokemonCatalogItem]


class CharacterModel(BaseModel):
    id: str
    name: str
    anime: str
    img_url: str
    count: int | None = 1
    owned: bool | None = False


class PaginatedResponse(BaseModel):
    total: int
    page: int
    items: list[CharacterModel]


class QuestModel(BaseModel):
    id: str
    name: str
    description: str
    icon: str
    symbol: str | None = "✦"
    progress: int
    target: int
    reward_xp: int
    reward_shards: int | None = 0
    claimed: bool
    locked: bool = False


class QuestsResponse(BaseModel):
    daily: list[QuestModel]
    weekly: list[QuestModel]
    pass_type: str = "free"
    pass_: list[QuestModel] = Field(default_factory=list, alias="pass")


class TradeOffer(BaseModel):
    id: str
    sender_id: int
    sender_name: str
    receiver_id: int
    receiver_name: str
    sender_char: CharacterModel
    receiver_char: CharacterModel
    status: str


class MarriageModel(BaseModel):
    partner_id: int
    partner_name: str
    partner_avatar: str | None = None
    married_at: str


class ReferralModel(BaseModel):
    referred_id: int
    referred_name: str
    rewarded: bool


class ReferralStatsModel(BaseModel):
    invited_count: int = 0
    tracked_count: int = 0
    earned_shards: int = 0
    referrer_reward_shards: int
    referrer_reward_xp: int
    referred_reward_shards: int


class BattleStatsModel(BaseModel):
    total_battles: int = 0
    wins: int = 0
    losses: int = 0
    win_rate: float = 0.0
