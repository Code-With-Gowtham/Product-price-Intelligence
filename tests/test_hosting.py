"""Free hosting: the database address, the settings file for Render, and the copy to the online database."""
import re
from datetime import datetime
from pathlib import Path

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.dialects import mysql
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateTable

from backend import copy_to_cloud
from backend.copy_to_cloud import CopyError, copy_catalogue, make_admin
from backend.database import Base, check_hosted_database, connection_settings
from backend.models import ApiCall, PriceAlert, PriceHistory, Product, SearchHistory, User, Wishlist

ROOT = Path(__file__).resolve().parent.parent
TIDB = "mysql://abc.root:S3cretPass@gateway01.ap-southeast-1.prod.aws.tidbcloud.com:4000/test"


# --- database address -------------------------------------------------------------------------------------------

@pytest.mark.parametrize("address", [
    TIDB,
    f"  {TIDB}\n",
    f"'{TIDB}'",
    TIDB.replace("mysql://", "mysql+pymysql://") + "?ssl_ca=/etc/ssl/cert.pem&ssl_verify_cert=true",
])
def test_a_tidb_address_works_as_copied_and_is_encrypted(address):
    url, options = connection_settings(address)
    assert url.drivername == "mysql+pymysql"
    assert (url.password, url.port, url.database, dict(url.query)) == ("S3cretPass", 4000, "test", {})
    tls = options["connect_args"]
    assert Path(tls["ssl_ca"]).is_file()
    assert tls["ssl_verify_cert"] is True and tls["ssl_verify_identity"] is True
    assert options["pool_recycle"] == 300


def test_a_local_mysql_address_is_left_as_it_was():
    address = "mysql+pymysql://root:p%40ss@127.0.0.1:3306/nexbuy?charset=utf8mb4"
    url, options = connection_settings(address)
    assert url.render_as_string(hide_password=False) == address
    assert options["connect_args"] == {}


def test_a_lookalike_host_does_not_count_as_tidb():
    _, options = connection_settings("mysql://u:p@tidbcloud.com.example.org/test")
    assert options["connect_args"] == {}


def test_sqlite_still_works():
    url, options = connection_settings("sqlite:///./nexbuy.db")
    assert url.database == "./nexbuy.db" and options == {"connect_args": {"check_same_thread": False}}


@pytest.mark.parametrize("address", ["S3cretPass", "mysql://u:S3cretPass@host:notaport/test", ""])
def test_a_bad_address_is_never_repeated_in_the_error(address):
    with pytest.raises(ValueError) as error:
        connection_settings(address)
    assert "S3cretPass" not in str(error.value) and error.value.__suppress_context__


def test_the_hosted_site_refuses_a_database_that_would_be_wiped(monkeypatch):
    monkeypatch.delenv("RENDER", raising=False)
    check_hosted_database("sqlite:///./nexbuy.db")
    monkeypatch.setenv("RENDER", "true")
    with pytest.raises(RuntimeError, match="DATABASE_URL is missing"):
        check_hosted_database("sqlite:///./nexbuy.db")
    check_hosted_database(TIDB)


# --- tables on a new database -----------------------------------------------------------------------------------

def _create(model) -> str:
    return str(CreateTable(model.__table__).compile(dialect=mysql.dialect()))


@pytest.mark.parametrize("model", [Product, PriceHistory, ApiCall])
def test_new_tables_keep_ids_in_order_on_tidb(model):
    assert _create(model).endswith("/*T![auto_id_cache] AUTO_ID_CACHE=1 */")


def test_new_tables_store_prices_exactly():
    prices = _create(PriceHistory)
    for column in ("mrp", "selling_price", "delivery_fee"):
        assert re.search(rf"\b{column} NUMERIC\(12, 2\)", prices)
    assert "target_price NUMERIC(12, 2)" in _create(PriceAlert)


# --- copying ----------------------------------------------------------------------------------------------------

