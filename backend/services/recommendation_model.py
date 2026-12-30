from datetime import datetime, timedelta, timezone
from collections import Counter
from math import log1p
import re
from typing import Any

from sqlalchemy import func
from sqlalchemy.orm import Session

from ..models import PriceAlert, PriceHistory, Product, ProductInteraction, SearchHistory, User, Wishlist
from ..utils.times import utc_iso
from .cities import seen_in, user_city
from .price_check import price_checks
from .price_tracking import is_buyable
from .search_ideas import search_ideas
from .product_matching import _STORAGE_RE, _head, _words, confidence
from .value_score import add_value_scores


_HISTORY_DAYS = 180
_MAX_USER_EVENTS = 100
_MAX_PRODUCT_SUGGESTIONS = 8
_MAX_PRODUCT_CANDIDATES = 2000   # most recently priced products considered
_PRODUCT_PRICE_MAX_AGE_DAYS = 14  # older prices are too stale to show as "from ₹X"
_MIN_PRODUCT_SIMILARITY = 0.2     # the product must clearly share words with one search or click
_MAX_PICKS_PER_REASON = 2
_VALUE_PULL = 0.6                 # a value score of 0 / 50 / 100 multiplies the match by 0.7 / 1.0 / 1.3
_SAME_PRODUCT = 80                # product_matching confidence for "same product, other store"


def _text_similarity():
    """scikit-learn, loaded at the first use: it takes longer to load than the rest of NEXBUY together, and
    the free host starts the site again after every quiet spell, with a visitor waiting."""
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.metrics.pairwise import cosine_similarity
    return TfidfVectorizer, cosine_similarity


def personalized_queries(age: int | None, gender: str | None) -> list[dict[str, str]]:
    if age is None:
        life_stage = "adult"
    elif age < 18:
        life_stage = "teen"
    elif age < 30:
        life_stage = "young_adult"
    elif age < 50:
        life_stage = "adult"
    elif age < 65:
        life_stage = "middle_age"
    else:
        life_stage = "senior"

    queries = {
        "teen": ["school backpack", "sports shoes", "wireless earbuds", "notebooks"],
        "young_adult": ["wireless earbuds", "smart watch", "laptop accessories", "fitness products"],
        "adult": ["smart watch", "home appliances", "office essentials", "health supplements"],
        "middle_age": ["home appliances", "fitness equipment", "books", "kitchen essentials"],
        "senior": ["health monitoring device", "comfortable footwear", "reading lamp", "kitchen essentials"],
    }
    stage_label = life_stage.replace("_", " ")
    article = "an" if stage_label[0] in "aeiou" else "a"
    items = [
        {
            "title": query.title(),
            "search_query": query,
            "reason": f"Suggested for {article} {stage_label} profile.",
        }
        for query in queries[life_stage]
    ]

    gender_catalogs = {
        "male": ("Men’s personal care", "men's personal care"),
        "female": ("Women’s personal care", "women's personal care"),
        "non_binary": ("Inclusive personal care", "personal care"),
        "prefer_not_to_say": ("Personal care", "personal care"),
    }
    catalog_title, catalog_query = gender_catalogs.get(gender or "", ("Personal care", "personal care"))
    items.append({
        "title": catalog_title,
        "search_query": catalog_query,
        "reason": "Catalog suggestion uses the gender preference selected on your profile.",
    })
    return items


