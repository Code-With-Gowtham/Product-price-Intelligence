"""Group the same product across stores, and separate accessories from main results.

Two rules keep comparisons honest:
- A group holds at most one offer per store, so different products from the
  same store are never shown as "one product" with fake savings.
- Listings only match when nothing in them conflicts: brand, model code,
  variant words (Pro, Max...), RAM/storage, pack size and colour.
"""
import re
from functools import lru_cache

from rapidfuzz import fuzz

# ------------------------------------------------------------------ parsing

_WORD_RE = re.compile(r"[a-z0-9]+(?:[.\-][a-z0-9]+)*")
_HEAD_SPLIT_RE = re.compile(r"[,|(\[]| - | with ", re.IGNORECASE)
_QTY_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(kg|kgs|g|gm|gms|grams?|ltr|litres?|liters?|l|ml|pcs|pc|pieces?|packs?|units?)\b"
    r"(?:\s*[x×*]\s*(\d+))?",
    re.IGNORECASE,
)
_COUNT_BEFORE_RE = re.compile(r"(?<![\w.])(\d{1,3})\s*[x×*]\s*$", re.IGNORECASE)  # the "4 x " of "4 x 50 g"
_PACK_OF_RE = re.compile(r"\b(?:pack|set|combo|box)\s+of\s+(\d{1,3})\b", re.IGNORECASE)
_STORAGE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(gb|tb)\b", re.IGNORECASE)
_FIRST_NUMBER_RE = re.compile(r"(?<![\w.])(\d{1,3}[a-fh-km-vx-z]?)(?![\w.\"'%]|\s*(?:inch|in\b|cm|mm|gb|tb|w\b|mp|mah|ml|l\b|g\b|kg|hz))", re.IGNORECASE)

_UNIT_ALIASES = {
    "kg": ("g", 1000), "kgs": ("g", 1000), "g": ("g", 1), "gm": ("g", 1), "gms": ("g", 1),
    "gram": ("g", 1), "grams": ("g", 1),
    "l": ("ml", 1000), "ltr": ("ml", 1000), "litre": ("ml", 1000), "litres": ("ml", 1000),
    "liter": ("ml", 1000), "liters": ("ml", 1000), "ml": ("ml", 1),
    "pc": ("pcs", 1), "pcs": ("pcs", 1), "piece": ("pcs", 1), "pieces": ("pcs", 1),
    "pack": ("pcs", 1), "packs": ("pcs", 1), "unit": ("pcs", 1), "units": ("pcs", 1),
}

# Words that change which model it is: "iPhone 17 Pro" is not "iPhone 17 Pro Max".
_VARIANT_WORDS = {"pro", "max", "plus", "mini", "ultra", "air", "lite", "neo", "go", "fe", "se", "prime"}

# One brand sells many rices whose titles are otherwise alike: "Daawat Super Basmati" is not "Daawat Brown Basmati".
_RICE_VARIETIES = {"super", "gold", "brown", "everyday", "classic", "dubar", "mogra", "pulav", "biryani", "rozana",
                   "delight", "select", "tibar", "feast", "sona", "kolam", "ponni", "matta", "traditional", "royale"}

_COLOURS = {
    "black", "white", "silver", "grey", "gray", "blue", "red", "green", "gold", "pink", "purple",
    "orange", "burgundy", "indigo", "glacier", "midnight", "starlight", "yellow", "brown", "titanium",
}

