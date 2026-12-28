"""Insert demo data for testing and demonstrations.

    python -m backend.seed            # add demo data (safe to run again: nothing is duplicated)
    python -m backend.seed --reset    # remove all demo data, then add it again
    python -m backend.seed --remove   # remove all demo data only

Demo accounts use the reserved domain demo.nexbuy.example and demo products use external ids
starting with "seed-". The nightly price refresh skips both, so demo data never spends API quota.
Prices are sample values and every demo product is labelled "Sample data" on the website.

Passwords: SEED_ADMIN_PASSWORD and SEED_USER_PASSWORD environment variables, or the demo defaults
below. The script refuses to use the defaults when ENVIRONMENT=production.
"""
import argparse
import os
import random
import sys
from datetime import datetime, timedelta, timezone
from urllib.parse import quote_plus

from .config import settings
from .database import Base, SessionLocal, engine
from .models import PriceAlert, PriceHistory, Product, ProductInteraction, SearchHistory, User, UserPreference, Wishlist
from .utils.security import hash_password

SEED_PREFIX = "seed-"
SEED_DOMAIN = "demo.nexbuy.example"
DEFAULT_ADMIN_PASSWORD = "NexbuyAdmin@2026"
DEFAULT_USER_PASSWORD = "NexbuyDemo@2026"

USERS = [
    # key, name, role, age, gender
    ("admin", "Priya Menon", "admin", 34, "prefer_not_to_say"),
    ("asha", "Asha Rao", "user", 27, "female"),
    ("vikram", "Vikram Shah", "user", 45, "male"),
    ("neha", "Neha Kulkarni", "user", 19, "non_binary"),  # new account with no activity: empty states
]

SEARCH_URLS = {
    "Amazon": "https://www.amazon.in/s?k={}",
    "Flipkart": "https://www.flipkart.com/search?q={}",
    "BlinkIt": "https://blinkit.com/s/?q={}",
    "Zepto": "https://www.zeptonow.com/search?query={}",
}