def build_recommendations(db: Session, user: User, limit: int = 6) -> dict[str, Any]:
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    cutoff = now - timedelta(days=_HISTORY_DAYS)
    searches = (
        db.query(SearchHistory)
        .filter(
            SearchHistory.user_id == user.id,
            SearchHistory.result_count > 0,
            SearchHistory.created_at >= cutoff,
        )
        .order_by(SearchHistory.created_at.desc())
        .limit(_MAX_USER_EVENTS)
        .all()
    )
    clicks = (
        db.query(ProductInteraction)
        .filter(
            ProductInteraction.user_id == user.id,
            ProductInteraction.created_at >= cutoff,
        )
        .order_by(ProductInteraction.created_at.desc())
        .limit(_MAX_USER_EVENTS)
        .all()
    )

    previously_seen = {
        _normalize(search.query)
        for search in searches
        if search.query
    }
    previously_seen.update(
        _normalize(click.product_name)
        for click in clicks
        if click.product_name
    )

    candidates: list[dict[str, Any]] = []
    candidate_by_query: dict[str, dict[str, Any]] = {}

    def add_candidate(
        title: str,
        query: str,
        reason: str,
        profile_prior: float = 0.0,
        popularity: int = 0,
        brand: str | None = None,
        category: str | None = None,
    ) -> None:
        normalized_query = _normalize(query)
        if not re.search(r"\w", normalized_query) or normalized_query in previously_seen:
            return
        existing = candidate_by_query.get(normalized_query)
        if existing:
            existing["popularity"] = max(existing["popularity"], popularity)
            return
        candidate = {
            "title": title,
            "search_query": query,
            "reason": reason,
            "profile_prior": profile_prior,
            "popularity": popularity,
            "brand": brand or "",
            "category": category or "",
        }
        candidates.append(candidate)
        candidate_by_query[normalized_query] = candidate

    for item in personalized_queries(user.age, user.gender):
        add_candidate(
            item["title"],
            item["search_query"],
            item["reason"],
            profile_prior=1.0,
        )

    search_count = func.count(SearchHistory.id)
    other_searchers = func.count(func.distinct(SearchHistory.user_id))
    popular_searches = (
        db.query(func.min(SearchHistory.query), search_count, other_searchers)
        .filter(
            SearchHistory.user_id.isnot(None),
            SearchHistory.user_id != user.id,
            SearchHistory.result_count > 0,
            SearchHistory.created_at >= cutoff,
        )
        .group_by(func.lower(func.trim(SearchHistory.query)))
        .having(other_searchers >= 2)
        .order_by(search_count.desc())
        .limit(30)
        .all()
    )
    for query, count, _ in popular_searches:
        if query:
            add_candidate(
                query.title(),
                query,
                "Popular with other shoppers.",
                popularity=int(count),
            )

    click_count = func.count(ProductInteraction.id)
    other_clickers = func.count(func.distinct(ProductInteraction.user_id))
    popular_clicks = (
        db.query(
            func.min(ProductInteraction.product_name),
            func.min(ProductInteraction.brand),
            func.min(ProductInteraction.category),
            click_count,
            other_clickers,
        )
        .filter(
            ProductInteraction.user_id != user.id,
            ProductInteraction.created_at >= cutoff,
        )
        .group_by(func.lower(func.trim(ProductInteraction.product_name)))
        .having(other_clickers >= 2)
        .order_by(click_count.desc())
        .limit(30)
        .all()
    )
    for name, brand, category, count, _ in popular_clicks:
        if name:
            add_candidate(
                name,
                name,
                "Popular with other shoppers.",
                popularity=int(count),
                brand=brand,
                category=category,
            )

    signals: list[tuple[str, float]] = []
    for search in searches:
        if search.query:
            signals.append((search.query, _recency_weight(search.created_at, now)))
    for click in clicks:
        text = " ".join(
            value for value in (
                click.search_query,
                click.product_name,
                click.brand,
                click.category,
            )
            if value
        )
        if text:
            signals.append((text, 3.0 * _recency_weight(click.created_at, now)))

    if signals and candidates:
        candidate_documents = [
            " ".join(
                value for value in (
                    candidate["title"],
                    candidate["search_query"],
                    candidate["brand"],
                    candidate["category"],
                )
                if value
            )
            for candidate in candidates
        ]
        TfidfVectorizer, cosine_similarity = _text_similarity()
        vectorizer = TfidfVectorizer(
            ngram_range=(1, 2),
            token_pattern=_MATCH_TOKENS,
            strip_accents="unicode",
            sublinear_tf=True,
        )
        vectors = vectorizer.fit_transform([_with_compounds(text) for text in candidate_documents + [text for text, _ in signals]])
        candidate_vectors = vectors[:len(candidates)]
        signal_vectors = vectors[len(candidates):]
        similarities = cosine_similarity(candidate_vectors, signal_vectors)
        total_weight = sum(weight for _, weight in signals)
        behavior_scores = [
            float(sum(float(similarities[index, signal_index]) * weight
                      for signal_index, (_, weight) in enumerate(signals)) / total_weight)
            for index in range(len(candidates))
        ]
    else:
        behavior_scores = [0.0] * len(candidates)

    popularity_values = [log1p(candidate["popularity"]) for candidate in candidates]
    max_popularity = max(popularity_values, default=0.0)
    for index, candidate in enumerate(candidates):
        popularity_score = popularity_values[index] / max_popularity if max_popularity else 0.0
        if signals:
            score = (
                0.70 * behavior_scores[index]
                + 0.20 * candidate["profile_prior"]
                + 0.10 * popularity_score
            )
        else:
            score = 0.80 * candidate["profile_prior"] + 0.20 * popularity_score
        candidate["score"] = score
        if behavior_scores[index] >= 0.08:
            candidate["reason"] = "Related to your recent searches and product clicks."

    candidates.sort(
        key=lambda candidate: (
            -candidate["score"],
            -candidate["profile_prior"],
            -candidate["popularity"],
            candidate["search_query"].casefold(),
        )
    )

    return {
        "model": "tfidf_content_similarity",
        "learning_status": "personalized" if signals else "cold_start",
        "behavior_events": len(searches) + len(clicks),
        "products": suggest_tracked_products(db, user, searches, clicks, now),
        "items": _explore_ideas(db, searches, candidates, limit),
    }


