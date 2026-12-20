# NEXBUY System Architecture

- FastAPI REST API
- SQLAlchemy persistence with SQLite for local development and MySQL 8 as production target
- QuickCommerce official API as primary live source
- RapidFuzz plus quantity and name matching for platform offer grouping
- MySQL timestamped cache entries and normalized price observations
- JWT authentication with PBKDF2-HMAC-SHA256 password hashing
- Chart.js for browser-side history visualization
- Vanilla JavaScript frontend with shared CSS
