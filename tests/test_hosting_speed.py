"""The free host is small and restarts often: no dropped connections, a quick start, and no repeated work."""
import re
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend import main
from backend.database import Base, get_db
from backend.main import app
from backend.models import PriceHistory, Product
from backend.routers import products

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture()
def shop():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False)

    def override():
        with factory() as db:
            yield db

    app.dependency_overrides[get_db] = override
    yield {"client": TestClient(app), "factory": factory}
    app.dependency_overrides.pop(get_db, None)


def add_deal(factory, number):
    now = datetime.utcnow()
    with factory() as db:
        product = Product(external_id=f"p{number}", name=f"Steel Kettle {number}", brand="Acme", category="Home")
        db.add(product)
        db.flush()
        for days, price in ((3, 900), (0, 500)):
            db.add(PriceHistory(product_id=product.id, platform="Amazon", mrp=1000, selling_price=price,
                                availability="in_stock", observed_at=now - timedelta(days=days)))
        db.commit()


def test_idle_connections_stay_open_longer_than_the_hosts():
    command = re.search(r"startCommand: (.+)", (ROOT / "render.yaml").read_text(encoding="utf-8")).group(1)
    assert int(re.search(r"--timeout-keep-alive (\d+)", command).group(1)) >= 100


def test_the_site_starts_without_loading_the_machine_learning_library():
    code = "import sys, backend.main; print('sklearn' in sys.modules)"
    done = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=100)
    assert done.stdout.strip().endswith("False"), done.stderr[-500:]


@pytest.mark.parametrize("path, expected", [
    ("/js/app.js?v=1", "public, max-age=86400"),
    ("/css/styles.css?v=1", "public, max-age=86400"),
    ("/assets/icons.svg", "public, max-age=86400"),
    ("/", "no-cache"),
    ("/deals.html", "no-cache"),
    ("/js/missing.js", None),
    ("/api/health", None),
])
def test_browsers_keep_design_files_but_always_check_pages(path, expected, monkeypatch):
    monkeypatch.setattr(main.settings, "environment", "production")
    assert TestClient(app).get(path).headers.get("cache-control") == expected


def test_nothing_is_kept_by_the_browser_while_developing(monkeypatch):
    monkeypatch.setattr(main.settings, "environment", "development")
    assert "cache-control" not in TestClient(app).get("/js/app.js").headers


def test_home_page_results_are_reused_until_a_price_is_saved(shop, monkeypatch):
    calls = []
    real = products.build_deals
    monkeypatch.setattr(products, "build_deals", lambda *args: calls.append(1) or real(*args))
    add_deal(shop["factory"], 1)
    first = shop["client"].get("/api/deals/top").json()
    assert first["count"] == 1 and shop["client"].get("/api/deals/top").json() == first
    assert len(calls) == 1
    add_deal(shop["factory"], 2)
    assert shop["client"].get("/api/deals/top").json()["count"] == 2
    assert len(calls) == 2


def test_home_page_results_are_worked_out_again_after_five_minutes(shop, monkeypatch):
    calls, clock = [], [1000.0]
    real = products.build_check_summary
    monkeypatch.setattr(products, "monotonic", lambda: clock[0])
    monkeypatch.setattr(products, "build_check_summary", lambda *a, **k: calls.append(1) or real(*a, **k))
    add_deal(shop["factory"], 1)
    for clock[0], expected in ((1000.0, 1), (1299.0, 1), (1301.0, 2)):
        assert shop["client"].get("/api/price-check").status_code == 200
        assert len(calls) == expected
