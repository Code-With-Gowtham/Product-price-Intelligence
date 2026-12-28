"""The shopping assistant: what it understands, what it finds and what it says. Prices here are made up for the tests;
nothing reaches a store or the real database."""
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.database import Base, get_db
from backend.main import app
from backend.models import ApiCall, PriceAlert, PriceHistory, Product, SearchHistory, User, Wishlist
from backend.services.assistant import Catalogue, short_name, understand
from backend.services.deals import section_for
from backend.utils.security import create_access_token, hash_password

LAPTOP = "Acer Aspire 3 Laptop, Intel Core i3, 8GB RAM, 512GB SSD"
TODAY = datetime.utcnow() - timedelta(hours=1)

# name, brand, quantity, store, price, MRP, rating, ratings
SHELF = [
    (LAPTOP, "Acer", None, "Amazon", 42000, 60000, 4.4, 900),
    ("HP 15 Laptop, Ryzen 5, 16GB RAM, 512GB SSD", "HP", None, "Flipkart", 55000, 70000, 4.0, 300),
    ("ASUS TUF Gaming Laptop, 16GB RAM, 1TB SSD, Backlit Keyboard", "ASUS", None, "Amazon", 98000, 120000, 4.6, 40),
    ("Adjustable Laptop Stand (Black)", "Dyazo", None, "Flipkart", 299, 999, 4.8, 5000),
    ("My Buddy Foldable Laptop Table", "Portronics", None, "Zepto", 799, 1999, 4.5, 700),
    ("Zebronics Phero Wired Gaming Mouse", "Zebronics", None, "Amazon", 199, 599, 3.9, 800),
    ("Logitech G102 Wired Gaming Mouse", "Logitech", None, "Zepto", 1209, 1995, 4.5, 2000),
    ("Logitech M185 Wireless Mouse", "Logitech", None, "Amazon", 645, 995, 4.4, 9000),
    ("Prism Gaming Mouse Pad", "Ant Esports", None, "BlinkIt", 79, 299, 4.1, 60),
    ("Apple iPhone 17 (Black, 256 GB)", "Apple", None, "Flipkart", 80000, 82900, 4.7, 500),
    ("Apple iPhone 17 (Black, 256 GB)", "Apple", None, "Amazon", 82900, 82900, 4.6, 900),
    ("Apple iPhone 17 Pro (Silver, 256 GB)", "Apple", None, "Amazon", 130900, 134900, 4.7, 300),
    ("Daawat Basmati Rice 5 kg", "Daawat", "5 kg", "Amazon", 400, 700, 4.3, 800),
    ("Daawat Basmati Rice 1 kg", "Daawat", "1 kg", "BlinkIt", 110, 150, 4.2, 200),
    ("Printed Men Round Neck T-Shirt (Black)", "Max", None, "Flipkart", 199, 499, 4.0, 90),
    ("Printed Women Round Neck T-Shirt (White)", "Max", None, "Flipkart", 249, 499, 4.1, 80),
    ("Solid Men Casual Shirt (Blue)", "Max", None, "Flipkart", 499, 999, 4.0, 70),
    ("Dairy Milk Milk Chocolate Bar", "Cadbury", "25 g", "BlinkIt", 25, 25, None, None),
]


@pytest.fixture()
def env():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)

    def _db():
        with factory() as db:
            yield db

    app.dependency_overrides[get_db] = _db
    with factory() as db:
        for index, (name, brand, quantity, store, price, mrp, rating, count) in enumerate(SHELF):
            product = Product(external_id=f"t-{index}", name=name, brand=brand, quantity=quantity, rating=rating, rating_count=count)
            db.add(product)
            db.flush()
            db.add(PriceHistory(product_id=product.id, platform=store, selling_price=price, mrp=mrp, availability="in_stock",
                                observed_at=TODAY, source_url="https://store.example/p"))
        user = User(name="Test", email="a@example.test", password_hash=hash_password("password1"))
        db.add(user)
        db.commit()
        token = create_access_token(str(user.id))
    client = TestClient(app)

    def ask(message, context=None, headers=None):
        response = client.post("/api/ai/chat", json={"message": message, "context": context}, headers=headers)
        assert response.status_code == 200, response.text
        return response.json()

    yield {"ask": ask, "factory": factory, "client": client, "me": {"Authorization": f"Bearer {token}"}}
    app.dependency_overrides.pop(get_db, None)
    engine.dispose()


