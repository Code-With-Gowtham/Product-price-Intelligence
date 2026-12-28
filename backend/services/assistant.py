"""The shopping assistant: reads a question, then answers from prices NEXBUY has recorded.

1. Understand: fix spelling against the words in saved product names, then take out the price range, stores, pack
   size and what is wanted (cheapest, best rated, is the discount real, buy or wait, ...). What is left names the product.
2. Find: the kind of product must fit ("laptop" is never a laptop stand) and the other words must be in its name.
3. Answer: a short text and up to five product cards.

It never calls the store API and never invents a price: when nothing fits, it says so.
"""
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from datetime import timedelta
from functools import lru_cache
from math import log10

from rapidfuzz import fuzz, process
from sqlalchemy.orm import Session

from ..models import PriceAlert, PriceHistory, Product, User, Wishlist
from ..utils.times import utc_iso
from .cities import LOCAL_STORES, seen_in
from .deals import ACCESSORIES, FASHION, SHOES, _model_key, build_deals, section_for, top_deal
from .price_check import add_price_checks
from .price_tracking import is_buyable, is_current
from .product_matching import (_COLOURS, _FOOD_SECTIONS, _SWEET_WORDS, _VARIANT_WORDS, _head, listing_quantity,
                               match_products, parse_quantity, split_with_match)
from .unit_price import _KITCHENWARE_RE, unit_price
from .value_score import MIN_RATINGS, _kind, add_value_scores, fair_rating

POWERED_BY = "NEXBUY Price Intelligence"
MAX_CARDS = 5
STORES = {"amazon": "Amazon", "flipkart": "Flipkart", "blinkit": "BlinkIt", "zepto": "Zepto"}
STORE_LABELS = {"BlinkIt": "Blinkit"}
_INDIA = timedelta(hours=5, minutes=30)


# ------------------------------------------------------------------ words

# One spelling for what people and stores write in several ways, used on questions and product names alike.
_COMPOUNDS = [(re.compile(rf"\b{pattern}\b"), word) for pattern, word in (
    (r"t[\s-]?shirts?", "tshirt"), (r"i[\s-]phone", "iphone"), (r"smart[\s-]?watch(?:es)?", "smartwatch"),
    (r"ear[\s-]?(?:buds?|phones?|pods?)|air[\s-]?(?:pods?|dopes?)|tws", "earbud"), (r"head[\s-]?phones?", "headphone"),
    (r"back[\s-]?packs?", "backpack"), (r"mouse[\s-]?(?:pad|mat)s?", "mousepad"), (r"cooling[\s-]?pads?", "coolingpad"),
    (r"flip[\s-]?flops?", "flipflop"), (r"key[\s-]?boards?", "keyboard"), (r"type[\s-]?c", "typec"),
    (r"one[\s-]?plus", "oneplus"), (r"lap[\s-]?tops?", "laptop"), (r"sona[\s-]?mas(?:u|oo)ri", "sona masoori"),
    (r"smart[\s-]?phones?", "smartphone"), (r"mac[\s-]?books?", "macbook"), (r"chrome[\s-]?books?", "chromebook"))]
_ALIASES = {"woman": "women", "lady": "women", "ladie": "women", "female": "women", "man": "men", "gent": "men",
            "male": "men", "gentlemen": "men", "gray": "grey", "colour": "color", "sneake": "sneaker", "aata": "atta",
            "saree": "sari", "kurti": "kurta", "tee": "tshirt", "adaptor": "adapter", "biscuit": "biscuit"}
_SHOW = {"tshirt": "t-shirt", "iphone": "iPhone", "mousepad": "mouse pad", "coolingpad": "cooling pad",
         "flipflop": "flip-flops", "typec": "Type-C", "earbud": "earbuds", "oneplus": "OnePlus"}


def _normal(text: str) -> str:
    text = text.lower().replace("’", "'").replace("‘", "'")
    text = re.sub(r"'s\b", "", text)
    text = re.sub(r"(\d)\s+(gb|tb)\b", r"\1\2", text)
    for pattern, word in _COMPOUNDS:
        text = pattern.sub(word, text)
    return text


def _stem(word: str) -> str:
    word = word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith("ss") else word
    return _ALIASES.get(word, word)


def _tokens(text: str) -> list[str]:
    return [_stem(word) for word in re.findall(r"[a-z0-9]+", _normal(text))]


# Words that carry no product: they never have to be in a product's name.
_FILLER = {_stem(word) for word in """
    a an the is are was were be been am i im me my mine we us our you your u it its this that these those there here he she they
    of for to in on at and or by from with as if so but than then into per off out up down
    what whats which where when how why who much many does do did can could would should will shall may might has have had
    show find tell give get gimme list see search look looking want wanna need like buy buying purchase order please pls kindly
    price prices pricing priced cost costs rate rates mrp rs inr rupee rupees money amount
    cheap cheaper cheapest low lower lowest least less costlier costly expensive high higher highest dear dearest
    best better good great nice top popular recommend recommended suggest suggestion worth value quality rated rating ratings
    review reviews reviewed deal deals offer offers discount discounts discounted sale bargain real fake genuine true legit
    compare comparison versus vs difference between among under below above over more within upto around about near approx
    maximum minimum store stores site sites app apps shop shops platform platforms online website available availability stock
    now today currently right latest recent ever time still already yet wait later any some all every each other another
    one ones only just also too very really actually item items product products thing things something anything brand brands
    kind type model models option options choice available hey hi hello ok okay thanks thank sir madam bro
    not no dont don know think same budget affordable star stars me myself big biggest huge
    """.split()}

# Things people shop for that may not be saved yet: never "corrected" to a similar word, never called off-topic.
_GOODS = {_stem(word) for word in """
    refrigerator fridge television tv washing machine microwave oven ac conditioner fan cooler heater iron vacuum mixer
    grinder kettle toaster speaker soundbar tablet ipad camera printer monitor router drive pendrive console playstation xbox
    powerbank bank soap shampoo conditioner detergent toothpaste toothbrush facewash perfume deodorant cream lotion lipstick
    diaper toy doll bicycle cycle helmet book pen pencil bottle lunchbox umbrella mattress pillow bedsheet curtain sofa chair
    bread egg eggs butter cheese ghee paneer curd dahi oil sugar salt dal pulses masala spices jaggery honey jam sauce ketchup
    noodles pasta maggi oats cereal juice water soda cola banana apple tomato onion potato mango vegetables fruit chicken fish
    chips namkeen popcorn almond cashew flour maida suji besan wheat ragi
    """.split()}

_GOAL_WORDS = ["cheapest", "cheaper", "lowest", "discount", "price", "compare", "between", "under", "below", "above",
               "best", "rated", "rating", "quality", "deals", "offers", "watchlist", "expensive", *STORES]


# ------------------------------------------------------------------ kinds of product

@dataclass(frozen=True)
class Info:
    """What a saved product is, worked out once from its title."""
    section: str
    kind: str
    name: frozenset  # words of the title, without the brand
    head: frozenset  # words before the specifications start
    words: frozenset  # title and brand
    kitchenware: bool


@lru_cache(maxsize=20_000)
def _info(name: str, brand: str | None, category: str | None) -> Info:
    section, kind = _kind(name, category)
    plain = re.sub(r"\bpepe jeans\b", "pepe", name, flags=re.IGNORECASE)  # a brand, not jeans
    title = frozenset(_tokens(plain))
    return Info(section, kind, title, frozenset(_tokens(_head(plain))), title | frozenset(_tokens(brand or "")),
                bool(_KITCHENWARE_RE.search(name)))


@dataclass(frozen=True)
class Kind:
    label: str           # "laptops"
    generic: frozenset   # words that only name the kind, so a product's title need not repeat them
    also: frozenset      # words that name the kind and must be in the title too ("iphone", "cookie")
    fits: object


def _in(section: str, *any_of: str, no: tuple = (), head: bool = False):
    def fits(info: Info) -> bool:
        words = info.head if head else info.name
        return info.section == section and (not any_of or bool(words & set(any_of))) and not words & set(no)
    return fits


def _accessory(*kinds: str):
    return lambda info: info.section == ACCESSORIES and info.kind in kinds


def _food(section: str, *any_of: str, no: tuple = ()):
    return lambda info: info.section == section and not info.kitchenware and not info.head & set(no) \
        and (not any_of or bool(info.words & set(any_of)))