# A listing whose title starts with one of these is an accessory for the product, not the product.
_ACCESSORY_WORDS = {
    "sleeve", "sleeves", "bag", "bags", "backpack", "backpacks", "stand", "stands", "holder", "holders",
    "mount", "mounts", "cover", "covers", "case", "cases", "skin", "skins", "protector",
    "protectors", "guard", "tempered", "cable", "cables", "charger", "chargers", "adapter", "adapters",
    "adaptor", "cord", "cords", "dock", "hub", "cooler", "cooling", "mousepad", "mouse", "keyboard",
    "keyboards", "stylus", "strap", "straps", "sticker", "stickers", "lanyard", "tripod", "replacement",
}
# Toys can mention the toy anywhere in the title ("Baby Laptop - Educational Toy").
_TOY_WORDS = {"toy", "toys"}
_MOUSE_PAD_RE = re.compile(r"\bmouse[ -]?(?:pad|mat)s?\b", re.IGNORECASE)
# Words that make another product when they come right after the searched word:
# "Laptop Table", "Laptop Cleaning Kit", "Milk Chocolate Bar", "Milk Biscuits".
_OTHER_PRODUCT_AFTER = {
    "table", "tables", "desk", "desks", "cleaner", "cleaning", "cloth", "kit", "spray", "lock",
    "chocolate", "chocolates", "bar", "bars", "biscuit", "biscuits", "cookie", "cookies", "cake", "cakes",
    "shake", "shakes", "candy", "toffee", "toffees", "rusk", "wafer", "wafers",
}
# A title that starts with one of these is a kit, cleaner or organizer, which often lists every gadget it is
# for: "Electronic Cleaning Kit with ... for Laptop, Keyboard, Mobile, Earbuds" is not a pair of earbuds.
_KIT_WORDS = {"cleaning", "cleaner", "cleaners", "kit", "kits", "organizer", "organizers", "organiser", "organisers"}
_SWEET_WORDS = {"chocolate", "chocolates", "candy", "candies", "toffee", "toffees", "lollipop"}
# Grocery shelves: a result from another shelf ("Coffee Premix ... Milk") is not what was searched.
_FOOD_SECTIONS = {"Biscuits & cookies", "Snacks", "Atta & flour", "Rice", "Coffee & tea", "Milk & dairy",
                  "Cooking essentials"}


def _words(text: str | None) -> list[str]:
    return _WORD_RE.findall((text or "").lower())


def _plain_words(text: str | None) -> list[str]:
    """Words split on every non-letter/digit: 'Sleeve-13' -> ['sleeve', '13']."""
    return re.findall(r"[a-z0-9]+", (text or "").lower())


def _head(name: str | None) -> str:
    """The part of a title before specs start: 'HP 15 Laptop, Intel i3, 8GB' -> 'HP 15 Laptop'."""
    name = re.sub(r"^\s*(?:[(\[][^)\]]*[)\]]\s*)+", "", name or "")  # '(8 pin) Nylon Cable' -> 'Nylon Cable'
    return _HEAD_SPLIT_RE.split(name, maxsplit=1)[0]


def parse_quantity(value: str | None) -> tuple[float, str, int] | None:
    """(size, unit, how many): '1 L' -> (1000, 'ml', 1); '500 ml x 2', '2 x 500 ml' and '500 ml (Pack of 2)'
    -> (500, 'ml', 2); 'Pack of 3' -> (3, 'pcs', 1). Values like '48MP' or 'Glass' -> None."""
    if not value:
        return None
    match = _QTY_RE.search(value)
    pack = _PACK_OF_RE.search(value)
    if not match:
        return (float(pack.group(1)), "pcs", 1) if pack else None
    unit, factor = _UNIT_ALIASES[match.group(2).lower()]
    size = round(float(match.group(1)) * factor, 3)
    before = _COUNT_BEFORE_RE.search(value[:match.start()])
    if match.group(3):
        count = int(match.group(3))
    elif before:
        count = int(before.group(1))
    elif pack and not (unit == "pcs" and float(pack.group(1)) == size):  # "Pack of 10 pcs" is 10 pieces, not 100
        count = int(pack.group(1))
    else:
        count = 1
    return size, unit, max(count, 1)


def listing_quantity(quantity: str | None, name: str | None) -> tuple[float, str, int] | None:
    """The size of a listing from the store's size field, with the number of packs from the title when only
    the title gives it: field "396 g" and title "Cookies, 396 g, Pack of 2" -> (396, 'g', 2)."""
    field, titled = parse_quantity(quantity), parse_quantity(name)
    if not field or not titled:
        return field or titled
    if field[:2] == titled[:2] and field[2] == 1:
        return titled
    pack = _PACK_OF_RE.search(name or "")
    if field == (1, "pcs", 1) and pack and int(pack.group(1)) > 1:
        return titled  # "1 pc" of a listing titled "Pack of 2"
    return field


def _model_codes(name: str) -> set[str]:
    """Codes mixing letters and digits, e.g. 'X1504VAP-IN005WS', 'A325-39', 'NS1500'."""
    codes = set()
    for word in _words(name):
        if len(word) < 5 or not re.search(r"\d", word) or not re.search(r"[a-z]", word):
            continue
        if re.fullmatch(r"\d+(?:\.\d+)?(gb|tb|mb|mah|mp|hz|mhz|ghz|w|cm|mm|inch|kg|g|ml|l|th|nd|rd|st)", word):
            continue
        if word.startswith(("ddr", "lpddr")):
            continue
        codes.add(word)
    return codes


