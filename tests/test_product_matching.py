from backend.services.product_matching import is_accessory, match_products, parse_quantity, split_by_relevance


def offer(name, platform, price, brand=None, quantity=None):
    return {"name": name, "platform": platform, "selling_price": price, "brand": brand, "quantity": quantity}


def test_parse_quantity_handles_multipacks_and_ignores_junk():
    assert parse_quantity("1 L") == (1000, "ml", 1)
    assert parse_quantity("500 ml x 2") == (500, "ml", 2)
    assert parse_quantity("48MP") is None
    assert parse_quantity("Glass") is None


def test_same_product_on_different_stores_is_grouped():
    groups = match_products([
        offer("Pasteurised Toned Milk", "Swiggy", 25, "Nandini", "500 ml"),
        offer("Toned Fresh Milk | Pouch", "Zepto", 27, "Nandini", "500 ml"),
        offer("Toned Milk", "BlinkIt", 27, "Nandini", "500 ml"),
    ])
    assert len(groups) == 1
    assert groups[0]["store_count"] == 3
    assert groups[0]["potential_savings"] == 2


def test_different_products_from_one_store_are_never_merged():
    groups = match_products([
        offer("Samsung Galaxy Book4 Metal Intel Core i5 13th Gen 1335U - (16 GB/512 GB SSD)", "Flipkart", 65990, "Samsung"),
        offer("Samsung Galaxy Book6 Intel Core 5 315 (Latest) - (16 GB/512 GB SSD)", "Flipkart", 104990, "Samsung"),
    ])
    assert len(groups) == 2
    assert all(group["potential_savings"] == 0 for group in groups)


def test_conflicting_size_variant_or_storage_is_not_merged():
    assert len(match_products([
        offer("Pasteurised Toned Milk", "Swiggy", 25, "Nandini", "500 ml"),
        offer("Pasteurised Toned Milk", "BigBasket", 54, "Nandini", "1 L"),
    ])) == 2
    assert len(match_products([
        offer("iPhone 17 Pro (256GB, Silver)", "BigBasket", 125990, "Apple"),
        offer("iPhone 17 Pro Max (256GB, Silver)", "BlinkIt", 133990, "Apple"),
    ])) == 2
    assert len(match_products([
        offer("iPhone 18 Pro | 256 GB Storage | Glacier", "Swiggy", 159449, "Apple"),
        offer("iPhone 18 Pro (Glacier)", "BlinkIt", 181900, "Apple"),
    ])) == 2


def test_laptop_matches_across_stores():
    groups = match_products([
        offer("ASUS Vivobook 15 (2026),Intel Core 3 100U,(i3-14th Gen),Intel iGPU,8GB RAM,512GB SSD,FHD", "Amazon", 48990),
        offer("ASUS Vivobook 15 (2026) Intel Core 3 100U - (8 GB/512 GB SSD/Windows 11 Home)", "Flipkart", 52990, "ASUS"),
    ])
    assert len(groups) == 1
    assert groups[0]["potential_savings"] == 4000


def test_accessories_are_detected():
    for name in [
        "Water Resistant Laptop Sleeve Case | 15 to 15.6 Inch | Black",
        "Unisex Solid Polyester Laptop Sleeve-13 inch | Light Pink",
        "Hipster Anti - Theft Faux Leather Laptop Backpack Black Yellow",
        "Baby Laptop - Educational Toy",
        "(8 pin) Nylon Braided USB A to Lightning Cable",
        "iPhone 17 Air Tempered Glass (Transparent)",
    ]:
        assert is_accessory({"name": name}, "laptop iphone"), name
    for name in [
        "HP 255 G10 Laptop for Home or Work, 16GB RAM DDR5, 512GB SSD",
        "Acer Aspire 3 with Infinity Learn NEET 2027 Capsule Course Intel Celeron",
        "iPhone 17 Pro Max (256GB, Cosmic Orange)",
        "Toned Fresh Milk | Pouch",
    ]:
        assert not is_accessory({"name": name}, "laptop iphone milk"), name


def test_searching_for_the_accessory_keeps_it():
    assert not is_accessory({"name": "Water Resistant Laptop Sleeve Case"}, "laptop sleeve")


def test_other_brands_move_to_related_for_a_brand_search():
    items = [
        offer("iPhone 18 Pro (Glacier)", "BlinkIt", 181900, "Apple"),
        offer("iPhone 17 (256 GB, Black)", "BlinkIt", 94500, "Apple"),
        offer("iPhone 16 (128GB, Black)", "BigBasket", 69900, "Apple"),
        offer("Edge 60 Fusion | 12 GB RAM & 256 GB Storage", "Swiggy", 25999, "Motorola"),
        offer("Type C to Lightning Cable (1.25 m)", "BlinkIt", 178, "Ambrane"),
    ]
    main, related = split_by_relevance(items, "iPhone")
    assert [item["name"] for item in main] == [item["name"] for item in items[:3]]
    assert len(related) == 2


def test_everything_is_main_when_all_results_are_accessories():
    items = [offer("Laptop Stand (Black)", "BlinkIt", 299), offer("Laptop Sleeve 14 inch", "Zepto", 359)]
    main, related = split_by_relevance(items, "laptop")
    assert len(main) == 2 and related == []


def test_a_letter_after_the_model_number_is_another_model():
    from backend.services.product_matching import confidence
    iphone = {"name": "Apple iPhone 17 (Black, 256 GB)"}
    assert confidence(iphone, {"name": "Apple iPhone 17e 256 GB: 15.40 cm (6.1″) Super Retina XDR Display"}) == 0
    assert confidence({"name": "Redmi 15C 5G (128 GB)"}, {"name": "Redmi 15 5G (128 GB)"}) == 0
    assert confidence(iphone, {"name": "iPhone 17 (256 GB, Black)"}) >= 80
    assert confidence({"name": "Amul Butter 500g"}, {"name": "Amul Butter 500 g"}) >= 80  # units are not model letters