_OPEN_SHOES = ("slipper", "flipflop", "sandal", "chappal", "floater", "slide", "slider")
_KINDS_ASKED = {key: Kind(label, frozenset(generic.split()), frozenset(also.split()), fits)
                for key, label, generic, also, fits in (
    ("laptop", "laptops", "laptop notebook", "macbook chromebook vivobook ideapad thinkpad zenbook", _in("Laptops")),
    ("phone", "phones", "phone mobile smartphone cellphone", "iphone", _in("Mobiles")),
    ("earbuds", "earbuds", "earbud", "headphone headset neckband", _in("Earbuds & headphones")),
    ("smartwatch", "smartwatches", "smartwatch", "", _in("Smartwatches")),
    ("mouse pad", "mouse pads", "mousepad", "", _accessory("mouse pad")),
    ("mouse", "mice", "mouse mice", "", _accessory("mouse")),
    ("keyboard", "keyboards", "keyboard", "", lambda i: i.section == ACCESSORIES and i.kind == "keyboard"
        and not i.head & {"cleaning", "cleaner", "brush", "protection", "protector", "imprint", "cover"}),
    ("stand", "stands", "stand riser holder", "", _accessory("stand")),
    ("sleeve", "sleeves", "sleeve", "", _accessory("sleeve")),
    ("bag", "bags", "bag", "backpack", lambda i: i.section == ACCESSORIES and bool(i.head & {"bag", "backpack"}) and "sleeve" not in i.head),
    ("cooling pad", "cooling pads", "coolingpad cooler", "", _accessory("cooling")),
    ("charger", "chargers", "charger adapter", "", _in(ACCESSORIES, "charger", "adapter", head=True, no=("hub", "sleeve", "bag", "backpack"))),
    ("cable", "cables", "cable cord", "", _in(ACCESSORIES, "cable", "cord", head=True)),
    ("hub", "USB hubs", "hub", "", _in(ACCESSORIES, "hub", head=True)),
    ("cover", "covers", "cover case skin", "protector", _accessory("cover")),
    ("watch", "watches", "watch watche", "", _accessory("watch")),
    ("accessory", "accessories", "accessory accessorie", "", _in(ACCESSORIES)),
    ("t-shirt", "t-shirts", "tshirt", "", _in(FASHION, "tshirt")),
    ("shirt", "shirts", "shirt", "", _in(FASHION, "shirt", no=("tshirt", "kurta"))),
    ("jeans", "jeans", "jean", "", _in(FASHION, "jean")),
    ("kurta", "kurtas", "kurta", "", _in(FASHION, "kurta")),
    ("saree", "sarees", "sari", "", _in(FASHION, "sari")),
    ("trousers", "trousers", "trouser pant chino", "", _in(FASHION, "trouser", "pant", "chino")),
    ("clothes", "clothes", "clothe clothing fashion wear", "", _in(FASHION)),
    ("sneakers", "sneakers", "sneaker", "", _in(SHOES, "sneaker")),
    ("sandals", "sandals", "sandal", "", _in(SHOES, "sandal", "floater")),
    ("slippers", "slippers", "slipper flipflop chappal", "", _in(SHOES, "slipper", "flipflop", "chappal", "slide", "slider")),
    ("shoes", "shoes", "shoe", "", lambda i: i.section == SHOES and i.kind != "bag" and not i.name & set(_OPEN_SHOES)),
    ("footwear", "footwear", "footwear", "", lambda i: i.section == SHOES and i.kind != "bag"),
    ("rice", "rice", "rice", "basmati", _food("Rice")),
    ("atta", "atta", "atta flour", "maida besan", _food("Atta & flour")),
    ("milk", "milk", "milk", "", _food("Milk & dairy", "milk", no=tuple(_SWEET_WORDS))),
    ("coffee", "coffee", "coffee", "", _food("Coffee & tea", "coffee", "nescafe", "bru", "espresso")),
    ("tea", "tea", "tea chai", "", lambda i: i.section == "Coffee & tea" and bool(i.head & {"tea", "chai"}) and "coffee" not in i.head),
    ("biscuits", "biscuits", "biscuit", "cookie wafer rusk cracker", _food("Biscuits & cookies")),
    ("chocolate", "chocolates", "chocolate", "", lambda i: "chocolate" in i.head and i.section not in ("Biscuits & cookies", "Coffee & tea")),
)}
_KIND_WORDS = {word: key for key, kind in _KINDS_ASKED.items() for word in kind.generic | kind.also}
# A laptop bag must say "laptop"; a mouse for a laptop need not.
_NAMED_AFTER = {"bag", "stand", "sleeve", "cover", "charger", "cooling pad", "accessory", "chocolate", "biscuits", "table"}
_NEXT_BEST = {"shirt": "t-shirt", "t-shirt": "shirt", "sneakers": "shoes", "sandals": "slippers", "slippers": "sandals"}
_WORN = {"t-shirts", "shirts", "jeans", "kurtas", "sarees", "trousers", "clothes", "sneakers", "sandals", "slippers", "shoes", "footwear"}
_AUDIENCE = {"men", "women", "boy", "girl", "kid", "unisex"}


# ------------------------------------------------------------------ prices and sizes in a question

_NOT_MONEY = (r"(?!\s*(?:gb|tb|kgs?|g|gms?|grams?|ml|l|ltrs?|lit(?:re|er)s?|inch(?:es)?|cm|mm|mah|mp|w|hz|dpi|pcs?|pieces?|"
              r"stars?|ratings?|%|percent)(?![a-z]))")
_MONEY = (r"(?:rs\.?|₹|inr)?\s*(\d[\d,]*(?:\.\d+)?)(?:\s*(k|thousand|lakhs?|lacs?)\b|\b" + _NOT_MONEY + r")"
          r"(?:\s*(?:rs|rupees?|inr|bucks)\b)?")
_UNITS = {"k": 1_000, "thousand": 1_000, "lakh": 100_000, "lac": 100_000}
_STARS = re.compile(r"\b(?:above|over|at ?least|more than|minimum)?\s*(\d(?:\.\d)?)\s*(?:\+\s*)?(?:stars?|ratings?)\b(?:\s*(?:and|or) (?:above|more|up))?")
_BETWEEN = re.compile(rf"\b(?:(?:in )?between|from|in the range(?: of)?)?\s*{_MONEY}\s*(?:and|to|-|–)\s*{_MONEY}")
_UNDER = re.compile(rf"\b(?:not more than|no more than|under|below|less than|lesser than|cheaper than|within|up ?to|(?:my )?budget(?: (?:of|is))?|"
                    rf"(?<!pro )max(?:imum)?)\s*{_MONEY}")
_ABOVE = re.compile(rf"\b(?:above|over|more than|greater than|higher than|at ?least|min(?:imum)?|starting (?:from|at))\s*{_MONEY}")
_AROUND = re.compile(rf"\b(?:around|about|near|nearly|approx(?:imately)?|roughly)\s*{_MONEY}")
_PLAIN_MONEY = re.compile(r"(?:₹|\brs\.?|\binr)\s*(\d[\d,]*(?:\.\d+)?)()\b|\b(\d[\d,]*)\s*(?:rs|rupees?)\b")
_SIZE = re.compile(r"\b(\d+(?:\.\d+)?)\s*(kgs?|kilos?|g|gms?|grams?|ml|l|ltrs?|lit(?:re|er)s?)\b")
_PER_UNIT = re.compile(r"\b(?:price |value |cost )?per (?:kg|kilo|kilogram|lit(?:re|er)|l|g|gram|100 ?g)\b")


def _money(number: str, unit: str | None) -> float:
    unit = unit or ""
    return float(number.replace(",", "")) * _UNITS.get(unit if unit == "k" else unit.rstrip("s"), 1)


# ------------------------------------------------------------------ what is wanted

_FAQ = [(re.compile(pattern), key) for pattern, key in (
    (r"\bhow\b.*\b(?:check|know|tell|verify|detect|find out)\b.*\b(?:discounts?|deals?|offers?|mrp)\b|\bwhat(?: is|'s)? (?:the |a )?price check\b|\bmrp checked\b", "check"),
    (r"\bvalue score\b|\bhow\b.*\b(?:score|rank|rate)\b.*\bproducts?\b", "value"),
    (r"\b(?:what|which|how many) (?:stores?|sites?|apps?|platforms?|shops?)\b.*\b(?:cover|support|compare|use|check|have|track)|\bstores? (?:do )?you\b", "stores"),
    (r"\b(?:set|create|add|make|how)\b.*\b(?:alerts?|notif\w+)\b|\b(?:notify|alert) me\b|\btell me when\b", "alert"),
    (r"\b(?:track|cancel|return|refund|where is)\b.*\b(?:order|parcel|package|delivery)\b|\brefund\b|\bcustomer care\b", "order"),
    (r"\b(?:change|set|which|what|my)\b.*\bcity\b", "city"),
    (r"\b(?:live|real[- ]?time|up to date|how old|how often)\b.*\bprices?\b|\bprices? (?:are |is )?(?:live|real[- ]?time|updated)\b", "fresh"),
)]
_HELP = re.compile(r"\bwhat (?:all )?(?:can|do) you\b|\bwhat can i ask\b|\bhow (?:do|does|can|to) (?:you|this|it|i use)\b|\bwho are you\b|"
                   r"\bhelp\b|\bwhat is (?:this|nexbuy)\b|\babout nexbuy\b")
_OFF_TOPIC = re.compile(
    r"\b(?:jokes?|weather|temperature|president|prime minister|capital of|news|movies?|songs?|lyrics|poems?|essay|homework|story|"
    r"translate|meaning of|python|javascript|program|algorithm|recipe|cricket|football|ipl|election|horoscope|love you|marry|"
    r"how old are|what time|what day|who (?:is|was|won|are|made|invented)|solve|calculate|stock market|bitcoin)\b")
