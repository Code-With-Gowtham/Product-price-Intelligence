# NEXBUY

NEXBUY is an original, API-first product price intelligence application built with FastAPI, vanilla HTML/CSS/JavaScript, and SQLAlchemy.

## Setup

1. Copy `.env.example` to `.env`.
2. Set `QUICKCOMMERCE_API_KEY`.
3. Create a virtual environment:

```powershell
python -m venv .venv
.\\.venv\\Scripts\\Activate.ps1
pip install -r backend/requirements.txt
playwright install chromium
```

4. Start the application:

```powershell
python -m uvicorn backend.main:app --reload
```

Open `http://127.0.0.1:8000`. Swagger is available at `/docs`.

## Project structure

- `backend/` — FastAPI application, routers, services, and scheduled jobs
- `database/` — MySQL schema and seed scripts
- `frontend/` — HTML pages and static CSS, JavaScript, and store assets
- `tests/` — API and recommendation tests
- `docs/` — API, architecture, and feature documentation

## MySQL

For a local MySQL server, set `DATABASE_URL` in `.env` to `mysql+pymysql://root:YOUR_MYSQL_PASSWORD@127.0.0.1:3306/nexbuy`, replacing `YOUR_MYSQL_PASSWORD` with your local MySQL password. URL-encode reserved characters in the password (for example, `@` as `%40`). Then import `database/schema.sql` and `database/seed.sql`.

## Behavior and limits

- Live product search depends on the configured QuickCommerce API key.
- Missing API credentials produce an explicit configuration error rather than fake products.
- Product recommendations use a local TF-IDF content-similarity ranker, seeded by age/gender profile suggestions and tuned from up to 180 days of signed-in searches and product clicks. Anonymous searches are not used for personalization; recommendation scoring runs locally, while search queries are still sent to the configured commerce provider.
- Shared popular searches and clicked products are eligible as candidates only after signals from at least two other signed-in users; an account's own recent searches and clicked products are excluded from its recommendations.
- Historical charts should be populated only by timestamped observations from live retrieval.
- Price alerts can be set from live search offers or the Watchlist. Prices refresh daily at 00:00 UTC for up to 100 distinct tracked queries, prioritizing products in watchlists and active alerts before signed-in searches from the last 30 days. The app must be running and `QUICKCOMMERCE_API_KEY` must be configured. Alerts trigger once when a fresh price reaches the target and are then paused; triggered alerts appear on the Watchlist page.
- The optional OpenAI integration is not enabled until `OPENAI_API_KEY` is configured.

## Project Development Progress

## Day 1 – 02 November 2026

### Completed Tasks

On Day 1, the team focused on understanding the problem statement and completing the initial project requirements.

The following tasks were completed:

- Collected relevant datasets based on the project problem statement.
- Performed data preprocessing using Python and Pandas.
- Completed Exploratory Data Analysis (EDA).
- Analyzed the dataset to understand its structure, patterns, and important features.
- Completed the initial UI design snapshots.

### Team Members & Task Allocation

| Team Member | Completed Tasks |
|---|---|
| **Gowtham** | Dataset collection, data preprocessing, and EDA |
| **Mohamed Asik** | Dataset collection, data preprocessing, and EDA |
| **Yaseer Ahmed** | Completed UI design snapshots |
| **Sanjay** | Completed UI design snapshots |

### Day 1 Status

<badge color="success">Completed</badge>

All planned Day 1 tasks have been completed successfully.

### Technologies & Tools Used

- **Python** – Data processing
- **Pandas** – Data preprocessing
- **NumPy** – Numerical operations
- **Matplotlib / Seaborn** – Data visualization
- **EDA** – Exploratory Data Analysis
- **UI Design Tools** – User interface design and snapshots

---

*More daily progress updates will be added as the project development continues.*