def _prices(answer):
    return [product["price"] for product in answer["products"]]


def _add_price(env, name, price, days_ago, mrp=None):
    with env["factory"]() as db:
        product = db.query(Product).filter(Product.name == name).first()
        latest = db.query(PriceHistory).filter(PriceHistory.product_id == product.id).first()
        db.add(PriceHistory(product_id=product.id, platform=latest.platform, selling_price=price, mrp=mrp or latest.mrp,
                            availability="in_stock", observed_at=TODAY - timedelta(days=days_ago)))
        db.commit()


# ------------------------------------------------------------------ understanding

@pytest.mark.parametrize("message, low, high", [
    ("laptops between 40000 and 60000", 40000, 60000), ("laptops from 40k to 60k", 40000, 60000), ("laptop 40-60k", 40000, 60000),
    ("laptop above 1 lakh", 100000, None), ("laptop not more than 50,000", None, 50000), ("laptop around 50000", 40000, 60000),
    ("20 rs biscuit", None, 20), ("iphone 17 pro max 256gb", None, None), ("laptop with 16 gb ram", None, None),
    ("rice under 5 kg", None, None), ("biscuits between 20 and 60", 20, 60),
])
def test_price_ranges(env, message, low, high):
    with env["factory"]() as db:
        ask = understand(message, Catalogue(db))
    assert (ask.low, ask.high) == (low, high)


@pytest.mark.parametrize("message, goal", [
    ("cheapest laptop", "cheapest"), ("laptop", "cheapest"), ("best laptop", "value"), ("best rated laptop", "rated"),
    ("which laptop has the best reviews", "rated"), ("deals on laptops", "deals"), ("is the discount on this laptop real", "check"),
    ("should I buy a laptop now or wait", "wait"), ("laptop: buy now or wait?", "wait"), ("price drop on laptop", "drop"),
    ("lowest price of laptop ever", "history"), ("which store is cheapest for laptop", "stores"),
    ("laptop on amazon or flipkart", "stores"), ("most expensive laptop", "dearest"), ("show my watchlist", "watchlist"),
])
def test_goals(env, message, goal):
    with env["factory"]() as db:
        assert understand(message, Catalogue(db)).goal == goal


@pytest.mark.parametrize("message, kind, words", [
    ("labtop", "laptop", []), ("logitec moues", "mouse", ["logitech"]), ("basmathi rice", "rice", ["basmati"]),
    ("laptop stand", "stand", ["laptop"]), ("gaming mouse pad", "mouse pad", ["gaming"]), ("cover for iphone 17", "cover", ["iphone", "17"]),
    ("milk chocolate", "chocolate", ["milk"]), ("i phone 17", "phone", ["iphone", "17"]), ("t shirt for ladies", "t-shirt", ["women"]),
])
def test_product_words_and_spelling(env, message, kind, words):
    with env["factory"]() as db:
        ask = understand(message, Catalogue(db))
    assert (ask.kind, ask.words) == (kind, words)


# ------------------------------------------------------------------ finding

def test_a_stand_or_table_is_never_a_laptop(env):
    answer = env["ask"]("cheapest laptop")
    assert _prices(answer) == [42000, 55000, 98000]
    assert answer["products"][0]["badge"] == "Cheapest"
    assert _prices(env["ask"]("laptop stand")) == [299]


