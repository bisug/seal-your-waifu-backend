from unittest.mock import MagicMock, patch

from backend.modules.economy import shop


def test_shop_price_uses_role_discount():
    with (
        patch.object(shop, "SHOP_CHARACTER_PRICE", 100),
        patch.object(shop, "apply_role_discount", MagicMock(return_value=(97, 3))) as discount,
    ):
        assert shop.shop_price(7) == 97

    discount.assert_called_once_with(7, 100)
