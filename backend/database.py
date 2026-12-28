import os

import certifi
from sqlalchemy import create_engine
from sqlalchemy.engine import URL, Engine, make_url
from sqlalchemy.exc import ArgumentError
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import declarative_base, sessionmaker
from sqlalchemy.schema import CreateTable

from .config import settings


def connection_settings(address: str) -> tuple[URL, dict]:
    """The database address and engine options to use for DATABASE_URL.

    Accepts the address as TiDB Cloud shows it (mysql://...). The error never repeats the address,
    because it holds the password and would end up in the server log.
    """
    try:
        url = make_url(address.strip().strip("'\""))
    except (ArgumentError, ValueError):
        raise ValueError("DATABASE_URL is not a valid database address.") from None
    if url.drivername == "mysql":
        url = url.set(drivername="mysql+pymysql")
    if url.get_backend_name() == "sqlite":
        return url, {"connect_args": {"check_same_thread": False}}
    options: dict = {"pool_recycle": 300, "connect_args": {}}  # a sleeping cloud database drops idle connections
    if (url.host or "").lower().endswith(".tidbcloud.com"):
        # TiDB Cloud refuses unencrypted connections. The certificate path in a copied address belongs to
        # another computer, so certifi's certificates are used instead, and the server's identity is checked.
        url = url.set(query={})
        options["connect_args"] = {"ssl_ca": certifi.where(), "ssl_verify_cert": True, "ssl_verify_identity": True}
    return url, options


def make_engine(address: str) -> Engine:
    url, options = connection_settings(address)
    return create_engine(url, pool_pre_ping=True, **options)


@compiles(CreateTable, "mysql")
def _ids_in_order(element, compiler, **kw):
    """TiDB hands out ids in blocks, so a newer row can get a lower id, but NEXBUY reads the highest id as the
    latest price. This option keeps ids in order. MySQL sees only a comment."""
    return compiler.visit_create_table(element, **kw).rstrip() + " /*T![auto_id_cache] AUTO_ID_CACHE=1 */"


def check_hosted_database(address: str) -> None:
    """Render wipes its files at every restart, so accounts saved in a SQLite file there would be lost."""
    if os.environ.get("RENDER") and make_url(address).get_backend_name() == "sqlite":
        raise RuntimeError("DATABASE_URL is missing. Add the online database address on Render's Environment page.")


engine = make_engine(settings.database_url)
check_hosted_database(settings.database_url)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