_GOALS = [(goal, re.compile(pattern)) for goal, pattern in (
    ("alerts", r"\bmy (?:price )?(?:alerts?|notifications?)\b|\b(?:show|see|view|open|check) (?:the )?(?:price )?alerts?\b"),
    ("watchlist", r"\b(?:watch|wish) ?list\b|\bmy saved (?:items?|products?)\b|\bwhat am i watching\b"),
    ("wait", r"\bor wait\b|\bshould i (?:buy|wait|get|order)\b|\bwait (?:for|or|till|until)\b|\b(?:good|right|best) time to (?:buy|get|order)\b|\bbuy .*\bnow\b|\bworth buying now\b|\bbuy now\b|\bwill .*(?:drop|fall|go down)\b"),
    ("check", r"\b(?:real|fake|genuine|true|false|honest|legit|correct|inflated|raised|cheating|scam)\b.*\b(?:discounts?|offers?|deals?|mrp|sale|price)\b|"
              r"\b(?:discounts?|offers?|deals?|mrp|sale|price)\b.*\b(?:real|fake|genuine|true|false|honest|legit|correct|inflated|raised|cheating|scam)\b|"
              r"\bis (?:it|this|that|the|there)\b.*\bgood (?:discount|deal|offer|price)\b"),
    ("drop", r"\bprices? (?:drops?|falls?|cuts?|dips?)\b|\b(?:dropped|fallen|reduced|come down|gone down|went down|decreased|cheaper than (?:before|yesterday|last week))\b|\bdrops? in price\b"),
    ("history", r"\bever\b|\ball[- ]time\b|\bprice history\b|\bhistory of\b|\bso far\b|\b(?:past|previous|old) prices?\b|\blowest recorded\b"),
    ("stores", r"\b(?:which|what) (?:store|site|app|shop|platform|website)\b|\bwhere (?:can|do|should|is|to|will)\b|\b(?:all|across|each|every|other|different) (?:the )?(?:\w+ )?(?:stores?|sites?|apps?|platforms?)\b|"
               r"\bcompare\b.*\b(?:stores?|prices?)\b"),
    ("dearest", r"\b(?:most expensive|costliest|priciest|highest[- ]priced?|most costly|premium)\b"),
    ("rated", r"\b(?:best|top|high(?:est|ly)?|good|most|better)[- ]?(?:customer )?(?:rated|ratings?|reviews?|reviewed|quality|popular)\b|\bpopular\b|\b(?:by|with) ratings?\b|\bratings?\b|\breviews?\b"),
    ("deals", r"\b(?:deals?|discounts?|discounted|offers?|bargains?|sale|clearance)\b|\b(?:%|percent) off\b"),
    ("cheapest", r"\b(?:cheap(?:est|er)?|low(?:est|er)? (?:price|cost|rate)|lowest|least(?: expensive| price| cost)?|minimum price|best price|affordable|budget|economical|less price)\b"),
    ("value", r"\bbest\b|\bgood\b(?! day)|\bbetter\b|\brecommend\w*\b|\bsuggest\w*\b|\btop\b|\bworth\b|\bvalue\b|\bnice\b|\bgreat\b|\bwhich .*(?:buy|choose|get)\b"),
)]
_EVERY_DEAL = re.compile(r"\b(?:best|top|today|biggest|all|latest|new|hot)\b")
_CARRY_ON = re.compile(r"^\W*(?:(?:what|how) about|and|only|just|in|for|with|but|also|or|any|show|then|on|from)\b")


@dataclass
class Ask:
    goal: str = "cheapest"
    said_goal: bool = False
    stores: list[str] = field(default_factory=list)
    low: float | None = None
    high: float | None = None
    stars: float | None = None
    size: tuple | None = None
    kind: str | None = None
    words: list[str] = field(default_factory=list)    # must be in the product's title or brand
    purpose: list[str] = field(default_factory=list)  # the words after "for": "laptop for students"
    topic: str = ""                                   # what is shown back: "wireless mouse"
    fixed: list[tuple[str, str]] = field(default_factory=list)
    sides: list["Ask"] = field(default_factory=list)  # "boat or noise earbuds"
    per_unit: bool = False
    instead: bool = False                             # already looking at another kind

    @property
    def names_product(self) -> bool:
        return bool(self.kind or self.words)


class Catalogue:
    """Every saved product with the words of its title, and the words the assistant knows."""

    def __init__(self, db: Session):
        self.rows = db.query(Product).all()
        self.info = {row.id: _info(row.name, row.brand, row.category) for row in self.rows}
        self.words = Counter(word for info in self.info.values() for word in info.words)
        self.brands = {word for row in self.rows for word in _tokens(row.brand or "")
                       if len(word) > 1 and word not in _KIND_WORDS and word not in _FILLER}

    def correct(self, word: str) -> str:
        """The word meant by a misspelt one: "biskut" -> "biscuit". Unknown words stay as they are."""
        stem = _stem(word)
        if len(word) < 4 or not word.isalpha() or _OFF_TOPIC.search(word) or stem in self.words or stem in _FILLER or stem in _KIND_WORDS \
                or stem in _GOODS or word in _GOAL_WORDS:
            return word
        best = (0.0, word)
        for known, cutoff in ((list(_KIND_WORDS) + _GOAL_WORDS, 75 if len(stem) > 4 else 88), ([w for w, n in self.words.items() if n > 1 and w.isalpha() and len(w) > 3], 84)):
            for match, score, _ in process.extract(stem, known, scorer=fuzz.ratio, score_cutoff=cutoff, limit=8):
                if match[0] == word[0] and abs(len(match) - len(stem)) <= 2:
                    best = max(best, (score + 2 * log10(1 + self.words.get(match, 1)), match))
        return best[1]


def _kind_and_words(text: str, known: Catalogue) -> tuple[str | None, list[str], str]:
    """(kind of product, words its title must have, how to show it) for the part of a question naming a product."""
    shown, tokens, link = [], [], ""
    for word in re.findall(r"[a-z0-9]+", text):
        stem = _stem(word)
        if word in ("for", "with") and shown:
            link = f"{word} "  # "laptop for gaming", but never "laptop for"
        if stem in _FILLER or word in STORES or (len(word) == 1 and not word.isdigit() and word != "g"):
            continue
        tokens.append(stem)
        shown.append(link + _SHOW.get(word, _SHOW.get(stem, word)))
        link = ""
    # The kind is the last one named before "for" or "with": "cover for iPhone 17" is a cover, "laptop stand" a stand.
    main = re.split(r"\b(?:for|with|to|from)\b", text)
    kind = None
    for part in [main[0], text]:
        found = [_KIND_WORDS[word] for word in _tokens(part) if word in _KIND_WORDS]
        if found:
            fashion = [key for key in found if key in ("t-shirt", "shirt", "kurta")]
            kind = fashion[-1] if found[-1] == "sleeve" and fashion else found[-1]
            break
    if kind and _KITCHENWARE_RE.search(text) and _KINDS_ASKED[kind].fits(Info("Rice", "", *[frozenset()] * 3, False)):
        kind = None  # "rice cooker"
    words = []
    for word in dict.fromkeys(tokens):
        owner = _KIND_WORDS.get(word)
        if kind and owner and word in _KINDS_ASKED[owner].generic:
            if owner == kind or kind not in _NAMED_AFTER:
                continue
        words.append(word)
    return kind, words, " ".join(shown)


def understand(message: str, known: Catalogue) -> Ask:
    """Everything the assistant takes from one question."""
    ask = Ask()
    text = _normal(message)

    def fix(match):
        word = known.correct(match.group())
        if word != match.group():
            ask.fixed.append((match.group(), word))
        return word

    text = _normal(re.sub(r"[a-z]+", fix, text))
    if ask.fixed:  # "sneeker" is shown as "sneakers"
        for _, word in ask.fixed:
            if word in _KIND_WORDS and word in _KINDS_ASKED[_KIND_WORDS[word]].generic:
                text = re.sub(rf"\b{word}\b", _KINDS_ASKED[_KIND_WORDS[word]].label, text)

    def take(pattern, use):
        nonlocal text
        match = pattern.search(text)
        if match and use(match) is not False:
            text = text[:match.start()] + " " + text[match.end():]
            return True
        return False

    def stars(match):
        ask.stars = float(match.group(1))
        return ask.stars <= 5

    def between(match):
        low, high = _money(match[1], match[2]), _money(match[3], match[4])
        if match[4] and not match[2] and low < float(match[3].replace(",", "")):
            low = _money(match[1], match[4])  # "40 to 60k"
        if low < 100 and "between" not in match.group() or high <= low:
            return False
        ask.low, ask.high = low, high

    def around(match):
        ask.low, ask.high = _money(match[1], match[2]) * 0.8, _money(match[1], match[2]) * 1.2

    if not take(_STARS, stars):
        ask.stars = None
    if not take(_BETWEEN, between):
        take(_UNDER, lambda match: setattr(ask, "high", _money(match[1], match[2])))
        take(_ABOVE, lambda match: setattr(ask, "low", _money(match[1], match[2])))
        if ask.low is None and ask.high is None:
            take(_AROUND, around)
        if ask.low is None and ask.high is None:
            take(_PLAIN_MONEY, lambda match: setattr(ask, "high", _money(match[1] or match[3], None)))
    ask.per_unit = take(_PER_UNIT, lambda match: None)
    ask.stores = [STORES[word] for word in dict.fromkeys(re.findall(r"[a-z]+", text)) if word in STORES]

    found = []
    for goal, pattern in _GOALS:
        if pattern.search(text):
            found.append(goal)
    if len(ask.stores) > 1 and not set(found) & {"wait", "check", "drop", "history", "alerts", "watchlist"}:
        found.insert(0, "stores")
    if found:
        ask.goal, ask.said_goal = found[0], True
    if ask.goal == "drop":
        text = re.sub(r"\b(?:drop\w*|fall\w*|cuts?|dips?|reduced|decreased|come|gone|went)\b", " ", text)
    if ask.goal in ("wait", "history", "check"):
        text = re.sub(r"\b(?:will|go|drop|fall|history|past|previous|old|recorded|far|wait|worth|inflated|raised|cheating|scam|"
                      r"correct|false|honest)\b", " ", text)
    if ask.goal == "dearest":
        text = re.sub(r"\b(?:most|costliest|priciest|premium)\b", " ", text)

    # A size counts for groceries: a laptop's "1.3 kg" is its weight, and "16 GB" stays a word.
    size = _SIZE.search(text)
    rest = text[:size.start()] + " " + text[size.end():] if size else text
    ask.kind, ask.words, ask.topic = _kind_and_words(rest, known)
    if size:
        section_words = {"rice", "atta", "milk", "coffee", "tea", "biscuits", "chocolate"}
        if ask.kind is None or ask.kind in section_words:
            ask.size = parse_quantity(size.group())
        else:
            ask.kind, ask.words, ask.topic = _kind_and_words(text, known)

    after = re.search(r"\bfor\b(.*)", rest)
    ask.purpose = [word for word in _tokens(after.group(1)) if word in ask.words and word in known.words
                   and word not in known.brands and word.isalpha() and word not in _KIND_WORDS] if after else []
    ask.sides = _two_sides(rest, ask, known)
    return ask


