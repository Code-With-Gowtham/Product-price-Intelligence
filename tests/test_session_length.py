"""Sign-ins last 7 days, a visit renews them, and a new password still ends the old ones."""
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from jose import jwt
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.config import Settings, settings
from backend.database import Base, get_db
from backend.main import app
from backend.models import User
from backend.utils import security
from backend.utils.security import create_access_token, hash_password

DAY = 24 * 60


@pytest.fixture()
def shop(monkeypatch):
    monkeypatch.setattr(settings, "access_token_minutes", Settings.model_fields["access_token_minutes"].default)
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False)
    with factory() as db:
        db.add(User(name="Asha", email="asha@example.com", password_hash=hash_password("first-pass-1")))
        db.commit()

    def override():
        with factory() as db:
            yield db

    app.dependency_overrides[get_db] = override
    yield {"client": TestClient(app), "factory": factory}
    app.dependency_overrides.pop(get_db, None)


def token_made(shop, monkeypatch, minutes_ago):
    class Past(datetime):
        @classmethod
        def utcnow(cls):
            return datetime.utcnow() - timedelta(minutes=minutes_ago)

    with shop["factory"]() as db:
        user = db.query(User).one()
        with monkeypatch.context() as patch:
            patch.setattr(security, "datetime", Past)
            return create_access_token(str(user.id), user.password_hash)


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.parametrize("minutes_ago, status", [(0, 200), (6 * DAY, 200), (7 * DAY + 5, 401)])
def test_a_sign_in_works_for_seven_days(shop, monkeypatch, minutes_ago, status):
    headers = bearer(token_made(shop, monkeypatch, minutes_ago))
    assert shop["client"].get("/api/auth/me", headers=headers).status_code == status


def test_a_visit_renews_the_sign_in_for_seven_more_days(shop, monkeypatch):
    reply = shop["client"].post("/api/auth/refresh", headers=bearer(token_made(shop, monkeypatch, 6 * DAY)))
    assert reply.status_code == 200
    left = jwt.get_unverified_claims(reply.json()["access_token"])["exp"] - datetime.now().timestamp()
    assert 6.9 * DAY * 60 < left <= 7 * DAY * 60 + 5


def test_a_new_password_ends_older_sign_ins(shop, monkeypatch):
    headers = bearer(token_made(shop, monkeypatch, 60))
    with shop["factory"]() as db:
        db.query(User).one().password_hash = hash_password("second-pass-2")
        db.commit()
    assert shop["client"].get("/api/auth/me", headers=headers).status_code == 401