# key, brand, category, quantity, mrp, {platform: (listing name, typical price)}
PRODUCTS = [
    ("amul-gold-500ml", "Amul", "Dairy", "500 ml", 36, {
        "BlinkIt": ("Amul Gold Full Cream Milk", 35), "Zepto": ("Amul Gold Full Cream Fresh Milk | Pouch", 36),
        "Flipkart": ("Amul Gold Full Cream Milk Pouch", 36)}),
    ("nandini-toned-500ml", "Nandini", "Dairy", "500 ml", 27, {
        "BlinkIt": ("Nandini Toned Milk", 27), "Zepto": ("Nandini Toned Fresh Milk | Pouch", 27)}),
    ("aashirvaad-atta-5kg", "Aashirvaad", "Staples", "5 kg", 335, {
        "Amazon": ("Aashirvaad Shudh Chakki Atta", 289), "Flipkart": ("Aashirvaad Shudh Chakki Whole Wheat Atta", 279),
        "BlinkIt": ("Aashirvaad Shudh Chakki Atta", 305), "Zepto": ("Aashirvaad Shudh Chakki Atta | Whole Wheat", 299)}),
    ("tata-salt-1kg", "Tata", "Staples", "1 kg", 30, {
        "Amazon": ("Tata Salt Vacuum Evaporated Iodised Salt", 28), "BlinkIt": ("Tata Salt Iodised", 28),
        "Zepto": ("Tata Salt Iodised Salt", 29)}),
    ("tata-salt-500g", "Tata", "Staples", "500 g", 16, {  # same name, different pack size: must not be merged
        "BlinkIt": ("Tata Salt Iodised", 15)}),
    ("fortune-oil-1l", "Fortune", "Staples", "1 L", 190, {
        "Amazon": ("Fortune Sunlite Refined Sunflower Oil", 155), "Flipkart": ("Fortune Sunlite Refined Sunflower Oil Pouch", 152),
        "BlinkIt": ("Fortune Sunlite Refined Sunflower Oil", 162), "Zepto": ("Fortune Sunlite Refined Sunflower Oil | Pouch", 159)}),
    ("india-gate-basmati-1kg", "India Gate", "Staples", "1 kg", 245, {
        "Amazon": ("India Gate Basmati Rice Classic", 210), "Flipkart": ("India Gate Classic Basmati Rice", 214),
        "Zepto": ("India Gate Basmati Rice Classic", 219)}),
    ("nescafe-classic-100g", "Nescafe", "Beverages", "100 g", 385, {
        "Amazon": ("Nescafe Classic Instant Coffee Jar", 345), "BlinkIt": ("Nescafe Classic Instant Coffee", 355),
        "Zepto": ("Nescafe Classic Instant Coffee | Jar", 349)}),
    ("tata-tea-gold-500g", "Tata Tea", "Beverages", "500 g", 340, {
        "Amazon": ("Tata Tea Gold Leaf Tea", 290), "Flipkart": ("Tata Tea Gold Premium Assam Tea", 286),
        "BlinkIt": ("Tata Tea Gold", 299)}),
    ("boat-airdopes-141", "boAt", "Electronics", "1 pc", 4490, {
        "Amazon": ("boAt Airdopes 141 TWS Earbuds with 42H Playtime (Bold Black)", 1299),
        "Flipkart": ("boAt Airdopes 141 Bluetooth Headset (Bold Black)", 1199)}),
    ("iphone-17-256-black", "Apple", "Mobiles", None, 89900, {
        "Amazon": ("Apple iPhone 17 (256 GB, Black)", 89900), "Flipkart": ("Apple iPhone 17 (Black, 256 GB)", 88999),
        "BlinkIt": ("iPhone 17 (256 GB, Black)", 89900)}),
    ("vivobook-15-core3", "ASUS", "Laptops", None, 86990, {
        "Amazon": ("ASUS Vivobook 15 (2026), Intel Core 3 100U, 8GB RAM, 512GB SSD, FHD 15.6\", Windows 11, Cool Silver", 48990),
        "Flipkart": ("ASUS Vivobook 15 (2026) Intel Core 3 100U - (8 GB/512 GB SSD/Windows 11 Home) Thin and Light Laptop", 52990)}),
    ("noise-colorfit-pro6", "Noise", "Wearables", "1 pc", 7999, {
        "Amazon": ("Noise ColorFit Pro 6 Smart Watch with 1.85\" AMOLED Display (Jet Black)", 3999),
        "Flipkart": ("Noise ColorFit Pro 6 Smartwatch (Jet Black Strap, Regular)", 3799)}),
    ("laptop-sleeve-15", "Dyazo", "Accessories", "1 unit", 999, {  # accessory: shows under "related" for laptop
        "Zepto": ("Water Resistant Laptop Sleeve with Handle | 15.6 Inch | Grey", 289),
        "BlinkIt": ("Slim 15.6\" Laptop Sleeve with Handle & Pocket (Grey)", 299)}),
    ("lays-classic-52g", "Lay's", "Snacks", "52 g", 20, {  # never priced: product exists with no price history
        "Zepto": ("Lay's Classic Salted Potato Chips", None)}),
    # Products related to the demo users' searches, so "Picked for you" has something to suggest.
    ("fortune-chakki-atta-5kg", "Fortune", "Staples", "5 kg", 320, {
        "Amazon": ("Fortune Chakki Fresh Atta", 262), "Zepto": ("Fortune Chakki Fresh Atta | 100% Whole Wheat", 269)}),
    ("oneplus-nord-buds-3", "OnePlus", "Electronics", "1 pc", 2999, {
        "Amazon": ("OnePlus Nord Buds 3 Truly Wireless Earbuds (Harmonic Gray)", 2299),
        "Flipkart": ("OnePlus Nord Buds 3 TWS Wireless Earbuds with 32dB ANC (Harmonic Gray)", 2199)}),
    ("daawat-basmati-1kg", "Daawat", "Staples", "1 kg", 230, {
        "Amazon": ("Daawat Rozana Super Basmati Rice", 189), "BlinkIt": ("Daawat Rozana Super Basmati Rice", 195)}),
    ("bru-instant-coffee-100g", "Bru", "Beverages", "100 g", 330, {
        "BlinkIt": ("Bru Instant Coffee", 299), "Zepto": ("Bru Instant Coffee | Jar", 305)}),
    ("amazfit-bip-6", "Amazfit", "Wearables", "1 pc", 9999, {
        "Amazon": ("Amazfit Bip 6 Smart Watch with 1.97\" AMOLED Display (Black)", 7999),
        "Flipkart": ("Amazfit Bip 6 Smartwatch (Black Strap, Regular)", 7799)}),
]

# Listings whose last 2 days are out of stock: their low price must not be suggested or set off an alert.
OUT_OF_STOCK = {("oneplus-nord-buds-3", "Flipkart")}

