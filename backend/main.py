import logging
import math
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import inspect, text

from .config import DEFAULT_CITY, settings
from .database import Base, engine
from .routers import auth, other, products
from .scheduler.jobs import scheduler

# NEXBUY's own INFO lines (such as the store API's credit cost per search) go to the server output.
_app_logger = logging.getLogger("backend")
if not _app_logger.handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("%(levelname)s:     %(name)s: %(message)s"))
    _app_logger.addHandler(_handler)
    _app_logger.setLevel(logging.INFO)
    _app_logger.propagate = False

Base.metadata.create_all(bind=engine)

with engine.begin() as connection:
    alert_columns = {column["name"] for column in inspect(connection).get_columns("price_alerts")}
    if "triggered_price" not in alert_columns:
        connection.execute(text("ALTER TABLE price_alerts ADD COLUMN triggered_price DECIMAL(12,2) NULL"))
    if "seen" not in alert_columns:
        connection.execute(text("ALTER TABLE price_alerts ADD COLUMN seen BOOLEAN NOT NULL DEFAULT 0"))
    product_columns = {column["name"] for column in inspect(connection).get_columns("products")}
    if "rating" not in product_columns:
        connection.execute(text("ALTER TABLE products ADD COLUMN rating FLOAT NULL"))
    if "rating_count" not in product_columns:
        connection.execute(text("ALTER TABLE products ADD COLUMN rating_count INTEGER NULL"))
    # Everything saved before shoppers could give a city was asked for the default one.
    for table in ("price_history", "api_calls"):
        if "city" not in {column["name"] for column in inspect(connection).get_columns(table)}:
            connection.execute(text(f"ALTER TABLE {table} ADD COLUMN city VARCHAR(120) NOT NULL DEFAULT '{DEFAULT_CITY}'"))

if str(engine.url).startswith("sqlite"):
    with engine.begin() as connection:
        columns = {row[1] for row in connection.execute(text("PRAGMA table_info(users)"))}
        if "age" not in columns:
            connection.execute(text("ALTER TABLE users ADD COLUMN age INTEGER"))
        if "gender" not in columns:
            connection.execute(text("ALTER TABLE users ADD COLUMN gender VARCHAR(30)"))

if not scheduler.running:
    scheduler.start()

app = FastAPI(title="NEXBUY API", version="1.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,  # the API uses bearer tokens, not cookies; "*" with credentials is rejected by browsers
    allow_methods=["*"],
    allow_headers=["*"],
)


# The sign-in token lives in localStorage, so the main defence is never letting injected script run:
# only NEXBUY's own script file may execute, and pages can't be framed by other sites.
CONTENT_SECURITY_POLICY = "; ".join([
    "default-src 'self'",
    "script-src 'self'",
    "style-src 'self' https://fonts.googleapis.com",
    "font-src 'self' https://fonts.gstatic.com",
    "img-src 'self' https: data:",  # product photos come from the stores' image servers
    "connect-src 'self'",
    "object-src 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    "frame-ancestors 'none'",
])
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=()",
}
_DOCS_PATHS = ("/docs", "/redoc", "/openapi.json")  # FastAPI's API docs load their own scripts from a CDN


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    for name, value in SECURITY_HEADERS.items():
        response.headers.setdefault(name, value)
    if not request.url.path.startswith(_DOCS_PATHS):
        response.headers.setdefault("Content-Security-Policy", CONTENT_SECURITY_POLICY)
    cache = _browser_cache(request.url.path, response.status_code)
    if cache:
        response.headers.setdefault("Cache-Control", cache)
    return response


def _browser_cache(path: str, status: int) -> str | None:
    """On the hosted site a browser keeps the design files for a day instead of asking again on every page.
    Pages themselves are always checked, and they name the version of the CSS and script they need."""
    if settings.environment != "production" or status not in (200, 304) or path.startswith("/api/"):
        return None
    if path.startswith(("/css/", "/js/", "/assets/")) or path == "/favicon.svg":
        return "public, max-age=86400"
    return "no-cache"


def _json_safe(value):
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, dict):
        return {key: _json_safe(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_json_safe(item) for item in value]
    return value


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError):
    # The default 422 echoes the submitted value back: that crashed with a 500 on Infinity/NaN
    # and repeated rejected passwords in the reply. Only the field and the reason are returned.
    errors = [{key: item for key, item in error.items() if key not in ("input", "url")} for error in exc.errors()]
    return JSONResponse(status_code=422, content={"detail": _json_safe(jsonable_encoder(errors))})


app.include_router(auth.router)
app.include_router(products.router)
app.include_router(other.router)

@app.get("/api/health")
async def health():  # async: it answers even while every worker thread is busy, so the host sees a live site
    return {"status": "healthy", "service": "NEXBUY"}

frontend_dir = Path(__file__).resolve().parent.parent / "frontend"
@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    return FileResponse(frontend_dir / "favicon.svg", media_type="image/svg+xml")

if frontend_dir.exists():
    app.mount("/", StaticFiles(directory=str(frontend_dir), html=True), name="frontend")
