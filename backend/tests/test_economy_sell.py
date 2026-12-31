from backend.core.constants import SELL_CHARACTER_PRICE
from backend.modules.economy.sell import get_sell_price, get_sell_price_details


def test_sell_price_is_fixed_for_every_character():
    assert get_sell_price() == SELL_CHARACTER_PRICE
    assert get_sell_price_details() == (SELL_CHARACTER_PRICE, 0)


def test_sell_price_applies_role_bonus():
    from unittest.mock import patch

    with patch(
        "backend.modules.economy.sell.apply_role_bonus",
        return_value=(SELL_CHARACTER_PRICE + 10, 10),
    ) as bonus:
        assert get_sell_price_details(7) == (SELL_CHARACTER_PRICE + 10, 10)

    bonus.assert_called_once_with(7, SELL_CHARACTER_PRICE, "sell_bonus_percent")
