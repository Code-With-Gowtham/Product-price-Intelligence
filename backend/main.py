from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import inspect, text

from .database import Base, engine
from .routers import auth, other, products
from .scheduler.jobs import scheduler

Base.metadata.create_all(bind=engine)

with engine.begin() as connection:
    alert_columns = {column["name"] for column in inspect(connection).get_columns("price_alerts")}
    if "triggered_price" not in alert_columns:
        connection.execute(text("ALTER TABLE price_alerts ADD COLUMN triggered_price FLOAT NULL"))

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
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(auth.router)
app.include_router(products.router)
app.include_router(other.router)

@app.get("/api/health")
def health():
    return {"status": "healthy", "service": "NEXBUY"}

frontend_dir = Path(__file__).resolve().parent.parent / "frontend"
@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    return FileResponse(frontend_dir / "favicon.svg", media_type="image/svg+xml")

if frontend_dir.exists():
    app.mount("/", StaticFiles(directory=str(frontend_dir), html=True), name="frontend")