@pytest.fixture
def databases(tmp_path):
    source, target = (create_engine(f"sqlite:///{(tmp_path / name).as_posix()}") for name in ("home.db", "online.db"))
    Base.metadata.create_all(source)
    with Session(source) as db:
        db.add_all([
            Product(id=3, external_id="amazon-3", name="Boat earbuds", rating=4.1, rating_count=900),
            Product(id=9, external_id="seed-9", name="Sample milk"),
            Product(id=1500, external_id="zepto-1500", name="நெய் ghee 1 L"),
            PriceHistory(id=7, product_id=3, platform="Amazon", mrp=12999.99, selling_price=12345.67, observed_at=datetime(2026, 12, 1, 9, 30)),
            PriceHistory(id=8, product_id=9, platform="Zepto", selling_price=30),
            PriceHistory(id=12, product_id=1500, platform="Zepto", city="Chennai", selling_price=640.5),
            ApiCall(id=2, query="ghee", city="Chennai", credit_cost=1, credits_remaining=93),
            User(id=1, name="Asha", email="asha@example.com", password_hash="x"),
            SearchHistory(user_id=1, query="ghee", result_count=2),
            Wishlist(user_id=1, product_id=3),
            PriceAlert(user_id=1, product_id=3, target_price=11000),
        ])
        db.commit()
    yield source, target
    source.dispose()
    target.dispose()


def _count(engine, model) -> int:
    with Session(engine) as db:
        return db.scalar(select(func.count()).select_from(model))


def test_copy_takes_real_products_and_prices_only(databases):
    source, target = databases
    assert copy_catalogue(source, target) == {"products": 2, "price_history": 2, "api_calls": 1}
    with Session(target) as db:
        assert [p.id for p in db.scalars(select(Product).order_by(Product.id))] == [3, 1500]
        price = db.get(PriceHistory, 7)
        assert (price.selling_price, price.mrp, price.observed_at) == (12345.67, 12999.99, datetime(2026, 12, 1, 9, 30))
        assert db.get(PriceHistory, 12).city == "Chennai"
        assert db.get(ApiCall, 2).credits_remaining == 93


def test_copy_leaves_personal_data_at_home(databases):
    source, target = databases
    copy_catalogue(source, target)
    for model in (User, SearchHistory, Wishlist, PriceAlert):
        assert _count(target, model) == 0
        assert _count(source, model) == 1


def test_copy_never_adds_to_a_database_in_use(databases):
    source, target = databases
    copy_catalogue(source, target)
    with pytest.raises(CopyError, match="already has products"):
        copy_catalogue(source, target)
    assert _count(target, Product) == 2


def test_copy_saves_nothing_when_it_fails_half_way(databases, monkeypatch):
    source, target = databases
    real = copy_to_cloud.insert

    def broken(table):
        if table.name == "api_calls":
            raise RuntimeError("connection lost")
        return real(table)

    monkeypatch.setattr(copy_to_cloud, "insert", broken)
    with pytest.raises(RuntimeError):
        copy_catalogue(source, target)
    assert _count(target, Product) == 0 and _count(target, PriceHistory) == 0


def test_make_admin_changes_one_account(databases):
    _, target = databases
    with pytest.raises(CopyError, match="no accounts yet"):
        make_admin(target, "a@example.com")
    Base.metadata.create_all(target)
    with Session(target) as db:
        db.add_all([User(name="A", email="a@example.com", password_hash="x"), User(name="B", email="b@example.com", password_hash="x")])
        db.commit()
    assert make_admin(target, " A@Example.com ") == "A"
    with pytest.raises(CopyError, match="No account"):
        make_admin(target, "c@example.com")
    with Session(target) as db:
        assert dict(db.execute(select(User.email, User.role)).all()) == {"a@example.com": "admin", "b@example.com": "user"}


@pytest.mark.parametrize("typed", [
    "S3cretPass", "sqlite:///S3cretPass.db", "mysql://u:<S3cretPass>@host:4000/test",
    "mysql://u:S3cretPass@host:notaport/test", "mysql://u:S3cretPass@127.0.0.1:9/test",
])
def test_the_tool_never_shows_the_address(typed, monkeypatch, capsys):
    monkeypatch.setattr(copy_to_cloud.getpass, "getpass", lambda prompt: typed)
    assert copy_to_cloud.main(["--make-admin", "a@example.com"]) == 1
    shown = capsys.readouterr()
    assert "Stopped:" in shown.err and "S3cretPass" not in shown.out + shown.err


