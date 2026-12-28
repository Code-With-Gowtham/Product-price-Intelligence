"""Deals page: the biggest discounts among prices NEXBUY has already recorded.

Built only from the price_history table, so opening the Deals page never calls the store API.
"""
import re
from datetime import datetime, timedelta, timezone

from sqlalchemy import func
from sqlalchemy.orm import Session

from ..models import PriceHistory, Product
from ..utils.times import utc_iso
from .cities import seen_in
from .price_tracking import PRICE_MAX_AGE_DAYS, is_buyable
from .product_matching import _STORAGE_RE, _head, _words, is_accessory

DEAL_MAX_AGE_DAYS = PRICE_MAX_AGE_DAYS
MAX_DEALS = 1000

# Checked in this order: "OnePlus Nord Buds" is an earbud before it can look like a phone,
# "Jaggery Atta Cookies" are cookies before they can look like atta, and
# "Hunza Tea ... Atta" is atta before it can look like tea.
SECTIONS: list[tuple[str, tuple[str, ...]]] = [
    ("Earbuds & headphones", ("earbud", "earbuds", "buds", "tws", "earphone", "earphones", "headphone", "headphones",
                              "headset", "neckband", "airpods", "airdopes")),
    ("Smartwatches", ("smartwatch", "smart watch", "fitness band", "smart band")),
    ("Laptops", ("laptop", "notebook", "chromebook", "macbook", "ideapad", "vivobook", "thinkpad", "zenbook", "omnibook")),
    ("Mobiles", ("smartphone", "mobile phone", "iphone", "5g phone", "galaxy s", "galaxy a", "galaxy m", "redmi note")),
    ("Biscuits & cookies", ("biscuit", "biscuits", "cookie", "cookies", "rusk", "cracker", "crackers", "wafer", "wafers",
                            "brownie", "brittle")),
    ("Snacks", ("chips", "namkeen", "snack", "snacks", "popcorn", "bhujia", "makhana", "trail mix")),
    ("Atta & flour", ("atta", "aata", "flour", "maida", "suji", "sooji", "besan")),
    ("Rice", ("rice", "basmati", "sona masoori")),
    ("Coffee & tea", ("coffee", "nescafe", "nescafé", "bru", "espresso", "tea", "chai")),
    ("Milk & dairy", ("milk", "curd", "dahi", "paneer", "butter", "cheese", "ghee", "yogurt", "lassi")),
    ("Cooking essentials", ("oil", "salt", "sugar", "masala", "dal", "jaggery", "spices")),
]
ACCESSORIES = "Accessories"
FASHION = "Fashion"
SHOES = "Shoes & footwear"
FEATURED = (FASHION, SHOES, ACCESSORIES)  # always shown on the Deals page, even before any deal is recorded
# Tech accessories (laptop stands, phone cases) and fashion accessories (watches, wallets, jewellery).
_ACCESSORY_RE = re.compile(r"\b(bag|backpack|sleeve|stand|cover|case|skin|charger|cable|adapter|mouse|keyboard|"
                           r"cooling pad|screen guard|tempered glass|strap|wallet|belt|sunglass|sunglasses|handbag|"
                           r"purse|clutch|cap|hat|jewellery|jewelry|necklace|earring|earrings|bracelet|bangle|bangles|"
                           r"pendant|anklet|watch|watches|scarf|stole|tie)s?\b", re.IGNORECASE)
_SHOES_RE = re.compile(r"\b(shoe|shoes|sneaker|sneakers|sneake|sandal|sandals|slipper|slippers|flip[- ]?flops?|floaters?|"
                       r"boots?|loafers?|heels|crocs|clogs|footwear|mojaris?|juttis?|chappals?|slides?|sliders|flats|casuals|studs|"
                       r"bellies|wedges|mules|stilettos?|kolhapuris?|lace-?up|chunky sole|casual shoes?)\b", re.IGNORECASE)