def test_range_store_and_size(env):
    assert _prices(env["ask"]("laptops between 50000 and 60000")) == [55000]
    assert _prices(env["ask"]("mouse on amazon")) == [199, 645]
    assert _prices(env["ask"]("basmati rice 5 kg")) == [400]


def test_plain_model_is_not_the_pro(env):
    assert 130900 not in _prices(env["ask"]("iphone 17 price"))
    assert _prices(env["ask"]("iphone 17 pro price")) == [130900]


def test_best_rated_is_by_rating_not_price(env):
    assert _prices(env["ask"]("best rated mouse"))[0] == 1209 or _prices(env["ask"]("best rated mouse"))[0] == 645
    assert _prices(env["ask"]("best rated mouse"))[-1] == 199
    assert _prices(env["ask"]("most expensive laptop"))[0] == 98000


def test_says_so_when_nothing_is_recorded(env):
    milk = env["ask"]("cheapest milk")
    assert milk["products"] == [] and "haven’t recorded" in milk["title"]
    assert milk["actions"][0]["href"] == "/search.html?q=milk"
    cheap = env["ask"]("laptop under 10000")
    assert cheap["products"] == [] and "₹42,000" in cheap["text"]
    boat = env["ask"]("dell laptop")
    assert boat["closest"] and "haven’t recorded “dell”" in boat["text"] and _prices(boat) == [42000, 55000, 98000]


def test_never_offers_mens_clothes_for_women(env):
    answer = env["ask"]("shirts for women")
    assert _prices(answer) == [249] and "haven’t recorded shirts for women" in answer["text"]


@pytest.mark.parametrize("message", ["who is the president of india", "weather in chennai today", "tell me a joke", "sing a song for me"])
def test_off_topic(env, message):
    answer = env["ask"](message)
    assert answer["products"] == [] and answer["title"] == "I can only help with shopping"


# ------------------------------------------------------------------ answering

def test_compares_the_same_product_between_stores(env):
    answer = env["ask"]("is iphone 17 cheaper on amazon or flipkart?")
    assert answer["title"] == "Flipkart is ₹2,900 cheaper"
    assert [offer["platform"] for offer in answer["groups"][0]["offers"]] == ["Flipkart", "Amazon"]


def test_buy_now_or_wait_uses_recorded_prices(env):
    assert "two different days" in env["ask"]("should I buy the acer laptop now or wait")["products"][0]["why"]
    _add_price(env, LAPTOP, 39000, 5)
    answer = env["ask"]("should I buy the acer laptop now or wait")
    assert answer["products"][0]["tone"] == "warn" and "₹39,000" in answer["products"][0]["why"]
    assert "isn’t a forecast" in answer["note"]
    assert "₹39,000" in env["ask"]("lowest price of acer laptop ever")["title"]
    assert "No price drop" in env["ask"]("price drop on acer laptop")["title"]


def test_price_drop_is_found(env):
    _add_price(env, LAPTOP, 50000, 5)
    answer = env["ask"]("price drop on laptops")
    assert _prices(answer) == [42000] and "₹50,000" in answer["products"][0]["why"]


def test_raised_mrp_is_called_out(env):
    _add_price(env, LAPTOP, 42000, 5, mrp=45000)
    answer = env["ask"]("is the discount on acer laptop real?")
    assert answer["products"][0]["tone"] == "warn" and "7% off, not 30%" in answer["products"][0]["why"]


def test_two_brands_side_by_side(env):
    answer = env["ask"]("zebronics or logitech mouse")
    assert {product["brand"] for product in answer["products"]} == {"Zebronics", "Logitech"}
    assert "logitech" in answer["text"].lower()


def test_follow_ups_keep_the_product(env):
    first = env["ask"]("gaming mouse")
    assert _prices(first) == [199, 1209]
    zepto = env["ask"]("on zepto?", first["context"])
    assert _prices(zepto) == [1209]
    assert _prices(env["ask"]("under 500", first["context"])) == [199]
    assert _prices(env["ask"]("what about logitech", first["context"])) == [1209]
    assert _prices(env["ask"]("laptop", zepto["context"])) == [42000, 55000, 98000]  # a new product starts afresh
    shirt = env["ask"]("t shirt for men")
    assert _prices(env["ask"]("for women", shirt["context"])) == [249]