def _features(item: dict) -> dict:
    """Pre-compute everything matching needs, once per listing."""
    name = item.get("name") or ""
    head = _head(name)
    head_words = set(_words(head))
    brand = (item.get("brand") or "").strip().lower() or None
    # '8 GB' and '8GB', '500 ml' and '500ml' should read as the same word.
    clean_name = " ".join(_words(re.sub(r"(\d)\s+(gb|tb|ml|g|kg|l|w)\b", r"\1\2", name, flags=re.IGNORECASE)))
    first_number = _FIRST_NUMBER_RE.search(head)
    return {
        "name": clean_name,
        "name_words": set(_words(name)),
        "compact_name": re.sub(r"[^a-z0-9]", "", name.lower()),
        "brand": brand,
        "compact_brand": re.sub(r"[^a-z0-9]", "", brand) if brand else None,
        "quantity": (quantity := listing_quantity(item.get("quantity"), name)),
        "multipack": bool(quantity and quantity[2] > 1)
        or any(int(count) > 1 for count in _PACK_OF_RE.findall(f"{name} {item.get('quantity') or ''}")),
        "storage": {round(float(v) * (1024 if u.lower() == "tb" else 1)) for v, u in _STORAGE_RE.findall(name)},
        "models": _model_codes(name),
        "variants": head_words & _VARIANT_WORDS,
        "rice": set(_plain_words(head)) & _RICE_VARIETIES if "rice" in _plain_words(name) else None,
        "colours": set(_words(name)) & _COLOURS,
        "number": first_number.group(1).lower() if first_number else None,  # "17" vs "17e": different models
    }


# ------------------------------------------------------------------ relevance

def is_accessory(item: dict, query: str) -> bool:
    """True for listings that are accessories or toys rather than the searched product.

    A search for an accessory ('laptop bag') keeps every result in the main list.
    """
    query_words = set(_plain_words(query))
    if "mouse" in query_words and not query_words & {"pad", "pads", "mat", "mats", "mousepad"} \
            and _MOUSE_PAD_RE.search(_head(item.get("name"))):
        return True  # "gaming mouse": a mouse pad is not a mouse
    if query_words & (_ACCESSORY_WORDS | _TOY_WORDS):
        return False  # the person is looking for accessories ('laptop sleeve'), so nothing is "related"
    accessory_words = _ACCESSORY_WORDS
    head_words = set(_plain_words(_head(item.get("name"))))
    if query_words & _KIT_WORDS and head_words & _KIT_WORDS:
        return False  # "laptop cleaning kit": a kit is what the person is looking for
    if head_words & accessory_words:
        return True
    # Only when the search isn't for the kit itself ("cleaning kit") and the title doesn't start with the searched
    # product either ("Harpic Toilet Cleaner" stays a main result for "harpic").
    if query_words and head_words & _KIT_WORDS \
            and not {_stem(word) for word in head_words} & {_stem(word) for word in query_words}:
        return True
    words = _plain_words(item.get("name"))
    if set(words) & _TOY_WORDS:
        return True
    # '... Laptop Backpack ...', 'Laptop Table', 'Milk Chocolate': another product named after the searched word.
    # Not when that next word was searched too: "cleaning kit", "laptop table", "milk chocolate".
    # "Milk Chocolate Bar" is still the chocolate that was searched.
    if any(word in query_words and following not in query_words
           and not (word in _SWEET_WORDS and following in ("bar", "bars"))
           and (following in accessory_words or following in _OTHER_PRODUCT_AFTER)
           for word, following in zip(words, words[1:])):
        return True
    # 'Cleaning Cloth for Laptop Screen': made for the searched product, when it isn't named before "for".
    for index, word in enumerate(words):
        if word == "for" and set(words[index + 1:index + 3]) & query_words and not set(words[:index]) & query_words:
            return True
    return False


def _stem(word: str) -> str:
    return word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith("ss") else word


