# NEXBUY — Test Report

**Scope:** full quality-assurance pass covering every page and feature, the API, the MySQL database, recommendations, price alerts, security and responsiveness.
**Build:** working tree on `main`, not yet committed. Report updated 21 December 2026.
**Result:** **all tests pass on the final build:**

- 182 automated API and unit tests;
- 54 browser checks in Chrome, and the same checks in Firefox (53) and WebKit, Safari's engine (53), on MySQL with demo data and real store data;
- an axe-core accessibility audit of every page, signed out and signed in: 0 violations.

Every problem found along the way was fixed and re-tested. Section 3 lists them. Of the 17 open issues in the previous version of this report, 12 are fixed (section 3.1). The other 5 can't be fixed in code; section 4 explains why.

Every row in the results tables records a test that was actually run. Tables 6.1–6.4 were generated from the test tools' own output files (pytest JUnit XML and the browser test's results files). Nothing in them was typed by hand.

## 1. Summary

| Item | Result |
|---|---|
| Frontend pages tested | 11 |
| API endpoints tested | 25 |
| Automated API and unit tests (pytest) | 182 run (129 test functions), 182 passed, 0 failed |
| Browser checks (Playwright) on MySQL | Chrome 54 of 54, Firefox 53 of 53, WebKit 53 of 53 passed |
| Accessibility audit (axe-core 4.14, WCAG 2.2 AA rules) | 19 page states, 0 violations |
| Calls to the real store API | **1** in total, made in the first round (rule: at most one); 0 since |
| Screen widths checked | 390px, 768px and 1440px, on 13 pages each, in all 3 browsers |
| Server errors (5xx) in the final runs | 2 per run, both expected (see section 2) |
| JavaScript page errors in the final runs | 0 |
| Open issues fixed in this round | 12 of 17, plus 3 new problems found while fixing them (section 3.1) |
| Known issues still open | 5 that can't be fixed in code, and 4 notes (section 4) |

## 2. How the testing was done

**The one real API call.** A small local gatekeeper sat between NEXBUY and the QuickCommerce API. It let exactly one request through and refused and logged every later one.

The single real call was a search for **"atta"** across all 4 stores, made by the demo user Asha while signed in. The API answered with:

- 30 Flipkart offers;
- 30 Amazon offers, 18 of them without a price;
- 18 BlinkIt offers;
- 0 Zepto offers.

Gatekeeper log for that run:

- forwarded to the real API: 1;
- refused: 2.

The 2 refused requests were deliberate tests of a store outage: a search after changing the store filter, and a search-idea card.

**Reruns without new calls.** After fixing bugs, the browser test was rerun from a freshly rebuilt database each time. The gatekeeper replayed the saved reply of the one real call, byte for byte, and its "real API" address pointed at a closed local port, so it could not have reached the internet even by mistake. Every rerun: real calls 0, replayed 1, refused 2. The app processed that reply exactly as it would a live one.

**Nightly job, end to end.** The nightly price refresh was run the way the scheduler runs it, on a temporary database:

- a signed-in user searched "atta", watched one live product and set an alert ₹1 above another's price;
- a demo account watched a third product;
- the day's cache was then expired.

An offline stand-in answered every search with the saved "atta" reply. The job:

- searched 3 queries; the demo account's product was not among them;
- deleted 1 expired cache row;
- set off the alert at ₹474 against its ₹475 target;
- made 0 calls to the internet.

This run found one new bug, fixed in section 3.1: when two of the night's searches returned the same listing, its price was saved twice.

**Three browsers and an accessibility audit.** The same browser test ran in Chrome, Firefox and WebKit, each on a freshly rebuilt database. In Chrome it also ran axe-core on all 11 pages signed out and 8 page states signed in as the admin. Two differences between browsers come from the test tool, not the site:

- Firefox has no mobile emulation in Playwright, so its 390px run uses a narrow desktop window.
- WebKit logs a style refusal each time Playwright takes a screenshot: Playwright adds its own style tag, which the site's security policy correctly blocks. These 15 messages were set aside; a separate check browsing 4 pages without screenshots logged none.

**Database.** The browser test ran against a separate MySQL database, `nexbuy_qa`, on the same server as the real one and with the same character set:

- it was built fresh and loaded with the demo data before each run;
- it was deleted at the end;
- the real `nexbuy` database was only changed by adding the new demo products (see section 5).

**What the browser test compares.** Most checks compare the page with a source of truth, not just "something appears":

- prices on screen against the API reply the page received;
- admin and Insights numbers against `COUNT(*)` queries in MySQL;
- chart statistics against `MIN`/`MAX`/`COUNT` in MySQL;
- basket totals re-added by hand.

**Automated tests.** pytest runs against a fresh in-memory SQLite database each time. A shared setup file (`tests/conftest.py`) points every test at a temporary database and at a closed local port instead of the store API, whatever `.env` says. The store API is replaced by saved replies.

**Expected errors in the final runs.** The browser console showed only messages from tests that check refusals:

- 401: signed out or a forged session;
- 403: a user opening the admin page;
- 409: a duplicate email;
- 502: the 2 refused store searches.

The 2 server 5xx errors are those 502 replies, which is the correct response when the stores can't be reached. Firefox and WebKit also logged store images and web fonts that didn't finish loading when the test moved on quickly, or that the store's image server refused; none come from NEXBUY's code.

## 3. Bugs found and fixed

### 3.1 This round: fixing the open issues

The numbers in the first column refer to the open-issues list in the previous version of this report.