@pytest.mark.parametrize("context", [{"topic": ""}, {"topic": "x" * 201}, {"topic": "rice", "goal": "hack"},
                                     {"topic": "rice", "stores": ["eBay"]}, {"topic": "rice", "low": -1}, "rice"])
def test_bad_context_is_refused(env, context):
    assert env["client"].post("/api/ai/chat", json={"message": "under 500", "context": context}).status_code == 422


def test_watchlist_and_alerts_need_sign_in_and_show_only_mine(env):
    guest = env["ask"]("show my watchlist")
    assert guest["products"] == [] and guest["actions"][0]["href"].startswith("/login.html")
    assert "empty" in env["ask"]("show my watchlist", headers=env["me"])["title"]
    with env["factory"]() as db:
        mine = db.query(User).one().id
        laptop = db.query(Product).filter(Product.name == LAPTOP).one().id
        other = User(name="Other", email="b@example.test", password_hash="x")
        db.add(other)
        db.flush()
        db.add_all([Wishlist(user_id=mine, product_id=laptop), Wishlist(user_id=other.id, product_id=laptop + 1),
                    PriceAlert(user_id=mine, product_id=laptop, target_price=40000)])
        db.commit()
    assert _prices(env["ask"]("show my watchlist", headers=env["me"])) == [42000]
    alerts = env["ask"]("my price alerts", headers=env["me"])
    assert _prices(alerts) == [42000] and "₹2,000 less than now" in alerts["products"][0]["why"]


def test_answers_never_use_a_store_credit_or_save_a_search(env):
    for message in ("cheapest laptop", "refrigerator", "best deals", "compare iphone 17 on all stores"):
        env["ask"](message)
    with env["factory"]() as db:
        assert db.query(ApiCall).count() == 0 and db.query(SearchHistory).count() == 0


@pytest.mark.parametrize("message", ["💻", "???", "0", "-", "a or b", "under", "between 5 and 1", "' OR 1=1 --", "%", "for for for", "or", "₹₹₹ 5",
                                     "laptop vs", "vs laptop", "9999999999999999 laptop", "5 stars", "women", "in black", "x" * 500])
def test_odd_messages_get_a_calm_answer(env, message):
    answer = env["ask"](message)
    assert answer["title"] and answer["reply"]


# ------------------------------------------------------------------ names and kinds

def test_short_names_keep_brand_and_drop_specifications():
    assert short_name(LAPTOP, "Acer") == "Acer Aspire 3 Laptop"
    assert short_name("Value Tibar ( Medium Grain ) Basmati Rice", "Unbranded") == "Value Tibar Basmati Rice"
    assert short_name("Men's Jeans", "Levi's") == "Levi's Men's Jeans"


@pytest.mark.parametrize("name, section", [
    ("OnePlus N6 | 4GB+128GB | Midnight Green | 8000mAh Battery | 50MP Camera", "Mobiles"),
    ("Google Pixel 11 5G (Obsidian) | 12GB RAM, 256GB Storage", "Mobiles"),
    ("TUF A15, AMD Ryzen 7, Gaming Laptop(RTX 3050-4GB/16GB RAM/512GB SSD/Backlit Keyboard)", "Laptops"),
    ("My Buddy J Portable/Foldable Laptop Table with Laminated Board", "Accessories"),
    ("Laptop Backpack for Men", "Accessories"), ("5G WiFi Router with 1 GB Memory", "More deals"),
    ("USB Wired Keyboard for PC & Laptop (Black)", "Accessories"),
])
def test_specifications_decide_the_section(name, section):
    assert section_for(name) == section
