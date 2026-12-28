"""End-to-end API tests on an isolated in-memory database filled with the demo seed data.

The store search (QuickCommerce) is replaced by a fake, so these tests never spend API quota.
"""
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from jose import jwt
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend import seed as seed_module
from backend.config import settings
from backend.database import Base, get_db
from backend.main import app
from backend.models import PriceAlert, PriceHistory, Product, SearchHistory, User, Wishlist
from backend.routers import products as products_router
from backend.scheduler import jobs
from backend.utils.security import create_access_token, verify_password

ADMIN = "admin@demo.nexbuy.example"
ASHA = "asha@demo.nexbuy.example"
VIKRAM = "vikram@demo.nexbuy.example"
NEHA = "neha@demo.nexbuy.example"
SEED_LISTINGS = sum(len(offers) for *_, offers in seed_module.PRODUCTS)


@pytest.fixture()
def env(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    with factory() as db:
        seed_module.seed(db)

    def override():
        with factory() as db:
            yield db

    calls = []

    async def fake_group_search(db, query, lat, lon, platforms, pincode=None, limit=30, page=1, city=None, saved_only=False):
        calls.append({"query": query, "platforms": platforms})
        if "fail" in query:
            raise RuntimeError("upstream exploded with secret details")
        items = [
            {"external_id": f"live-{query}-{p}", "name": f"Live {query.title()} 500 ml", "brand": "Amul",
             "category": None, "quantity": "500 ml", "image_url": None, "platform": p,
             "mrp": 40.0, "selling_price": 30.0 + i, "discount_percent": None, "availability": "in_stock",
             "delivery_fee": None, "url": "https://example.test/p", "last_updated": None}
            for i, p in enumerate(platforms)
        ]
        items.append({"external_id": f"live-{query}-cover", "name": f"{query.title()} Cover Case", "brand": "Spigen",
                      "category": None, "quantity": None, "image_url": None, "platform": platforms[0],
                      "mrp": None, "selling_price": 299.0, "discount_percent": None, "availability": "in_stock",
                      "delivery_fee": None, "url": None, "last_updated": None})
        return {"items": items, "count": len(items)}

    monkeypatch.setattr(products_router, "group_search", fake_group_search)
    app.dependency_overrides[get_db] = override
    client = TestClient(app)

    def login(email, password=None):
        password = password or (seed_module.DEFAULT_ADMIN_PASSWORD if email == ADMIN else seed_module.DEFAULT_USER_PASSWORD)
        response = client.post("/api/auth/login", json={"email": email, "password": password})
        assert response.status_code == 200, response.text
        return {"Authorization": f"Bearer {response.json()['access_token']}"}

    yield {"client": client, "factory": factory, "login": login, "calls": calls}
    app.dependency_overrides.pop(get_db, None)
    engine.dispose()


def _product_id(factory, external_id):
    with factory() as db:
        return db.query(Product).filter(Product.external_id == external_id).one().id


# ---------------------------------------------------------------- health, static pages

def test_health_and_platforms(env):
    c = env["client"]
    assert c.get("/api/health").json() == {"status": "healthy", "service": "NEXBUY"}
    assert c.get("/api/platforms").json()["platforms"] == ["Amazon", "Flipkart", "BlinkIt", "Zepto"]


@pytest.mark.parametrize("page", ["/", "/index.html", "/search.html", "/wishlist.html", "/basket.html",
                                  "/price-history.html", "/analytics.html", "/assistant.html", "/profile.html",
                                  "/admin.html", "/login.html", "/register.html", "/css/styles.css",
                                  "/js/app.js", "/assets/icons.svg", "/favicon.ico"])
def test_every_page_and_asset_is_served(env, page):
    assert env["client"].get(page).status_code == 200


def test_unknown_page_and_api_return_404(env):
    assert env["client"].get("/does-not-exist.html").status_code == 404
    assert env["client"].get("/api/nope").status_code == 404


def test_wrong_http_method_is_rejected(env):
    assert env["client"].delete("/api/platforms").status_code == 405
    # GET on a POST-only API route falls through to the static site mount, which answers 404.
    assert env["client"].get("/api/auth/login").status_code in (404, 405)


# ---------------------------------------------------------------- authentication

def test_register_login_me_flow(env):
    c = env["client"]
    registered = c.post("/api/auth/register", json={"name": "  Ravi Kumar ", "email": "Ravi.K@Example.com",
                                                    "password": "ravi-pass-123", "age": 31, "gender": "male"})
    assert registered.status_code == 200
    body = registered.json()
    assert body["user"]["role"] == "user" and body["user"]["name"] == "Ravi Kumar"
    assert body["user"]["email"] == "ravi.k@example.com"  # stored lower-case
    login = c.post("/api/auth/login", json={"email": "RAVI.K@example.com", "password": "ravi-pass-123"})
    assert login.status_code == 200  # email is case-insensitive
    me = c.get("/api/auth/me", headers={"Authorization": f"Bearer {login.json()['access_token']}"})
    profile = me.json()
    assert profile.pop("member_since").endswith("Z")
    assert profile.pop("preferences") == {"avatar_color": "blue", "preferred_stores": [],
                                          "default_sort": "relevance", "in_stock_only": False,
                                          "city": "Bengaluru"}
    assert profile == {"id": body["user"]["id"], "name": "Ravi Kumar", "email": "ravi.k@example.com",
                       "age": 31, "gender": "male", "role": "user"}


def test_register_duplicate_email_is_409_case_insensitive(env):
    response = env["client"].post("/api/auth/register", json={"name": "Copy", "email": ASHA.upper(),
                                                              "password": "whatever-123", "age": 30, "gender": "female"})
    assert response.status_code == 409


@pytest.mark.parametrize("payload", [
    {"name": "A", "email": "x@example.com", "password": "long-enough-1", "age": 20, "gender": "male"},      # name too short
    {"name": "   ", "email": "x@example.com", "password": "long-enough-1", "age": 20, "gender": "male"},    # blank name
    {"name": "Valid", "email": "not-an-email", "password": "long-enough-1", "age": 20, "gender": "male"},
    {"name": "Valid", "email": "x@example.com", "password": "short", "age": 20, "gender": "male"},
    {"name": "Valid", "email": "x@example.com", "password": "long-enough-1", "age": 12, "gender": "male"},  # under 13
    {"name": "Valid", "email": "x@example.com", "password": "long-enough-1", "age": 101, "gender": "male"},
    {"name": "Valid", "email": "x@example.com", "password": "long-enough-1", "age": 20, "gender": "other"},
    {"name": "Valid", "email": "x@example.com", "password": "long-enough-1", "age": 20},                     # missing field
    {},
])
def test_register_rejects_invalid_input(env, payload):
    assert env["client"].post("/api/auth/register", json=payload).status_code == 422


def test_register_cannot_grant_admin_role(env):
    response = env["client"].post("/api/auth/register", json={"name": "Sneaky", "email": "sneaky@example.com",
                                                              "password": "sneaky-pass-1", "age": 30,
                                                              "gender": "male", "role": "admin"})
    assert response.status_code == 200 and response.json()["user"]["role"] == "user"


def test_login_failures_are_401_with_one_message(env):
    c = env["client"]
    wrong_password = c.post("/api/auth/login", json={"email": ASHA, "password": "wrong-password"})
    unknown_user = c.post("/api/auth/login", json={"email": "nobody@example.com", "password": "wrong-password"})
    assert wrong_password.status_code == unknown_user.status_code == 401
    assert wrong_password.json() == unknown_user.json()  # does not reveal which emails exist
    assert c.post("/api/auth/login", json={"email": ASHA}).status_code == 422


def test_passwords_are_hashed_never_stored_or_returned(env):
    with env["factory"]() as db:
        user = db.query(User).filter(User.email == ASHA).one()
        assert seed_module.DEFAULT_USER_PASSWORD not in user.password_hash
        assert "$" in user.password_hash and len(user.password_hash) > 60
        assert verify_password(seed_module.DEFAULT_USER_PASSWORD, user.password_hash)
    me = env["client"].get("/api/auth/me", headers=env["login"](ASHA)).json()
    assert "password" not in str(me).lower() and "hash" not in str(me).lower()


@pytest.mark.parametrize("header", [
    None,
    "Bearer not-a-jwt",
    "Bearer " + jwt.encode({"sub": "1", "exp": datetime.utcnow() - timedelta(minutes=1)}, settings.jwt_secret, settings.jwt_algorithm),
    "Bearer " + jwt.encode({"sub": "1", "exp": datetime.utcnow() + timedelta(minutes=5)}, "wrong-secret", settings.jwt_algorithm),
    "Bearer " + jwt.encode({"sub": "99999", "exp": datetime.utcnow() + timedelta(minutes=5)}, settings.jwt_secret, settings.jwt_algorithm),
    "Bearer " + jwt.encode({"exp": datetime.utcnow() + timedelta(minutes=5)}, settings.jwt_secret, settings.jwt_algorithm),
])
def test_protected_routes_reject_missing_expired_forged_tokens(env, header):
    headers = {"Authorization": header} if header else {}
    c = env["client"]
    for method, url in [("get", "/api/auth/me"), ("patch", "/api/auth/me"), ("get", "/api/wishlist"),
                        ("post", "/api/wishlist?product_id=1"), ("delete", "/api/wishlist/1"), ("get", "/api/alerts"),
                        ("post", "/api/alerts"), ("delete", "/api/alerts/1"), ("get", "/api/recommendations"),
                        ("post", "/api/recommendations/interactions"), ("get", "/api/admin/dashboard")]:
        assert getattr(c, method)(url, headers=headers).status_code == 401, (method, url)


def test_profile_update(env):
    c, headers = env["client"], env["login"](NEHA)
    updated = c.patch("/api/auth/me", headers=headers, json={"name": " Neha K ", "age": 22, "gender": "female"})
    assert updated.status_code == 200
    assert updated.json()["name"] == "Neha K" and updated.json()["age"] == 22 and updated.json()["gender"] == "female"
    assert c.get("/api/auth/me", headers=headers).json()["age"] == 22  # persisted
    # role and email cannot be changed through this endpoint
    c.patch("/api/auth/me", headers=headers, json={"role": "admin", "email": "x@example.com", "age": 23})
    me = c.get("/api/auth/me", headers=headers).json()
    assert me["role"] == "user" and me["email"] == NEHA and me["age"] == 23
    for bad in [{}, {"age": 5}, {"gender": "robot"}, {"name": " "}, {"name": None}]:
        assert c.patch("/api/auth/me", headers=headers, json=bad).status_code == 422, bad


# ---------------------------------------------------------------- role-based access

def test_admin_dashboard_requires_admin_role(env):
    c = env["client"]
    assert c.get("/api/admin/dashboard", headers=env["login"](ASHA)).status_code == 403
    data = c.get("/api/admin/dashboard", headers=env["login"](ADMIN))
    assert data.status_code == 200
    body = data.json()
    assert body["users"] == 4 and body["admins"] == 1
    assert body["products"] == SEED_LISTINGS and body["price_observations"] > 1000
    assert body["watchlist_items"] == 6 and body["active_alerts"] == 3 and body["triggered_alerts"] == 1
    assert len(body["recent_users"]) == 4 and {"query": "milk", "count": 1} in body["top_searches"]
    assert all("password" not in str(row).lower() for row in body["recent_users"])


# ---------------------------------------------------------------- watchlist CRUD

def test_watchlist_crud_and_isolation(env):
    c, factory = env["client"], env["factory"]
    asha, vikram = env["login"](ASHA), env["login"](VIKRAM)
    items = c.get("/api/wishlist", headers=asha).json()["items"]
    assert len(items) == 4 and all(item["is_sample"] for item in items)

    salt = _product_id(factory, "seed-tata-salt-1kg-amazon")
    added = c.post(f"/api/wishlist?product_id={salt}", headers=asha)
    assert added.status_code == 200
    again = c.post(f"/api/wishlist?product_id={salt}", headers=asha)
    assert again.json()["id"] == added.json()["id"]  # no duplicate rows
    assert len(c.get("/api/wishlist", headers=asha).json()["items"]) == 5

    # Vikram cannot see or delete Asha's item
    assert all(i["product_id"] != salt for i in c.get("/api/wishlist", headers=vikram).json()["items"])
    assert c.delete(f"/api/wishlist/{added.json()['id']}", headers=vikram).status_code == 404

    assert c.delete(f"/api/wishlist/{added.json()['id']}", headers=asha).json() == {"deleted": True}
    assert c.delete(f"/api/wishlist/{added.json()['id']}", headers=asha).status_code == 404
    assert c.post("/api/wishlist?product_id=999999", headers=asha).status_code == 404
    assert c.post("/api/wishlist?product_id=abc", headers=asha).status_code == 422
    assert c.post("/api/wishlist", headers=asha).status_code == 422
    with factory() as db:
        assert db.query(Wishlist).filter(Wishlist.product_id == salt).count() == 0


def test_new_user_sees_empty_lists(env):
    c, headers = env["client"], env["login"](NEHA)
    assert c.get("/api/wishlist", headers=headers).json() == {"items": []}
    assert c.get("/api/alerts", headers=headers).json() == {"items": []}


# ---------------------------------------------------------------- alerts CRUD

def test_alerts_crud_trigger_and_validation(env):
    c, factory = env["client"], env["factory"]
    asha, vikram = env["login"](ASHA), env["login"](VIKRAM)
    alerts = c.get("/api/alerts", headers=asha).json()["items"]
    assert len(alerts) == 3
    reached = [a for a in alerts if not a["enabled"]]
    assert len(reached) == 1 and reached[0]["triggered_price"] == 1199  # boAt target 1250 >= price 1199

    oil = _product_id(factory, "seed-fortune-oil-1l-flipkart")  # latest price 152
    created = c.post("/api/alerts", headers=asha, json={"product_id": oil, "target_price": 140})
    assert created.status_code == 200 and created.json()["enabled"] is True
    # Edit: same product updates the existing alert instead of adding a duplicate
    updated = c.post("/api/alerts", headers=asha, json={"product_id": oil, "target_price": 160})
    assert updated.json()["id"] == created.json()["id"]
    assert updated.json()["enabled"] is False and updated.json()["triggered_price"] == 152
    with factory() as db:
        assert db.query(PriceAlert).filter(PriceAlert.product_id == oil).count() == 1

    for bad in [{"product_id": oil, "target_price": 0}, {"product_id": oil, "target_price": -5},
                {"product_id": oil, "target_price": "cheap"}, {"product_id": oil}, {"target_price": 10}]:
        assert c.post("/api/alerts", headers=asha, json=bad).status_code == 422, bad
    assert c.post("/api/alerts", headers=asha, json={"product_id": 999999, "target_price": 10}).status_code == 404

    assert c.delete(f"/api/alerts/{created.json()['id']}", headers=vikram).status_code == 404
    assert c.delete(f"/api/alerts/{created.json()['id']}", headers=asha).json() == {"deleted": True}
    assert c.delete(f"/api/alerts/{created.json()['id']}", headers=asha).status_code == 404


# ---------------------------------------------------------------- products & price history

def test_tracked_products_list_search_and_pagination(env):
    c = env["client"]
    first = c.get("/api/products?limit=5").json()
    assert first["total"] == SEED_LISTINGS - 1 and len(first["items"]) == 5  # one seed product is never priced
    second = c.get("/api/products?limit=5&offset=5").json()
    assert {i["id"] for i in first["items"]}.isdisjoint({i["id"] for i in second["items"]})
    atta = c.get("/api/products?q=atta").json()
    assert atta["total"] == 6 and all("Atta" in i["name"] for i in atta["items"])  # 4 Aashirvaad + 2 Fortune
    assert c.get("/api/products?q=no-such-thing").json() == {"total": 0, "limit": 20, "offset": 0, "items": []}
    assert c.get("/api/products?limit=0").status_code == 422
    assert c.get("/api/products?limit=101").status_code == 422
    assert c.get("/api/products?offset=-1").status_code == 422


def test_product_detail_history(env):
    c, factory = env["client"], env["factory"]
    detail = c.get(f"/api/products/{_product_id(factory, 'seed-aashirvaad-atta-5kg-amazon')}").json()
    assert detail["is_sample"] is True and len(detail["history"]) == 31
    times = [row["observed_at"] for row in detail["history"]]
    assert times == sorted(times)
    assert detail["history"][-1]["selling_price"] == 289
    never_priced = c.get(f"/api/products/{_product_id(factory, 'seed-lays-classic-52g-zepto')}").json()
    assert never_priced["history"] == []
    assert c.get("/api/products/999999").status_code == 404
    assert c.get("/api/products/abc").status_code == 422


# ---------------------------------------------------------------- search

def test_search_records_prices_groups_and_hides_accessories(env):
    c = env["client"]
    response = c.get("/api/products/search?q=  toned   milk ", headers=env["login"](ASHA))
    assert response.status_code == 200
    data = response.json()
    assert data["query"] == "toned milk" and data["count"] == 5
    assert len(data["groups"]) == 1 and data["groups"][0]["store_count"] == 4
    assert data["groups"][0]["potential_savings"] == 3
    assert data["related_count"] == 1 and "Cover" in data["related_groups"][0]["representative"]["name"]
    with env["factory"]() as db:
        assert db.query(SearchHistory).filter(SearchHistory.query == "toned milk").count() == 1
        assert db.query(Product).filter(Product.external_id.like("live-toned milk-%")).count() == 5


def test_search_validation_and_store_filter(env):
    c = env["client"]
    assert c.get("/api/products/search").status_code == 422
    assert c.get("/api/products/search?q=").status_code == 422
    assert c.get("/api/products/search?q=%20%20").status_code == 422
    assert c.get("/api/products/search?q=" + "a" * 201).status_code == 422
    assert c.get("/api/products/search?q=milk&limit=0").status_code == 422
    assert c.get("/api/products/search?q=milk&platforms=Evil,Other").status_code == 422
    filtered = c.get("/api/products/search?q=milk&platforms=zepto,Evil")
    assert filtered.status_code == 200 and env["calls"][-1]["platforms"] == ["Zepto"]


def test_search_upstream_failure_hides_internal_details(env):
    response = env["client"].get("/api/products/search?q=fail")
    assert response.status_code == 502
    assert "secret" not in response.text and "exploded" not in response.text


def test_sql_injection_strings_are_treated_as_text(env):
    c, factory = env["client"], env["factory"]
    payload = "milk'; DROP TABLE users; --"
    assert c.get("/api/products", params={"q": payload}).status_code == 200
    assert c.get("/api/products/search", params={"q": payload}).status_code == 200
    assert c.post("/api/auth/login", json={"email": "a@b.co", "password": "' OR '1'='1"}).status_code == 401
    assert c.post("/api/ai/chat", json={"message": payload}).status_code == 200
    with factory() as db:
        assert db.query(User).count() == 4
    assert set(inspect(factory().get_bind()).get_table_names()) >= {"users", "products", "price_history"}


# ---------------------------------------------------------------- basket

def test_basket_totals_per_store(env):
    c, factory = env["client"], env["factory"]
    atta = [_product_id(factory, f"seed-aashirvaad-atta-5kg-{p}") for p in ("amazon", "flipkart", "blinkit", "zepto")]
    salt = [_product_id(factory, f"seed-tata-salt-1kg-{p}") for p in ("amazon", "blinkit", "zepto")]
    data = c.post("/api/compare/basket", json={"lines": [atta, salt]}).json()
    assert data["count"] == 2 and data["unpriced_lines"] == 0
    assert data["cheapest_mix_total"] == 279 + 28  # Flipkart atta + Amazon/BlinkIt salt
    stores = {s["platform"]: s for s in data["stores"]}
    assert stores["Amazon"]["complete"] and stores["Amazon"]["total"] == 289 + 28
    assert not stores["Flipkart"]["complete"] and stores["Flipkart"]["items_priced"] == 1
    assert data["best_single_store"] == {"platform": "Amazon", "total": 317, "items_priced": 2, "complete": True}


def test_basket_edge_cases(env):
    c, factory = env["client"], env["factory"]
    lays = _product_id(factory, "seed-lays-classic-52g-zepto")
    data = c.post("/api/compare/basket", json={"lines": [[lays], [999999]]}).json()
    assert data["unpriced_lines"] == 2 and data["best_single_store"] is None and data["cheapest_mix_total"] is None
    legacy = c.post("/api/compare/basket", json={"product_ids": [_product_id(factory, "seed-tata-salt-1kg-zepto")]})
    assert legacy.status_code == 200 and legacy.json()["cheapest_mix_total"] == 29
    assert c.post("/api/compare/basket", json={}).status_code == 422
    assert c.post("/api/compare/basket", json={"lines": [[]]}).status_code == 422
    assert c.post("/api/compare/basket", json={"lines": [[1]] * 51}).status_code == 422
    assert c.post("/api/compare/basket", json={"lines": "x"}).status_code == 422


# ---------------------------------------------------------------- assistant

def test_assistant_answers_from_recorded_prices(env):
    c = env["client"]
    reply = c.post("/api/ai/chat", json={"message": "What's the cheapest atta?"}).json()
    assert "Fortune" in reply["reply"] and "262" in reply["reply"] and "Amazon" in reply["reply"]
    assert "Aashirvaad" in reply["reply"] and "279" in reply["reply"]  # the next brand is listed too
    assert "(sample data)" in reply["reply"] and reply["products"][0]["price"] == 262
    unknown = c.post("/api/ai/chat", json={"message": "price of a submarine"}).json()
    assert unknown["products"] == [] and "haven’t recorded" in unknown["reply"]
    help_reply = c.post("/api/ai/chat", json={"message": "what is the price?"}).json()
    assert help_reply["products"] == [] and "Tell me a product" in help_reply["reply"]


@pytest.mark.parametrize("payload", [{}, {"message": ""}, {"message": "   "}, {"message": "x" * 501}, ["milk"], "milk"])
def test_assistant_rejects_bad_input_without_500(env, payload):
    assert env["client"].post("/api/ai/chat", json=payload).status_code == 422


# ---------------------------------------------------------------- recommendations & insights

def test_recommendations_use_profile_and_history(env):
    c = env["client"]
    data = c.get("/api/recommendations", headers=env["login"](ASHA)).json()
    assert data["profile"] == {"age": 27, "gender": "female"} and data["items"]
    recorded = c.post("/api/recommendations/interactions", headers=env["login"](ASHA),
                      json={"search_query": "milk", "product_name": "Amul Gold", "platform": "BlinkIt"})
    assert recorded.status_code == 201
    assert c.post("/api/recommendations/interactions", headers=env["login"](ASHA),
                  json={"product_name": "", "platform": "BlinkIt"}).status_code == 422


def test_analytics_overview_counts_database(env):
    data = env["client"].get("/api/analytics/overview").json()
    assert data["tracked_products"] == SEED_LISTINGS and data["supported_platforms"] == 4
    assert data["price_observations"] > 1000 and data["searches"] == 9


# ---------------------------------------------------------------- security headers & config

def test_cors_allows_any_origin_without_credentials(env):
    response = env["client"].options("/api/health", headers={"Origin": "https://example.org",
                                                             "Access-Control-Request-Method": "GET"})
    assert response.headers.get("access-control-allow-origin") == "*"
    assert "access-control-allow-credentials" not in response.headers


def test_frontend_contains_no_secrets(env):
    js = env["client"].get("/js/app.js").text
    for secret in [settings.jwt_secret, settings.quickcommerce_api_key, settings.openai_api_key]:
        if secret:
            assert secret not in js


def test_token_has_expiry_and_subject(env):
    token = create_access_token("42")
    claims = jwt.decode(token, settings.jwt_secret, algorithms=[settings.jwt_algorithm])
    assert claims["sub"] == "42" and claims["exp"] > datetime.utcnow().timestamp()


# ---------------------------------------------------------------- seed data & nightly job

def test_seed_is_idempotent_and_removable(env):
    factory = env["factory"]
    with factory() as db:
        before = (db.query(User).count(), db.query(Product).count(), db.query(PriceHistory).count())
        assert set(seed_module.seed(db).values()) == {0}
        assert (db.query(User).count(), db.query(Product).count(), db.query(PriceHistory).count()) == before
        removed = seed_module.remove_seed_data(db)
        assert removed["users"] == 4 and removed["products"] == SEED_LISTINGS
        assert db.query(User).count() == 0 and db.query(PriceHistory).count() == 0


def test_nightly_refresh_skips_demo_data(env):
    with env["factory"]() as db:
        assert jobs.collect_daily_queries(db) == []
        real = User(name="Real", email="real@example.com", password_hash="x")
        product = Product(external_id="live-1", name="Real Product")
        db.add_all([real, product])
        db.flush()
        db.add(Wishlist(user_id=real.id, product_id=product.id))
        db.add(SearchHistory(user_id=real.id, query="real query", result_count=3))
        db.commit()
        assert sorted(jobs.collect_daily_queries(db)) == ["Real Product", "real query"]
