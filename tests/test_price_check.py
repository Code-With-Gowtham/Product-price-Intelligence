"""Price check: is the discount real, and buy now or wait."""
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.database import Base, get_db
from backend.main import app
from backend.models import PriceHistory, Product
from backend.services.price_check import price_checks


@pytest.fixture()
def env():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False)

    def override():
        with factory() as db:
            yield db

    app.dependency_overrides[get_db] = override
    yield {"client": TestClient(app), "factory": factory}
    app.dependency_overrides.pop(get_db, None)
    engine.dispose()


def _listing(env, name, platform, readings, brand="Acme", quantity=None, stock="in_stock", external_id=None):
    """readings: (days ago, mrp, price), oldest first."""
    with env["factory"]() as db:
        product = Product(external_id=external_id or f"{platform}-{name}-{quantity}", name=name, brand=brand, quantity=quantity)
        db.add(product)
        db.flush()
        for days, mrp, price in readings:
            db.add(PriceHistory(product_id=product.id, platform=platform, mrp=mrp, selling_price=price, availability=stock,
                                observed_at=datetime.utcnow() - timedelta(days=days)))
        db.commit()
        return product.id


def _check(env, product_id):
    with env["factory"]() as db:
        return price_checks(db, {product_id}).get(product_id)


# ------------------------------------------------------------- is the discount real?

def test_discount_that_only_grew_because_the_mrp_went_up(env):
    check = _check(env, _listing(env, "V14 Laptop", "Amazon", [(8, 85000, 60311), (7, 145899, 59990)]))
    assert (check["verdict"], check["claimed"], check["checked"]) == ("smaller", 59, 29)
    assert check["lowest_mrp"] == 85000 and check["lowest_mrp_platform"] is None and check["lowest_mrp_at"].endswith("Z")


def test_unchanged_mrp_confirms_the_discount(env):
    check = _check(env, _listing(env, "V14 Laptop", "Amazon", [(8, 1000, 700), (1, 1000, 500)]))
    assert (check["verdict"], check["claimed"], check["checked"]) == ("confirmed", 50, 50)
    assert check["highest_price"] == 700  # shown with it: nobody was seen paying the MRP of 1000


def test_mrp_that_went_down_does_not_count_against_the_store(env):
    check = _check(env, _listing(env, "V14 Laptop", "Amazon", [(8, 2000, 700), (1, 1000, 500)]))
    assert (check["verdict"], check["checked"]) == ("confirmed", 50)


@pytest.mark.parametrize("readings", [[(1, 1000, 500)], [(1.02, 1000, 500), (1, 1000, 500)]])
def test_one_day_of_prices_is_never_called_checked(env, readings):
    # Two readings 30 minutes apart can fall on either side of midnight, so pin them to one Indian day.
    product_id = _listing(env, "V14 Laptop", "Amazon", readings)
    with env["factory"]() as db:
        rows = db.query(PriceHistory).filter_by(product_id=product_id).all()
        for index, row in enumerate(rows):
            row.observed_at = (datetime.utcnow() - timedelta(days=2)).replace(hour=8, minute=index)
        db.commit()
    check = _check(env, product_id)
    assert (check["verdict"], check["checked"]) == ("unchecked", None)


@pytest.mark.parametrize("mrp", [None, 500, 400])
def test_no_discount_shown(env, mrp):
    check = _check(env, _listing(env, "V14 Laptop", "Amazon", [(8, 900, 500), (1, mrp, 500)]))
    assert (check["verdict"], check["claimed"]) == ("none", 0)


def test_no_real_saving_is_zero_not_negative(env):
    check = _check(env, _listing(env, "V14 Laptop", "Amazon", [(8, 500, 500), (1, 1000, 600)]))
    assert (check["verdict"], check["claimed"], check["checked"]) == ("smaller", 40, 0)


def test_old_and_demo_prices_are_left_out(env):
    old = _listing(env, "V14 Laptop", "Amazon", [(200, 500, 400), (1, 1000, 400)])
    demo = _listing(env, "V15 Laptop", "Amazon", [(8, 500, 400), (1, 1000, 400)], external_id="seed-1")
    assert _check(env, old)["verdict"] == "unchecked"
    assert _check(env, demo) is None


# ------------------------------------------------------------- the same product on another store

def _rice(env, platform, mrp, price, name="Rozana Super Basmati Rice", brand="Daawat", quantity="5 kg", **extra):
    return _listing(env, name, platform, [(1, mrp, price)], brand=brand, quantity=quantity, **extra)


def test_lower_mrp_on_another_store_shrinks_the_discount(env):
    flipkart = _rice(env, "Flipkart", 289, 253, quantity="1 kg", name="Daawat Super Basmati Rice")
    _rice(env, "BlinkIt", 210, 179, quantity="1 kg", name="Super Basmati Rice (Long Grain)")
    check = _check(env, flipkart)
    assert (check["verdict"], check["claimed"], check["checked"]) == ("smaller", 12, 0)
    assert (check["lowest_mrp"], check["lowest_mrp_platform"]) == (210, "BlinkIt")
    assert (check["advice"]["action"], check["advice"]["platform"], check["advice"]["difference"]) == ("switch", "BlinkIt", 74)


@pytest.mark.parametrize("other", [
    {"quantity": "1 kg"},                                    # another pack size
    {"quantity": None},                                      # unknown size
    {"brand": "Fortune"},                                    # another brand
    {"brand": None},                                         # unknown brand
    {"name": "Rozana Gold Basmati Rice"},                    # another variety
    {"mrp": 200, "price": 180},                              # MRP far lower: probably a different pack
    {"mrp": 390, "price": 390},                              # the store repeats its price as the MRP
])
def test_only_the_same_pack_is_compared(env, other):
    mine = _rice(env, "Zepto", 499, 380)
    _rice(env, "Amazon", **{"mrp": 420, "price": 400, **other})
    assert _check(env, mine)["verdict"] == "unchecked"