def _two_sides(text: str, ask: Ask, known: Catalogue) -> list[Ask]:
    """The two things in "zebronics or logitech mouse" and "compare iphone 17 and iphone 16"."""
    parts = re.split(r"\b(?:or|vs|versus)\b", text)
    if len(parts) != 2 and re.search(r"\b(?:compare|difference|better)\b", text):
        parts = re.split(r"\band\b", text)
    if len(parts) != 2 or len(ask.stores) > 1 or ask.goal in ("wait", "check", "alerts", "watchlist", "history"):
        return []
    sides = []
    for part in parts:
        kind, words, topic = _kind_and_words(part, known)
        if not kind and not words:
            return []
        sides.append(Ask(kind=kind, words=words, topic=topic, stores=ask.stores, low=ask.low, high=ask.high, stars=ask.stars))
    first, second = sides
    first.kind, second.kind = first.kind or second.kind, second.kind or first.kind
    if not first.kind or (first.kind, set(first.words)) == (second.kind, set(second.words)):
        return []
    return sides


def carry_on(ask: Ask, message: str, before: Ask | None, known: Catalogue) -> Ask:
    """A follow-up keeps the earlier product: "on Zepto?", "under 1000", "what about black?"."""
    if before is None or ask.goal in ("alerts", "watchlist") or ask.sides:
        return ask
    text = _normal(message)
    asks_more = ask.said_goal or ask.stores or ask.low is not None or ask.high is not None or ask.size or ask.stars
    if not ask.names_product:
        if not asks_more or (ask.goal == "deals" and _EVERY_DEAL.search(text)):
            return ask
        words, topic, kind = before.words, before.topic, before.kind
    elif not ask.kind and before.kind and (_CARRY_ON.search(text) or set(ask.words) <= _AUDIENCE | _COLOURS):
        old = _tokens(before.topic)
        dropped = set()
        for group in (_AUDIENCE, _COLOURS, known.brands):  # another colour or brand takes the place of the earlier one
            if set(ask.words) & group:
                dropped |= group & set(old)
        kept = [word for word in before.words if word not in dropped]
        words = kept + [word for word in ask.words if word not in kept]
        new = ask.topic.removeprefix("for ")
        earlier = before.topic.split()
        spot = next((index for index, word in enumerate(earlier) if set(_tokens(word)) & dropped), None)
        if spot is not None:  # "t-shirt for men", then "for women"
            topic = " ".join(earlier[:spot] + [new] + [word for word in earlier[spot + 1:] if not set(_tokens(word)) <= dropped])
        else:
            topic = f"{before.topic} for {new}" if set(ask.words) <= _AUDIENCE and " for " not in before.topic else f"{new} {before.topic}"
        kind = before.kind
    else:
        return ask
    priced = ask.low is not None or ask.high is not None
    return replace(ask, words=words, topic=topic, kind=kind, goal=ask.goal if ask.said_goal else before.goal,
                   stores=ask.stores or before.stores, size=ask.size or before.size, stars=ask.stars or before.stars,
                   low=ask.low if priced else before.low, high=ask.high if priced else before.high)


# ------------------------------------------------------------------ finding products

def _money_text(value: float) -> str:
    """Indian digit grouping, as on the rest of the site: 130900 -> "₹1,30,900"."""
    whole = str(int(round(value)))
    head, tail = whole[:-3], whole[-3:]
    groups = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    return "₹" + ",".join(([head] if head else []) + groups + [tail])


def _day(value) -> str:
    at = value + _INDIA
    return f"{at.day} {at:%b}"


def _day_iso(text: str) -> str:
    from datetime import datetime
    return _day(datetime.fromisoformat(text.rstrip("Z")))


def _store(platform: str) -> str:
    return STORE_LABELS.get(platform, platform)


def short_name(name: str, brand: str | None = None, limit: int = 64) -> str:
    """A title without its specifications: "Ant Esports GM320 RGB Optical Wired Gaming Mouse"."""
    plain = re.sub(r"\s*[(\[][^()\[\]]*[)\]]", " ", name)  # "Value Tibar (Medium Grain) Basmati Rice"
    short = re.sub(r"\s+", " ", re.split(r": ", _head(plain))[0]).strip(" -–|,:;")
    if len(short) < 8:
        short = re.split(r"[|(\[]", name)[0].strip(" -–|,:;") or name
    if len(short) > limit:
        short = short[:limit].rsplit(" ", 1)[0].rstrip(" -–|,:;&") + "…"
    if brand and brand.lower() not in ("unbranded", "generic") and re.sub(r"\W", "", brand.lower()) not in re.sub(r"\W", "", short.lower()):
        short = f"{brand} {short}"
    return short


def _details(name: str, quantity: str | None, section: str) -> str:
    """What tells two alike titles apart: the pack size, or a phone's or laptop's memory."""
    if section == "Laptops":  # "RTX 3050-4GB/16GB RAM/512GB SSD": the graphics memory is not the laptop's
        ram = re.search(r"(\d+)\s?GB\s*(?:LP)?(?:DDR\w*\s*)?(?:RAM\b|(?=/\d+\s?(?:GB|TB)))", name, re.IGNORECASE)
        disk = re.search(r"(\d+)\s?(GB|TB)\s*(?:PCIe\s*|NVMe\s*|M\.2\s*)*(SSD|eMMC|storage)", name, re.IGNORECASE)
        parts = [f"{ram.group(1)} GB RAM"] if ram else []
        if disk:
            kind = {"ssd": "SSD", "emmc": "eMMC"}.get(disk.group(3).lower(), "storage")
            parts.append(f"{disk.group(1)} {disk.group(2).upper()} {kind}")
        return ", ".join(parts)
    if section == "Mobiles":
        inside = re.search(r"\(([^()]*\d+\s?(?:GB|TB)[^()]*)\)", name)
        if inside and len(inside.group(1)) <= 45:
            return re.sub(r"\s+,", ",", inside.group(1))
        if re.search(r"\d\s?(?:GB|TB)\b", short_name(name)):
            return ""
        return " + ".join(f"{number} {unit.upper()}" for number, unit in re.findall(r"\b(\d+)\s?(GB|TB)\b", name, re.IGNORECASE)[:2])
    if quantity and re.sub(r"\W", "", quantity.lower()) in re.sub(r"\W", "", short_name(name).lower()):
        return ""  # "Zeeba Everyday Basmati Rice 5 Kg" says it already
    if quantity and not re.fullmatch(r"\s*1\s*(?:pcs?|units?|pieces?|n|pair)?\s*", quantity, re.IGNORECASE):
        return re.sub(r"\s+,", ",", quantity)
    return ""


def _load(db: Session, rows: list[Product], known: Catalogue, city: str, buyable: bool = True) -> list[dict]:
    """The latest price of each product in this city, with its earlier readings on that store."""
    ids = [row.id for row in rows]
    readings = defaultdict(list)
    if ids:
        for price in (db.query(PriceHistory).filter(PriceHistory.product_id.in_(ids), seen_in(city))
                      .order_by(PriceHistory.observed_at, PriceHistory.id)):
            readings[price.product_id].append(price)
    items = []
    for row in rows:
        if not readings[row.id]:
            continue
        now = readings[row.id][-1]
        if not now.selling_price or (buyable and not is_buyable(now.availability)):
            continue
        past = [price for price in readings[row.id] if price.platform == now.platform and price.selling_price and is_buyable(price.availability)]
        info = known.info[row.id]
        items.append({
            "product_id": row.id, "name": row.name, "brand": row.brand, "quantity": row.quantity, "category": row.category,
            "image_url": row.image_url, "rating": row.rating, "rating_count": row.rating_count, "is_sample": row.is_sample,
            "platform": now.platform, "selling_price": now.selling_price, "mrp": now.mrp, "availability": now.availability,
            "url": now.source_url, "observed_at": utc_iso(now.observed_at), "seen": now.observed_at,
            "unit_price": unit_price(now.selling_price, row.quantity, row.name), "section": info.section,
            "lowest": min(past, key=lambda price: price.selling_price) if past else None,
            "days": len({(price.observed_at + _INDIA).date() for price in past}),
        })
    fresh = [item for item in items if is_current(item["seen"])]
    return fresh or items  # an old price is only shown when there is no newer one