# Tech words that keep a "sleeve" or "cover" an accessory even when it shares a word with clothing.
_TECH_RE = re.compile(r"\b(laptop|macbook|phone|mobile|iphone|tablet|ipad|kindle|camera|webcam|console|controller)\b", re.IGNORECASE)
# Shoe-care products: "Shoe Polish", "Shoe Rack", "Insoles for Shoes" (but "Lace Sneakers" are shoes).
_SHOE_CARE_RE = re.compile(r"\b(polish|cleaner|rack|deodori[sz]er|horn|stretcher)\b|^\W*(insoles?|shoe ?laces?)\b", re.IGNORECASE)
_SHOE_TAIL_RE = re.compile(r"\b(men|women|boys|girls|kids)'?s?\s+casual\s*$", re.IGNORECASE)  # "BERSACHE Men Casual"
_FASHION_RE = re.compile(r"\b(t-?shirts?|tees?|shirts?|jeans|trousers|pants|chinos|kurtas?|kurtis?|sarees?|saris?|"
                         r"dress|dresses|tops?|jackets?|hoodies?|sweatshirts?|sweaters?|shorts|leggings|joggers|"
                         r"track ?pants|lehengas?|dupattas?|blazers?|cardigans?|pyjamas?|pajamas?|nightwear|"
                         r"innerwear|briefs|boxers|trunks|vests?|socks|ethnic wear|co-?ord set|half sleeves?|full sleeves?|round neck|"
                         r"crew neck|v-neck|polo|oversized|palazzos?)\b", re.IGNORECASE)
_PATTERNS = [(name, re.compile(r"\b(" + "|".join(re.escape(word) for word in words) + r")\b", re.IGNORECASE))
             for name, words in SECTIONS]
_CATEGORY_SECTIONS = {"mobiles": "Mobiles", "laptops": "Laptops", "wearables": "Smartwatches",
                      "dairy": "Milk & dairy", "beverages": "Coffee & tea", "snacks": "Snacks"}
OTHER = "More deals"


# What a product goes with is not what it is: "iPhone 16 ... Works with AirPods" is a phone, not earbuds.
_WORKS_WITH_RE = re.compile(r"\b(?:works?|compatible)\s+with\b[^;|.]*", re.IGNORECASE)
# Specifications decide where the words alone mislead: "Backlit Keyboard" in a laptop's title, a phone that never says "phone".
_LAPTOP_SPECS_RE = re.compile(r"\b(?:laptop|notebook)\b.*\b(?:ram|ssd|ddr\d)\b|\b(?:ram|ssd|ddr\d)\b.*\b(?:laptop|notebook)\b", re.IGNORECASE)
_PHONE_SPECS_RE = re.compile(r"\b\d+\s?GB\b.*(?:\b5G\b|\bmAh\b|\d{4}mAh|\d+\s?MP\b)|\b(?:4G|5G)\b.*\b\d+\s?GB\b", re.IGNORECASE)
_NOT_PHONE_RE = re.compile(r"\b(?:tablet|tab|ipad|router|hotspot|dongle|watch|power ?bank|pen ?drive|ssd|laptop|monitor|tv)\b", re.IGNORECASE)
_LAPTOP_TABLE_RE = re.compile(r"\blaptop (?:table|desk|tray|cooler|cooling)\b", re.IGNORECASE)
_GADGET_KIT_RE = re.compile(r"\b(?:cleaning (?:kit|brush|cloth)|organi[sz]er)\b", re.IGNORECASE)


def section_for(name: str, category: str | None = None) -> str:
    name = _WORKS_WITH_RE.sub(" ", name or "")
    text = name
    if _GADGET_KIT_RE.search(_head(text)) and _TECH_RE.search(text):
        return ACCESSORIES  # "Electronic Cleaning Kit ... for Laptop, Mobile, Earbuds"
    if (_SHOES_RE.search(text) or _SHOE_TAIL_RE.search(text)) and not _SHOE_CARE_RE.search(text) \
            and not _TECH_RE.search(text):
        return SHOES  # sneakers, sandals, slippers (a "Webcam Cover Slider" is not a shoe)
    if _FASHION_RE.search(text) and not _TECH_RE.search(text):
        return FASHION  # "Half Sleeve T-Shirt", "Tie & Dye Kurta" are clothes, not accessories
    if _LAPTOP_TABLE_RE.search(_head(text)):
        return ACCESSORIES
    if _LAPTOP_SPECS_RE.search(text) and re.search(r"\d\s?GB\b", text, re.IGNORECASE) and not is_accessory({"name": name}, ""):
        return "Laptops"
    food_pack = re.search(r"\b(tea|coffee|sugar|rice|atta|flour|chips|snacks?)\b", text, re.IGNORECASE)
    if not food_pack and (is_accessory({"name": name}, "") or (_ACCESSORY_RE.search(name or "") and not re.search(
            r"\b(smart ?watch|earbuds?|tws|laptop with|notebook\b.*\bram)\b", name or "", re.IGNORECASE))):
        return ACCESSORIES  # laptop stands, phone cases, mouse pads, watches, wallets
    if _FASHION_RE.search(text):
        return FASHION  # t-shirts, jeans, kurtas, sarees
    for section, pattern in _PATTERNS:
        if pattern.search(name or ""):
            return section
    if _PHONE_SPECS_RE.search(text) and not _NOT_PHONE_RE.search(text):
        return "Mobiles"  # "OnePlus N6 | 4GB+128GB | ... 8000mAh Battery"
    return _CATEGORY_SECTIONS.get((category or "").strip().lower(), OTHER)