# Other names stores use for a searched word. Phrases, not single words: "wheat flour" is atta,
# but "gram flour" (besan) and "multigrain flour" are not.
_SYNONYMS = {
    "atta": ("aata", "wheat flour", "chakki"),
    "curd": ("dahi",), "dahi": ("curd",),
    "earbuds": ("earphones", "tws"), "earphones": ("earbuds", "tws"),
    "smartphone": ("mobile phone",), "mobile": ("smartphone",),
    "smartwatch": ("smart watch",),
}


def _mentions_query(item: dict, query_words: set[str]) -> bool:
    stems = {_stem(w) for w in query_words}
    words = _plain_words(item.get("name"))
    if any(_stem(w) in stems for w in words):
        return True
    text = " " + " ".join(words) + " "
    return any(f" {phrase} " in text for word in query_words for phrase in _SYNONYMS.get(word, ()))


def split_by_relevance(items: list[dict], query: str) -> tuple[list[dict], list[dict]]:
    """Split listings into (main results, accessories & related)."""
    main, related, _ = split_with_match(items, query)
    return main, related


def split_with_match(items: list[dict], query: str) -> tuple[list[dict], list[dict], bool]:
    """Like split_by_relevance, and also says whether any result is the searched product itself.
    False means every result was only related (a "milk" search that saved only milk chocolates)."""
    from .deals import section_for  # deals imports this module

    main, related = [], []
    query_section = section_for(query)
    query_sweet = bool(set(_plain_words(query)) & _SWEET_WORDS)
    for item in items:
        name = item.get("name") or ""
        item_section = section_for(name)
        other_shelf = query_section in _FOOD_SECTIONS and (
            (item_section in _FOOD_SECTIONS and item_section != query_section)
            # "Cadbury Dairy Milk Fruit & Nut Chocolate Bar" is a chocolate, not milk
            or (not query_sweet and bool(set(_plain_words(name)) & _SWEET_WORDS)))
        (related if other_shelf or is_accessory(item, query) else main).append(item)

    # When the search is for one brand's product ('iPhone' -> nearly all Apple), other brands'
    # listings that never mention the searched words are unrelated (a Motorola phone).
    query_words = set(_plain_words(query))
    brands = [(item.get("brand") or "").strip().lower() for item in main if _mentions_query(item, query_words)]
    brands = [brand for brand in brands if brand]
    if len(brands) >= 3:
        top = max(set(brands), key=brands.count)
        if brands.count(top) / len(brands) >= 0.8:
            keep = []
            for item in main:
                brand = (item.get("brand") or "").strip().lower()
                if brand and brand != top and not _mentions_query(item, query_words):
                    related.append(item)
                else:
                    keep.append(item)
            main = keep

    # When most results name what was searched ('atta'), the ones that never mention it (maida, suji,
    # sattu) are other products the store added; they move to the related section.
    if query_words and main:
        mentioning = [item for item in main if _mentions_query(item, query_words)]
        if len(mentioning) >= 0.6 * len(main) and len(mentioning) < len(main):
            related += [item for item in main if not _mentions_query(item, query_words)]
            main = mentioning

    if not main:  # e.g. every result is a cover: show them as the main results, marked as not exact
        return related, [], False
    return main, related, True


# ------------------------------------------------------------------ matching

def _conflicts(a: dict, b: dict) -> bool:
    """True when two listings are clearly different products."""
    if a["brand"] and b["brand"] and a["brand"] != b["brand"]:
        # Some stores leave the brand out of the field but keep it in the name.
        if a["brand"] not in b["name_words"] and b["brand"] not in a["name_words"]:
            return True
    # Only one store gave a brand: the other listing must name it ("MillD High Protein Atta" is not
    # Aashirvaad's "High Protein Atta"; "Anveshan ... Atta" is not "Sugar.fit ... Atta").
    for branded, other in ((a, b), (b, a)):
        if branded["compact_brand"] and not other["brand"] and branded["compact_brand"] not in other["compact_name"]:
            return True
    if a["quantity"] and b["quantity"] and a["quantity"] != b["quantity"]:
        return True
    if (a["multipack"] and not b["quantity"]) or (b["multipack"] and not a["quantity"]):
        return True  # "T-Shirt (Pack of 2)" and a "T-Shirt" with no count: the price may be for a single one
    if a["storage"] != b["storage"]:  # also when only one says "256 GB": the price may be for another size
        return True
    if a["models"] and b["models"] and not a["models"] & b["models"]:
        return True
    if a["variants"] != b["variants"]:
        return True
    if a["rice"] is not None and b["rice"] is not None \
            and (a["rice"] != b["rice"] or bool(a["quantity"]) != bool(b["quantity"])):
        return True  # another variety, or a bag of unknown size next to a 1 kg one
    if a["colours"] and b["colours"] and not a["colours"] & b["colours"]:
        return True
    if a["number"] and b["number"] and a["number"] != b["number"]:
        return True
    return False


