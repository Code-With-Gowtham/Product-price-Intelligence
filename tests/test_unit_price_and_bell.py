"""Price per kg or litre on search results, and the notification bell for reached price alerts."""
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.database import Base, get_db
from backend.main import app
from backend.models import PriceAlert, PriceHistory, Product, User
from backend.routers import products as products_router
from backend.services.price_tracking import record_price_observations
from backend.services.quickcommerce import CreditGuardError
from backend.services.unit_price import unit_price
from backend.utils.security import create_access_token, hash_password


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


def _user(factory, email):
    with factory() as db:
        user = User(name="Asha", email=email, password_hash=hash_password("a-password"))
        db.add(user)
        db.commit()
        return {"Authorization": f"Bearer {create_access_token(str(user.id))}"}


def _product(factory, name, price=100.0, quantity=None):
    with factory() as db:
        product = Product(external_id=name, name=name, quantity=quantity)
        db.add(product)
        db.flush()
        db.add(PriceHistory(product_id=product.id, platform="Zepto", selling_price=price, availability="in_stock",
                            observed_at=datetime.utcnow() - timedelta(days=1)))
        db.commit()
        return product.id


def _store_reports(factory, name, price):
    """A search brings a new price for the product, as a live search or the nightly refresh would."""
    with factory() as db:
        record_price_observations(db, [{"external_id": name, "name": name, "platform": "Zepto", "selling_price": price,
                                        "availability": "in_stock"}])


# ------------------------------------------------------------------ price per kg or litre

@pytest.mark.parametrize("price, quantity, name, expected", [
    (288, "5 kg", "Aashirvaad Atta", (57.6, "kg")),
    (99, "50 g", "Instant Coffee", (1980, "kg")),
    (599, "4 x 50 g, Chicory Flavoured", "Instant Coffee", (2995, "kg")),
    (130, "396 g", "Choco Chip Cookies, 396 g, Pack of 2", (164.14, "kg")),
    (33, "500 ml", "Amul Taaza Milk", (66, "L")),
    (62000, None, "HP Laptop 1.3 kg", None),
    (1800, None, "Prestige Rice Cooker 1.8 L", None),
    (100, "Silver", "Basmati Rice 1 kg", None),
    (100, "1 pc", "Basmati Rice", None),
    (None, "1 kg", "Basmati Rice", None),
])
def test_unit_price(price, quantity, name, expected):
    assert unit_price(price, quantity, name) == expected


def test_search_results_carry_the_unit_price(env, monkeypatch):
    _product(env["factory"], "Fortune Basmati Rice", 300, "5 kg")

    async def paused(*args, **kwargs):
        raise CreditGuardError("paused")

    monkeypatch.setattr(products_router, "group_search", paused)
    data = env["client"].get("/api/products/search?q=basmati rice").json()
    assert data["groups"][0]["offers"][0]["unit_price"] == {"value": 60, "unit": "kg"}


# ------------------------------------------------------------------ notification bell

def test_bell_counts_a_reached_alert_until_it_is_opened(env):
    client, factory = env["client"], env["factory"]
    headers = _user(factory, "asha@example.com")
    product_id = _product(factory, "Phone", 1000)
    client.post("/api/alerts", json={"product_id": product_id, "target_price": 900}, headers=headers)
    assert client.get("/api/notifications", headers=headers).json() == {"unread": 0, "items": []}

    _store_reports(factory, "Phone", 880)
    data = client.get("/api/notifications", headers=headers).json()
    assert data["unread"] == 1
    item = data["items"][0]
    assert (item["product_id"], item["price"], item["target_price"], item["platform"], item["new"]) == (product_id, 880, 900, "Zepto", True)
    assert item["reached_at"].endswith("Z")

    assert client.post("/api/notifications/seen", headers=headers).json() == {"marked": 1}
    data = client.get("/api/notifications", headers=headers).json()
    assert data["unread"] == 0 and data["items"][0]["new"] is False  # still listed, no longer new


def test_a_new_target_makes_the_bell_ring_again(env):
    client, factory = env["client"], env["factory"]
    headers = _user(factory, "asha@example.com")
    product_id = _product(factory, "Phone", 1000)
    for target, price in ((900, 880), (800, 790)):
        client.post("/api/alerts", json={"product_id": product_id, "target_price": target}, headers=headers)
        assert client.get("/api/notifications", headers=headers).json()["unread"] == 0
        _store_reports(factory, "Phone", price)
        assert client.get("/api/notifications", headers=headers).json()["unread"] == 1
        client.post("/api/notifications/seen", headers=headers)


def test_bell_is_private(env):
    client, factory = env["client"], env["factory"]
    asha, ravi = _user(factory, "asha@example.com"), _user(factory, "ravi@example.com")
    client.post("/api/alerts", json={"product_id": _product(factory, "Phone", 1000), "target_price": 900}, headers=asha)
    _store_reports(factory, "Phone", 880)
    assert client.get("/api/notifications", headers=ravi).json() == {"unread": 0, "items": []}
    assert client.post("/api/notifications/seen", headers=ravi).json() == {"marked": 0}
    assert client.get("/api/notifications", headers=asha).json()["unread"] == 1
    assert client.get("/api/notifications").status_code == 401
    assert client.post("/api/notifications/seen").status_code == 401


def test_opening_the_bell_does_not_mark_alerts_still_waiting(env):
    client, factory = env["client"], env["factory"]
    headers = _user(factory, "asha@example.com")
    client.post("/api/alerts", json={"product_id": _product(factory, "Phone", 1000), "target_price": 900}, headers=headers)
    client.post("/api/notifications/seen", headers=headers)
    _store_reports(factory, "Phone", 880)
    assert client.get("/api/notifications", headers=headers).json()["unread"] == 1
    with factory() as db:
        assert db.query(PriceAlert).one().seen is False