| Open issue | What was wrong | Fix | Tested by |
|---|---|---|---|
| 1 | No limit on sign-in attempts; passwords could be guessed by brute force. | After 5 failed sign-ins for one email, or 20 from one network address, in 15 minutes, NEXBUY answers "Too many attempts. Please wait N minutes" (HTTP 429 with Retry-After). The right password is refused too during the wait. A successful sign-in resets the count. New accounts are limited to 10 per address per hour. | 6.3 |
| 2 | Sign-in token readable by any injected script; everyone signed out after 60 minutes. | A strict Content-Security-Policy, plus nosniff, frame, referrer and permissions headers, on every page and API reply. The page allows only its own scripts and no inline script, so injected script can't run to read the token. Active users now stay signed in: the page swaps the token for a fresh one when under 20 minutes are left. An expired token still needs a new sign-in. | 6.1, 6.3, 6.4 |
| 6 | "Natureland Organics Whole Wheat Flour" moved to "related" for "atta". | Common other names count as the search: whole wheat flour / aata / chakki for atta, dahi for curd, earphones / TWS for earbuds, and a few more. In the live reply, Natureland is back in the main results. | 6.3 |
| 7 | The nightly job had never run end to end. | Run end to end on the live atta data (section 2). | Section 2 |
| 8 | Product picks could all be one brand. | At most 2 picks per brand while other brands are available, as well as 2 per search. | 6.3 |
| 10 | Admin dashboard was view-only. | New **Accounts** section on the admin page: search by name or email, make or remove administrators, and delete accounts, each after a confirmation. Admins can't change or delete their own account, and the last admin can't be removed. Deleting an account removes its Watchlist, alerts and clicks; its searches stay, without a name, so search counts don't change. | 6.1, 6.3 |
| 11 | The SQLAlchemy models lacked the Watchlist unique rule and the delete rules that MySQL has. | Models now match MySQL. Saving the same product twice, for example with a double click, returns the existing row instead of an error. | 6.3 |
| 12 | `database/seed.sql` listed 7 stores NEXBUY never searches (Swiggy, BigBasket, DMart, …). | It now lists Amazon, Flipkart, BlinkIt and Zepto and removes the others. The `platforms` table in your MySQL database was corrected the same way. The app doesn't read that table; it was a cleanup. `schema.sql` was checked against the models. | Read-only check on MySQL |
| 14 | `tests/test_api.py` wrote to whichever database was configured. | `tests/conftest.py` forces a temporary database for every test file. Two leftover test accounts from earlier runs are in your MySQL database (section 4). | 6.3 |
| 15 | Tested in Chrome only. | Firefox and WebKit runs, plus an axe-core audit (6.4). A screen-reader check still needs a person (section 4). | 6.1, 6.4 |
| 16 | Old cached replies held Swiggy and BigBasket offers; expired cache rows were never deleted. | Offers from stores that weren't asked for are dropped from every reply. The nightly job deletes expired cache rows. | 6.3, section 2 |
| 17 | BlinkIt's "Superior MP Chakki Atta - **l** kg" (a letter l for the digit 1). | A lone l or I before a unit becomes 1, but only when the store's size field says 1 of that unit. | 6.3 |

Found while fixing the above:

| # | Bug | Found by | Fix |
|---|---|---|---|
| A | The nightly job **saved the same listing's price several times** when two searches returned it (3 rows in one night for a watched atta). | Nightly end-to-end run | One price per listing per night. |
| B | **Light grey text failed colour contrast** (3.5–3.7 to 1; 4.5 is needed): page footer, store note and step numbers on the home page. | axe-core audit | Darkened to 4.7–5.2 to 1 on every background it's used on. |
| C | With one search, the per-search limit filled first and the spare pick slots all went to one brand again. | New unit test | Spare slots are filled with other brands first. |

### 3.2 Previous round: recommendations, alerts and the full-site test with live data

| # | Bug | Found by | Fix |
|---|---|---|---|
| 1 | **Open redirect after sign-in.** A link like `/login.html?next=/\evil.example` sent the user to `http://evil.example` once they signed in. | Browser test (security) | The return address is resolved the same way the browser would resolve it; only pages on this site are allowed. |
| 2 | **Fake price records.** Every reload of a search saved the cached reply again as a new price with a new time; one live product had 3 "observations" from 1 real call. | Browser test (MySQL check) | Cached replies are marked, and only fresh replies record prices and check alerts. |
| 3 | An **out-of-stock price set off price alerts**, then switched the alert off. | Unit test | Out-of-stock prices are recorded but never set off an alert. |
| 4 | Basket totals and the assistant used **out-of-stock prices** as the cheapest. | Code review during testing | Only buyable prices count. |
| 5 | A target price of **Infinity was saved**, after which that user's alert list failed with a 500 error every time. | Unit test | Target must be a real number from ₹0.01 to ₹1 crore, checked on the server and the page. |
| 6 | Any **Infinity/NaN input gave a 500** error (for example, search coordinates), and error replies **repeated rejected passwords** back. | Unit test | Error replies give only the field and the reason. |
| 7 | **Different brands grouped as one product** with a fake saving, for example Anveshan vs Sugar.fit atta ("Save up to ₹34"). This happened because Amazon sends no brand field. | Live data | A listing without a brand field must name the other listing's brand. |
| 8 | Live Watchlist items of **demo accounts would be refreshed nightly**, spending API quota. | Browser test | Demo accounts are excluded from the nightly refresh. |
| 9 | Stock status shown as the raw code **"In_stock"**. | Browser test | Shown as "In stock" or "Out of stock" (in red). |
| 10 | Price history didn't show **which days were out of stock**. | Browser test | A Stock column was added. |
| 11 | **Offers without a price silently dropped** (18 of 78), while the status line still counted them. | Live data | They are shown, after priced offers, as "Price unavailable" with a link to the store; the status line says how many there are. |
| 12 | **Brand missing** on product cards when the store leaves it out of the name (BlinkIt). | Live data | The brand is shown above the name, and the assistant adds it too. |
| 13 | Store size **"2 g" for "Aashirvaad Atta 2 KG"**. | Live data | When the size field is off by exactly 1000, the size in the title is used. |
| 14 | **Unrelated products** (maida, suji, sattu) among the main results for "atta". | Live data | When most results name the search, the others move to "related". |
| 15 | Assistant's **"cheapest" compared pack prices**, so a 1 kg pack always beat a 5 kg one. | Live data | It compares price per kg or per litre when sizes are known, and shows it. |
| 16 | **All 4 product picks came from one search**, because 60 live atta listings crowded out milk and earbuds. | Screenshot review | At most 2 picks per search; spare slots are filled by score. |
| 17 | A separator **dot was left dangling** when product details wrapped on phones. | Screenshot review | The dot moves with the next item. |
| 18 | Recommendation reason said "Suggested for **a** adult profile". | Read-only check on MySQL | "an adult". |
| 19 | Recommendations only reordered a fixed list of generic ideas, never actual products. | Read-only check on MySQL | New **product picks** (section 5). |