_MIN_IDEAS = 4


def _explore_ideas(db: Session, searches: list[SearchHistory], candidates: list[dict[str, Any]], limit: int) -> list[dict]:
    """Ideas from the shopper's own searches first; profile ideas only fill the row when there are too few."""
    ideas = search_ideas(db, searches, limit=limit)
    taken = {re.sub(r"[^0-9a-z]", "", idea["search_query"].casefold()) for idea in ideas}
    # Search ideas found: profile ideas only top the row up. None found: the ranked ideas fill it as before.
    wanted = max(len(ideas), min(limit, _MIN_IDEAS)) if ideas else limit
    for candidate in candidates:
        if len(ideas) >= wanted:
            break
        key = re.sub(r"[^0-9a-z]", "", candidate["search_query"].casefold())
        if key not in taken:
            taken.add(key)
            ideas.append({"title": candidate["title"], "search_query": candidate["search_query"], "reason": candidate["reason"]})
    return ideas


def suggest_tracked_products(
    db: Session,
    user: User,
    searches: list[SearchHistory],
    clicks: list[ProductInteraction],
    now: datetime,
    limit: int = _MAX_PRODUCT_SUGGESTIONS,
) -> list[dict[str, Any]]:
    """Products NEXBUY already has current prices for, ranked by similarity to the user's own activity and
    then by value: among products that match equally well, the better rated and better priced one comes first.

    Each suggestion is one product across stores, priced at its cheapest buyable listing, with the
    search or click that led to it. Products the user already watches or has alerts on are left out.
    """
    # (text compared with products, weight, explanation shown to the user)
    signals: list[tuple[str, float, str, str | None]] = []
    for search in searches:
        if search.query:
            signals.append((search.query, _recency_weight(search.created_at, now), f"Because you searched “{search.query.strip()}”.", None))
    searched = {search.query.strip().casefold() for search in searches if search.query}
    for click in clicks:
        # Older clicks from the Deals page carry the deal section ("Shoes & footwear") as their query:
        # only a query the shopper really searched counts as a search.
        query = (click.search_query or "").strip()
        if query.casefold() not in searched:
            query = ""
        text = " ".join(v for v in (query, click.product_name, click.brand, click.category) if v)
        if text:
            label = (f"Because you searched “{query}”." if query
                     else f"Similar to “{click.product_name}”, which you viewed.")
            signals.append((text, 3.0 * _recency_weight(click.created_at, now), label, click.product_name))
    if not signals:
        return []

    city = user_city(db, user)
    latest_ids = (
        db.query(func.max(PriceHistory.id))
        .filter(PriceHistory.observed_at >= now - timedelta(days=_PRODUCT_PRICE_MAX_AGE_DAYS), seen_in(city))
        .group_by(PriceHistory.product_id)
    )
    rows = (
        db.query(Product, PriceHistory)
        .join(PriceHistory, PriceHistory.product_id == Product.id)
        .filter(PriceHistory.id.in_(latest_ids.scalar_subquery()))
        .order_by(PriceHistory.observed_at.desc())
        .limit(_MAX_PRODUCT_CANDIDATES)
        .all()
    )
    rows = [(product, price) for product, price in rows if is_buyable(price.availability)]
    if not rows:
        return []

    owned_ids = {pid for (pid,) in db.query(Wishlist.product_id).filter(Wishlist.user_id == user.id)}
    owned_ids |= {pid for (pid,) in db.query(PriceAlert.product_id).filter(PriceAlert.user_id == user.id)}
    owned = [_listing(product) for product in db.query(Product).filter(Product.id.in_(owned_ids))] if owned_ids else []

    documents = [" ".join(v for v in (p.name, p.brand, p.category) if v) for p, _ in rows]
    TfidfVectorizer, cosine_similarity = _text_similarity()
    vectorizer = TfidfVectorizer(token_pattern=_MATCH_TOKENS, strip_accents="unicode", sublinear_tf=True)
    vectors = vectorizer.fit_transform([_with_compounds(text) for text in documents + [text for text, _, _, _ in signals]])
    similarities = cosine_similarity(vectors[:len(rows)], vectors[len(rows):])
    total_weight = sum(weight for _, weight, _, _ in signals)

    scored = []
    for index, (product, price) in enumerate(rows):
        contributions = [float(similarities[index, j]) * weight for j, (_, weight, _, _) in enumerate(signals)]
        best = max(range(len(signals)), key=lambda j: contributions[j])
        if float(similarities[index, best]) < _MIN_PRODUCT_SIMILARITY:
            continue  # no real overlap with anything the user did
        reason, opened = signals[best][2], signals[best][3]
        if opened and opened.strip().casefold() == (product.name or "").strip().casefold():
            reason = "You opened this product earlier."
        scored.append((sum(contributions) / total_weight, product, price, reason))
    checks = price_checks(db, {product.id for _, product, _, _ in scored}, city)
    values = {item["product_id"]: item for item in add_value_scores([
        {**_listing(product), "product_id": product.id, "category": product.category, "rating": product.rating,
         "rating_count": product.rating_count, "selling_price": price.selling_price,
         "availability": price.availability, "check": checks.get(product.id), "reason": reason}
        for _, product, price, reason in scored], group_key="reason")}

    def value_factor(product: Product) -> float:
        value = values[product.id]["value"]
        return 1 + _VALUE_PULL * (value["score"] - 50) / 100 if value else 1.0  # unrated: neither helped nor hurt

    scored = [(score * value_factor(product), product, price, reason) for score, product, price, reason in scored]
    scored.sort(key=lambda entry: (-entry[0], entry[2].selling_price))

    # Each matching listing starts a product; its listings on other stores join it even when their
    # wording doesn't match the search ("Smartwatch" vs "smart watch").
    def same_brand(a: Product, b: Product) -> bool:
        return not a.brand or not b.brand or a.brand.casefold() == b.brand.casefold()

    used: set[int] = set()
    picked_models: list[tuple] = []

    def build_family(product: Product, price: PriceHistory, reason: str) -> dict[str, Any] | None:
        listing = _listing(product)
        if product.id in owned_ids or any(confidence(listing, other) >= _SAME_PRODUCT for other in owned):
            return None  # already on the Watchlist or alerts, on this or another store
        family = {"reason": reason, "listings": [listing], "platforms": {price.platform.lower()},
                  "offers": [(price, product)]}
        used.add(product.id)
        for other, other_price in rows:
            other_listing = _listing(other)
            if (other.id in used or other_price.platform.lower() in family["platforms"]
                    or not same_brand(product, other)
                    or not all(confidence(other_listing, member) >= _SAME_PRODUCT for member in family["listings"])):
                continue
            family["listings"].append(other_listing)
            family["platforms"].add(other_price.platform.lower())
            family["offers"].append((other_price, other))
            used.add(other.id)
        return family

    # Pass 1: at most 2 picks per search or click, so one busy search (60 live "atta" listings)
    # can't push out the user's other interests, and at most 2 per brand.
    # Pass 2: fill free slots, still at most 2 per brand. Pass 3: fill what is left in score order.
    chosen: list[dict[str, Any]] = []
    per_reason: Counter = Counter()
    per_brand: Counter = Counter()
    for cap_reason, cap_brand in ((True, True), (False, True), (False, False)):
        for score, product, price, reason in scored:
            if len(chosen) >= limit:
                break
            brand = _brand_key(product)
            if product.id in used or (cap_reason and per_reason[reason] >= _MAX_PICKS_PER_REASON) \
                    or (cap_brand and per_brand[brand] >= _MAX_PICKS_PER_REASON):
                continue
            key = _variant_key(product)
            if any(_same_model(key, other) for other in picked_models):
                continue  # the same phone in another colour is not a new suggestion
            family = build_family(product, price, reason)
            if family is not None:
                picked_models.append(key)
                family["rank"] = score
                chosen.append(family)
                per_reason[reason] += 1
                per_brand[brand] += 1
    chosen.sort(key=lambda family: -family["rank"])

    suggestions = []
    for family in chosen:
        price, product = min(family["offers"], key=lambda offer: offer[0].selling_price)
        names = [p.name for _, p in family["offers"]]
        suggestions.append({
            "product_id": product.id,
            "product_ids": [p.id for _, p in family["offers"]],
            "name": min(names, key=len),
            "brand": product.brand,
            "quantity": product.quantity,
            "image_url": product.image_url,
            "price": price.selling_price,
            "platform": price.platform,
            "store_count": len(family["platforms"]),
            "observed_at": utc_iso(price.observed_at),
            "is_sample": product.is_sample,
            "reason": family["reason"],
            "rating": product.rating,
            "rating_count": product.rating_count,
            "value": (values.get(product.id) or {}).get("value"),
        })
    return suggestions