def test_the_tool_accepts_the_certificate_placeholder_tidb_shows(monkeypatch):
    typed = TIDB.replace("mysql://", "mysql+pymysql://") + "?ssl_ca=<CA_PATH>&ssl_verify_cert=true&ssl_verify_identity=true"
    monkeypatch.setattr(copy_to_cloud.getpass, "getpass", lambda prompt: typed)
    url, options = connection_settings(copy_to_cloud._ask_for_address())
    assert dict(url.query) == {} and Path(options["connect_args"]["ssl_ca"]).is_file()


def test_the_tool_asks_only_for_the_password_when_given_the_shown_address(databases, monkeypatch, capsys):
    source, target = databases
    opened, clipboard = [], []
    monkeypatch.setattr(copy_to_cloud, "local_engine", source)
    monkeypatch.setattr(copy_to_cloud, "make_engine", lambda address: opened.append(address) or target)
    monkeypatch.setattr(copy_to_cloud, "_to_clipboard", lambda text: clipboard.append(text) or True)
    monkeypatch.setattr(copy_to_cloud.getpass, "getpass", lambda prompt: " p@ss/1 ")
    assert copy_to_cloud.main(["--address", TIDB.replace("S3cretPass", "<PASSWORD>")]) == 0
    assert opened == clipboard == [TIDB.replace("S3cretPass", "p%40ss%2F1")]
    shown = capsys.readouterr()
    assert "copied and checked" in shown.out and "p%40ss" not in shown.out + shown.err


@pytest.mark.parametrize("typed", ["", "<PASSWORD>", "****", TIDB])
def test_the_tool_refuses_something_that_is_not_the_password(typed, monkeypatch, capsys):
    monkeypatch.setattr(copy_to_cloud.getpass, "getpass", lambda prompt: typed)
    assert copy_to_cloud.main(["--address", TIDB.replace("S3cretPass", "<PASSWORD>")]) == 1
    assert "not the password" in capsys.readouterr().err


def test_ctrl_c_and_a_failed_paste_are_explained(monkeypatch, capsys):
    def pressed_ctrl_c(prompt):
        raise KeyboardInterrupt

    shown_address = ["--address", TIDB.replace("S3cretPass", "<PASSWORD>")]
    monkeypatch.setattr(copy_to_cloud.getpass, "getpass", pressed_ctrl_c)
    assert copy_to_cloud.main(shown_address) == 1
    assert "nothing was copied" in capsys.readouterr().err
    monkeypatch.setattr(copy_to_cloud.getpass, "getpass", lambda prompt: "\x16")
    assert copy_to_cloud.main(shown_address) == 1
    assert "right-click" in capsys.readouterr().err


def test_a_real_password_is_not_accepted_in_the_command(monkeypatch, capsys):
    monkeypatch.setattr(copy_to_cloud.getpass, "getpass", lambda prompt: pytest.fail("should stop first"))
    assert copy_to_cloud.main(["--address", TIDB]) == 1
    shown = capsys.readouterr()
    assert "Leave <PASSWORD>" in shown.err and "S3cretPass" not in shown.err


# --- settings file for Render -----------------------------------------------------------------------------------

def test_render_file_is_free_and_holds_no_secrets():
    text = (ROOT / "render.yaml").read_text(encoding="utf-8")
    assert re.findall(r"plan: (\w+)", text) == ["free"]
    for key in ("DATABASE_URL", "QUICKCOMMERCE_API_KEY"):
        assert re.search(rf"key: {key}\n\s+sync: false", text)
    assert re.search(r"key: JWT_SECRET\n\s+generateValue: true", text)
    assert "--proxy-headers" in text and "$PORT" in text and "backend.main:app" in text