### 3.3 Earlier rounds

| # | Bug | Fix |
|---|---|---|
| 1 | Opening a product's details crashed the server (missing import) | Import added; the endpoint is now tested |
| 2 | Changing store filters quickly could show an older search's results | Older requests are cancelled |
| 3 | The assistant gave canned replies, and a malformed request caused a 500 | It answers from recorded prices and validates input |
| 4 | Basket, Price history and Admin pages were placeholders | All three pages built |
| 5 | Users couldn't edit their profile | Profile editing added |
| 6 | Insights showed 7 stores instead of 4 | The count now comes from the store list |
| 7 | An expired sign-in left pages broken | Users go to sign-in, then return to the page they were on |
| 8 | The same email in different letter case could register twice | Emails are compared without regard to case |
| 9 | CORS allowed any origin together with credentials | Credentials disabled |
| 10 | Search leaked error details and accepted bad input | Input validated; error messages are generic |
| 11 | The nightly refresh would spend quota on demo products | Demo products excluded |
| 12 | Price chart and mobile table display problems | Fixed |
| 13 | Different products grouped together, giving false savings | Stricter matching |
| 14 | Accessories cluttered broad searches | Moved to a collapsed "related" section |

## 4. Known issues still open

These can't be fixed in NEXBUY's code:

| # | Issue | Why it stays open |
|---|---|---|
| 1 | Only one real search ("atta") was made | The one-API-call rule. Other categories, and Zepto (no atta results), haven't been seen live. |
| 2 | Amazon returned no price for 18 of 30 offers | The API sent no price. NEXBUY shows them as "Price unavailable" with a store link. |
| 3 | Few products matched across stores in the live atta data (2 of 57) | The stores mostly listed different brands and sizes. NEXBUY won't group different products to make a saving look bigger. |
| 4 | The assistant is rule-based; the OpenAI key is not used | A design choice: answers come only from recorded prices, and an AI model would add paid external calls. |
| 5 | Demo data is in your MySQL database | You asked for it. Run `python -m backend.seed --remove` before deployment. |

Notes:

- **Leftover test accounts.** Your MySQL database has 2 accounts that the old `tests/test_api.py` made on 18 December (`nexbuy-test@example.com` and `recommendation-test@example.com`), with nothing saved. They were left in place; delete them from the new admin page if you want.
- **Sign-in limits are kept in memory.** That's right for one server. Counts reset when the server restarts; with several servers they would need a shared store such as Redis.
- **Safari skips links when you press Tab** unless "Press Tab to highlight each item" is turned on, so the skip link isn't the first Tab stop there. This is Safari's own setting; the link is present and works in Chrome and Firefox.
- **No screen-reader test by a person.** axe-core checks names, roles, labels and contrast automatically, but listening to the pages with NVDA or VoiceOver needs a person.

## 5. New feature: product picks, and the demo data

**Product picks.** Signed-in users now see "Picked for you from prices we track" on the home and search pages. Picks are real products NEXBUY has recorded prices for in the last 14 days, chosen by similarity to the user's own searches and store-link clicks. Each pick:

- shows the cheapest **in-stock** price, the store, and how many stores carry it;
- shows the reason, for example *Because you searched "milk"*;
- has **Price history** and **Add to basket** buttons;
- is never a product the user already has on their Watchlist or alerts, on any store.

There are at most 4 picks, at most 2 from any one search and at most 2 of any one brand while other brands are available. Users with no activity get only the profile-based ideas.

**Demo data** (`python -m backend.seed`; safe to run again):

| Data | Rows |
|---|---|
| Users | 4 (1 admin, 3 users) |
| Products | 20 items, 48 store listings |
| Price history | 1,457 observations over 31 days, including sales |
| Watchlist / alerts | 6 / 4 (one alert already reached) |
| Searches / store-link clicks | 9 / 4 |

5 products were added so demo users get meaningful picks: Fortune atta, OnePlus Nord Buds 3, Daawat basmati, Bru coffee and Amazfit Bip 6. One listing, OnePlus on Flipkart, is **out of stock** for its last 2 days, to test that out-of-stock prices are never shown as the best price or set off alerts.

The seed script was checked on MySQL: the second run added 0 rows. In your real database it added only the 10 new demo listings and their 310 prices.

Demo accounts and their passwords are listed in the README. In production, the passwords must be set through environment variables: the seed script refuses the built-in defaults when `ENVIRONMENT=production`.

### Demo users' results in the final browser run

