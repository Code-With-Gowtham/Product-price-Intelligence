"""'More to explore' ideas come from the shopper's own searches, read from saved product names."""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.database import Base
from backend.models import Product, SearchHistory, User
from backend.services.recommendation_model import build_recommendations
from backend.services.search_ideas import ideas_for_search, search_ideas


@pytest.fixture()
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    with sessionmaker(bind=engine)() as session:
        yield session
    engine.dispose()


def _products(db, names, brand=None):
    for name in names:
        db.add(Product(external_id=f"p-{len(name)}-{name[:20]}", name=name, brand=brand))
    db.flush()


def _ideas(db, query):
    return [idea for idea, _ in ideas_for_search(db, query)]


def test_words_after_the_search_become_ideas(db):
    _products(db, ["HP Laptop Stand Adjustable", "Portronics Laptop Stand", "Dyazo Laptop Sleeve 13 inch",
                   "Lapster Laptop Sleeve, Black", "Laptop Backpack 15.6"])
    assert _ideas(db, "laptop accessories")[:2] == ["Laptop Stand", "Laptop Sleeve"]  # needs 2 products each


def test_words_before_the_search_become_ideas_but_not_the_brand(db):
    _products(db, ["Allen Solly Men Polo T-Shirt", "US Polo Polo T-Shirt for Men", "Rare Rabbit Oversized T-shirt",
                   "Bewakoof Oversized T-shirt", "Half Sleeve T-Shirt", "Half Sleeve T-Shirt Pack"])
    _products(db, ["Aashirvaad Atta 5kg", "Aashirvaad Atta 10kg"], brand="Aashirvaad")
    ideas = _ideas(db, "T shirt")
    assert "Polo T-Shirt" in ideas and "Oversized T-shirt" in ideas
    assert not any(idea.startswith("Sleeve") for idea in ideas)  # "Half Sleeve" is a description, not a product
    assert _ideas(db, "atta") == []  # "Aashirvaad Atta" only repeats the brand


def test_specs_and_colours_are_not_ideas(db):
    _products(db, ["Apple iPhone 17 Pro (Silver, 256 GB)", "iPhone 17 Pro 512 GB", "Apple iPhone 17 (Black, 256 GB)",
                   "Apple iPhone 17 Black 512 GB", "iPhone 17 256 GB"])
    ideas = _ideas(db, "i phone 17")
    assert ideas == ["iPhone 17 Pro"]  # not "iPhone 17 Black" or "iPhone 17 256"


def test_names_with_every_search_word_are_preferred(db):
    _products(db, ["ASUS TUF Gaming A15 Laptop", "ASUS TUF Gaming F15 Laptop", "Zebronics Wired Gaming Mouse",
                   "Redgear Wired Gaming Mouse", "Ant Esports Optical Gaming Mouse", "Cosmic Byte Optical Gaming Mouse"])
    ideas = _ideas(db, "gaming mouse")
    assert set(ideas) == {"Wired Gaming Mouse", "Optical Gaming Mouse"}


def test_sample_products_are_not_used(db):
    db.add_all([Product(external_id="seed-1", name="Demo Coffee Powder"), Product(external_id="seed-2", name="Demo Coffee Powder 2")])
    db.flush()
    assert _ideas(db, "coffee") == []


def test_ideas_take_turns_between_searches_and_skip_what_was_searched(db):
    _products(db, ["Kohinoor Basmati Rice 1kg", "India Gate Basmati Rice", "Fortune Jeera Rice Pack", "Daawat Jeera Rice",
                   "Nescafe Instant Coffee", "Bru Instant Coffee", "Filter Coffee Powder", "Coffee Powder Pack"])
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    searches = [SearchHistory(query="rice", created_at=now), SearchHistory(query="coffee", created_at=now - timedelta(hours=1)),
                SearchHistory(query="basmati rice", created_at=now - timedelta(hours=2))]
    ideas = search_ideas(db, searches)
    titles = [idea["title"] for idea in ideas]
    assert titles[:2] == ["Jeera Rice", "Instant Coffee"]  # one from each search in turn; "Basmati Rice" was searched
    assert ideas[0]["reason"] == "Based on your search “rice”."


def test_recommendations_lead_with_search_ideas_and_fill_from_the_profile(db):
    user = User(name="U", email="ideas@example.com", password_hash="x", age=25)
    db.add(user)
    db.flush()
    _products(db, ["Portronics Laptop Stand", "HP Laptop Stand"])
    db.add(SearchHistory(user_id=user.id, query="laptop accessories", result_count=4))
    db.commit()
    items = build_recommendations(db, user)["items"]
    assert items[0] == {"title": "Laptop Stand", "search_query": "Laptop Stand",
                        "reason": "Based on your search “laptop accessories”."}
    assert len(items) == 4 and all("your search" not in item["reason"] for item in items[1:])
