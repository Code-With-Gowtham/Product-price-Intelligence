from rapidfuzz import fuzz


def parse_quantity(value: str | None) -> tuple[float | None, str | None]:
    if not value:
        return None, None
    import re
    match = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*(kg|g|ltr|l|ml|pcs|pack|units?|piece)?", value.lower())
    if not match:
        return None, None
    amount = float(match.group(1))
    unit = match.group(2) or ""
    conversions = {"kg": ("g", amount * 1000), "ltr": ("ml", amount * 1000), "l": ("ml", amount * 1000)}
    if unit in conversions:
        unit, amount = conversions[unit]
    elif unit == "g" or unit == "ml":
        pass
    elif unit in ("pcs", "pack", "unit", "units", "piece"):
        unit = "pcs"
    return amount, unit or None


def confidence(left: dict, right: dict) -> float:
    name_score = fuzz.token_set_ratio(left.get("name", ""), right.get("name", ""))
    brand_score = 100 if left.get("brand") and left.get("brand") == right.get("brand") else 70 if not left.get("brand") or not right.get("brand") else 0
    quantity_score = 100
    left_quantity = parse_quantity(left.get("quantity"))
    right_quantity = parse_quantity(right.get("quantity"))
    if left_quantity != (None, None) and right_quantity != (None, None):
        quantity_score = 100 if left_quantity == right_quantity else 0
    score = name_score * 0.65 + brand_score * 0.20 + quantity_score * 0.15
    return round(score, 1)


def match_products(items: list[dict], threshold: float = 72) -> list[dict]:
    groups: list[dict] = []
    for item in items:
        best = None
        best_score = 0
        for group in groups:
            score = confidence(item, group["representative"])
            if score > best_score:
                best = group
                best_score = score
        if best is not None and best_score >= threshold:
            best["offers"].append(item)
            if len(item["name"]) < len(best["representative"]["name"]):
                best["representative"] = item
            best["confidence"] = round((best["confidence"] * (len(best["offers"]) - 1) + best_score) / len(best["offers"]), 1)
        else:
            groups.append({
                "representative": item,
                "offers": [item],
                "confidence": 100.0,
            })
    for group in groups:
        available = [x for x in group["offers"] if x.get("selling_price") is not None]
        group["offers"] = sorted(available, key=lambda x: x["selling_price"])
        group["lowest_price"] = group["offers"][0]["selling_price"] if group["offers"] else None
        group["potential_savings"] = (
            max(x["selling_price"] for x in group["offers"]) - group["lowest_price"]
            if len(group["offers"]) > 1 else 0
        )
    return groups
