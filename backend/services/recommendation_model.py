from datetime import datetime, timedelta, timezone
from math import log1p
import re
from typing import Any

from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity
from sqlalchemy import func
from sqlalchemy.orm import Session

from ..models import ProductInteraction, SearchHistory, User


_HISTORY_DAYS = 180
_MAX_USER_EVENTS = 100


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
    items = [
        {
            "title": query.title(),
            "search_query": query,
            "reason": f"Suggested for a {life_stage.replace('_', ' ')} profile.",
        }
        for query in queries[life_stage]
    ]

    gender_catalogs = {
        "male": ("Men's personal care", "men's personal care"),
        "female": ("Women's personal care", "women's personal care"),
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
        vectorizer = TfidfVectorizer(
            ngram_range=(1, 2),
            token_pattern=r"(?u)\b\w+\b",
            strip_accents="unicode",
            sublinear_tf=True,
        )
        vectors = vectorizer.fit_transform(candidate_documents + [text for text, _ in signals])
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
        "items": [
            {
                "title": candidate["title"],
                "search_query": candidate["search_query"],
                "reason": candidate["reason"],
            }
            for candidate in candidates[:limit]
        ],
    }


def _normalize(value: str) -> str:
    return re.sub(r"\s+", " ", value.casefold()).strip()


def _recency_weight(timestamp: datetime, now: datetime) -> float:
    age_days = max(0.0, (now - timestamp).total_seconds() / 86400)
    return 1.0 / (1.0 + age_days / 45)