@lru_cache(maxsize=20_000)
def _saved_features(name: str, brand: str | None, quantity: str | None) -> dict:
    """_features, remembered: recommendations compare the same few hundred titles thousands of times."""
    return _features({"name": name, "brand": brand, "quantity": quantity})


def confidence(left: dict, right: dict) -> float:
    """Similarity score (0-100) for two listings; 0 when they cannot be the same product."""
    a, b = (_saved_features(item.get("name") or "", item.get("brand"), item.get("quantity")) for item in (left, right))
    return _score(a, b)


def _score(a: dict, b: dict) -> float:
    if _conflicts(a, b):
        return 0.0
    name_score = fuzz.token_set_ratio(a["name"], b["name"])
    brand_score = 100 if a["brand"] and a["brand"] == b["brand"] else 80
    quantity_score = 100 if a["quantity"] and a["quantity"] == b["quantity"] else 85
    return round(name_score * 0.7 + brand_score * 0.15 + quantity_score * 0.15, 1)


def match_products(items: list[dict], threshold: float = 80) -> list[dict]:
    """Group listings of the same product sold on different stores."""
    groups: list[dict] = []
    for item in items:
        features = _features(item)
        platform = (item.get("platform") or "").lower()
        best, best_score = None, 0.0
        for group in groups:
            if platform and platform in group["_platforms"]:
                continue  # one offer per store: a second listing from the same store is a different product
            scores = [_score(features, other) for other in group["_features"]]
            score = 0.0 if min(scores) == 0 else max(scores)
            if score > best_score:
                best, best_score = group, score
        if best is not None and best_score >= threshold:
            best["offers"].append(item)
            best["_features"].append(features)
            best["_platforms"].add(platform)
            best["_scores"].append(best_score)
            if len(item.get("name") or "") < len(best["representative"].get("name") or ""):
                best["representative"] = item
        else:
            groups.append({
                "representative": item,
                "offers": [item],
                "_features": [features],
                "_platforms": {platform},
                "_scores": [],
            })

    # Second pass: listings are compared in the order the stores sent them, so two groups of the
    # same product can form before the listing that links them arrives. Join them now.
    merged = True
    while merged:
        merged = False
        for i, first in enumerate(groups):
            for second in groups[i + 1:]:
                if first["_platforms"] & second["_platforms"]:
                    continue
                scores = [_score(a, b) for a in first["_features"] for b in second["_features"]]
                if min(scores) == 0 or max(scores) < threshold:
                    continue
                first["offers"] += second["offers"]
                first["_features"] += second["_features"]
                first["_platforms"] |= second["_platforms"]
                first["_scores"] += second["_scores"] + [max(scores)]
                if len(second["representative"].get("name") or "") < len(first["representative"].get("name") or ""):
                    first["representative"] = second["representative"]
                groups.remove(second)
                merged = True
                break
            if merged:
                break

    result = []
    for group in groups:
        offers = sorted(
            (offer for offer in group["offers"] if offer.get("selling_price") is not None),
            key=lambda offer: offer["selling_price"],
        )
        # Offers the store listed without a price stay visible (with a link to the store), after the priced ones.
        unpriced = [offer for offer in group["offers"] if offer.get("selling_price") is None]
        scores = group["_scores"]
        result.append({
            "representative": group["representative"],
            "offers": offers + unpriced,
            "store_count": len({(offer.get("platform") or "").lower() for offer in offers}),
            "confidence": round(sum(scores) / len(scores), 1) if scores else 100.0,
            "lowest_price": offers[0]["selling_price"] if offers else None,
            "potential_savings": offers[-1]["selling_price"] - offers[0]["selling_price"] if len(offers) > 1 else 0,
        })
    # Products sold on several stores (real comparisons) first, products without any price last;
    # otherwise keep the stores' order.
    result.sort(key=lambda group: (-group["store_count"], group["lowest_price"] is None))
    return result
