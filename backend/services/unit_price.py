"""Price per kg or per litre, so packs of different sizes can be compared fairly."""
import re

from .deals import section_for
from .product_matching import _FOOD_SECTIONS, listing_quantity, parse_quantity

# Kitchen items named after a food: a rice cooker's "1.8 L" is its capacity, not a pack size.
_KITCHENWARE_RE = re.compile(r"\b(cookers?|makers?|machines?|mugs?|dispensers?|frothers?|grinders?|kettles?|tumblers?|"
                             r"flasks?|containers?|canisters?)\b", re.IGNORECASE)


def unit_price(price: float | None, quantity: str | None, name: str) -> tuple[float, str] | None:
    """(57.6, "kg") for ₹288 for 5 kg. Groceries only: a laptop's "1.3 kg" is its weight. None when the size is unknown."""
    if not price or price <= 0 or section_for(name) not in _FOOD_SECTIONS or _KITCHENWARE_RE.search(name):
        return None
    if quantity and not parse_quantity(quantity):
        return None  # "Silver": a colour in the size field, so a weight in the title is not a pack size
    parsed = listing_quantity(quantity, name)
    if not parsed or parsed[1] not in ("g", "ml") or parsed[0] * parsed[2] <= 0:
        return None
    return round(price / (parsed[0] * parsed[2]) * 1000, 2), "kg" if parsed[1] == "g" else "L"


def add_unit_prices(items: list[dict]) -> list[dict]:
    """Give each search result its "unit_price": {"value": 57.6, "unit": "kg"}, or None."""
    for item in items:
        found = unit_price(item.get("selling_price"), item.get("quantity"), item.get("name") or "")
        item["unit_price"] = {"value": found[0], "unit": found[1]} if found else None
    return items
