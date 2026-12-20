# NEXBUY API

Swagger is available at `/docs` when the application is running.

| Endpoint | Purpose |
|---|---|
| `GET /api/platforms` | Verified supported platform identifiers |
| `GET /api/products/search` | Live multi-platform search |
| `POST /api/auth/register` | Create account |
| `POST /api/auth/login` | Obtain JWT |
| `GET /api/auth/me` | Current profile |
| `GET /api/wishlist` | User wishlist |
| `POST /api/wishlist?product_id={id}` | Add a product to the signed-in user's Watchlist |
| `DELETE /api/wishlist/{wishlist_id}` | Remove a Watchlist item |
| `GET /api/alerts` | List the signed-in user's active and triggered price alerts |
| `POST /api/alerts` | Create or update a one-shot target-price alert |
| `DELETE /api/alerts/{alert_id}` | Remove a price alert |
| `POST /api/compare/basket` | Compare basket product IDs |
| `POST /api/ai/chat` | Data-grounded assistant response |
| `GET /api/analytics/overview` | Activity overview |

Price alert creation expects JSON such as `{"product_id": 12, "target_price": 499.00}`. Fresh live observations can trigger an alert immediately; otherwise, the daily tracker refreshes up to 100 distinct queries, prioritizing watchlist and active-alert products and then signed-in searches from the previous 30 days. A reached target triggers once and pauses the alert.

QuickCommerce credentials must be supplied through `QUICKCOMMERCE_API_KEY`. The public API is never called for synthetic/demo data.