@dataclass
class Found:
    items: list[dict]
    missing: list[str] = field(default_factory=list)  # asked words that no product has: these are only the closest
    loose: list[str] = field(default_factory=list)    # describing words that could not be used
    apart: bool = False                               # each word is saved, but never in one product
    instead: str | None = None                        # another kind that does come for this person
    outside: list[dict] = field(default_factory=list)  # the right product, but not at that price, store or size


def find(db: Session, ask: Ask, known: Catalogue, city: str) -> Found:
    if ask.kind:
        fits = _KINDS_ASKED[ask.kind].fits
        rows = [row for row in known.rows if fits(known.info[row.id])]
    else:
        rows = known.rows
    words = list(ask.words)
    missing, loose, apart = [], [], False
    have = {row.id: known.info[row.id].words for row in rows}
    matched = [row for row in rows if all(word in have[row.id] for word in words)]
    clothes = bool(ask.kind) and _KINDS_ASKED[ask.kind].label in _WORN
    person = _AUDIENCE & set(words) if clothes else set()
    if person and ask.kind and not any(person <= have[row.id] for row in rows):
        # No shirts for women: never men's shirts. Another kind that does come for women, or nothing.
        if ask.kind in _NEXT_BEST and not ask.instead:
            other = find(db, replace(ask, kind=_NEXT_BEST[ask.kind], instead=True), known, city)
            if other.items and not other.missing:
                return replace(other, instead=_NEXT_BEST[ask.kind])
        return Found([])
    purpose = [word for word in ask.purpose if word in words and word not in person]
    if purpose and ask.kind and len(matched) < 3:  # one title that says "students" is not the only laptop for them
        rest = [word for word in words if word not in purpose]
        wider = [row for row in rows if all(word in have[row.id] for word in rest)]
        if len(wider) > len(matched):
            matched, loose = wider, purpose
    if not matched and ask.kind and rows:
        usable = []
        for word in words:
            here = any(word in have[row.id] for row in rows)
            if here:
                usable.append(word)
            elif word in known.words and word not in known.brands and not any(char.isdigit() for char in word):
                loose.append(word)
            else:
                missing.append(word)
        if not missing and usable:
            matched = [row for row in rows if all(word in have[row.id] for word in usable)]
            if not matched:  # each word exists, but never together
                missing, apart = usable, True
        if not matched:
            best = max(sum(word in have[row.id] for word in usable) for row in rows)
            matched = [row for row in rows if sum(word in have[row.id] for word in usable) == best]
    elif not ask.kind:
        in_head = [row for row in matched if all(word in known.info[row.id].head | set(_tokens(row.brand or "")) for word in words)]
        main, _, exact = split_with_match([{"name": row.name, "brand": row.brand, "id": row.id} for row in in_head or matched], " ".join(words))
        keep = {item["id"] for item in main} if exact or in_head else set()
        # "Cleaning Cloth for Laptop Screen, Monitor" is not a monitor.
        made_for = {row.id for row in matched if known.info[row.id].section == ACCESSORIES
                    and set(words) & set(_tokens(re.split(r"\bfor\b", row.name.lower(), maxsplit=1)[-1] if " for " in row.name.lower() else ""))}
        keep = keep - made_for or keep
        matched = [row for row in matched if row.id in keep]
    if ask.kind == "phone" and any(re.fullmatch(r"\d+[a-z]?", word) for word in words):
        # "iPhone 17" is not the 17 Pro Max, when the plain one is saved too.
        extra = lambda row: known.info[row.id].head & (_VARIANT_WORDS - set(words))
        matched = [row for row in matched if not extra(row)] or matched

    items = _load(db, matched, known, city)
    inside = [item for item in items
              if (not ask.stores or item["platform"] in ask.stores)
              and (ask.low is None or item["selling_price"] >= ask.low) and (ask.high is None or item["selling_price"] <= ask.high)
              and (ask.stars is None or ((item["rating"] or 0) >= ask.stars and (item["rating_count"] or 0) >= MIN_RATINGS))
              and (ask.size is None or _same_size(item, ask.size))]
    return Found(inside, missing, loose, outside=[] if inside else items, apart=apart)


def _same_size(item: dict, size: tuple) -> bool:
    has = listing_quantity(item["quantity"], item["name"])
    return bool(has) and has[1] == size[1] and abs(has[0] * has[2] - size[0] * size[2]) < 1


def _one_each(items: list[dict]) -> list[dict]:
    """Drop later colours and repeats of a model; the list is already in order."""
    seen, kept = set(), []
    for item in items:
        size = listing_quantity(item["quantity"], item["name"]) if item["section"] in _FOOD_SECTIONS else None
        key = (_model_key(item), size, item["selling_price"] if item["section"] == "Laptops" else None)
        if not key[0][1] or key not in seen:
            seen.add(key)
            kept.append(item)
    return kept


# ------------------------------------------------------------------ answering

def _limits(ask: Ask) -> str:
    text = ""
    if ask.size:
        amount, unit = ask.size[0] * ask.size[2], ask.size[1]
        text += f" in {amount / 1000:g} {'kg' if unit == 'g' else 'L'}" if amount >= 1000 else f" in {amount:g} {unit}"
    if ask.low is not None and ask.high is not None:
        text += f" between {_money_text(ask.low)} and {_money_text(ask.high)}"
    elif ask.high is not None:
        text += f" under {_money_text(ask.high)}"
    elif ask.low is not None:
        text += f" above {_money_text(ask.low)}"
    if ask.stars:
        text += f" rated {ask.stars:g} or more"
    if ask.stores:
        names = [_store(store) for store in ask.stores]
        text += " on " + (names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1])
    return text


def _advice_text(check: dict | None) -> tuple[str, str]:
    """(tone, sentence) for "buy now or wait?", from what was recorded; it looks back only."""
    if not check:
        return "info", "Too early to say: there is only one price recorded."
    advice = check["advice"]
    action = advice["action"]
    if advice["price"]:
        was = f"{_money_text(advice['price'])} on {_day_iso(advice['at'])}"
        gap = _money_text(advice["difference"])
    return {
        "buy": lambda: ("good", f"Good time to buy: it was {was}, {gap} more than now."),
        "wait": lambda: ("warn", f"Wait if you can: it was {was}, {gap} less than now."),
        "switch": lambda: ("warn", f"Cheaper on {_store(advice['platform'])}: {was}, {gap} less."),
        "steady": lambda: ("info", f"No need to rush: the price was about the same on the {check['days']} days recorded."),
        "early": lambda: ("info", "Too early to say: prices are needed from two different days."),
        "stale": lambda: ("warn", "Check the store first: this price is more than 30 days old."),
        "out_of_stock": lambda: ("warn", "Out of stock when last checked."),
    }[action]()


def _discount_text(check: dict | None) -> tuple[str, str]:
    """(tone, sentence) for "is the discount real?"."""
    if not check or check["verdict"] == "none":
        return "info", "No discount: the store sells it at its MRP."
    if check["verdict"] == "unchecked":
        return "info", f"{check['claimed']}% off, not checked yet: the MRP was recorded on one day only."
    if check["verdict"] == "confirmed":
        days, stores = check["days"], check["other_stores"]
        where = f"{days} {'day' if days == 1 else 'days'} of prices" + (f" and {stores} other {'store' if stores == 1 else 'stores'}" if stores else "")
        return "good", f"{check['claimed']}% off, and no lower MRP was found in {where}."
    if check["checked"]:
        return "warn", f"{check['checked']}% off, not {check['claimed']}%: the MRP was {_money_text(check['lowest_mrp'])} before."
    return "warn", f"No real saving, though it says {check['claimed']}% off: the MRP was {_money_text(check['lowest_mrp'])} before."


def _effective_discount(item: dict) -> float:
    check = item.get("check")
    if not check:
        return 0
    return check["claimed"] / 2 if check["verdict"] == "unchecked" else check["checked"] or 0


def _value_text(item: dict) -> str:
    """How its price compares; the card shows the rating itself."""
    below = item["value"]["below_similar"] if item["value"] else None
    if below is None or abs(below) < 5:
        return ""
    return f"{abs(below)}% {'below' if below > 0 else 'above'} the usual price of similar products."


def card(item: dict, badge: str = "", why: str = "", tone: str = "info") -> dict:
    """One product as the page shows it."""
    mrp = item["mrp"] if item["mrp"] and item["mrp"] > item["selling_price"] else None
    return {
        "product_id": item["product_id"], "name": item["name"], "brand": item["brand"], "quantity": item["quantity"],
        "short_name": short_name(item["name"], item["brand"]), "details": _details(item["name"], item["quantity"], item["section"]),
        "platform": item["platform"], "price": item["selling_price"], "mrp": mrp, "unit_price": item["unit_price"],
        "discount_percent": round((mrp - item["selling_price"]) / mrp * 100) if mrp else None,
        "image_url": item["image_url"], "url": item["url"], "rating": item["rating"], "rating_count": item["rating_count"],
        "check": item.get("check"), "value_score": item["value"]["score"] if item.get("value") else None,
        "observed_at": item["observed_at"], "is_sample": item["is_sample"], "badge": badge, "why": why, "tone": tone,
    }


