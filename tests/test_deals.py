"""Deals page: section names and the /api/deals list built from recorded prices (no store calls)."""
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.database import Base, get_db
from backend.main import app
from backend.models import PriceHistory, Product
from backend.services.deals import ACCESSORIES, OTHER, section_for


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


@pytest.fixture()
def env():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    def override():
        with factory() as db:
            yield db

    app.dependency_overrides[get_db] = override
    yield {"client": TestClient(app), "factory": factory}
    app.dependency_overrides.pop(get_db, None)
    engine.dispose()


@pytest.mark.parametrize("name, expected", [
    ("HP 15 Laptop, AMD Ryzen 5, 16GB RAM", "Laptops"),
    ("Laptop Stand Aluminium Adjustable", ACCESSORIES),
    ("Laptop Backpack 15.6 inch", ACCESSORIES),
    ("Aashirvaad Atta Cookies 100 g", "Biscuits & cookies"),
    ("Britannia Butter Cookies", "Biscuits & cookies"),
    ("Aashirvaad Whole Wheat Atta 5 kg", "Atta & flour"),
    ("Nescafe Classic Instant Coffee 100 g", "Coffee & tea"),
    ("boAt Airdopes 141 TWS Earbuds", "Earbuds & headphones"),
    ("Noise ColorFit Smartwatch", "Smartwatches"),
    ("Some Unknown Thing", OTHER),
    ("Albeto Sneakers For Men", "Shoes & footwear"),
    ("Bata Slippers for Women", "Shoes & footwear"),
    ("Shoe Polish Black", OTHER),
    ("Levi's Men Slim Fit Jeans", "Fashion"),
    ("Allen Solly Men Polo T-Shirt", "Fashion"),
    ("Silk Saree with Blouse Piece", "Fashion"),
    ("Fastrack Analog Watch for Men", ACCESSORIES),
    ("Leather Wallet for Men", ACCESSORIES),
    ("Gold Plated Necklace Set", ACCESSORIES),
    ("Noise ColorFit Pro 5 Smartwatch", "Smartwatches"),
    ("Lipton Green Tea Bags", "Coffee & tea"),
    ("Men's Round Neck Half Sleeve Oversized T-shirt", "Fashion"),
    ("APF Tie & Dye Men Round Neck T-Shirt", "Fashion"),
    ("Laptop Sleeve 15.6 inch", ACCESSORIES),
    ("Men's Flip-Flops (Orange, Grey)", "Shoes & footwear"),
    ("Birde Boys Lace Sneakers", "Shoes & footwear"),
    ("Sandals for Men with Grip Insole", "Shoes & footwear"),
    ("Insoles for Shoes", OTHER),
    ("Wooden Shoe Rack", OTHER),
    ("Lapster Laptop Camera Cover Webcam Cover Slider, Ultra Thin Slide Blocker (Pack of 10 pcs)", ACCESSORIES),
    ("Adidas Adilette Slides for Men", "Shoes & footwear"),
])
def test_section_for_puts_products_in_the_right_panel(name, expected):
    assert section_for(name) == expected


def _product(db, external_id, name, **extra):
    product = Product(external_id=external_id, name=name, **extra)
    db.add(product)
    db.flush()
    return product


def _price(db, product, price, mrp, availability="in_stock", days_ago=0, platform="flipkart"):
    db.add(PriceHistory(product_id=product.id, platform=platform, selling_price=price, mrp=mrp,
                        availability=availability, observed_at=_now() - timedelta(days=days_ago),
                        source_url=f"https://www.flipkart.com/p/{product.external_id}"))
    db.flush()


def test_deals_list_only_current_in_stock_discounts(env):
    with env["factory"]() as db:
        coffee = _product(db, "c1", "Bru Instant Coffee 100 g", image_url="https://img.example/c.png")
        laptop = _product(db, "l1", "Lenovo IdeaPad Slim 3 Laptop")
        _price(db, coffee, 300, 300, days_ago=2)  # older row: no discount
        _price(db, coffee, 150, 300)              # latest row wins: 50% off
        _price(db, laptop, 40000, 50000)
        no_discount = _product(db, "n1", "Tata Tea Gold 500 g")
        _price(db, no_discount, 250, 250)
        sold_out = _product(db, "s1", "Red Label Tea 250 g")
        _price(db, sold_out, 100, 200, availability="out_of_stock")
        old = _product(db, "o1", "India Gate Basmati Rice 5 kg")
        _price(db, old, 300, 600, days_ago=45)
        sample = _product(db, "seed-1", "Daawat Rice 1 kg")
        _price(db, sample, 90, 100)
        db.commit()

    body = env["client"].get("/api/deals").json()
    names = [deal["name"] for deal in body["deals"]]
    assert names == ["Bru Instant Coffee 100 g", "Lenovo IdeaPad Slim 3 Laptop"]  # no sample (seed-) products
    top = body["deals"][0]
    assert top["discount_percent"] == 50 and top["saved"] == 150 and top["price"] == 150 and top["mrp"] == 300
    assert top["section"] == "Coffee & tea" and top["url"].startswith("https://www.flipkart.com/")
    assert top["image_url"] == "https://img.example/c.png"
    assert body["count"] == 2 and body["max_age_days"] == 30
    assert {s["name"]: s["count"] for s in body["sections"]} == {"Coffee & tea": 1, "Laptops": 1}
    assert body["featured"] == ["Fashion", "Shoes & footwear", "Accessories"]


def test_deals_page_is_served(env):
    page = env["client"].get("/deals.html")
    assert page.status_code == 200 and 'id="dealSections"' in page.text


def test_deals_keep_one_colour_per_model():
    from backend.services.deals import _one_per_model

    deals = [
        {"name": "Apple iPhone 17 (Sage, 256 GB)", "brand": "Apple"},
        {"name": "Apple iPhone 17 (Black, 256 GB)", "brand": "Apple"},
        {"name": "iPhone 17 (White, 256 GB)", "brand": None},
        {"name": "Apple iPhone 17 (Black, 512 GB)", "brand": "Apple"},
        {"name": "Apple iPhone 17e (Black, 256 GB)", "brand": "Apple"},
    ]
    kept = [deal["name"] for deal in _one_per_model(deals)]
    assert kept == [
        "Apple iPhone 17 (Sage, 256 GB)",
        "Apple iPhone 17 (Black, 512 GB)",
        "Apple iPhone 17e (Black, 256 GB)",
    ]
