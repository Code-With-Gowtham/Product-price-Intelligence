from fastapi.testclient import TestClient

from backend.main import app

client = TestClient(app)


def test_health():
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json()["status"] == "healthy"


def test_register_login_and_me():
    email = "nexbuy-test@example.com"
    registered = client.post("/api/auth/register", json={
        "name": "NEXBUY Test",
        "email": email,
        "password": "test-password-123",
        "age": 28,
        "gender": "prefer_not_to_say",
    })
    assert registered.status_code in (200, 409)
    if registered.status_code == 409:
        login = client.post("/api/auth/login", json={"email": email, "password": "test-password-123"})
    else:
        login = registered
    assert login.status_code == 200
    token = login.json()["access_token"]
    me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200


def test_platforms_response():
    response = client.get("/api/platforms")
    assert response.status_code == 200
    platforms = response.json()["platforms"]
    assert platforms == ["Amazon", "Flipkart", "BlinkIt", "Zepto"]


def test_profile_includes_age_and_gender():
    registration = client.post("/api/auth/register", json={
        "name": "Recommendation Test",
        "email": "recommendation-test@example.com",
        "password": "test-password-123",
        "age": 45,
        "gender": "female",
    })
    login = client.post("/api/auth/login", json={
        "email": "recommendation-test@example.com",
        "password": "test-password-123",
    }) if registration.status_code == 409 else registration
    assert login.status_code == 200
    me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {login.json()['access_token']}"})
    assert me.status_code == 200
    assert me.json()["age"] == 45
    assert me.json()["gender"] == "female"

    recommendations = client.get("/api/recommendations", headers={"Authorization": f"Bearer {login.json()['access_token']}"})
    assert recommendations.status_code == 200
    assert recommendations.json()["profile"] == {"age": 45, "gender": "female"}
    assert any(item["search_query"] == "women's personal care" for item in recommendations.json()["items"])
