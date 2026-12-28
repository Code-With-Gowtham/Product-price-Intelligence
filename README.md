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

## Free hosting

The site runs on [Render](https://render.com) (free web service) and the database on [TiDB Cloud](https://tidbcloud.com) (free Starter plan, works like MySQL). `render.yaml` holds the settings and no secrets.

1. **Database.** Create a free Starter cluster on TiDB Cloud, in Singapore if offered. Open **Connect**, choose the `test` database, generate a password and copy the connection address (`mysql://...:4000/test`). Keep it private: it contains the password.
2. **Products and prices.** On your computer, with the local database running, copy them to the new database before opening the online site:

   ```powershell
   python -m backend.copy_to_cloud
   ```

   Paste the address when asked; it stays hidden and is not saved. Accounts, Watchlists, alerts and search histories are not copied, and a database that already has products is left alone.
3. **Website.** Push the project to GitHub. On Render choose **New > Blueprint**, pick the repository, and enter `DATABASE_URL` (the same address) and `QUICKCOMMERCE_API_KEY` when asked. Render creates `JWT_SECRET` itself.
4. **Administrator.** Sign up on the online site, then run this and paste the address again:

   ```powershell
   python -m backend.copy_to_cloud --make-admin you@example.com
   ```

Limits of the free plans: the site sleeps after 15 minutes without visitors, and the next visit takes about a minute. Anyone who signs up can use store API credits. Searches stop at `API_CREDIT_RESERVE` credits; to limit each day as well, add `API_DAILY_CALL_LIMIT` in Render's Environment page. The nightly refresh is off, and would not run while the site is asleep.

## Demo data

Load demo accounts, products, 30 days of price history, Watchlists, alerts and searches into the database set in `.env`:

```powershell
python -m backend.seed            # add demo data; running it again adds nothing new
python -m backend.seed --reset    # remove the demo data, then add it again
python -m backend.seed --remove   # remove the demo data only
```

| Role  | Email                          | Password           | What it shows |
|-------|--------------------------------|--------------------|---------------|
| Admin | `admin@demo.nexbuy.example`    | `NexbuyAdmin@2026` | Admin dashboard and account management (via Profile) |
| User  | `asha@demo.nexbuy.example`     | `NexbuyDemo@2026`  | 4 Watchlist items, 3 price alerts (1 reached), search history, product picks for milk, atta and earbuds |
| User  | `vikram@demo.nexbuy.example`   | `NexbuyDemo@2026`  | Laptop, smartwatch, coffee and rice activity, with product picks |
| User  | `neha@demo.nexbuy.example`     | `NexbuyDemo@2026`  | New account with no activity (empty states) |

These passwords are for local demos only. Set `SEED_ADMIN_PASSWORD` and `SEED_USER_PASSWORD` to use your own; the script refuses the defaults when `ENVIRONMENT=production`.

Demo prices are sample values and every demo product is labelled **Sample data** on the website. Demo products (external ids starting `seed-`) and demo accounts (`@demo.nexbuy.example`) are skipped by the nightly price refresh, including live products a demo account saves, so they never use API quota. One demo listing (OnePlus Nord Buds 3 on Flipkart) is out of stock, to show that out-of-stock prices are never used as the best price or for alerts.

## Tests

```powershell
pip install pytest
python -m pytest tests
```

`tests/conftest.py` runs every test on a temporary SQLite database and points the store API at a closed local port, so tests never touch your MySQL database or use API quota. The tests replace the QuickCommerce API with a fake.

## Behavior and limits

- **Price check** (`backend/services/price_check.py`): each store discount is measured again from the lowest MRP NEXBUY has recorded for that product (earlier readings, or the same pack on another store), and recorded prices give “buy now or wait” advice. It uses saved prices only, so it costs no store API credits; with only one day of prices and no matching store, a discount is shown as “not checked yet”. “MRP checked” means no clearly lower MRP was found, not that the MRP is a normal selling price.
- **Share card**: the Share button on a product’s Price history page draws its price check as a picture in the browser, to send on WhatsApp or download. It uses recorded prices only, so it costs no store API credits. A link is added to the text only when the site is not running on localhost.
- **Assistant** (`backend/services/assistant.py`): answers shopping questions from recorded prices, never the store API. It corrects spelling (RapidFuzz), reads price ranges, stores, sizes and brands, works out what is wanted (cheapest, best rated, best value, deals, compare stores, is the discount real, buy or wait, price drops, lowest recorded price, my Watchlist) and shows up to five product cards. The kind of product must fit, so a laptop stand is never shown as a laptop. It uses rules and word matching, not a trained language model
- **City** (`backend/services/cities.py`): shoppers type their city at sign-up and can change it on the Account page (Shopping). Store searches use that city’s location, and Blinkit and Zepto prices are saved per city and only shown, compared or used for alerts there. Amazon and Flipkart prices are shared by all cities. Guests and accounts without a city use Bengaluru. A search asks the stores in one city only, but the same search from another city is a separate paid call. City names and locations come from [GeoNames](https://www.geonames.org) (CC BY 4.0).
- **Value score** (`backend/services/value_score.py`): 50% customer rating (a Bayesian average, so a few top ratings do not beat many good ones), 30% price against the same kind of product in the results, 20% checked discount. Ratings are customer opinion, not a quality test; products with fewer than 10 ratings get no score. Recommendations rank by relevance first, then the score moves a pick up or down by at most 30%.
- There is no daily limit on live store searches (`API_DAILY_CALL_LIMIT=0`; set a number to add one). They still stop when only `API_CREDIT_RESERVE` credits are left, need a signed-in shopper, and the same search can be repeated only every `LIVE_REFRESH_COOLDOWN_HOURS` hours.
- Live product search depends on the configured QuickCommerce API key.
- Missing API credentials produce an explicit configuration error rather than fake products.
- Product recommendations use a local TF-IDF content-similarity ranker, seeded by age/gender profile suggestions and tuned from up to 180 days of signed-in searches and product clicks. Anonymous searches are not used for personalization; recommendation scoring runs locally, while search queries are still sent to the configured commerce provider.
- Shared popular searches and clicked products are eligible as candidates only after signals from at least two other signed-in users; an account's own recent searches and clicked products are excluded from its recommendations.
- Historical charts should be populated only by timestamped observations from live retrieval.
- Price alerts can be set from live search offers or the Watchlist. Prices refresh daily at 00:00 UTC for up to 100 distinct tracked queries, prioritizing products in watchlists and active alerts before signed-in searches from the last 30 days. The app must be running and `QUICKCOMMERCE_API_KEY` must be configured. Alerts trigger once when a fresh price reaches the target and are then paused; triggered alerts appear on the Watchlist page.
- Sign-in is limited to 5 failed attempts per email and 20 per network address in 15 minutes, and sign-up to 10 accounts per address per hour (HTTP 429 with `Retry-After`). Counts are kept in memory, which suits a single server.
- Sessions last 60 minutes; pages in use renew the session automatically when less than 20 minutes are left.
- Every response carries a Content-Security-Policy and other security headers. Pages load only their own scripts, with no inline scripts or styles; the API docs at `/docs` are exempt from the CSP.
- Administrators can search accounts, make or remove administrators, and delete accounts from the admin page. They can't change their own account, and the last administrator can't be removed.
- Only Amazon, Flipkart, BlinkIt and Zepto offers are kept from search replies. The nightly job also deletes expired cached replies and saves each listing's price once per night.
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