def _line(product: dict) -> str:
    details = f" ({product['details']})" if product["details"] else ""
    unit = f" ({_money_text(product['unit_price'][0])}/{product['unit_price'][1]})" if product["unit_price"] else ""
    why = f" {product['why']}" if product["why"] else ""
    rated = f", rated {product['rating']:g} by {product['rating_count']:,} people" if product["rating"] and product["rating_count"] else ""
    return (f"• {product['short_name']}{details}: {_money_text(product['price'])} on {_store(product['platform'])}{unit}{rated}"
            f"{' (sample data)' if product['is_sample'] else ''}{'.' + why if why else ''}")


def respond(title: str, text: str = "", products: list[dict] | None = None, *, groups: list[dict] | None = None,
            note: str = "", actions: list[tuple] = (), suggestions: list[str] = (), ask: Ask | None = None,
            closest: bool = False) -> dict:
    """The answer in parts for the page, and as plain text in "reply"."""
    products, groups = products or [], groups or []
    lines = [f"• {group['name']}: " + ", ".join(f"{_money_text(offer['price'])} on {_store(offer['platform'])}" for offer in group["offers"])
             + f" ({group['verdict']})" for group in groups] or [_line(product) for product in products]
    context = None
    if ask and ask.names_product:
        context = {"topic": ask.topic[:200], "goal": ask.goal, "stores": ask.stores, "low": ask.low, "high": ask.high}
    return {
        "reply": "\n".join(part for part in [title, text, *lines, note] if part), "title": title, "text": text, "note": note,
        "products": products, "groups": groups, "closest": closest, "goal": ask.goal if ask else None,
        "actions": [{"label": label, "href": href} for label, href in actions],
        "suggestions": list(dict.fromkeys(suggestions))[:4], "context": context, "powered_by": POWERED_BY,
    }


def _note(items: list[dict], city: str) -> str:
    if not items:
        return ""
    days = sorted({item["seen"] for item in items})
    first, last = _day(days[0]), _day(days[-1])
    text = f"Prices recorded {'on ' + first if first == last else f'from {first} to {last}'}. Check the store before you buy."
    if any(item["platform"] in LOCAL_STORES for item in items):
        text += f" Blinkit and Zepto prices are for {city}."
    return text


def _search_action(topic: str) -> tuple:
    from urllib.parse import quote
    return f"Search stores for “{topic}”", f"/search.html?q={quote(topic)}"


STARTERS = ["Best rated laptop under 60000", "Is iPhone 17 cheaper on Amazon or Flipkart?", "Biggest discounts today",
            "Cheapest basmati rice 5 kg"]
_FAQ_ANSWERS = {
    "check": ("How I check a discount", "Stores work out “% off” from the MRP they show. I compare that MRP with the lowest MRP NEXBUY "
              "has recorded for the same product, on earlier days and on other stores. If the MRP was raised, you see the smaller, checked discount."),
    "value": ("How the value score works", "It is out of 100: half from customer ratings, 30% from the price against similar products and "
              "20% from the discount. Products with fewer than 10 ratings get no score."),
    "stores": ("I compare four stores", "Amazon, Flipkart, Blinkit and Zepto. Blinkit and Zepto prices depend on your city."),
    "alert": ("How to get a price alert", "Open a product’s price history, choose “Save to Watchlist” and set your target price. "
              "The bell at the top shows when the price reaches it."),
    "order": ("I can’t see orders", "NEXBUY compares prices and doesn’t sell anything. For orders, returns and refunds, open the store where you bought it."),
    "city": ("Your city", "Blinkit and Zepto prices depend on it. You can change it on your Account page."),
    "fresh": ("How fresh the prices are", "I answer from the latest prices NEXBUY recorded, and each answer says when. For prices right now, "
              "search the product on the Compare prices page."),
}


def _small_talk(message: str, ask: Ask, city: str) -> dict | None:
    text = _normal(message)
    tokens = set(re.findall(r"[a-z]+", text))
    for pattern, key in _FAQ:
        if pattern.search(text) and not (key in ("stores", "alert") and ask.goal in ("alerts", "stores") and ask.names_product):
            title, answer = _FAQ_ANSWERS[key]
            actions = {"alert": [("Open your Watchlist", "/wishlist.html")], "city": [("Open your account", "/profile.html")]}.get(key, [])
            if key == "city":
                answer = f"I’m using prices for {city}. " + answer
            return respond(title, answer, actions=actions, suggestions=STARTERS)
    if ask.goal in ("alerts", "watchlist"):
        return None
    if tokens & {"thanks", "thank", "thankyou", "thx"} and not ask.names_product:
        return respond("You’re welcome!", "Ask me about another product any time.", suggestions=STARTERS)
    if tokens & {"bye", "goodbye"} and len(tokens) < 4:
        return respond("Bye!", "Your searches and Watchlist will be here when you come back.")
    greeting = re.match(r"\W*(?:hi+|hello|hey+|heya|namaste|vanakkam|good (?:morning|afternoon|evening)|hlo|helo|yo)\b", text)
    if _HELP.search(text) and not ask.kind or (greeting and not ask.names_product and not ask.said_goal) or \
            (greeting and set(ask.words) <= {"morning", "evening", "afternoon", "there", "hii", "heya", "namaste", "vanakkam", "hlo", "helo", "yo"}):
        return respond(
            "Hi! I can help you shop for less",
            "Ask me for the cheapest or best rated product, a price range, or one store. I can also compare stores, check if a discount "
            "is real and say if now is a good time to buy. My answers come from prices NEXBUY has recorded.", suggestions=STARTERS)
    if _OFF_TOPIC.search(text) and not ask.kind:
        return respond("I can only help with shopping", "Ask me about a product and its price.", suggestions=STARTERS)
    return None


def _mine(db: Session, ask: Ask, known: Catalogue, city: str, user: User | None) -> dict:
    """The signed-in shopper's Watchlist or price alerts."""
    watch = ask.goal == "watchlist"
    page, what = "/wishlist.html", "Watchlist" if watch else "price alerts"
    if user is None:
        return respond(f"Sign in to see your {what}", "Then I can show each product with its latest price.",
                       actions=[("Sign in", "/login.html?next=/assistant.html")])
    table = Wishlist if watch else PriceAlert
    saved = {row.product_id: row for row in db.query(table).filter(table.user_id == user.id).order_by(table.id)}
    if not saved:
        return respond(f"Your {what} {'is' if watch else 'list is'} empty", "Save a product from its price history page, and set a target price there.",
                       actions=[("Search products", "/search.html")], suggestions=STARTERS)
    items = _load(db, [row for row in known.rows if row.id in saved], known, city, buyable=False)
    add_price_checks(db, items, city)
    cards = []
    for item in items:
        if watch:
            tone, why = _advice_text(item["check"])
        else:
            target = saved[item["product_id"]].target_price
            reached = item["selling_price"] <= target
            tone = "good" if reached else "info"
            why = f"Your target of {_money_text(target)} is reached." if reached else \
                f"Your target is {_money_text(target)}, {_money_text(item['selling_price'] - target)} less than now."
        cards.append(card(item, why=why, tone=tone))
    cards.sort(key=lambda product: product["tone"] != "good")
    count = len(saved)
    good = sum(product["tone"] == "good" for product in cards)
    text = (f"{good} {'is' if good == 1 else 'are'} {'a good buy now' if watch else 'at your target'}, shown first." if good else
            ("None of them is at a clear low right now." if watch else "None has reached its target yet."))
    return respond(f"Your {what}: {count} {'product' if count == 1 else 'products'}", text, cards[:MAX_CARDS], note=_note(items[:MAX_CARDS], city),
                   actions=[("Open your Watchlist", page)])


def _all_deals(db: Session, known: Catalogue, city: str, ask: Ask) -> dict:
    """The biggest discounts of every kind: one from each part of the catalogue."""
    deals = build_deals(db, city)["deals"]
    deals = [deal for deal in deals if (not ask.stores or deal["platform"] in ask.stores)
             and (ask.high is None or deal["price"] <= ask.high) and (ask.low is None or deal["price"] >= ask.low)]
    if not deals:
        return respond("I haven’t recorded any deals yet" if not _limits(ask) else f"I haven’t recorded a deal{_limits(ask)}",
                       "Deals appear here when a store’s price is below its MRP.", suggestions=STARTERS)
    deals.sort(key=lambda deal: -_effective_discount(deal))
    first = top_deal(deals)
    picked, sections = [], set()
    for deal in ([first] if first else []) + deals:
        if deal["section"] not in sections:
            sections.add(deal["section"])
            picked.append(deal["product_id"])
        if len(picked) == MAX_CARDS:
            break
    items = {item["product_id"]: item for item in _load(db, [row for row in known.rows if row.id in picked], known, city)}
    items = [items[key] for key in picked if key in items]
    add_price_checks(db, items, city)
    cards = [card(item, "Top deal" if first and item["product_id"] == first["product_id"] else "", _discount_text(item["check"])[1],
                  _discount_text(item["check"])[0]) for item in items]
    return respond(f"Biggest discounts{_limits(ask) or ' right now'}", "One from each category. Discounts with a checked MRP count for more.", cards,
                   note=_note(items, city), actions=[("See all deals", "/deals.html")],
                   suggestions=["Deals on laptops", "Deals on shoes", "Deals on coffee"])


