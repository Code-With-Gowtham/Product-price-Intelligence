"""Search ideas from the shopper's own searches, read from the products NEXBUY already has.

For a search such as "i phone 17", the names of matching products show what people go on to look
for: "iPhone 17 Pro Max", "iPhone 17 Tempered Glass". The most common of these become ideas.
No store API call is made: only product names already in the database are read.
"""
import re
from collections import Counter, defaultdict

from sqlalchemy import or_
from sqlalchemy.orm import Session

from ..models import Product, SearchHistory
from .product_matching import _COLOURS, _head
from .saved_search import _singular, query_terms, term_pattern

MAX_SEARCHES = 5            # most recent distinct searches used
MAX_IDEAS_PER_SEARCH = 3
MAX_NAMES = 1500            # product names read per search
MIN_PRODUCTS = 2            # an idea must come from at least this many products

# Words after which the name stops describing the product and starts listing specs or filler.
_STOP_WORDS = {
    "with", "for", "and", "&", "of", "in", "by", "the", "to", "a", "an", "from", "at", "on", "or", "is", "only",
    "pack", "combo", "set", "new", "latest", "original", "compatible", "edition", "version", "model", "pcs", "pieces",
    "men", "women", "mens", "womens", "boys", "girls", "kids", "unisex", "multicolor", "multicolour", "transparent",
    "black", "white",
    # Pieces of a longer description: "15.6 Inch Laptop", "Slim Fit T-Shirt", "Round Neck T-Shirt".
    "inch", "inches", "fit", "neck", "grain", "size", "free", "type", "style", "premium", "best", "upto", "up",
}
# Words that only end a longer description when they come before the search words:
# "Half Sleeve T-Shirt", "Casual Wear T-Shirt", "Water Resistant Laptop Sleeve".
_BEFORE_ONLY_STOP = {"sleeve", "sleeves", "half", "full", "wear", "resistant", "proof", "waterproof", "sync"}
_EXTRA_COLOURS = {"maroon", "navy", "beige", "olive", "cream", "lavender", "sage", "teal", "peach", "khaki", "charcoal",
                  "multi", "violet", "rose", "mint", "sky", "dark", "light", "cosmic", "space"}
_SPEC_RE = re.compile(r"^\d+(?:\.\d+)?(?:gb|tb|mb|mp|mah|w|cm|mm|inch|in|kg|g|ml|l|hz|ghz|pcs|pc|x)$|^\d{3,}$", re.IGNORECASE)
_WORD_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9'+]*")


def _compact(text: str) -> str:
    return re.sub(r"[^0-9a-z]", "", text.casefold())


def _is_describing(word: str) -> bool:
    folded = word.casefold()
    return not (folded in _STOP_WORDS or folded in _COLOURS or folded in _EXTRA_COLOURS or folded.endswith("'s")
                or _SPEC_RE.match(word) or len(word) == 1)


def _idea_key(idea: str) -> str:
    """"Sneakers Shoes" and "Sneaker Shoes" are one idea."""
    return "".join(_singular(word) for word in re.findall(r"[0-9a-z]+", idea.casefold()))  # "T-Shirt" = "Tshirt"


def _tail_words(text: str) -> list[str]:
    """Up to two describing words right after the search words: "Pro Max", "Tempered Glass"."""
    words = []
    for word in _WORD_RE.findall(text):
        if not _is_describing(word):
            break
        words.append(word)
        if len(words) == 2:
            break
    return words


