# NEXBUY internship review: speaker script

Read this alongside the slides. About 1.5 to 2 minutes per slide.

## Slide 1: Problem statement

PROBLEM: When you shop online in India, the same product sells at different prices on Amazon, Flipkart, Blinkit and Zepto. Each store also names it differently, so it is hard to be sure you are looking at the same item. Shoppers jump between four apps and still can’t tell which one is cheapest.

END USER: Indian online shoppers who buy both gadgets and daily groceries: students, families and working professionals who like to compare before they buy.

PURPOSE: NEXBUY gives one search that finds the same product on all four stores, shows the lowest price, keeps a history of that price and tells the shopper when it drops.

USP: Three things together. First, e-commerce stores that deliver in days and quick-commerce stores that deliver in minutes, side by side in one view. Second, exact product matching: an iPhone 17 is never mixed up with an iPhone 17e, and a 1 kg pack is never compared with a 5 kg pack. Third, only real prices, each one showing the date it was recorded. No sample or made-up data.

## Slide 2: How it works (Execution 1 of 3)

This is the architecture: five parts.

WEBSITE: 14 pages built with plain HTML, CSS and JavaScript, no framework. Search and compare, Deals, Watchlist with price alerts, Basket, the shopping Assistant, personal Insights and the admin dashboard.

FASTAPI BACKEND: written in Python, with SQLAlchemy to talk to the database. The website talks to it in JSON. It holds all the logic: product matching, recommendations, deals, price tracking, alerts and the basket. It also handles security: passwords stored with PBKDF2 hashing, sign-in with JWT tokens, a Content Security Policy and a limit on login attempts.

STORE API: a paid API that returns listings from Amazon, Flipkart, Blinkit and Zepto. We call it only when there is no recently saved price, and every call goes through a cache and a credit guard so we never run out of credits.

MYSQL: stores products, the full price history, users, their preferences, watchlists, alerts and search history.

SCHEDULER: APScheduler runs every night at midnight and checks every price alert against the latest recorded price.

## Slide 3: Technical flow (Execution 2 of 3)

LEFT: what happens in one search.
1. SEARCH: the shopper types a product and ticks the stores they want: Amazon, Flipkart, Blinkit or Zepto.
2. SAVED PRICES: NEXBUY first looks for prices saved in the last 7 days. That answer is instant and costs nothing.
3. STORE API: only when nothing is saved, it makes one API call that covers all four stores. A cache and a credit guard protect our limited credits.
4. MATCH: results are cleaned, so accessories like phone covers move to a Related section. Then listings of the same product from different stores are grouped together, cheapest first.
5. SAVE: every price is stored as history, and the search is used for recommendations.

RIGHT: the four algorithms.
PRODUCT MATCHING uses RapidFuzz fuzzy matching. Score = 70% name similarity + 15% brand + 15% pack size. A score of 80 or more means the same product. Rules block wrong matches on brand, size, storage, model (iPhone 17 vs 17e) and colour.
RECOMMENDATIONS use TF-IDF and cosine similarity from scikit-learn. Score = 70% the shopper’s own searches and clicks + 20% profile + 10% popularity. Recent activity counts more. Up to 8 picks, one per model, each with a reason.
DEALS are rule-based: the selling price must be below the store’s MRP, in stock, and recorded in the last 30 days. Ranked by discount, one deal per model.
PRICE ALERTS: each price also gets a deal score from 0 to 100, based on the 30-day price position, the discount, and how close it is to the 30-day low. The scheduler checks alerts every night.

Tech stack in one line: HTML, CSS, JavaScript; Python, FastAPI, SQLAlchemy; MySQL; RapidFuzz; scikit-learn; APScheduler; tested with pytest, more than 290 automated tests.

## Slide 4: Business process (Execution 3 of 3)

This is the business side: the shopper’s journey, and what NEXBUY does at each step.
1. DISCOVER: the shopper browses the Deals page, which shows only real discounts below the store’s MRP, and personal picks based on their past searches.
2. COMPARE: one search, with the stores they choose. The same product is shown side by side, cheapest first.
3. TRACK: they save a product to the Watchlist and set a target price. NEXBUY shows the price history and a deal score, and checks the alert every night.
4. DECIDE: the basket works out the cheapest mix of stores compared with buying everything from one store, and shows price per kg for groceries.
5. BUY: clicking Buy now opens the product on the store’s own website. NEXBUY does not sell anything itself.

WHO BENEFITS: shoppers save money and time, with one search instead of four apps and prices they can trust because each one is dated. Stores receive shoppers who are ready to buy, through direct product links. The admin runs everything from one dashboard: user accounts, top searches and API credits.

## Slide 5: Limitations

Each row pairs a limit we have today with what we would build next, and why it isn't possible yet.

1. PAID STORE API: we get only 5 live calls a day, so most prices come from saved searches, not live data. FUTURE: real-time prices for every product. Not today, because that needs a bigger API plan or partnerships with the stores.

2. NAME-BASED MATCHING: stores don’t share a common product ID, so matching relies on names and rules, and new naming patterns need new rules. FUTURE: exact matching by barcode (EAN). Not today, because the stores don’t share these IDs with us.

3. SIMPLE, EXPLAINABLE AI: recommendations are content-based and the assistant is rule-based. They are easy to explain, but their accuracy has not been measured yet; that is the next thing to measure. FUTURE: a “buy now or wait” price prediction. Not today, because it needs months of price history and we started recording recently.

4. LOCATION AND ALERTS: Blinkit and Zepto prices change with the pincode, so a price can differ for another shopper. Alerts show only inside the app. FUTURE: alerts by email or WhatsApp. Not today, because that needs a paid messaging service.

Close: thank you, and I’m happy to take questions.