def _model_key(deal: dict) -> tuple:
    """Brand, model words and storage without the colour, so "iPhone 17 (Sage, 256 GB)" and
    "Apple iPhone 17 (256 GB, Black)" are one model."""
    brand = (deal.get("brand") or "").strip().casefold()
    name = deal.get("name") or ""
    words = frozenset(word for word in _words(_head(name)) if word != brand)
    storage = frozenset(v.lower() + u.lower() for v, u in _STORAGE_RE.findall(name))
    return brand, words, storage


def _one_per_model(deals: list[dict]) -> list[dict]:
    """Keep only the best deal for each model: the list is already sorted best first, so a later
    colour of the same model (on any store) is dropped instead of filling the page with repeats."""
    kept: list[dict] = []
    seen: dict[tuple, list[str]] = {}  # (model words, storage) -> brands already kept
    for deal in deals:
        brand, words, storage = _model_key(deal)
        if not words:
            kept.append(deal)
            continue
        bucket = seen.setdefault((words - {brand}, storage), [])
        if any(not brand or not other or other == brand for other in bucket):
            continue
        bucket.append(brand)
        kept.append(deal)
    return kept


def top_deal(deals: list[dict]) -> dict | None:
    """The home page deal: one whose saving NEXBUY has seen itself, not the biggest claim off an MRP.

    First choice is the biggest fall from the highest price recorded for that listing, at its lowest price now.
    Without one, the biggest discount whose MRP was checked, and None when nothing has been checked.
    """
    trusted = [deal for deal in deals if deal["check"] and deal["check"]["verdict"] == "confirmed"
               and deal["check"]["advice"]["action"] not in ("stale", "out_of_stock", "switch", "wait")]
    fallen = [deal for deal in trusted if deal["check"]["advice"]["action"] == "buy"]
    if fallen:
        best = max(fallen, key=lambda deal: deal["check"]["advice"]["difference"] / deal["check"]["advice"]["price"])
        past = best["check"]["advice"]
        return {**best, "kind": "price_drop", "was": past["price"], "was_at": past["at"],
                "drop_percent": round(past["difference"] / past["price"] * 100)}
    return {**trusted[0], "kind": "checked_discount"} if trusted else None  # deals are sorted by discount


def build_deals(db: Session, city: str | None = None) -> dict:
    cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=DEAL_MAX_AGE_DAYS)
    latest_ids = (
        db.query(func.max(PriceHistory.id))
        .filter(PriceHistory.observed_at >= cutoff, seen_in(city))
        .group_by(PriceHistory.product_id)
        .subquery()
    )
    rows = (
        db.query(PriceHistory, Product)
        .join(Product, Product.id == PriceHistory.product_id)
        .filter(PriceHistory.id.in_(db.query(latest_ids)))
        .all()
    )
    deals = []
    for price, product in rows:
        if product.is_sample:
            continue  # demo products from backend/seed.py have made-up prices, not real store deals
        selling, mrp = price.selling_price, price.mrp
        if not selling or selling <= 0 or not is_buyable(price.availability):
            continue
        if not mrp or mrp <= selling:
            continue  # only real discounts: a price below the store's own MRP
        saved = round(mrp - selling, 2)
        deals.append({
            "product_id": product.id,
            "name": product.name,
            "brand": product.brand or None,
            "quantity": product.quantity,
            "image_url": product.image_url,
            "platform": price.platform,
            "price": selling,
            "mrp": mrp,
            "saved": saved,
            "discount_percent": round(saved / mrp * 100),
            "url": price.source_url,
            "observed_at": utc_iso(price.observed_at),
            "section": section_for(product.name, product.category),
        })
    deals.sort(key=lambda deal: (-deal["discount_percent"], deal["price"], deal["product_id"]))
    deals = _one_per_model(deals)[:MAX_DEALS]
    from .price_check import add_price_checks  # price_check imports this module
    add_price_checks(db, deals, city)
    counts: dict[str, int] = {}
    for deal in deals:
        counts[deal["section"]] = counts.get(deal["section"], 0) + 1
    order = sorted(counts, key=lambda name: (name == OTHER, -counts[name], name))
    return {
        "max_age_days": DEAL_MAX_AGE_DAYS,
        "count": len(deals),
        "sections": [{"name": name, "count": counts[name]} for name in order],
        "featured": list(FEATURED),
        "deals": deals,
    }