def test_two_candidates_on_one_store_are_not_guessed_between(env):
    mine = _rice(env, "Zepto", 499, 380)
    _rice(env, "Amazon", 420, 300, external_id="a")
    _rice(env, "Amazon", 430, 310, external_id="b")
    check = _check(env, mine)
    assert (check["verdict"], check["advice"]["action"]) == ("unchecked", "early")


def test_laptops_are_never_compared_across_stores(env):
    mine = _listing(env, "ASUS X1504VAP Laptop", "Amazon", [(1, 90000, 60000)], brand="ASUS")
    _listing(env, "ASUS X1504VAP Laptop", "Flipkart", [(1, 80000, 50000)], brand="ASUS")
    check = _check(env, mine)
    assert (check["verdict"], check["advice"]["action"]) == ("unchecked", "early")


def test_same_model_code_is_compared(env):
    mine = _listing(env, "GM320 RGB Gaming Mouse", "Zepto", [(1, 3299, 600)], brand="Ant Esports")
    _listing(env, "Ant Esports GM320 RGB Gaming Mouse", "BlinkIt", [(1, 2799, 500)], brand="Ant Esports")
    assert _check(env, mine)["advice"]["action"] == "switch"


# ------------------------------------------------------------- buy now or wait?

@pytest.mark.parametrize("readings, stock, action, price", [
    ([(8, 1000, 700), (1, 1000, 500)], "in_stock", "buy", 700),
    ([(8, 1000, 500), (1, 1000, 700)], "in_stock", "wait", 500),
    ([(8, 1000, 500), (1, 1000, 503)], "in_stock", "steady", None),
    ([(1, 1000, 500)], "in_stock", "early", None),
    ([(60, 1000, 700), (40, 1000, 500)], "in_stock", "stale", None),
    ([(8, 1000, 700), (1, 1000, 500)], "out_of_stock", "out_of_stock", None),
])
def test_advice(env, readings, stock, action, price):
    advice = _check(env, _listing(env, "V14 Laptop", "Amazon", readings, stock=stock))["advice"]
    assert (advice["action"], advice["price"]) == (action, price)


def test_cheaper_store_without_stock_is_not_suggested(env):
    mine = _rice(env, "Zepto", 499, 450)
    _rice(env, "Amazon", 480, 400, stock="out_of_stock")
    assert _check(env, mine)["advice"]["action"] == "early"


# ------------------------------------------------------------- where it is shown, without any store call

def test_search_deals_product_and_home_agree(env, monkeypatch):
    async def no_store_call(*args, **kwargs):
        raise AssertionError("the price check must not call the store API")

    monkeypatch.setattr("backend.routers.products.group_search", no_store_call)
    monkeypatch.setattr("backend.config.settings.saved_results_first", True)
    raised = _listing(env, "V14 Laptop", "Amazon", [(3, 85000, 60311), (2, 145899, 59990)])
    for index in range(4):
        _listing(env, f"Model{index} Laptop", "Amazon", [(1, 1000, 500)])
    client = env["client"]
    found = {item["product_id"]: item["check"] for item in client.get("/api/products/search?q=laptop").json()["items"]}
    deals = {deal["product_id"]: deal["check"] for deal in client.get("/api/deals").json()["deals"]}
    product = client.get(f"/api/products/{raised}").json()["check"]
    assert found[raised] == deals[raised] == product and product["checked"] == 29
    home = client.get("/api/price-check").json()
    assert (home["discounts"], home["checked"], home["smaller"]) == (5, 1, 1)
    assert [(item["product_id"], item["platform"], item["checked"]) for item in home["examples"]] == [(raised, "Amazon", 29)]


def test_nothing_recorded_yet(env):
    assert env["client"].get("/api/price-check").json() == {"discounts": 0, "checked": 0, "smaller": 0, "examples": []}


# ------------------------------------------------------------- the home page deal

def test_top_deal_is_a_real_price_drop_not_the_biggest_claim(env):
    _listing(env, "Huge Claim Laptop", "Amazon", [(8, 9999, 500), (1, 9999, 500)])          # 95% off an MRP nobody was seen paying
    _listing(env, "Raised Mrp Laptop", "Amazon", [(8, 1000, 900), (1, 5000, 400)])          # bigger fall, but the MRP was raised
    fell = _listing(env, "Fallen Laptop", "Amazon", [(8, 1000, 800), (1, 1000, 600)])
    reply = env["client"].get("/api/deals/top").json()
    assert (reply["deal"]["product_id"], reply["deal"]["kind"]) == (fell, "price_drop")
    assert (reply["deal"]["was"], reply["deal"]["drop_percent"], reply["count"], reply["more"]) == (800, 25, 3, False)


def test_top_deal_falls_back_to_a_checked_discount(env):
    _listing(env, "Unchecked Laptop", "Amazon", [(1, 9999, 500)])
    steady = _listing(env, "Steady Laptop", "Amazon", [(8, 1000, 500), (1, 1000, 500)])
    deal = env["client"].get("/api/deals/top").json()["deal"]
    assert (deal["product_id"], deal["kind"]) == (steady, "checked_discount")


def test_no_top_deal_when_nothing_was_checked(env):
    _listing(env, "Unchecked Laptop", "Amazon", [(1, 9999, 500)])
    assert env["client"].get("/api/deals/top").json()["deal"] is None