def _nothing(ask: Ask, found: Found) -> dict:
    topic, limits = ask.topic, _limits(ask)
    if found.outside:  # the product is saved, but not at that price, store or size
        prices = [item["selling_price"] for item in found.outside]
        stores = sorted({_store(item["platform"]) for item in found.outside})
        text = f"The ones I have cost {_money_text(min(prices))} to {_money_text(max(prices))}, on {', '.join(stores)}." \
            if len(prices) > 1 else f"The one I have is {_money_text(prices[0])} on {stores[0]}."
        kind = _KINDS_ASKED[ask.kind].label if ask.kind else ""
        more = [f"Cheapest {topic}"] + ([f"Cheapest {kind}{limits.replace('₹', '')}"] if kind and ask.words and not ask.size else [])
        return respond(f"I haven’t recorded “{topic}”{limits}", text, ask=ask, actions=[_search_action(topic)], suggestions=more)
    return respond(f"I haven’t recorded any prices for “{topic}” yet",
                   "Search for it once on the Compare prices page, and I can answer from those prices.",
                   ask=ask, actions=[_search_action(topic)], suggestions=STARTERS[:3])


def _rank(items: list[dict], goal: str, ask: Ask) -> tuple[str, str, list[tuple]]:
    """(title, text, [(item, badge, why, tone)]) with the best answer first."""
    topic = f"“{ask.topic}”{_limits(ask)}"
    if goal in ("value", "rated"):
        rated = [item for item in items if item["fair_rating"] and (item["rating_count"] or 0) >= MIN_RATINGS]
        if not rated:
            title, text, rows = _rank(items, "cheapest", ask)
            return title, "None of these has enough ratings to judge quality, so they are in price order.", rows
        if goal == "rated":
            ordered = _one_each(sorted(rated, key=lambda item: (-item["fair_rating"], -(item["rating_count"] or 0))))
            return (f"Best rated {topic}", "In order of customer rating. A rating from many people counts for more.",
                    [(item, "Best rated" if not index else "", _value_text(item), "info") for index, item in enumerate(ordered)])
        ordered = _one_each(sorted((item for item in rated if item["value"]), key=lambda item: -item["value"]["score"]))
        # "Best" should not mean a badly rated product that is only cheap.
        ordered = [item for item in ordered if item["fair_rating"] >= 3.9] or ordered
        return (f"Best value for {topic}", "I weigh customer ratings, the price against similar products, and the discount.",
                [(item, "Best value" if not index else "", f"Value score {item['value']['score']} of 100. {_value_text(item)}".strip(), "info") for index, item in enumerate(ordered)])
    if goal == "deals":
        ordered = _one_each(sorted((item for item in items if item["check"] and item["check"]["claimed"] >= 1),
                                   key=lambda item: (-_effective_discount(item), item["selling_price"])))
        if not ordered:
            title, _, rows = _rank(items, "cheapest", ask)
            return f"No discount recorded for {topic}", "The stores sell these at their MRP. In price order:", rows
        return (f"Biggest discounts on {topic}", "A discount with a checked MRP counts for more than one that isn’t checked yet.",
                [(item, "Biggest discount" if not index else "", *reversed(_discount_text(item["check"]))) for index, item in enumerate(ordered)])
    if goal == "dearest":
        ordered = _one_each(sorted(items, key=lambda item: -item["selling_price"]))
        return f"Highest prices for {topic}", "", [(item, "Highest price" if not index else "", "", "info") for index, item in enumerate(ordered)]
    if goal == "history":
        ordered = _one_each(sorted((item for item in items if item["lowest"]), key=lambda item: item["lowest"].selling_price))
        rows = []
        for item in ordered:
            low = item["lowest"]
            if item["days"] < 2:
                why, tone = "Recorded on one day only, so there is no history yet.", "info"
            elif low.selling_price < item["selling_price"]:
                why, tone = f"Lowest: {_money_text(low.selling_price)} on {_day(low.observed_at)}.", "warn"
            else:
                why, tone = f"This is the lowest in {item['days']} days of prices.", "good"
            rows.append((item, "", why, tone))
        low = ordered[0]["lowest"]
        return (f"Lowest price recorded for {topic}: {_money_text(low.selling_price)}",
                f"On {_store(low.platform)}, {_day(low.observed_at)}. I only know prices from the days NEXBUY looked.", rows)
    # Cheapest. Packs of different sizes are compared per kg or litre, otherwise 1 kg always "beats" 5 kg.
    known = [item for item in items if item["unit_price"]]
    units = {item["unit_price"][1] for item in known}
    by_unit = len(units) == 1 and len(known) >= 0.7 * len(items) and ask.size is None
    if by_unit:
        ordered = sorted(known, key=lambda item: item["unit_price"][0]) + sorted((item for item in items if not item["unit_price"]), key=lambda item: item["selling_price"])
        unit = next(iter(units))
        title, badge, text = f"Best value per {unit} for {topic}", f"Best per {unit}", f"Packs differ in size, so I compare the price per {'kg' if unit == 'kg' else 'litre'}."
    else:
        ordered = sorted(items, key=lambda item: item["selling_price"])
        title, badge, text = f"Lowest prices for {topic}", "Cheapest", ""
    return title, text, [(item, badge if not index else "", "", "info") for index, item in enumerate(_one_each(ordered))]


def _more(ask: Ask, items: list[dict]) -> list[str]:
    """Good next questions for this answer."""
    topic, limit = ask.topic, _limits(replace(ask, stores=[], size=None)).replace("₹", "")
    ideas = []
    if ask.goal != "rated" and sum((item["rating_count"] or 0) >= MIN_RATINGS for item in items) > 1:
        ideas.append(f"Best rated {topic}{limit}")
    if ask.goal not in ("deals", "check"):
        ideas.append(f"Biggest discounts on {topic}{limit}")
    if ask.goal != "wait":
        ideas.append(f"{topic[0].upper() + topic[1:] if not topic.startswith('iPhone') else topic}: buy now or wait?")
    if ask.goal != "stores" and len({item["platform"] for item in items}) > 1:
        ideas.append(f"Which store is cheapest for {topic}?")
    if ask.goal != "cheapest":
        ideas.insert(0, f"Cheapest {topic}{limit}")
    return ideas


def _stores(ask: Ask, found: Found, city: str) -> dict:
    """The same product on each store; without one, the cheapest on each."""
    stores = ask.stores if len(ask.stores) > 1 else list(STORES.values())
    items = [item for item in found.items if item["platform"] in stores]
    topic = f"“{ask.topic}”{_limits(replace(ask, stores=[]))}"
    groups, used, wins = [], [], Counter()
    if ask.words:
        for group in match_products([{**item, "quantity": item["quantity"]} for item in items]):
            offers = {}
            for offer in sorted(group["offers"], key=lambda offer: offer["selling_price"]):
                offers.setdefault(offer["platform"], offer)
            if len(offers) < 2:
                continue
            ordered = list(offers.values())
            gap = ordered[-1]["selling_price"] - ordered[0]["selling_price"]
            if gap > 0:
                wins[ordered[0]["platform"]] += 1
            best = ordered[0]
            groups.append({
                "name": short_name(best["name"], best["brand"]) + (f" ({_details(best['name'], best['quantity'], best['section'])})" if _details(best["name"], best["quantity"], best["section"]) else ""),
                "product_id": best["product_id"], "image_url": best["image_url"], "gap": gap,
                "verdict": f"{_store(best['platform'])} is {_money_text(gap)} cheaper" if gap > 0 else "Same price",
                "offers": [{"platform": offer["platform"], "price": offer["selling_price"], "url": offer["url"], "product_id": offer["product_id"],
                            "observed_at": offer["observed_at"]} for offer in ordered]})
            used += ordered
    names = " and ".join(_store(store) for store in stores) if len(stores) == 2 else "each store"
    if groups:
        groups.sort(key=lambda group: -group["gap"])
        count = len(groups)
        if wins:
            leader, won = wins.most_common(1)[0]
            title = f"{_store(leader)} is cheaper for {won} of {count} matching products" if count > 1 else \
                f"{_store(leader)} is {_money_text(groups[0]['gap'])} cheaper"
            if len([1 for value in wins.values() if value == won]) > 1:
                title = "It depends on the product"
        else:
            title = "Same price on " + (names if len(stores) == 2 else "the stores I recorded")
        shown = groups[:MAX_CARDS]
        ids = {offer["product_id"] for group in shown for offer in group["offers"]}
        products = [card(item) for item in used if item["product_id"] in ids][:MAX_CARDS]
        return respond(title, f"The same {topic} on {names}, matched by brand, model and size.", products, groups=shown,
                       note=_note([item for item in used if item["product_id"] in ids], city), ask=ask, suggestions=_more(ask, found.items))
    units = Counter(item["unit_price"][1] for item in items if item["unit_price"])
    known = [item for item in items if item["unit_price"] and item["unit_price"][1] == units.most_common(1)[0][0]]
    by_unit = bool(known) and {item["platform"] for item in known} == {item["platform"] for item in items}
    if by_unit:  # a 2 g sachet is not "cheaper" than a jar
        items = known
    price = lambda item: item["unit_price"][0] if by_unit else item["selling_price"]
    best = {}
    for item in sorted(items, key=price):
        best.setdefault(item["platform"], item)
    cards = [card(item, "Cheapest" if not index else "") for index, item in enumerate(best.values())]
    none = [_store(store) for store in stores if store not in best]
    first = next(iter(best.values()))
    unit = first["unit_price"][1] if by_unit else ""
    text = ("These are different products, not the same one on each store. " if len(best) > 1 else "") + \
        (f"Compared per {unit}. " if by_unit else "") + (f"I have no price from {' or '.join(none)}." if none else "")
    return respond(f"Cheapest {topic} is on {_store(first['platform'])}: {_money_text(price(first))}{'/' + unit if unit else ''}",
                   text.strip(), cards, note=_note(list(best.values()), city), ask=ask, suggestions=_more(ask, found.items))


