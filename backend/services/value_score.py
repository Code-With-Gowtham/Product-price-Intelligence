"""Value score: how good a buy a product is, from customer ratings, price and discount together.

value = 50% quality + 30% price + 20% discount, each from 0 to 100.

- Quality: the store's customer rating, pulled towards the usual rating when few people have rated it
  (a Bayesian average), so 5.0 from 3 people does not beat 4.4 from 5,000. It is customer opinion, not a test.
- Price: against the middle price of similar products (the same kind of product in the same results);
  per kg or litre for groceries. With too few similar products it stays neutral.
- Discount: the discount NEXBUY could check (see price_check). An unchecked one counts for half.

A product with too few ratings gets no score, never a guessed one.
"""
import re
from collections import defaultdict
from functools import lru_cache
from math import log2
from statistics import median

from .deals import section_for
from .price_tracking import is_buyable
from .product_matching import _FOOD_SECTIONS, _head
from .unit_price import unit_price

WEIGHTS = {"quality": 0.5, "price": 0.3, "discount": 0.2}
USUAL_RATING = 4.1   # the average of the store ratings NEXBUY has saved
PULL = 50            # as strong as this many ratings at the usual rating
MIN_RATINGS = 10     # fewer than this and there is no score
LOW, HIGH = 3.5, 4.7  # nine in ten products fall between these: 0 and 100 points
FULL_DISCOUNT = 50   # percent; a bigger claim earns nothing extra
MIN_SIMILAR = 5      # priced products needed before "cheaper than similar products" means something

# Kinds that share a section but not a price level: a mouse pad is not a cheap mouse, nor ordinary rice a cheap
# basmati. The first that fits counts, so "Mouse Pad" comes before "Mouse". The last two read the whole title.
_KINDS = [(kind, re.compile(rf"\b(?:{words})s?\b", re.IGNORECASE)) for kind, words in (
    ("combo", r"combo|\d in 1"), ("mouse pad", r"mouse ?pad|mouse ?mat|desk ?mat|gaming ?pad"), ("mouse", "mouse|mice"),
    ("cover", "cover|case|skin|protector|guard|glass"), ("keyboard", "keyboard"), ("stand", "stand|holder|mount|riser"),
    ("sleeve", "sleeve|pouch"), ("bag", "bag|backpack"), ("cooling", "cooler|cooling pad"),
    ("power", "charger|adapter|adaptor|cable|cord|hub|dock"), ("cleaning", "cleaner|cleaning|brush"),
    ("table", "table|desk"), ("watch", "watch|watche"), ("wallet", "wallet|belt|cap|purse"))]
_TITLE_KINDS = {"Rice": ("basmati", re.compile(r"\bbasmati\b", re.IGNORECASE)),
                "Laptops": ("gaming", re.compile(r"\b(?:gaming|rtx|tuf|rog)\b", re.IGNORECASE))}


@lru_cache(maxsize=20_000)
def _kind(name: str, category: str | None) -> tuple[str, str]:
    """What a product is compared with: its section, and its kind within it."""
    section = section_for(name, category)
    if section in _TITLE_KINDS:
        kind, pattern = _TITLE_KINDS[section]
        return section, kind if pattern.search(name) else ""
    if section in _FOOD_SECTIONS:
        return section, ""
    head = _head(name)
    return section, next((kind for kind, pattern in _KINDS if pattern.search(head)), "")


def _clamp(points: float) -> float:
    return max(0.0, min(points, 100.0))


def fair_rating(rating: float | None, count: int | None) -> float | None:
    """The rating after allowing for how many people gave it."""
    if not rating:
        return None
    votes = count or 1
    return round((USUAL_RATING * PULL + rating * votes) / (PULL + votes), 2)


def _price_points(price: float, usual: float | None) -> float:
    """50 at the usual price, 100 at half of it, 0 at double."""
    return _clamp(50 - 50 * log2(price / usual)) if usual else 50.0


def _discount_points(check: dict | None) -> float:
    if not check:
        return 0.0
    percent = check["claimed"] / 2 if check["verdict"] == "unchecked" else check["checked"] or 0
    return _clamp(percent / FULL_DISCOUNT * 100)


def add_value_scores(items: list[dict], group_key: str | None = None) -> list[dict]:
    """Give each item "fair_rating" and "value" (None without enough ratings or a price).

    items need price_check's "check" already. Items are compared with similar ones in the same list, or, with
    group_key, in the same group of it.
    """
    similar, keys = defaultdict(list), []
    for item in items:
        price, name = item.get("selling_price"), item.get("name") or ""
        (section, kind), unit = _kind(name, item.get("category")), None
        if section in _FOOD_SECTIONS:
            unit = unit_price(price, item.get("quantity"), name)
            price = unit[0] if unit else None  # a pack of unknown size can't be compared by price
        key = (item.get(group_key) if group_key else None, section, kind, unit[1] if unit else None)
        keys.append((key, price))
        if price and price > 0 and is_buyable(item.get("availability")):
            similar[key].append(price)
    for item, (key, price) in zip(items, keys):
        item["fair_rating"] = fair = fair_rating(item.get("rating"), item.get("rating_count"))
        item["value"] = None
        if fair is None or (item.get("rating_count") or 0) < MIN_RATINGS or not item.get("selling_price"):
            continue
        usual = median(similar[key]) if price and len(similar[key]) >= MIN_SIMILAR else None
        points = {"quality": _clamp((fair - LOW) / (HIGH - LOW) * 100), "price": _price_points(price, usual),
                  "discount": _discount_points(item.get("check"))}
        item["value"] = {
            "score": round(sum(WEIGHTS[part] * points[part] for part in WEIGHTS)),
            **{part: round(value) for part, value in points.items()},
            "below_similar": round((1 - price / usual) * 100) if usual else None,  # negative: costs more
        }
    return items