# Words of two or more characters: a lone "I" in "Cashew I Jeera" must not match the "i" of "i phone 17".
_MATCH_TOKENS = r"(?u)\b\w\w+\b"
_SPLIT_LETTER = re.compile(r"(?<!\w)([^\W\d_])[\s\-]+([^\W\d_]{2,})")


def _with_compounds(text: str) -> str:
    """Add the joined form of a lone letter and the next word, so "i phone" also reads "iphone" and
    "T-Shirt" also reads "tshirt" once one-letter words are ignored."""
    joined = [first + rest for first, rest in _SPLIT_LETTER.findall(text or "")]
    return " ".join([text or "", *joined])


def _variant_key(product: Product) -> tuple:
    """Brand, model words and storage, without the colour: "Apple iPhone 17 (Sage, 256 GB)" and
    "iPhone 17 (256 GB, Black)" are one model in two colours."""
    brand = (product.brand or "").strip().casefold()
    words = frozenset(word for word in _words(_head(product.name or "")) if word != brand)
    storage = frozenset(v.lower() + u.lower() for v, u in _STORAGE_RE.findall(product.name or ""))
    return brand, words, storage


def _same_model(a: tuple, b: tuple) -> bool:
    """Same model words and storage, and the same brand (or a store that left the brand out)."""
    (brand_a, words_a, storage_a), (brand_b, words_b, storage_b) = a, b
    if brand_a and brand_b and brand_a != brand_b:
        return False
    return storage_a == storage_b and words_a - {brand_b} == words_b - {brand_a}


def _brand_key(product: Product) -> str:
    """The brand, or the first word of the name when the store gave no brand ("MillD High Protein Atta")."""
    if product.brand and product.brand.strip():
        return product.brand.strip().casefold()
    words = (product.name or "").split()
    return words[0].casefold() if words else ""


def _listing(product: Product) -> dict[str, Any]:
    return {"name": product.name, "brand": product.brand, "quantity": product.quantity}


def _normalize(value: str) -> str:
    return re.sub(r"\s+", " ", value.casefold()).strip()


def _recency_weight(timestamp: datetime, now: datetime) -> float:
    age_days = max(0.0, (now - timestamp).total_seconds() / 86400)
    return 1.0 / (1.0 + age_days / 45)