def _two(db: Session, ask: Ask, known: Catalogue, city: str) -> dict | None:
    """"Zebronics or Logitech mouse": the best of each, side by side."""
    results = [find(db, side, known, city) for side in ask.sides]
    have = [bool(found.items) and not found.missing for found in results]
    if not any(have):
        return None
    everything = [item for found, ok in zip(results, have) if ok for item in found.items]
    add_price_checks(db, everything, city)
    add_value_scores(everything)
    cards, best, shown = [], [], []
    for side, found, ok in zip(ask.sides, results, have):
        if not ok:
            continue
        scored = _one_each(sorted((item for item in found.items if item["value"]), key=lambda item: -item["value"]["score"]))
        picks = (scored or _one_each(sorted(found.items, key=lambda item: item["selling_price"])))[:2]
        best.append((picks[0]["value"]["score"] if picks[0]["value"] else None, side.topic))
        shown += picks
        cards += [card(item, side.topic if not index else "", f"Value score {item['value']['score']} of 100."
                       if item["value"] else "Not enough ratings to judge quality.")
                  for index, item in enumerate(picks)]
    title = " or ".join(f"“{side.topic}”" for side in ask.sides) + "?"
    if not all(have):
        gone = ask.sides[have.index(False)].topic
        text = f"I haven’t recorded “{gone}”, so I can’t compare the two. Here is what I have:"
    elif None in (best[0][0], best[1][0]):
        text = "There aren’t enough ratings to say which is better. These are the best I have of each."
    elif abs(best[0][0] - best[1][0]) < 5:
        text = "They are close: the best of each has almost the same value score."
    else:
        text = f"“{max(best)[1]}” wins on value: its best product scores {max(best)[0]} out of 100, against {min(best)[0]}."
    return respond(title, text, cards, note=_note(shown, city), ask=ask, suggestions=[f"Cheapest {side.topic}" for side in ask.sides])


def _tally(total: int, parts: list[tuple]) -> str:
    parts = [f"{count} {what}" for count, what in parts if count]
    return f"Of {total} products: " + (" and ".join([", ".join(parts[:-1]), parts[-1]]) if len(parts) > 1 else parts[0] if parts else "none could be checked") + "."


def _focused(ask: Ask, items: list[dict], city: str) -> dict:
    """"Is the discount real?" and "buy now or wait?" for the products that were named."""
    checking = ask.goal == "check"
    explain = _discount_text if checking else _advice_text
    ordered = _one_each(sorted(items, key=lambda item: item["selling_price"]))
    if checking:
        rank = {"smaller": 0, "confirmed": 1, "unchecked": 2, "none": 3}
        verdicts = Counter(item["check"]["verdict"] if item["check"] else "none" for item in ordered)
        ordered.sort(key=lambda item: rank[item["check"]["verdict"] if item["check"] else "none"])
    else:
        rank = {"buy": 0, "wait": 1, "switch": 1, "steady": 2, "early": 3, "stale": 4, "out_of_stock": 5}
        verdicts = Counter(item["check"]["advice"]["action"] if item["check"] else "early" for item in ordered)
        ordered.sort(key=lambda item: rank[item["check"]["advice"]["action"] if item["check"] else "early"])
    topic = f"“{ask.topic}”{_limits(ask)}"
    rows = [(item, "", *reversed(explain(item["check"]))) for item in ordered[:MAX_CARDS if len(ordered) > 5 else 3]]
    if len(ordered) == 1:
        title = {"good": "Looks fine" if checking else "Good time to buy", "warn": "Be careful with this one" if checking else "Better to wait or switch",
                 "info": "Not checked yet" if checking and verdicts["unchecked"] else "No discount here" if checking else "No need to rush" if verdicts["steady"] else "Too early to say"}[rows[0][3]]
        text = ""
    elif checking:
        title = f"Discounts on {topic}, checked"
        text = _tally(len(ordered), [(verdicts["confirmed"], "with no sign of a raised MRP"), (verdicts["smaller"], "with a smaller real discount"),
                                     (verdicts["unchecked"], "not checked yet"), (verdicts["none"], "without a discount")])
    else:
        title = f"Buy {topic} now or wait?"
        text = _tally(len(ordered), [(verdicts["buy"], "at a good price now"), (verdicts["wait"] + verdicts["switch"], "to wait for or buy elsewhere"),
                                     (verdicts["steady"], "with a steady price"), (verdicts["early"], "with too few prices to say")])
    note = _note([row[0] for row in rows], city) + ("" if checking else " This looks back at recorded prices; it isn’t a forecast.")
    return respond(title, text, [card(*row) for row in rows], note=note, ask=ask, suggestions=_more(ask, items))


def _drops(ask: Ask, items: list[dict], city: str) -> dict:
    topic = f"“{ask.topic}”{_limits(ask)}"
    fallen = [item for item in items if item["check"] and item["check"]["advice"]["action"] == "buy"]
    fallen.sort(key=lambda item: -item["check"]["advice"]["difference"] / item["check"]["advice"]["price"])
    if fallen:
        rows = [(item, "Biggest drop" if not index else "", *reversed(_advice_text(item["check"]))) for index, item in enumerate(_one_each(fallen)[:MAX_CARDS])]
        title, text = f"Price drops on {topic}", "Measured from the highest price NEXBUY recorded on that store."
    else:
        again = sum(item["days"] > 1 for item in items)
        rows = [(item, "", *reversed(_advice_text(item["check"]))) for item in _one_each(sorted(items, key=lambda item: (item["days"] < 2, item["selling_price"])))[:3]]
        title = f"No price drop recorded for {topic}"
        text = f"{again} of {len(items)} have prices from more than one day, and none of those fell." if again else \
            "Each price was recorded on one day only, so there is nothing to compare with yet."
    return respond(title, text, [card(*row) for row in rows], note=_note([row[0] for row in rows], city), ask=ask, suggestions=_more(ask, items))


def answer(db: Session, message: str, city: str, user: User | None = None, context: dict | None = None) -> dict:
    known = Catalogue(db)
    ask = understand(message, known)
    before = None
    if context:
        before = understand(context["topic"], known)
        before = replace(before, goal=context["goal"], stores=context["stores"], low=context["low"], high=context["high"]) if before.names_product else None
    ask = carry_on(ask, message, before, known)

    talk = _small_talk(message, ask, city)
    if talk:
        return talk
    if ask.goal in ("alerts", "watchlist"):
        return _mine(db, ask, known, city, user)
    if ask.goal == "deals" and not ask.names_product:
        return _all_deals(db, known, city, ask)
    if not ask.names_product:
        return respond("Tell me a product", "For example “basmati rice”, “gaming mouse” or “iPhone 17”. I can then find the cheapest, "
                       "the best rated or the biggest discount.", suggestions=STARTERS)
    if ask.sides:
        both = _two(db, ask, known, city)
        if both:
            return both

    found = find(db, ask, known, city)
    if not found.items:
        return _nothing(ask, found)
    items = found.items
    intro = ""
    if found.instead:
        label = _KINDS_ASKED[found.instead].label
        person = next(word for word in ask.words if word in _AUDIENCE)
        intro = f"I haven’t recorded {_KINDS_ASKED[ask.kind].label} for {person}, but I have {label}. "
        ask = replace(ask, kind=found.instead, topic=f"{label} for {person}")
    elif found.missing:  # the kind is saved, but not this brand or model
        label = _KINDS_ASKED[ask.kind].label
        ask = replace(ask, topic=" ".join(word for word in ask.topic.split() if not set(_tokens(word)) & set(found.missing)) or label)
        gone = "” or “".join(_SHOW.get(word, word) for word in found.missing)
        intro = f"None of the {label} I have is all of “{' '.join(_SHOW.get(word, word) for word in found.missing)}”. These are the closest. " \
            if found.apart else f"I haven’t recorded “{gone}” {label}. These are the closest I have. "
        if found.apart:
            ask = replace(ask, topic=label)
    elif found.loose:
        said = [word for word in ask.topic.split() if set(_tokens(word)) & set(found.loose)]
        kept = " ".join(word for word in ask.topic.split() if word not in said)
        ask = replace(ask, topic=re.sub(r"\s+(?:for|with)$", "", kept))
        intro = f"Few or no titles say “{' '.join(said)}”, so I looked at all of them. "

    if ask.goal == "stores" and not found.missing:
        reply = _stores(ask, found, city)
    else:
        add_price_checks(db, items, city)
        add_value_scores(items)
        if ask.goal in ("check", "wait"):
            reply = _focused(ask, items, city)
        elif ask.goal == "drop":
            reply = _drops(ask, items, city)
        else:
            title, text, rows = _rank(items, "cheapest" if ask.goal == "stores" else ask.goal, ask)
            rows = rows[:MAX_CARDS]
            reply = respond(title, text, [card(*row) for row in rows], note=_note([row[0] for row in rows], city), ask=ask,
                            suggestions=_more(ask, items))
    if intro:
        reply.update(text=(intro + reply["text"]).strip(), closest=bool(found.missing), reply=intro + "\n" + reply["reply"])
    return reply