SEARCHES = [
    # user key, query, result count, days ago
    ("asha", "milk", 20, 2), ("asha", "aashirvaad atta", 8, 5), ("asha", "iphone 17", 12, 9),
    ("asha", "wireless earbuds", 15, 12), ("asha", "xyzzy gadget", 0, 14),  # a search that found nothing
    ("vikram", "laptop", 48, 3), ("vikram", "smart watch", 10, 6), ("vikram", "basmati rice", 9, 20),
    ("vikram", "coffee", 7, 1),
]

WATCHLIST = [("asha", "amul-gold-500ml", "BlinkIt"), ("asha", "aashirvaad-atta-5kg", "Flipkart"),
             ("asha", "iphone-17-256-black", "Flipkart"), ("asha", "boat-airdopes-141", "Amazon"),
             ("vikram", "vivobook-15-core3", "Amazon"), ("vikram", "noise-colorfit-pro6", "Flipkart")]

# user, product key, platform, target price. The boAt target is above the latest price, so it shows as reached.
ALERTS = [("asha", "aashirvaad-atta-5kg", "Flipkart", 260), ("asha", "boat-airdopes-141", "Flipkart", 1250),
          ("asha", "iphone-17-256-black", "Flipkart", 84999), ("vikram", "noise-colorfit-pro6", "Flipkart", 3499)]

CLICKS = [("asha", "milk", "amul-gold-500ml", "BlinkIt"), ("asha", "iphone 17", "iphone-17-256-black", "Flipkart"),
          ("asha", "wireless earbuds", "boat-airdopes-141", "Amazon"), ("vikram", "laptop", "vivobook-15-core3", "Amazon")]

HISTORY_DAYS = 30


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _email(key: str) -> str:
    return f"{key}@{SEED_DOMAIN}"


def _external_id(key: str, platform: str) -> str:
    return f"{SEED_PREFIX}{key}-{platform.lower()}"


def _passwords() -> tuple[str, str]:
    admin = os.environ.get("SEED_ADMIN_PASSWORD") or DEFAULT_ADMIN_PASSWORD
    user = os.environ.get("SEED_USER_PASSWORD") or DEFAULT_USER_PASSWORD
    if settings.environment.lower() == "production" and (admin == DEFAULT_ADMIN_PASSWORD or user == DEFAULT_USER_PASSWORD):
        sys.exit("Refusing to create demo accounts with default passwords in production. "
                 "Set SEED_ADMIN_PASSWORD and SEED_USER_PASSWORD.")
    return admin, user


def remove_seed_data(db) -> dict[str, int]:
    product_ids = [row.id for row in db.query(Product.id).filter(Product.external_id.startswith(SEED_PREFIX))]
    user_ids = [row.id for row in db.query(User.id).filter(User.email.endswith("@" + SEED_DOMAIN))]
    counts = {}
    for model, column, ids in [
        (Wishlist, Wishlist.product_id, product_ids), (Wishlist, Wishlist.user_id, user_ids),
        (PriceAlert, PriceAlert.product_id, product_ids), (PriceAlert, PriceAlert.user_id, user_ids),
        (PriceHistory, PriceHistory.product_id, product_ids),
        (SearchHistory, SearchHistory.user_id, user_ids),
        (ProductInteraction, ProductInteraction.user_id, user_ids),
        (UserPreference, UserPreference.user_id, user_ids),
    ]:
        if ids:
            counts[model.__tablename__] = counts.get(model.__tablename__, 0) + (
                db.query(model).filter(column.in_(ids)).delete(synchronize_session=False))
    counts["products"] = db.query(Product).filter(Product.id.in_(product_ids)).delete(synchronize_session=False) if product_ids else 0
    counts["users"] = db.query(User).filter(User.id.in_(user_ids)).delete(synchronize_session=False) if user_ids else 0
    db.commit()
    return counts