| User | What they see |
|---|---|
| Asha (27, many activities) | Picks: 2 for "atta", Nandini milk ₹27, OnePlus Nord Buds 3 ₹2,299 on Amazon (Flipkart's ₹2,199 is out of stock). Her Amul milk and boAt earbuds are not picked, because she already watches them. |
| Vikram (45) | Picks: Amazfit Bip 6, Bru and Nescafe coffee, Daawat basmati. His watched Noise smartwatch is not picked. |
| Neha (19, new) | Profile ideas only; empty Watchlist, alerts and basket, each with guidance. |
| Priya (admin) | Dashboard numbers equal the MySQL counts. |

## 6. Test results

### 6.1 Browser checks: final run in Chrome on MySQL with demo data and the replayed "atta" reply (54 of 54 passed)

Notes on reading this table:

- Row 1: in this run the store reply was the saved reply of the one real call, replayed offline (no new API call).
- Row 5: blank stock labels are offers inside the closed "related items" section, whose text reads as empty until it is opened.

| # | Area | Test Case | Expected Result | Actual Result | Status |
|---|---|---|---|---|---|
| 1 | Live search | One real search for 'atta' across 4 stores | The only real API call; results grouped by product | API answered 200; 78 offers ({'BlinkIt': 18, 'Flipkart': 30, 'Amazon': 30}) → 58 products, 16 related | Pass |
| 2 | Live search | Page shows exactly what the API returned | Same products, prices, order and lowest price | 58 product cards checked offer by offer | Pass |
| 3 | Live search | Grouping never mixes stores or pack sizes | One offer per store per product; one pack size per product | 2 of 58 products matched across 2+ stores; no mixed stores or sizes | Pass |
| 4 | Live search | Results are relevant to 'atta' | Main results are atta/flour; others under related | 58 of 58 main results mention atta/flour/wheat | Pass |
| 5 | Live search | Stock status is shown in plain words | e.g. 'In stock', never raw codes like in_stock | {'In stock': 62, '': 16} | Pass |
| 6 | Live search | Out-of-stock offers never shown as the lowest price | Lowest price and 'Lowest listed' use in-stock offers | stock values in reply: {'in_stock': 62} | Pass |
| 7 | Live search | Live prices are stored for history and alerts | Every priced offer saved; search logged for Asha | 60 live products have a price row; search_history ('atta', 78) | Pass |
| 8 | Live search | Store links are safe and open in a new tab | https, target=_blank, rel=noopener | 78 store links checked | Pass |
| 9 | Live search | Clicking a store link is remembered for recommendations | A product_interactions row for Asha | recorded 'Superior MP Chakki Atta - 1 kg (Godihittu)' for query 'atta' | Pass |
| 10 | Live search | Repeat search is served from cache | Reloading the same search makes no API call | store API still reached only once | Pass |
| 11 | Live search | Unavailable store API shows a clear error | Changing stores (new search) → friendly error, no internals | message: 'The stores could not be reached. Please try again in a moment.'; all-store results came back from the browser cache | Pass |
| 12 | Watchlist | Save a live product from search | Appears on Watchlist without a sample tag | product 109 saved; Watchlist now 5 items | Pass |
| 13 | Alerts | Alert above the live price is reached at once | 'already reached' message; alert stored as reached | live price ₹65, target ₹75 → reached at ₹65 | Pass |
| 14 | Alerts | Alert below the live price keeps monitoring | Status 'Monitoring' after re-arming with a lower target | target ₹52 saved as Monitoring; alert tags: Counter({'Monitoring': 3, 'Target reached': 1}) | Pass |
| 15 | Alerts | Alert input refuses bad targets | 0, negative and over ₹1 crore are refused with a message | refused: 0, -5, 20000000 | Pass |
| 16 | Alerts | Seeded alerts show correct states | Atta and iPhone monitoring; boAt reached at ₹1199 | 4 alerts in DB match the page | Pass |
| 17 | Recommendations | Home shows product picks related to Asha's activity | Picks with price, store, reason; no Watchlist items | Superior MP Chakki Atta 0% M ₹318 (hed “atta); AASHIRVAAD ATTA 2 KG ₹360 (hed “atta); Nandini Toned Milk ₹27 (hed “milk); OnePlus Nord Buds 3 Truly Wi ₹2299 (hed “wireless earbuds) | Pass |
| 18 | Recommendations | Pick buttons work | Price history opens the chart; Add to basket adds it once | basket line added with all store ids; chart opened | Pass |
| 19 | Recommendations | Search-idea cards lead to a search | 'View prices' opens search for that idea | opened search for 'fitness products' (store API blocked: 2 refused so far) | Pass |
| 20 | Basket | Basket totals are calculated correctly | Per-store totals and cheapest mix match the prices | 3 lines; mix ₹632; best single store BlinkIt ₹651 | Pass |
| 21 | Basket | Remove and clear | Lines removed; empty state survives reload | As expected | Pass |
| 22 | Price history | Viewing a search again adds no fake prices | Each live product has exactly 1 price row after many reloads | 60 live products, 1 price row each | Pass |
| 23 | Price history | List count matches the database | 'Tracked products (N)' = products with prices | 107 tracked products (database: 107) | Pass |
| 24 | Price history | Chart statistics match the database | Latest, lowest, highest and count for a sample product | latest ₹279, lowest ₹254, highest ₹288, 31 prices | Pass |
| 25 | Price history | Live product history | One live price, no sample tag | 1 row(s), labelled as live data | Pass |
| 26 | Price history | Out-of-stock days are visible in the table | OnePlus Flipkart shows its out-of-stock days | Stock column shows 'Out of stock' for the last 2 days | Pass |
| 27 | Assistant | Answers with recorded prices that match the database | Cheapest atta reply equals DB cheapest | Best value per kg for "atta": • Whole Farm Chakki Atta (100% Atta, 0% Maida) (Godihittu) (10 kg): ₹419 on BlinkIt (₹42/k | Pass |
| 28 | Assistant | Unknown product and empty input | 'haven't recorded' reply; empty message not sent | As expected | Pass |
| 29 | User role | Profile edit persists | Age change saved to the database | As expected | Pass |
| 30 | User role | Regular user cannot use admin features | Admin page shows 403 message; API returns 403 | As expected | Pass |
| 31 | Recommendations | Vikram gets picks from his searches | Smart watch, coffee, basmati picks; his Noise watch excluded | Amazfit Bip 6 Smartwatch (Blac \| Bru Instant Coffee \| Nescafe Classic Instant Coffee \| Daawat Rozana Super Basmati Ri | Pass |
| 32 | Alerts | Vikram's alert and Watchlist | 2 saved products; Noise alert monitoring at ₹3,499 | As expected | Pass |
| 33 | Empty states | New user with no activity | Profile ideas only; empty Watchlist and alerts with guidance | profile ideas, no product picks | Pass |
| 34 | Admin role | Dashboard numbers match the database | Every stat equals a COUNT in MySQL; atta in top searches | users=4, products=126, price_observations=1517, searches=12, watchlist_items=7, active_alerts=4, triggered_alerts=1 | Pass |
| 35 | Admin role | Admin can find, promote, demote and delete accounts | Search filters rows; role and delete change MySQL; own row has no buttons | 4 accounts listed; Vikram promoted and demoted; throwaway account and its Watchlist deleted | Pass |
| 36 | Insights | Public statistics match the database | Products, stores, prices and searches | [126.0, 4.0, 1517.0, 12.0] | Pass |
| 37 | Navigation | Every page loads with one h1 | 11 pages, status 200, exactly one h1 each | 11 pages | Pass |
| 38 | Navigation | No dead links anywhere | Every internal link on every page returns 200 | 24 internal links OK; no '#' placeholders | Pass |
| 39 | Accessibility | Buttons, inputs and images are labelled | No unnamed buttons, unlabelled inputs or images without alt | 13 page states checked | Pass |
| 40 | Accessibility | Keyboard users can see where they are | Tab shows a visible focus ring; skip link present | first Tab stop: A 'Skip to content' (solid 2px) | Pass |
| 41 | Guest | Signed-out actions ask to sign in | Save, alert and profile pages prompt sign-in | As expected | Pass |
| 42 | Guest | Search page asks guests to sign in for picks | Sign-in prompt in the recommendation area | As expected | Pass |
| 43 | Authentication | Login and register validation | Wrong password, duplicate email, short password all explained | upper-case duplicate email refused | Pass |
| 44 | Authentication | Register, use and sign out a new account | Account in DB as role 'user'; sign-out clears session | As expected | Pass |
| 45 | Authentication | Expired session returns you to the page | Forged token → sign-in → back to Watchlist | As expected | Pass |
| 46 | Security | Open redirect is blocked after login | next=//evil.example and next=/\evil.example are ignored | //evil.example/x → /; /%5Cevil.example/x → /; /%09/evil.example/x → / | Pass |
| 47 | Security | Script in user input is not executed | Name and search text are shown as text | As expected | Pass |
| 48 | Responsive | Layout at mobile width (390px) | No sideways scrolling; nothing cut off | 13 pages | Pass |
| 49 | Responsive | Layout at tablet width (768px) | No sideways scrolling; nothing cut off | 13 pages | Pass |
| 50 | Responsive | Layout at desktop width (1440px) | No sideways scrolling; nothing cut off | 13 pages | Pass |
| 51 | Security | Every page sends the security headers | CSP, nosniff, frame and referrer rules on all 11 pages | 4 headers on 11 pages | Pass |
| 52 | Security | The page never breaks its own security policy | No 'Refused to …' or CSP messages in any console during the whole run | 0 policy messages in 10 console errors | Pass |
| 53 | Accessibility | axe-core WCAG 2.2 AA audit, signed out and signed in | No violations on any page | 19 page states audited, 0 violations | Pass |
| 54 | Nightly refresh | Demo accounts never cause API calls | No queries from demo users' Watchlists, alerts or searches | 0 queries would run | Pass |

### 6.2 Browser checks: first run, before fixes (made the one real API call)

That run passed 46 of 49 checks. These are its 3 failures and 4 observations; all were fixed (section 3.1) and pass in table 6.1.

| # | Area | Test Case | Actual Result (run 1, before fixes) | Status |
|---|---|---|---|---|
| 1 | Live search | Stock status is shown in plain words | AssertionError: {'In_stock': 60} | Fail |
| 2 | Security | Open redirect is blocked after login | AssertionError: /%5Cevil.example/x → http://evil.example/x | Fail |
| 3 | Nightly refresh | Demo accounts never cause API calls | AssertionError: ['Superior MP Chakki Atta - l kg (Godihittu)'] | Fail |
| – | Search | Observation: Main results that are not atta | Kasturi MIX CHHATUA 1 KG (2 * 500g); Spicentra London Sattu Powder Roasted \| Chana Sattu High Pro; Kasturi MIX CHHATUA 1kg pack; Kasturi SUGARFREE CHHATUA 1 KG  | Found |
| – | Search | Observation: Raw stock codes shown to users | {'In_stock': 60} | Found |
| – | Price history | Observation: Stock status not shown | History table has no stock column, so out-of-stock prices look buyable | Found |
| – | Nightly refresh | Observation: Demo users' live Watchlist items would be refreshed | 1 queries, e.g. 'Superior MP Chakki Atta - l kg (Godihittu)' | Found |

### 6.3 Automated API and unit tests (pytest: 182 runs in 129 test functions, 182 passed)

| # | File | Test Case | Expected Result | Actual Result | Status |
|---|---|---|---|---|---|
| 1 | test_alerts_and_recommendations | price exactly at target triggers | Price equal to the target sets off the alert | Passed | Pass |
| 2 | test_alerts_and_recommendations | price above target keeps monitoring | Price ₹0.01 above target keeps the alert on | Passed | Pass |
| 3 | test_alerts_and_recommendations | out of stock price does not trigger | Out-of-stock price never sets off an alert; a later in-stock price does | Passed | Pass |
| 4 | test_alerts_and_recommendations | store wording for out of stock is recognised | 'Out of Stock', 'sold out', 'unavailable' all count as out of stock | 4 of 4 variants passed | Pass |
| 5 | test_alerts_and_recommendations | unknown availability still triggers | Stores that don't report stock still set off alerts | Passed | Pass |
| 6 | test_alerts_and_recommendations | offer without price records nothing and does not trigger | An offer with no price records nothing | Passed | Pass |
| 7 | test_alerts_and_recommendations | every users alert on the product triggers once | Each user's alert on a product is checked on its own target | Passed | Pass |
| 8 | test_alerts_and_recommendations | alert on other listing is not triggered | A price for another product never sets off the alert | Passed | Pass |
| 9 | test_alerts_and_recommendations | create alert when current price already below target | Saving an alert under the current price reports it reached at once | Passed | Pass |
| 10 | test_alerts_and_recommendations | create alert ignores out of stock latest price | Saving an alert ignores an out-of-stock latest price | Passed | Pass |
| 11 | test_alerts_and_recommendations | rearming a triggered alert | Saving a new target turns a reached alert back on | Passed | Pass |
| 12 | test_alerts_and_recommendations | invalid alert input is 422 | Target 0, negative, text, over ₹1 crore or missing → 422 | 6 of 6 variants passed | Pass |
| 13 | test_alerts_and_recommendations | non finite target price is rejected | Infinity / NaN target → 422 (was saved and broke the alert list) | 3 of 3 variants passed | Pass |
| 14 | test_alerts_and_recommendations | non finite numbers elsewhere give 422 not 500 | Infinity / NaN in search coordinates → 422, not 500 | 2 of 2 variants passed | Pass |
| 15 | test_alerts_and_recommendations | validation errors do not echo submitted values | Error replies never repeat the submitted password | Passed | Pass |
| 16 | test_alerts_and_recommendations | alert for missing product is 404 | Alert on an unknown product → 404 | Passed | Pass |
| 17 | test_alerts_and_recommendations | alerts require sign in | Alert endpoints → 401 when signed out | Passed | Pass |
| 18 | test_alerts_and_recommendations | users cannot see or delete each others alerts | Users can't see or delete each other's alerts | Passed | Pass |
| 19 | test_alerts_and_recommendations | nightly job triggers alerts and survives a failing query | Nightly job sets off alerts and continues past a failed search | Passed | Pass |
| 20 | test_alerts_and_recommendations | nightly job skips without api key and ignores triggered alerts | No API key → job skips; reached alerts aren't refreshed | Passed | Pass |
| 21 | test_alerts_and_recommendations | nightly job is scheduled daily at midnight utc | Job is scheduled daily at 00:00 UTC | Passed | Pass |
| 22 | test_alerts_and_recommendations | cold start uses age band | New users get ideas for their age band (6 bands) | 6 of 6 variants passed | Pass |
| 23 | test_alerts_and_recommendations | gender catalog suggestion | Gender preference picks the right catalogue idea (5 options) | 5 of 5 variants passed | Pass |
| 24 | test_alerts_and_recommendations | searches and clicks rerank suggestions | Searches and clicks move related ideas to the top | Passed | Pass |
| 25 | test_alerts_and_recommendations | recent activity beats old activity | Recent activity counts more than old activity | Passed | Pass |
| 26 | test_alerts_and_recommendations | already searched queries are not suggested again | Things already searched aren't suggested again | Passed | Pass |
| 27 | test_alerts_and_recommendations | zero result and expired searches are ignored | Searches with no results or older than 180 days are ignored | Passed | Pass |
| 28 | test_alerts_and_recommendations | popular needs two other signed in users | 'Popular' needs 2+ other signed-in users; anonymous ignored | Passed | Pass |
| 29 | test_alerts_and_recommendations | my own searches never count as popular for me | Your own searches never count as 'popular' for you | Passed | Pass |
| 30 | test_alerts_and_recommendations | no duplicate suggestions and limit respected | No duplicate ideas; at most 6 | Passed | Pass |
| 31 | test_alerts_and_recommendations | recommendations api requires sign in and returns profile | Recommendations need sign-in and return the profile used | Passed | Pass |
| 32 | test_alerts_and_recommendations | click tracking api records and validates | Store-link clicks are recorded and validated | Passed | Pass |
| 33 | test_alerts_and_recommendations | no product suggestions without activity | No product picks without activity | Passed | Pass |
| 34 | test_alerts_and_recommendations | related product is suggested at cheapest in stock store | Pick shows cheapest in-stock store and the search that led to it | Passed | Pass |
| 35 | test_alerts_and_recommendations | watched products are not suggested on any store | Watchlist products aren't picked on any store | Passed | Pass |
| 36 | test_alerts_and_recommendations | products with alerts are not suggested | Products with alerts aren't picked | Passed | Pass |
| 37 | test_alerts_and_recommendations | stale prices and old activity are not suggested | Prices older than 14 days aren't picked | Passed | Pass |
| 38 | test_alerts_and_recommendations | at most four product suggestions | At most 4 product picks | Passed | Pass |
| 39 | test_alerts_and_recommendations | product suggestions on demo data | Demo users get the expected picks | Passed | Pass |
| 40 | test_alerts_and_recommendations | recommendations api returns products | Recommendations API returns product picks | Passed | Pass |
| 41 | test_api | health | Health endpoint returns ok | Passed | Pass |
| 42 | test_api | register login and me | Register, log in and read own profile | Passed | Pass |
| 43 | test_api | platforms response | Platform list returned | Passed | Pass |
| 44 | test_api | profile includes age and gender | Profile includes age and gender | Passed | Pass |
| 45 | test_full_api | health and platforms | Health ok; exactly the 4 supported stores listed | Passed | Pass |
| 46 | test_full_api | every page and asset is served | Every page, CSS, JS and icon file returns 200 | 16 of 16 variants passed | Pass |
| 47 | test_full_api | unknown page and api return 404 | Unknown page or API path returns 404 | Passed | Pass |
| 48 | test_full_api | wrong http method is rejected | Wrong HTTP method is rejected (404/405), never 500 | Passed | Pass |
| 49 | test_full_api | register login me flow | Full register → login → /me flow works | Passed | Pass |
| 50 | test_full_api | register duplicate email is 409 case insensitive | Same email in different case is refused with 409 | Passed | Pass |
| 51 | test_full_api | register rejects invalid input | Bad name, email, password, age or gender → 422 | 9 of 9 variants passed | Pass |
| 52 | test_full_api | register cannot grant admin role | Sending role=admin at sign-up still creates a normal user | Passed | Pass |
| 53 | test_full_api | login failures are 401 with one message | Wrong email or password → 401 with the same message | Passed | Pass |
| 54 | test_full_api | passwords are hashed never stored or returned | Passwords stored hashed and never returned | Passed | Pass |
| 55 | test_full_api | protected routes reject missing expired forged tokens | Missing, expired or forged token → 401 on every protected route | 6 of 6 variants passed | Pass |
| 56 | test_full_api | profile update | Name, age and gender update; role and email cannot be changed | Passed | Pass |
| 57 | test_full_api | admin dashboard requires admin role | Admin dashboard: 401 signed out, 403 for users, 200 for admin | Passed | Pass |
| 58 | test_full_api | watchlist crud and isolation | Add/list/remove Watchlist items; users cannot touch each other's | Passed | Pass |
| 59 | test_full_api | new user sees empty lists | A new user sees empty Watchlist and alerts | Passed | Pass |
| 60 | test_full_api | alerts crud trigger and validation | Create, update, trigger and delete alerts; bad targets refused | Passed | Pass |
| 61 | test_full_api | tracked products list search and pagination | Tracked products list filters and pages correctly | Passed | Pass |
| 62 | test_full_api | product detail history | Product detail returns ordered price history | Passed | Pass |
| 63 | test_full_api | search records prices groups and hides accessories | Search records prices, groups stores, separates accessories | Passed | Pass |
| 64 | test_full_api | search validation and store filter | Blank/long query, bad pincode or store → 422; store filter applied | Passed | Pass |
| 65 | test_full_api | search upstream failure hides internal details | Price API failure returns a generic error, no internals | Passed | Pass |
| 66 | test_full_api | sql injection strings are treated as text | SQL injection strings are treated as plain text | Passed | Pass |
| 67 | test_full_api | basket totals per store | Basket totals per store, best single store and cheapest mix | Passed | Pass |
| 68 | test_full_api | basket edge cases | Empty, unknown or unpriced basket items handled | Passed | Pass |
| 69 | test_full_api | assistant answers from recorded prices | Assistant answers from recorded prices | Passed | Pass |
| 70 | test_full_api | assistant rejects bad input without 500 | Malformed assistant input → 422, never 500 | 6 of 6 variants passed | Pass |
| 71 | test_full_api | recommendations use profile and history | Recommendations use profile and history | Passed | Pass |
| 72 | test_full_api | analytics overview counts database | Insights numbers match the database | Passed | Pass |
| 73 | test_full_api | cors allows any origin without credentials | CORS does not combine * with credentials | Passed | Pass |
| 74 | test_full_api | frontend contains no secrets | No API keys or secrets in frontend files | Passed | Pass |
| 75 | test_full_api | token has expiry and subject | Token carries user id and an expiry | Passed | Pass |
| 76 | test_full_api | seed is idempotent and removable | Seeding twice adds nothing; --remove deletes only demo rows | Passed | Pass |
| 77 | test_full_api | nightly refresh skips demo data | Nightly refresh never queries demo products or demo users | Passed | Pass |
| 78 | test_open_issue_fixes | tests run on a temporary database | Tests always use a temporary database and can't reach the real store API | Passed | Pass |
| 79 | test_open_issue_fixes | login locks after five failures and says when to retry | 6th sign-in after 5 failures → 429 with Retry-After, even with the right password | Passed | Pass |
| 80 | test_open_issue_fixes | successful login clears the failure count | A successful sign-in resets the failure count | Passed | Pass |
| 81 | test_open_issue_fixes | unknown email failures are limited too | Guessing unknown emails is limited the same way | Passed | Pass |
| 82 | test_open_issue_fixes | sign ups are limited per address | 11th sign-up from one address in an hour → 429 | Passed | Pass |
| 83 | test_open_issue_fixes | pages and api send security headers | Pages and API send CSP, nosniff, frame, referrer and permissions headers | Passed | Pass |
| 84 | test_open_issue_fixes | api docs keep working without the strict policy | API docs (/docs) still load; other headers kept | Passed | Pass |
| 85 | test_open_issue_fixes | refresh gives a new token only for a valid one | Session refresh works with a valid token; missing or bad token → 401 | Passed | Pass |
| 86 | test_open_issue_fixes | whole wheat flour counts as atta | 'Whole wheat flour' and 'aata' count as atta; maida still moves to related | Passed | Pass |
| 87 | test_open_issue_fixes | dahi counts as curd | 'Dahi' counts as curd | Passed | Pass |
| 88 | test_open_issue_fixes | one brand cannot take every pick | At most 2 product picks per brand while other brands are available | Passed | Pass |
| 89 | test_open_issue_fixes | only admins can manage accounts | Account management: 401 signed out, 403 for users | Passed | Pass |
| 90 | test_open_issue_fixes | admin lists and searches accounts | Admin lists, searches and pages accounts; no password hashes returned | Passed | Pass |
| 91 | test_open_issue_fixes | admin changes roles but not their own | Admin promotes a user; own role, unknown role and unknown account refused | Passed | Pass |
| 92 | test_open_issue_fixes | last admin rule blocks demotion and deletion | The last administrator can't be demoted or deleted | Passed | Pass |
| 93 | test_open_issue_fixes | deleting an account removes its data and keeps search counts | Deleting an account removes its Watchlist, alerts and clicks; searches kept anonymously | Passed | Pass |
| 94 | test_open_issue_fixes | saving the same product twice keeps one row | Saving a product twice keeps one Watchlist row; the database refuses duplicates | Passed | Pass |
| 95 | test_open_issue_fixes | only the stores asked for are kept | Offers from stores that weren't asked for are dropped | Passed | Pass |
| 96 | test_open_issue_fixes | search drops stores nexbuy does not support | A search reply with a Swiggy offer keeps only supported stores | Passed | Pass |
| 97 | test_open_issue_fixes | expired cache rows are deleted by the nightly job | Expired cached replies are deleted (database and memory) by the nightly job | Passed | Pass |
| 98 | test_open_issue_fixes | letter l for one is fixed only when the size field agrees | 'Atta - l kg' becomes '1 kg' only when the size field says 1 kg | Passed | Pass |
| 99 | test_open_issue_fixes | nightly job saves one price per listing even when searches overlap | Nightly job saves one price per listing even when two searches return it | Passed | Pass |
| 100 | test_price_alerts | live price triggers one shot alert and records observation | Live price below target triggers alert once | Passed | Pass |
| 101 | test_price_alerts | daily refresh includes search history and watchlist once | Daily refresh covers searches and Watchlist without duplicates | Passed | Pass |
| 102 | test_price_alerts | alert api updates and returns only signed in users alerts | Alert API returns only the signed-in user's alerts | Passed | Pass |
| 103 | test_price_alerts | live search persists products for watchlist and alert controls | Searched products saved so they can be watched | Passed | Pass |
| 104 | test_product_matching | parse quantity handles multipacks and ignores junk | Sizes and multipacks parsed correctly | Passed | Pass |
| 105 | test_product_matching | same product on different stores is grouped | Same product on different stores grouped together | Passed | Pass |
| 106 | test_product_matching | different products from one store are never merged | One store's different products never merged | Passed | Pass |
| 107 | test_product_matching | conflicting size variant or storage is not merged | Different size, variant or storage not merged | Passed | Pass |
| 108 | test_product_matching | laptop matches across stores | Same laptop matched across stores | Passed | Pass |
| 109 | test_product_matching | accessories are detected | Cases, sleeves, chargers detected as accessories | Passed | Pass |
| 110 | test_product_matching | searching for the accessory keeps it | Searching for an accessory keeps accessories | Passed | Pass |
| 111 | test_product_matching | other brands move to related for a brand search | Brand search moves other brands to related | Passed | Pass |
| 112 | test_product_matching | everything is main when all results are accessories | If everything is an accessory, nothing is hidden | Passed | Pass |
| 113 | test_qa_regressions | brandless listing must name the other brand | Listing without a brand isn't matched to another brand's product | Passed | Pass |
| 114 | test_qa_regressions | brandless listing that names the brand still matches | Listing without a brand field still matches when its name has the brand | Passed | Pass |
| 115 | test_qa_regressions | items not mentioning the search move to related | Items not naming the search (maida, suji) move to related | Passed | Pass |
| 116 | test_qa_regressions | relevance rule does not fire when few results name the search | Rule doesn't hide phones when results don't say 'smartphone' | Passed | Pass |
| 117 | test_qa_regressions | plural and singular count as mentions | 'biscuit' matches a search for 'biscuits' | Passed | Pass |
| 118 | test_qa_regressions | offers without a price stay visible after priced ones | Offers without a price stay visible, after priced ones | Passed | Pass |
| 119 | test_qa_regressions | store size off by 1000 uses the title | Store size '2 g' for 'Atta 2 KG' is corrected | Passed | Pass |
| 120 | test_qa_regressions | cached search reply does not add price observations | Repeating a search adds no fake price records | Passed | Pass |
| 121 | test_qa_regressions | nightly refresh ignores demo users live products | Demo accounts' live products aren't refreshed nightly | Passed | Pass |
| 122 | test_qa_regressions | basket ignores out of stock prices | Basket totals ignore out-of-stock prices | Passed | Pass |
| 123 | test_qa_regressions | assistant skips out of stock and ranks by value | Assistant skips out-of-stock items and ranks by price per kg | Passed | Pass |
| 124 | test_qa_regressions | one search cannot take every pick | One search can't take every product pick | Passed | Pass |
| 125 | test_qa_regressions | many listings for one search still leave room for other searches | 60 listings from one search still leave room for others | Passed | Pass |
| 126 | test_qa_regressions | assistant names the brand when the store leaves it out | Assistant adds the brand a store left out of the name | Passed | Pass |
| 127 | test_recommendations | recommender ranks candidates from search and click signals | Recommender ranks from searches and clicks | Passed | Pass |
| 128 | test_recommendations | recommender hides shared candidates with only one other user | Recommender hides items backed by only one other user | Passed | Pass |
| 129 | test_recommendations | authenticated searches and product clicks feed recommendations | Signed-in searches and clicks feed recommendations | Passed | Pass |

### 6.4 The same browser test in three browsers

Each run started from a freshly rebuilt database. "Unexpected console errors" counts every console message except refused requests that the test caused on purpose (401, 403, 409, 502), and store images or fonts that didn't finish loading.

| Browser | Checks run | Passed | Failed | Findings | Real API calls | Unexpected console errors |
|---|---|---|---|---|---|---|
| Chrome | 54 | 54 | 0 | 0 | 0 | 0 |
| Firefox | 53 | 53 | 0 | 0 | 0 | 0 |
| WebKit (Safari engine) | 53 | 53 | 0 | 0 | 0 | 0 |

The axe-core audit runs in Chrome only, so Firefox and WebKit have one check fewer.

## 7. Security checks

| Check | Result |
|---|---|
| Passwords hashed (PBKDF2), never returned, never echoed in error replies | Pass (6.3) |
| Missing, expired or forged tokens rejected on every protected route | Pass (6.3) |
| A user can't grant themselves the admin role | Pass (6.3) |
| Admin dashboard and account management: 401 signed out, 403 for a user, 200 for an admin | Pass (6.1, 6.3) |
| Admins can't change or delete their own account; the last admin can't be removed | Pass (6.3) |
| Users can't read or change each other's Watchlist or alerts | Pass (6.3) |
| SQL injection strings treated as text | Pass (6.3) |
| Script typed into a name or search box isn't run | Pass (6.1) |
| Open redirect after sign-in (`//`, `/\`, tab tricks) | Pass after fix (6.1) |
| Store links are https, open in a new tab with `rel=noopener` | Pass (6.1) |
| No API keys or secrets in frontend files; `.env` ignored by git | Pass (6.3) |
| Sign-in and sign-up rate limiting (429 with Retry-After) | Pass (6.3) |
| Content-Security-Policy and security headers on every page and API reply | Pass (6.1, 6.3) |
| The site never breaks its own policy (no refused scripts or styles) in 3 browsers | Pass (6.1, 6.4) |
| Session refresh only with a valid token | Pass (6.3) |

## 8. How to rerun the tests

```powershell
python -m pytest -q
```

`tests/conftest.py` points the tests at a temporary database, so `DATABASE_URL` no longer needs setting. The browser test, the API gatekeeper and the saved live reply are QA tools kept outside the repository.

## 9. Final status

**Ready for demonstration.** Before a public deployment:

1. remove the demo data (`python -m backend.seed --remove`) and, if you like, the 2 leftover test accounts;
2. set strong production passwords and secrets;
3. check search results for a few more product categories with live data;
4. have someone try the main pages with a screen reader.
