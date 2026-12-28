"""Prepare the online database for free hosting (README "Free hosting").

    python -m backend.copy_to_cloud                       # copy products and prices from the database in .env
    python -m backend.copy_to_cloud --make-admin EMAIL    # make an account on the online site an administrator

Only products, prices and the store API call log are copied. Accounts, Watchlists, alerts and search
histories stay on this computer. The online database's address is typed in hidden and is never shown or saved.
"""
import argparse
import getpass
import subprocess
import sys
from urllib.parse import quote

from sqlalchemy import Engine, func, insert, inspect, select, update
from sqlalchemy.exc import SQLAlchemyError

from .database import Base, engine as local_engine, make_engine
from .models import ApiCall, PriceHistory, Product, User

COPIED = (Product.__table__, PriceHistory.__table__, ApiCall.__table__)  # products first: prices point to them
BATCH = 500
PLACEHOLDER = "<PASSWORD>"  # what TiDB Cloud shows in place of the password


class CopyError(Exception):
    """A problem to show as it is; the text never holds the database address."""


def _rows(table):
    """What is copied from a table: everything except sample products and their prices."""
    query = select(table).order_by(table.c.id)
    products = Product.__table__
    if table is products:
        return query.where(~products.c.external_id.startswith("seed-"))
    if table is PriceHistory.__table__:
        samples = select(products.c.id).where(products.c.external_id.startswith("seed-"))
        return query.where(table.c.product_id.not_in(samples))
    return query


def copy_catalogue(source: Engine, target: Engine) -> dict[str, int]:
    """Copy products, prices and the API call log into an empty database. All of it is saved, or none of it."""
    missing = [table.name for table in COPIED if not inspect(source).has_table(table.name)]
    if missing:
        raise CopyError(f"The database on this computer has no {missing[0]} table. Start NEXBUY here once, then try again.")
    with source.connect() as reader:
        rows = {table.name: [dict(row) for row in reader.execute(_rows(table)).mappings()] for table in COPIED}
    if not rows["products"]:
        raise CopyError("The database on this computer has no products to copy.")
    Base.metadata.create_all(bind=target)
    with target.begin() as writer:
        for table in COPIED:
            if writer.execute(select(func.count()).select_from(table)).scalar():
                raise CopyError(f"The online database already has {table.name.replace('_', ' ')}, so nothing was changed.")
        for table in COPIED:
            data = rows[table.name]
            for start in range(0, len(data), BATCH):
                writer.execute(insert(table), data[start:start + BATCH])
            saved = [dict(row) for row in writer.execute(select(table).order_by(table.c.id)).mappings()]
            if saved != data:
                raise CopyError(f"The copied {table.name.replace('_', ' ')} did not match, so nothing was saved.")
    return {name: len(data) for name, data in rows.items()}


def make_admin(target: Engine, email: str) -> str:
    """Make an account that already signed up on the online site an administrator."""
    if not inspect(target).has_table("users"):
        raise CopyError("The online database has no accounts yet. Sign up on the online site first.")
    with target.begin() as writer:
        changed = writer.execute(select(User.id, User.name).where(func.lower(User.email) == email.strip().lower())).first()
        if not changed:
            raise CopyError("No account with that email. Sign up on the online site first.")
        writer.execute(update(User).where(User.id == changed.id).values(role="admin"))
    return changed.name


def _ask_for_address(shown: str | None = None) -> str:
    """The whole address. When it still says <PASSWORD>, as TiDB Cloud shows it, the password is asked for separately."""
    if shown and PLACEHOLDER not in shown:
        # A real password typed in a command would be kept in the terminal's history.
        raise CopyError(f"Leave {PLACEHOLDER} in the address. The password is asked for separately, hidden.")
    address = (shown or getpass.getpass("Online database address (hidden while you paste it): ")).strip()
    if not address.startswith(("mysql://", "mysql+pymysql://")):
        raise CopyError("That is not a MySQL address. It should start with mysql://")
    if PLACEHOLDER in address:
        password = getpass.getpass("Online database password (hidden while you paste it): ").strip()
        if not password.isprintable():
            raise CopyError("The paste did not work. Run the command again and right-click in the terminal to paste.")
        if not password or "://" in password or any(letter in password for letter in "<>* "):
            raise CopyError("That is not the password. Copy only the password from TiDB Cloud, then try again.")
        address = address.replace(PLACEHOLDER, quote(password, safe=""))
    main_part = address.split("?")[0]  # the certificate path after "?" is not used, so a placeholder there is fine
    if "<" in main_part or "*" in main_part:
        raise CopyError("The address still has a placeholder in it. Put in the real password first.")
    return address


def _to_clipboard(text: str) -> bool:
    if sys.platform != "win32":
        return False
    try:
        return subprocess.run(["clip"], input=text.encode("ascii"), timeout=10).returncode == 0
    except (OSError, UnicodeError, subprocess.SubprocessError):
        return False


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m backend.copy_to_cloud", description="Prepare the online database.")
    parser.add_argument("--make-admin", metavar="EMAIL", help="make this online account an administrator")
    parser.add_argument("--address", help=f"the address as TiDB Cloud shows it, with {PLACEHOLDER} still in it")
    options = parser.parse_args(arguments)
    target = None
    try:
        address = _ask_for_address(options.address)
        target = make_engine(address)
        if options.make_admin:
            print(f"{make_admin(target, options.make_admin)} is now an administrator on the online site.")
        else:
            print("Copying products and prices...", flush=True)
            for name, count in copy_catalogue(local_engine, target).items():
                print(f"  {name.replace('_', ' ')}: {count:,} copied and checked")
            print("Done. No accounts, Watchlists, alerts or search histories were copied.")
            if options.address and _to_clipboard(address):
                print("The full address, with the password, is on your clipboard. Paste it into DATABASE_URL on Render.")
    except KeyboardInterrupt:
        print("\nStopped: Ctrl+C closes the tool, so nothing was copied. Run the command again; "
              "at the password question, right-click to paste, then press Enter.", file=sys.stderr)
        return 1
    except (CopyError, ValueError) as error:
        print(f"Stopped: {error}", file=sys.stderr)
        return 1
    except SQLAlchemyError as error:
        # The full error can name the server and the account, so only its kind and number are shown.
        code = next(iter(getattr(getattr(error, "orig", None), "args", ())), "")
        print(f"Stopped: a database error ({type(error).__name__} {code if isinstance(code, int) else ''}). "
              "Check the address and the password, and that both databases are running.", file=sys.stderr)
        return 1
    finally:
        if target is not None:
            target.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(main())