def seed(db) -> dict[str, int]:
    rng = random.Random(2026)  # fixed seed: the same sample prices every run
    now = _now()
    added = {"users": 0, "products": 0, "price_history": 0, "wishlists": 0, "price_alerts": 0,
             "search_history": 0, "product_interactions": 0}
    admin_password, user_password = _passwords()

    users = {}
    for key, name, role, age, gender in USERS:
        user = db.query(User).filter(User.email == _email(key)).first()
        if user is None:
            user = User(email=_email(key), name=name, password_hash="", role=role, age=age, gender=gender,
                        created_at=now - timedelta(days=40 - len(users) * 7))
            db.add(user)
            added["users"] += 1
        user.name, user.role, user.age, user.gender = name, role, age, gender
        user.password_hash = hash_password(admin_password if role == "admin" else user_password)
        users[key] = user
    db.flush()

    listings = {}  # (product key, platform) -> Product
    latest_price = {}
    for key, brand, category, quantity, mrp, offers in PRODUCTS:
        for platform, (name, price) in offers.items():
            external_id = _external_id(key, platform)
            product = db.query(Product).filter(Product.external_id == external_id).first()
            if product is None:
                product = Product(external_id=external_id, name=name, brand=brand, category=category,
                                  quantity=quantity, image_url=None, created_at=now - timedelta(days=HISTORY_DAYS))
                db.add(product)
                db.flush()
                added["products"] += 1
            listings[(key, platform)] = product
            if price is None or db.query(PriceHistory).filter(PriceHistory.product_id == product.id).first():
                continue
            # One observation a day for 30 days. Like real listings, the price holds for days at a time,
            # changes on roughly 1 day in 4 (less for expensive items), and has one 3-day sale.
            sale_day = rng.randint(8, 20)
            swing = 0.04 if price < 1000 else 0.015
            current = price
            for day in range(HISTORY_DAYS, -1, -1):
                if rng.random() < 0.25:
                    current = price * (1 + rng.uniform(-swing, swing))
                on_sale = sale_day - 2 <= day <= sale_day
                observed = round(current * (0.92 if on_sale else 1)) if day else price  # today's price is the listed price
                stock = "out_of_stock" if (key, platform) in OUT_OF_STOCK and day <= 1 else "in_stock"
                db.add(PriceHistory(
                    product_id=product.id, platform=platform, mrp=mrp, selling_price=float(observed),
                    delivery_fee=None, availability=stock,
                    observed_at=now - timedelta(days=day, hours=rng.randint(0, 5)),
                    source_url=SEARCH_URLS[platform].format(quote_plus(name)),
                ))
                added["price_history"] += 1
            latest_price[(key, platform)] = price
    db.flush()

    for user_key, product_key, platform in WATCHLIST:
        user, product = users[user_key], listings[(product_key, platform)]
        if not db.query(Wishlist).filter(Wishlist.user_id == user.id, Wishlist.product_id == product.id).first():
            db.add(Wishlist(user_id=user.id, product_id=product.id, created_at=now - timedelta(days=rng.randint(1, 15))))
            added["wishlists"] += 1

    for user_key, product_key, platform, target in ALERTS:
        user, product = users[user_key], listings[(product_key, platform)]
        if db.query(PriceAlert).filter(PriceAlert.user_id == user.id, PriceAlert.product_id == product.id).first():
            continue
        latest = (db.query(PriceHistory).filter(PriceHistory.product_id == product.id)
                  .order_by(PriceHistory.observed_at.desc()).first())
        reached = latest is not None and latest.selling_price <= target
        db.add(PriceAlert(
            user_id=user.id, product_id=product.id, target_price=float(target), enabled=not reached,
            last_triggered_at=latest.observed_at if reached else None,
            triggered_price=latest.selling_price if reached else None,
            created_at=now - timedelta(days=rng.randint(3, 20)),
        ))
        added["price_alerts"] += 1

    for user_key, query, count, days_ago in SEARCHES:
        user_id = users[user_key].id
        exists = db.query(SearchHistory).filter(SearchHistory.user_id == user_id, SearchHistory.query == query).first()
        if not exists:
            db.add(SearchHistory(user_id=user_id, query=query, result_count=count, created_at=now - timedelta(days=days_ago)))
            added["search_history"] += 1

    for user_key, query, product_key, platform in CLICKS:
        user, product = users[user_key], listings[(product_key, platform)]
        if not db.query(ProductInteraction).filter(
            ProductInteraction.user_id == user.id, ProductInteraction.product_name == product.name,
            ProductInteraction.platform == platform,
        ).first():
            db.add(ProductInteraction(user_id=user.id, search_query=query, product_name=product.name,
                                      brand=product.brand, category=product.category, platform=platform,
                                      created_at=now - timedelta(days=rng.randint(1, 10))))
            added["product_interactions"] += 1

    db.commit()
    return added


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Add or remove NEXBUY demo data.")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--reset", action="store_true", help="remove demo data, then add it again")
    group.add_argument("--remove", action="store_true", help="remove demo data only")
    args = parser.parse_args(argv)

    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        if args.reset or args.remove:
            print("Removed:", remove_seed_data(db))
        if not args.remove:
            print("Added:", seed(db))
            admin_password, user_password = _passwords()
            print("\nDemo accounts:")
            for key, name, role, _, _ in USERS:
                print(f"  {role:<6} {_email(key):<32} {admin_password if role == 'admin' else user_password}")
    finally:
        db.close()


if __name__ == "__main__":
    main()