def ideas_for_search(db: Session, query: str) -> list[tuple[str, int]]:
    """(idea, how many products name it), most common first, for one search."""
    terms = query_terms(query)
    if not terms:
        return []
    patterns = [term_pattern(parts) for parts in terms]
    keys = [max((_singular(p) if p == parts[-1] else p for p in parts), key=len) for parts in terms]
    keys = [key for key in keys if len(key) >= 2]
    if not keys:
        return []
    rows = [(name, brand) for name, brand in (
        db.query(Product.name, Product.brand)
        .filter(or_(*[Product.name.ilike(f"%{key}%") for key in keys]), ~Product.external_id.startswith("seed-"))
        .limit(MAX_NAMES)
    )]
    counts: Counter = Counter()
    spellings: dict[str, Counter] = defaultdict(Counter)
    searched = _compact(query)
    matched = []
    for name, brand in rows:
        head = _head(name)
        found = [match for pattern in patterns if (match := pattern.search(head))]
        if found:
            matched.append((head, brand, found))
    # Names holding every search word, when there are enough: "gaming mouse" then ignores "TUF Gaming" laptops.
    complete = [entry for entry in matched if len(entry[2]) == len(patterns)]
    if len(complete) >= MIN_PRODUCTS:
        matched = complete
    for head, brand, found in matched:
        start, end = min(m.start() for m in found), max(m.end() for m in found)
        if end - start > 40:
            continue  # the search words are far apart: not one phrase
        base = head[start:end].strip()
        tail = _tail_words(head[end:])
        before = _WORD_RE.findall(head[:start])[-1:]
        brand_word = (brand or "").strip().casefold() or head.split()[0].casefold()  # a store may leave the brand out
        before = [word for word in before if _is_describing(word) and word.casefold() not in _BEFORE_ONLY_STOP
                  and word.casefold() not in brand_word.split()]
        if tail:
            before = []  # "Foldable Laptop Stand": the product is the "Laptop Stand", not a "Foldable Laptop"
        # "iPhone 17 Pro", "iPhone 17 Pro Max", and the word in front: "Polo T-Shirt", "Chakki Atta".
        phrases = [[base, *tail[:size]] for size in (1, 2) if len(tail) >= size] + [[*before, base]] * bool(before)
        for words in phrases:
            idea = " ".join(words)
            key = _idea_key(idea)
            if _compact(idea) == searched:
                continue
            counts[key] += 1
            spellings[key][idea] += 1
    ideas = []
    for key, count in counts.most_common():
        if count < MIN_PRODUCTS:
            break
        ideas.append((spellings[key].most_common(1)[0][0], count))
    return ideas


def search_ideas(db: Session, searches: list[SearchHistory], limit: int = 6) -> list[dict]:
    """Ideas from the shopper's recent searches, taken in turn so one search can't fill the row."""
    recent, seen_queries = [], set()
    for search in searches:  # newest first
        query = " ".join((search.query or "").split())
        if query and _compact(query) not in seen_queries:
            seen_queries.add(_compact(query))
            recent.append(query)
        if len(recent) == MAX_SEARCHES:
            break
    per_search = []
    for query in recent:
        ideas = []
        for idea, _count in ideas_for_search(db, query):
            compact = _compact(idea)
            if compact in seen_queries:
                continue
            if any(_compact(other).startswith(compact) or compact.startswith(_compact(other)) for other, _ in ideas):
                continue  # "iPhone 17 Pro Max" adds little next to "iPhone 17 Pro"
            ideas.append((idea, query))
            if len(ideas) == MAX_IDEAS_PER_SEARCH:
                break
        per_search.append(ideas)
    chosen, taken = [], set()
    for round_index in range(MAX_IDEAS_PER_SEARCH):
        for ideas in per_search:
            if round_index < len(ideas) and len(chosen) < limit:
                idea, query = ideas[round_index]
                if _compact(idea) not in taken:
                    taken.add(_compact(idea))
                    chosen.append({"title": _display(idea), "search_query": idea,
                                   "reason": f"Based on your search “{query}”."})
    return chosen


def _display(idea: str) -> str:
    """Keep the store's spelling ("iPhone", "OnePlus") but capitalise all-lowercase words."""
    return " ".join(word[:1].upper() + word[1:] if word.islower() else word for word in idea.split())
