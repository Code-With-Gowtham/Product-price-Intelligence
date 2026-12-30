const token = localStorage.getItem("nexbuy_token");
const authHeader = token ? {"Authorization": `Bearer ${token}`} : {};

// Content meant only for visitors (sign-up prompts) or only for signed-in shoppers.
for (const element of document.querySelectorAll("[data-guest-only]")) element.hidden = Boolean(token);
for (const element of document.querySelectorAll("[data-member-only]")) element.hidden = !token;
let activeSearchController = null;
let activeSearchButton = null;
let activeSearchQuery = new URLSearchParams(location.search).get("q") || "";
const browserSearchCache = new Map();
const supportedStores = ["Amazon", "Flipkart", "BlinkIt", "Zepto"];
const storeLabels = {Amazon: "Amazon", Flipkart: "Flipkart", BlinkIt: "Blinkit", Zepto: "Zepto"};
// Each store’s official website, opened when a store logo is clicked.
const storeSites = {
  Amazon: "https://www.amazon.in/",
  Flipkart: "https://www.flipkart.com/",
  BlinkIt: "https://blinkit.com/",
  Zepto: "https://www.zepto.com/",
};
const storeLogoPaths = {
  amazon: "/assets/stores/amazon.svg",
  flipkart: "/assets/stores/flipkart.png",
  blinkit: "/assets/stores/blinkit.png",
  zepto: "/assets/stores/zepto.png",
};

/* ---------- Shared helpers ---------- */

function icon(name, extraClass = "") {
  return `<svg class="icon ${extraClass}" aria-hidden="true" focusable="false"><use href="/assets/icons.svg?v=4#${name}"></use></svg>`;
}

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, char => ({ "&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#039;" })[char]);
}

function formatPrice(value) {
  const number = Number(value);
  if (value == null || value === "" || !Number.isFinite(number)) return escapeHtml(value ?? "—");
  // Whole rupees stay whole; paise always show two digits ("₹314.10", not "₹314.1").
  const paise = Math.round(number * 100) % 100 !== 0;
  return `₹${number.toLocaleString("en-IN", paise ? {minimumFractionDigits: 2, maximumFractionDigits: 2} : {maximumFractionDigits: 0})}`;
}

function emptyState({iconName = "inbox", title, text = "", action = "", tone = ""}) {
  return `
    <div class="empty-state ${tone === "error" ? "is-error" : ""}">
      <span class="empty-icon">${icon(tone === "error" ? "alert-circle" : iconName)}</span>
      <h2>${escapeHtml(title)}</h2>
      ${text ? `<p>${escapeHtml(text)}</p>` : ""}
      ${action}
    </div>`;
}

function skeletonCards(count = 2, rows = 2) {
  const row = `<div class="skeleton-row"><span class="skeleton box"></span><div><span class="skeleton w-80"></span><span class="skeleton w-40"></span></div><span class="skeleton price-sk"></span></div>`;
  return Array.from({length: count}, () => `<div class="skeleton-card" aria-hidden="true"><span class="skeleton title"></span>${row.repeat(rows)}</div>`).join("");
}

function setButtonBusy(button, busy, busyLabel = "Please wait…") {
  if (!button) return;
  if (busy) {
    if (!button.dataset.idleHtml) button.dataset.idleHtml = button.innerHTML;
    button.disabled = true;
    button.setAttribute("aria-busy", "true");
    button.innerHTML = button.classList.contains("icon-button")
      ? `<span class="spinner" aria-hidden="true"></span>`  // icon-only buttons keep their size; aria-busy tells screen readers
      : `<span class="spinner" aria-hidden="true"></span><span>${escapeHtml(busyLabel)}</span>`;
  } else {
    button.disabled = false;
    button.removeAttribute("aria-busy");
    if (button.dataset.idleHtml) button.innerHTML = button.dataset.idleHtml;
    delete button.dataset.idleHtml;
  }
}

function showToast(message, tone = "info") {
  let region = document.getElementById("toastRegion");
  if (!region) {
    region = document.createElement("div");
    region.id = "toastRegion";
    region.className = "toast-region";
    region.setAttribute("role", "status");
    region.setAttribute("aria-live", "polite");
    document.body.append(region);
  }
  const iconName = tone === "error" ? "alert-circle" : tone === "success" ? "check" : "bell";
  // At most two messages at a time, and the same message is not stacked twice.
  const showing = [...region.querySelectorAll(".toast:not(.is-leaving)")];
  if (showing.some(item => item.textContent === message)) return;
  showing.slice(0, Math.max(0, showing.length - 1)).forEach(item => item.remove());
  const toast = document.createElement("div");
  toast.className = `toast toast-${tone}`;
  toast.innerHTML = `${icon(iconName)}<span>${escapeHtml(message)}</span>`;
  region.append(toast);
  setTimeout(() => {
    toast.classList.add("is-leaving");
    setTimeout(() => toast.remove(), 260);
  }, 4200);
}

// Reading data for the home page: the free host can drop a request while it wakes up, so those are tried again.
async function fetchAgain(url) {
  for (const wait of [1500, 4000, 0]) {
    try {
      const response = await fetch(url, {headers: authHeader});
      if (!wait || ![502, 503, 504].includes(response.status)) return response;
    } catch (error) {
      if (!wait) throw error;
    }
    await new Promise(resolve => setTimeout(resolve, wait));
  }
}

async function readJson(response) {
  try {
    return await response.json();
  } catch {
    return {};
  }
}

function apiErrorMessage(data, fallback) {
  const detail = data && data.detail;
  if (typeof detail === "string" && detail.trim()) return detail;
  if (Array.isArray(detail)) {
    const messages = detail.map(error => {
      if (typeof error === "string") return error;
      if (!error || typeof error !== "object" || typeof error.msg !== "string") return "";
      const location = Array.isArray(error.loc)
        ? error.loc.filter(part => !["body", "query", "path"].includes(part)).join(" ")
        : "";
      if (location === "email" && /email address/i.test(error.msg)) return "Enter a valid email address.";
      const field = location ? `${location.replace(/_/g, " ")}: ` : "";
      return `${field}${error.msg}`;
    }).filter(Boolean);
    if (messages.length) return messages.join(" ");
  }
  return fallback;
}

function safeExternalUrl(value) {
  try {
    const url = new URL(value);
    return url.protocol === "https:" ? escapeHtml(url.href) : "";
  } catch {
    return "";
  }
}

// Store stock codes in plain words; "unknown" says nothing useful, so it isn’t shown.
function stockLabel(value) {
  const key = String(value ?? "").trim().toLowerCase().replace(/[\s-]+/g, "_");
  if (!key || key === "unknown") return null;
  if (["in_stock", "instock", "available"].includes(key)) return {text: "In stock", out: false};
  if (["out_of_stock", "outofstock", "sold_out", "soldout", "unavailable", "not_available"].includes(key)) return {text: "Out of stock", out: true};
  const text = key.replace(/_/g, " ");
  return {text: text.charAt(0).toUpperCase() + text.slice(1), out: false};
}

function searchUrl(query) {
  return `/search.html?q=${encodeURIComponent(query)}`;
}

/* ---------- Header & navigation ---------- */

function setAuthActions() {
  const el = document.getElementById("authActions");
  if (!el) return;
  el.innerHTML = token
    ? `<div class="bell" id="bell">
        <button type="button" class="bell-button" aria-expanded="false" aria-controls="bellPanel" aria-label="Price alerts">${icon("bell")}<span class="bell-count" aria-hidden="true" hidden></span></button>
        <section class="bell-panel" id="bellPanel" aria-label="Price alerts reached" hidden></section>
      </div>
      <a class="account-link" href="/profile.html" aria-label="Your account">${icon("user")}<span>Account</span></a>`
    : `<a class="account-link" href="/login.html" aria-label="Sign in">${icon("user")}<span>Sign in</span></a>`;
}

/* ---------- Notification bell: price alerts that reached their target ---------- */

let bellData = null;

function renderBell() {
  const bell = document.getElementById("bell");
  if (!bell) return;
  const unread = bellData ? Number(bellData.unread) || 0 : 0;
  const count = bell.querySelector(".bell-count");
  count.hidden = !unread;
  count.textContent = unread > 9 ? "9+" : String(unread);
  bell.querySelector(".bell-button").setAttribute("aria-label", unread ? `Price alerts, ${unread} new` : "Price alerts");
}

function bellPanelHtml() {
  if (!bellData) return `<p class="bell-empty">Your price alerts could not be loaded. Please try again.</p>`;
  const items = bellData.items || [];
  if (!items.length) return `
    <h2 class="bell-title">Price alerts</h2>
    <div class="bell-empty">${icon("bell")}<p><strong>No alerts reached yet</strong>Save a product to your Watchlist and set a target price. It shows here when a recorded price reaches it.</p></div>
    <a class="bell-all" href="/wishlist.html">Go to your Watchlist ${icon("arrow-right")}</a>`;
  return `
    <h2 class="bell-title">Price alerts reached</h2>
    <ul class="bell-list">${items.map(item => {
      const imageUrl = safeExternalUrl(item.image_url);
      return `<li><a class="bell-item${item.new ? " is-new" : ""}" href="/price-history.html?id=${Number(item.product_id)}">
        <span class="bell-media">${imageUrl ? `<img src="${imageUrl}" alt="" loading="lazy" decoding="async">` : icon("package")}</span>
        <span class="bell-text"><span class="bell-name">${item.new ? `<span class="visually-hidden">New: </span>` : ""}${escapeHtml(item.product_name)}</span>
          <span class="bell-price"><strong>${formatPrice(item.price)}</strong>${item.platform ? ` on ${escapeHtml(storeName(item.platform))}` : ""}</span>
          <span class="bell-meta">Your target ${formatPrice(item.target_price)} · price seen ${escapeHtml(formatDate(item.reached_at))}</span></span>
      </a></li>`;
    }).join("")}</ul>
    <a class="bell-all" href="/wishlist.html">See all in your Watchlist ${icon("arrow-right")}</a>`;
}

async function loadBell() {
  if (!token || !document.getElementById("bell")) return;
  try {
    const response = await fetch("/api/notifications", {headers: authHeader});
    if (!response.ok) return;  // an expired sign-in is handled by the page itself
    bellData = await response.json();
    renderBell();
  } catch {
    // offline: the count stays as it was
  }
}

function initBell() {
  const bell = document.getElementById("bell");
  if (!bell) return;
  const button = bell.querySelector(".bell-button");
  const panel = bell.querySelector(".bell-panel");
  const close = () => { panel.hidden = true; button.setAttribute("aria-expanded", "false"); };
  button.addEventListener("click", async () => {
    if (!panel.hidden) return close();
    await loadBell();
    panel.innerHTML = bellPanelHtml();
    panel.hidden = false;
    button.setAttribute("aria-expanded", "true");
    if (!bellData || !bellData.unread) return;
    try {
      const response = await fetch("/api/notifications/seen", {method: "POST", headers: authHeader});
      if (!response.ok) return;
      bellData.unread = 0;
      renderBell();
    } catch {
      // offline: they stay new until the next time
    }
  });
  document.addEventListener("click", event => { if (!panel.hidden && !bell.contains(event.target)) close(); });
  bell.addEventListener("focusout", event => { if (event.relatedTarget && !bell.contains(event.relatedTarget)) close(); });
  bell.addEventListener("keydown", event => {
    if (event.key === "Escape" && !panel.hidden) { close(); button.focus(); }
  });
  document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible" && panel.hidden) void loadBell(); });
  void loadBell();
}

function initNavigation() {
  const topbar = document.querySelector(".topbar");
  const toggle = document.querySelector(".nav-toggle");
  if (!topbar || !toggle) return;
  const setOpen = open => {
    topbar.classList.toggle("nav-open", open);
    toggle.setAttribute("aria-expanded", String(open));
    toggle.setAttribute("aria-label", open ? "Close menu" : "Open menu");
  };
  toggle.addEventListener("click", () => setOpen(!topbar.classList.contains("nav-open")));
  document.addEventListener("keydown", event => {
    if (event.key === "Escape" && topbar.classList.contains("nav-open")) {
      setOpen(false);
      toggle.focus();
    }
  });
  document.addEventListener("click", event => {
    if (topbar.classList.contains("nav-open") && !topbar.contains(event.target)) setOpen(false);
  });
  window.matchMedia("(min-width: 921px)").addEventListener("change", event => { if (event.matches) setOpen(false); });
}

function initFooterYear() {
  document.querySelectorAll("[data-year]").forEach(el => { el.textContent = String(new Date().getFullYear()); });
}

/* ---------- Search ---------- */

// Says where the prices on screen came from. Saved prices and day-old store replies cost no
// store API credits; "Get live prices" asks the stores (signed in, once per search per few hours).
function renderSearchSource(data) {
  const results = document.getElementById("results");
  if (!results) return;
  let box = document.getElementById("searchSource");
  if (!data || (data.source !== "saved" && data.source !== "cached")) {
    if (box) box.remove();
    return;
  }
  if (!box) {
    box = document.createElement("div");
    box.id = "searchSource";
    box.className = "search-source";
    box.setAttribute("role", "status");
    results.before(box);
    box.addEventListener("click", event => {
      const button = event.target instanceof Element ? event.target.closest("[data-live-search]") : null;
      if (button && activeSearchQuery) {
        activeSearchButton = button;
        runSearch(activeSearchQuery, {live: true});
      }
    });
  }
  const when = data.saved_at ? formatDate(data.saved_at, true) : "an earlier search";
  const lead = data.source === "cached"
    ? `Showing store prices from <strong>${escapeHtml(when)}</strong>, saved from an earlier search.`
    : `Showing prices saved on <strong>${escapeHtml(when)}</strong>. Prices change often, so check the store before you buy.`;
  let action = "";
  if (data.live_paused) {
    action = "";
  } else if (data.live_refresh_after) {
    action = `<span class="search-source-note">Live prices can be fetched again after ${escapeHtml(formatDate(data.live_refresh_after, true))}.</span>`;
  } else if (data.live_needs_sign_in || !token) {
    action = `<a class="button button-secondary search-source-live" href="/login.html?next=${encodeURIComponent(location.pathname + location.search)}">${icon("user")}Sign in for live prices</a>`;
  } else {
    action = `<button type="button" class="button button-secondary search-source-live" data-live-search>${icon("zap")}Get live prices</button>`;
  }
  box.classList.toggle("is-paused", Boolean(data.live_paused));
  box.innerHTML = data.live_paused
    ? `${icon("alert-circle")}<p><strong>${escapeHtml(data.live_paused)}</strong> Showing saved prices from ${escapeHtml(when)}.</p>`
    : `${icon("clock")}<p>${lead}</p>${action}`;
}

async function runSearch(query, {live = false} = {}) {
  const status = document.getElementById("status");
  const results = document.getElementById("results");
  if (!query) return;
  activeSearchQuery = query.trim();
  const searchPicks = document.querySelector(".search-recommendations");
  if (searchPicks) searchPicks.hidden = true;
  const normalizedQuery = query.trim().toLowerCase();
  // Always one store-API call for all stores; the Stores filter then narrows the results on the page.
  const platforms = supportedStores;
  const cacheKey = `${normalizedQuery}|${platforms.join(",")}${live ? "|live" : ""}`;
  // Cancel any slower search still running, so its late answer can’t replace newer results.
  if (activeSearchController) {
    activeSearchController.abort();
    activeSearchController = null;
    setButtonBusy(activeSearchButton, false);
  }
  if (browserSearchCache.has(cacheKey)) {
    renderSearchResult(browserSearchCache.get(cacheKey), status, results);
    renderSearchSource(browserSearchCache.get(cacheKey));
    return;
  }
  const controller = new AbortController();
  activeSearchController = controller;
  setButtonBusy(activeSearchButton, true, live ? "Getting live prices…" : "Searching…");
  if (status) status.innerHTML = `<span class="spinner" aria-hidden="true"></span><span>${live ? `Getting live prices from ${platforms.length} stores` : "Searching"} for “${escapeHtml(activeSearchQuery)}”…</span>`;
  if (results && !live) results.innerHTML = skeletonGrid();  // a live refresh keeps the saved results on screen
  // Saved prices answer in a moment; a reply still missing after 2.5 s means the stores themselves are being asked.
  const slowNotice = setTimeout(() => {
    if (status && activeSearchController === controller) {
      status.innerHTML = `<span class="spinner" aria-hidden="true"></span><span>Checking Amazon, Flipkart, Blinkit and Zepto for “${escapeHtml(activeSearchQuery)}”. Store replies can take up to 20 seconds…</span>`;
    }
  }, 2500);
  try {
    const params = new URLSearchParams({q: query, limit: "30", platforms: platforms.join(",")});
    if (live) params.set("live", "true");
    const response = await fetch(`/api/products/search?${params}`, {signal: controller.signal, headers: authHeader});
    const data = await readJson(response);
    if (!response.ok) throw new Error(apiErrorMessage(data, "Search failed. Please try again."));
    browserSearchCache.set(cacheKey, data);
    // Once live prices are in, the plain search shows them too instead of the older saved ones.
    if (live && data.source !== "saved") browserSearchCache.set(cacheKey.replace(/\|live$/, ""), data);
    if (browserSearchCache.size > 20) browserSearchCache.delete(browserSearchCache.keys().next().value);
    if (activeSearchController !== controller) return;  // a newer search has taken over
    renderSearchResult(data, status, results);
    renderSearchSource(data);
    renderCityLine("searchCity", data.city);
    if (data.source === "live") void loadBell();  // new prices may have reached a target
  } catch (error) {
    if (error.name === "AbortError" || activeSearchController !== controller) return;
    if (live && searchView.data) {
      renderSearchGrid();  // put the saved results' status line back
      showToast(error.message || "Live prices could not be loaded.", "error");
      return;
    }
    if (status) status.textContent = "";
    renderSearchSource(null);
    for (const id of ["searchFilters", "resultsToolbar"]) {
      const element = document.getElementById(id);
      if (element) element.hidden = true;
    }
    document.getElementById("searchLayout")?.classList.remove("has-filters");
    if (results) results.innerHTML = emptyState({
      tone: "error",
      title: "We couldn’t complete this search",
      text: error.message || "Check your connection and try again.",
    });
  } finally {
    clearTimeout(slowNotice);
    if (activeSearchController === controller) {
      setButtonBusy(activeSearchButton, false);
      activeSearchController = null;
    }
  }
}

/* ---------- Search results: product grid, filters and sorting ---------- */

const SEARCH_PAGE_SIZE = 24;
const searchView = {
  limit: SEARCH_PAGE_SIZE,  // cards shown before "Show more"
  data: null,
  groups: [],
  related: [],
  sort: "relevance",
  brandQuery: "",
  filters: null,
};

function emptyFilters() {
  return {stores: new Set(), brands: new Set(), categories: new Set(), minPrice: null, maxPrice: null,
          minRating: 0, minDiscount: 0, inStock: false};
}

function isBuyableOffer(offer) {
  const stock = stockLabel(offer.availability);
  return offer.selling_price != null && !(stock && stock.out);
}

function brandOf(group) {
  const offers = group.offers || [];
  const named = offers.map(offer => String(offer.brand || "").trim()).find(Boolean);
  const raw = named || String((group.representative || {}).name || "").trim().split(/\s+/)[0] || "Other";
  const label = raw === raw.toUpperCase() && raw.length > 3 ? raw.charAt(0) + raw.slice(1).toLowerCase() : raw;
  return {key: raw.toLowerCase(), label};
}

// Everything the cards, filters and sorting need, worked out once per product.
function describeGroup(group, index) {
  const offers = (group.offers || []).slice();
  const priced = offers.filter(offer => offer.selling_price != null).sort((a, b) => a.selling_price - b.selling_price);
  const buyable = priced.filter(isBuyableOffer);
  const best = buyable[0] || priced[0] || offers[0] || {};
  const price = best.selling_price != null ? Number(best.selling_price) : null;
  const mrp = Number(best.mrp) || null;
  const discount = price && mrp && mrp > price ? Math.round((1 - price / mrp) * 100) : Math.round(Number(best.discount_percent) || 0);
  const rated = offers.filter(offer => Number(offer.rating) > 0);
  const votes = rated.reduce((total, offer) => total + (Number(offer.rating_count) || 1), 0);
  const rating = rated.length ? rated.reduce((total, offer) => total + Number(offer.rating) * (Number(offer.rating_count) || 1), 0) / votes : null;
  const ratingCount = rated.reduce((total, offer) => total + (Number(offer.rating_count) || 0), 0);
  const brand = brandOf(group);
  return {
    group, index, offers, best, price, mrp: mrp && price && mrp > price ? mrp : null, discount,
    rating, ratingCount, brand,
    value: price && best.value ? best.value : null,  // {score: 78, quality, price, discount, below_similar}
    fairRating: Number(best.fair_rating) || 0,  // the rating after allowing for how many people gave it
    unit: price && best.unit_price ? best.unit_price : null,  // {value: 57.6, unit: "kg"}, groceries only
    stores: [...new Set(offers.map(offer => offer.platform))],
    category: String((group.representative || {}).category || "").trim(),
    inStock: buyable.length > 0,
    savings: buyable.length > 1 ? buyable[buyable.length - 1].selling_price - buyable[0].selling_price : 0,
  };
}

// One card per store listing. The other stores' listings of the same product are kept
// on the card (view.others) so it can say where the product is cheaper.
function splitIntoListings(groups) {
  const views = [];
  for (const group of groups) {
    const offers = (group.offers || []).slice()
      .sort((a, b) => (a.selling_price == null) - (b.selling_price == null) || (a.selling_price ?? 0) - (b.selling_price ?? 0));
    const ids = offers.map(offer => Number(offer.product_id)).filter(id => Number.isInteger(id) && id > 0);
    for (const offer of offers) {
      const view = describeGroup({...group, representative: offer, offers: [offer], store_count: 1}, views.length);
      view.others = offers.filter(other => other !== offer);
      view.groupIds = ids;
      views.push(view);
    }
  }
  return views;
}

// A product shown with only the stores the shopper picked.
function limitToStores(view, stores) {
  if (!stores.size) return view;
  const offers = view.offers.filter(offer => stores.has(offer.platform));
  if (!offers.length) return null;
  return describeGroup({...view.group, offers, store_count: offers.length}, view.index);
}

function applySearchFilters(views) {
  const f = searchView.filters;
  return views.map(view => limitToStores(view, f.stores)).filter(view => {
    if (!view) return false;
    if (f.brands.size && !f.brands.has(view.brand.key)) return false;
    if (f.categories.size && !f.categories.has(view.category)) return false;
    if (f.minPrice != null && (view.price == null || view.price < f.minPrice)) return false;
    if (f.maxPrice != null && (view.price == null || view.price > f.maxPrice)) return false;
    if (f.minRating && !(view.rating >= f.minRating)) return false;
    if (f.minDiscount && !(view.discount >= f.minDiscount)) return false;
    if (f.inStock && !view.inStock) return false;
    return true;
  });
}

// Cheapest per kg or litre first. Kilos and litres can't be compared, so the more common one comes first;
// products of unknown size come last.
function byUnitPrice(views) {
  const count = unit => views.filter(view => view.unit && view.unit.unit === unit).length;
  const first = count("L") > count("kg") ? "L" : "kg";
  const rank = view => !view.unit ? 2 : view.unit.unit === first ? 0 : 1;
  return (a, b) => rank(a) - rank(b) || (a.unit ? a.unit.value - b.unit.value : 0) || a.index - b.index;
}

function sortViews(views) {
  const byPrice = direction => (a, b) => (a.price == null) - (b.price == null) || direction * ((a.price ?? 0) - (b.price ?? 0)) || a.index - b.index;
  const sorters = {
    "price-asc": byPrice(1),
    "price-desc": byPrice(-1),
    value: (a, b) => (b.value ? b.value.score : -1) - (a.value ? a.value.score : -1) || b.fairRating - a.fairRating || a.index - b.index,
    rating: (a, b) => b.fairRating - a.fairRating || (b.rating || 0) - (a.rating || 0) || (b.ratingCount || 0) - (a.ratingCount || 0) || a.index - b.index,
    discount: (a, b) => (b.discount || 0) - (a.discount || 0) || a.index - b.index,
    unit: byUnitPrice(views),
    relevance: (a, b) => a.index - b.index,
  };
  return views.slice().sort(sorters[searchView.sort] || sorters.relevance);
}

function activeFilterCount() {
  const f = searchView.filters;
  if (!f) return 0;
  return f.stores.size + f.brands.size + f.categories.size + (f.minPrice != null) + (f.maxPrice != null)
    + Boolean(f.minRating) + Boolean(f.minDiscount) + Boolean(f.inStock);
}

// The stores ticked under the search bar. One store-API call still covers all four stores (it costs
// the same), and the results are then limited to the ticked ones.
const SEARCH_STORES_KEY = "nexbuy_search_stores";
function loadSearchStores() {
  try {
    const saved = JSON.parse(localStorage.getItem(SEARCH_STORES_KEY) || "null");
    const valid = Array.isArray(saved) ? saved.filter(store => supportedStores.includes(store)) : [];
    if (valid.length) return new Set(valid);
  } catch { /* fall through to the profile preference */ }
  const preferred = token ? (cachedPrefs().preferred_stores || []).filter(store => supportedStores.includes(store)) : [];
  return new Set(preferred.length ? preferred : supportedStores);
}
let searchStores = new Set(supportedStores);  // read from storage in setupSearchStores()
function saveSearchStores() {
  localStorage.setItem(SEARCH_STORES_KEY, JSON.stringify(supportedStores.filter(store => searchStores.has(store))));
}
// A filter set with every store means "no store filter".
function storeFilterFromChoice() {
  return searchStores.size && searchStores.size < supportedStores.length ? new Set(searchStores) : new Set();
}
function syncStoreChecks() {
  document.querySelectorAll("#searchStores input[name='search_store']").forEach(input => {
    input.checked = searchStores.has(input.value);
  });
}

// Each new search starts from the stores ticked under the search bar and the shopper’s in-stock preference.
function preferredFilters() {
  const filters = emptyFilters();
  filters.stores = storeFilterFromChoice();
  if (token) filters.inStock = Boolean(cachedPrefs().in_stock_only);
  return filters;
}

function applySortPreference() {
  if (!token) return;
  const sort = cachedPrefs().default_sort;
  const select = document.getElementById("sortSelect");
  if (!select || !SORT_LABELS[sort]) return;
  searchView.sort = sort;
  select.value = sort;
}

// Both ways in bring the shopper back to this search.
function signInActions() {
  const next = encodeURIComponent(location.pathname + location.search);
  return `<a class="button button-primary" href="/login.html?next=${next}">Sign in</a>
    <a class="button button-secondary" href="/register.html?next=${next}">Create an account</a>`;
}

function renderSearchResult(data, status, results) {
  searchView.data = data;
  searchView.groups = splitIntoListings(Array.isArray(data.groups) ? data.groups : []);
  searchView.related = splitIntoListings(Array.isArray(data.related_groups) ? data.related_groups : []);
  searchView.filters = preferredFilters();
  searchView.brandQuery = "";
  searchView.limit = SEARCH_PAGE_SIZE;
  const title = document.getElementById("resultsTitle");
  if (title) title.textContent = `Search results for “${data.query || activeSearchQuery}”`;
  const hasResults = searchView.groups.length > 0;
  const toolbar = document.getElementById("resultsToolbar");
  if (toolbar) toolbar.hidden = !hasResults;
  const aside = document.getElementById("searchFilters");
  if (aside) aside.hidden = !hasResults;
  document.getElementById("searchLayout")?.classList.toggle("has-filters", hasResults);
  if (!hasResults) {
    if (status) status.textContent = "";
    if (results) results.innerHTML = emptyState({
      iconName: "search",
      title: data.source === "sign_in" ? "Sign in to check the stores" : "No matching offers yet",
      text: data.notice || "Try a broader product name, or check the spelling.",
      action: data.source === "sign_in" ? signInActions() : "",
    });
    return;
  }
  renderFilterPanel();
  renderSearchGrid();
}

// "Best value", "Best quality" and "Lowest price" among the products on show, so the filters are respected.
function pickLabels(views) {
  const labels = new Map();
  const buyable = views.filter(view => view.inStock && view.price != null);
  const scored = buyable.filter(view => view.value);
  if (scored.length < 3) return labels;  // too few to call one of them the best
  const award = (list, label, better) => {
    const winner = list.reduce((best, view) => better(view, best) ? view : best);
    labels.set(winner, [...(labels.get(winner) || []), label]);
  };
  award(scored, "Best value", (a, b) => a.value.score > b.value.score || (a.value.score === b.value.score && a.fairRating > b.fairRating));
  award(scored, "Best quality", (a, b) => a.fairRating > b.fairRating);
  award(buyable, "Lowest price", (a, b) => a.price < b.price);
  return labels;
}

function similarPriceText(value) {
  const percent = value.below_similar;
  if (percent == null) return "";
  return Math.abs(percent) < 3 ? "usual price" : `${Math.abs(percent)}% ${percent > 0 ? "cheaper" : "dearer"} than similar`;
}

function valueLine(view) {
  if (!view.value) return `<p class="card-value is-empty">Not enough ratings for a value score</p>`;
  const price = similarPriceText(view.value);
  return `<p class="card-value"><strong>Value ${view.value.score}</strong><span class="visually-hidden"> out of 100</span><span aria-hidden="true">/100</span>${price ? ` · ${price}` : ""}</p>`;
}

function renderSearchGrid() {
  if (searchView.filters) {
    const chosen = searchView.filters.stores;
    searchStores = new Set(chosen.size ? chosen : supportedStores);
    saveSearchStores();
    syncStoreChecks();
  }
  const status = document.getElementById("status");
  const results = document.getElementById("results");
  const data = searchView.data || {};
  const all = searchView.groups;
  const shown = sortViews(applySearchFilters(all));
  const filtering = activeFilterCount() > 0;
  const unpriced = all.reduce((total, view) => total + view.offers.filter(offer => offer.selling_price == null).length, 0);
  if (status) status.innerHTML = filtering
    ? `<span>Showing <strong>${shown.length}</strong> of ${all.length} products</span>`
    : `<span><strong>${all.length}</strong> ${all.length === 1 ? "product" : "products"} from ${new Set(all.flatMap(view => view.stores)).size} stores${unpriced ? ` (${unpriced} without a price from the store)` : ""}</span>`;
  const done = document.getElementById("filtersDone");
  if (done) done.textContent = shown.length ? `Show ${shown.length} ${shown.length === 1 ? "result" : "results"}` : "No results: change filters";
  const badge = document.getElementById("filterBadge");
  if (badge) { badge.hidden = !filtering; badge.textContent = String(activeFilterCount()); }
  const clear = document.getElementById("clearFilters");
  if (clear) clear.hidden = !filtering;
  if (!results) return;
  const related = searchView.related;
  const relatedHtml = related.length && !filtering ? `
    <details class="related-results">
      <summary>
        <span>Accessories &amp; related items <span class="related-count">${Number(data.related_count) || related.length}</span></span>
        <span class="related-hint">Other products the stores returned for “${escapeHtml(activeSearchQuery)}”</span>
      </summary>
      <div class="product-grid">${related.map(view => renderProductCard(view)).join("")}</div>
    </details>` : "";
  const nearMatch = data.exact_match === false && !filtering
    ? `<p class="search-near-match" role="note">${icon("alert-circle")}<span>We haven’t recorded “${escapeHtml(data.query || activeSearchQuery)}” itself yet. These products only mention it. Try a more specific name, such as the brand and pack size.</span></p>`
    : "";
  const visible = shown.slice(0, searchView.limit);
  const labels = pickLabels(shown);
  const valueNote = searchView.sort === "value" && shown.length
    ? `<p class="value-note" role="note">${icon("star")}<span><strong>How we score value:</strong> 50% customer ratings, 30% price against similar products in these results, 20% checked discount. Ratings from only a few people count for less, and products with fewer than 10 ratings come last.</span></p>`
    : "";
  const left = shown.length - visible.length;
  const more = left > 0
    ? `<div class="show-more"><p class="muted">Showing ${visible.length} of ${shown.length}</p><button type="button" class="button button-secondary" data-show-more>Show ${Math.min(left, SEARCH_PAGE_SIZE)} more</button></div>`
    : "";
  results.innerHTML = shown.length
    ? `${nearMatch}${valueNote}<div class="product-grid">${visible.map(view => renderProductCard(view, labels.get(view))).join("")}</div>${more}${relatedHtml}`
    : emptyState({
        iconName: "filter",
        title: "No products match these filters",
        text: "Remove a filter or widen the price range.",
        action: `<button type="button" class="button button-secondary" data-clear-filters>Clear all filters</button>`,
      }) + relatedHtml;
}

function ratingHtml(view) {
  if (!view.rating) return `<p class="card-rating is-empty" aria-hidden="true"></p>`;
  const value = view.rating.toFixed(1);
  const count = view.ratingCount ? Number(view.ratingCount).toLocaleString("en-IN") : "";
  const label = `Rated ${value} out of 5${count ? ` from ${count} ratings` : ""}`;
  return `<p class="card-rating"><span class="visually-hidden">${label}</span><span class="rating-pill${view.rating < 3 ? " is-low" : ""}" aria-hidden="true">${value}${icon("star")}</span>${count ? `<span class="rating-count" aria-hidden="true">(${count})</span>` : ""}</p>`;
}

function offerRow(offer, isBest) {
  const url = safeExternalUrl(offer.url);
  const productId = Number(offer.product_id);
  const stock = stockLabel(offer.availability);
  const store = storeLabels[offer.platform] || offer.platform;
  const tracking = url ? `data-product-name="${escapeHtml(offer.name)}" data-search-query="${escapeHtml(activeSearchQuery)}" data-brand="${escapeHtml(offer.brand || "")}" data-category="${escapeHtml(offer.category || "")}" data-platform="${escapeHtml(offer.platform)}"` : "";
  return `
    <li class="compare-row${isBest ? " is-best" : ""}">
      ${storeLogoLink(offer.platform, "compare-store")}
      <span class="compare-price${offer.selling_price == null ? " is-unavailable" : ""}">${offer.selling_price == null ? "No price" : formatPrice(offer.selling_price)}</span>
      <span class="compare-meta">${[isBest ? "Lowest" : "", stock ? `<span class="${stock.out ? "stock-out" : ""}">${escapeHtml(stock.text)}</span>` : "", offer.delivery ? escapeHtml(offer.delivery) : ""].filter(Boolean).join(" · ")}</span>
      <span class="compare-links">
        ${url ? `<a class="offer-link" href="${url}" target="_blank" rel="noopener noreferrer" ${tracking}>View${icon("arrow-up-right")}<span class="visually-hidden"> at ${escapeHtml(store)} (opens in a new tab)</span></a>` : ""}
      </span>
    </li>`;
}

// ---------- Price check: is the discount real, and is now a good time to buy? ----------

// A small tag for cards, only when NEXBUY had something to check the discount against.
function checkTag(check, productId, name) {
  if (!check || !(check.verdict === "confirmed" || check.verdict === "smaller")) return "";
  const smaller = check.verdict === "smaller";
  return `<a class="check-tag${smaller ? " is-warn" : ""}" href="/price-history.html?id=${Number(productId)}">${icon(smaller ? "alert-circle" : "shield-check")}${smaller ? `Checked: ${check.checked}% off` : "MRP checked"}<span class="visually-hidden">. See the price check for ${escapeHtml(name)}</span></a>`;
}

function checkStore(platform) { return escapeHtml(storeLabels[platform] || platform || "the store"); }

function smallerReason(check) {
  const before = formatPrice(check.lowest_mrp), now = formatPrice(check.mrp);
  return check.lowest_mrp_platform
    ? `${checkStore(check.lowest_mrp_platform)} shows an MRP of ${before} for the same product; here it is ${now}.`
    : `The MRP shown was ${before} on ${escapeHtml(formatDate(check.lowest_mrp_at))}. When we last looked, it was ${now}.`;
}

function discountVerdict(check) {
  const days = `${check.days} ${check.days === 1 ? "day" : "days"}`;
  if (check.verdict === "smaller") return {
    tone: "is-warn", icon: "alert-circle",
    title: check.checked > 0 ? `${check.checked}% off, not ${check.claimed}%` : `No real saving, though it says ${check.claimed}% off`,
    text: `${smallerReason(check)} We measure the discount from the lower MRP.`,
  };
  if (check.verdict === "confirmed") return {
    tone: "is-info", icon: "check", title: "No sign of a raised MRP",
    text: `The ${check.claimed}% is off the MRP of ${formatPrice(check.mrp)}. We found no clearly lower MRP in our prices from ${days}${check.other_stores ? ` and ${check.other_stores} other ${check.other_stores === 1 ? "store" : "stores"}` : ""}. The highest price we’ve recorded here is ${formatPrice(check.highest_price)}, so compare with that too.`,
  };
  if (check.verdict === "unchecked") return {
    tone: "", icon: "clock", title: `${check.claimed}% off, not checked yet`,
    text: "We’ve recorded this product on one day only, so there’s nothing to compare the MRP with. We can check it once we record its price on another day.",
  };
  return {tone: "", icon: "tag", title: "No discount shown", text: "The store sells this at its MRP, so there’s no discount to check."};
}

function buyAdvice(check) {
  const {action, price, at, platform, difference, product_id: otherId} = check.advice;
  const amount = formatPrice(price), date = escapeHtml(formatDate(at));
  return {
    buy: {tone: "is-good", icon: "check", title: "Good time to buy", text: `This is the lowest price we’ve recorded. It was ${amount} on ${date}.`},
    wait: {tone: "is-warn", icon: "clock", title: "Wait if you can", text: `It was ${amount} on ${date}, ${formatPrice(difference)} less than now. Save it to your Watchlist and set that as your target.`, watch: true},
    switch: {tone: "is-warn", icon: "store", title: `Cheaper on ${checkStore(platform)}`, text: `The same product was ${amount} there on ${date}, ${formatPrice(difference)} less.`, link: `/price-history.html?id=${Number(otherId)}`, linkText: `See the ${checkStore(platform)} price`},
    steady: {tone: "", icon: "check", title: "No need to rush", text: `The price was about the same on the ${check.days} days we recorded it (within 1%).`},
    early: {tone: "", icon: "clock", title: "Too early to say", text: "We need prices from at least two days before we can tell you whether to buy or wait."},
    stale: {tone: "", icon: "clock", title: "Check the store first", text: "Our last price is more than 30 days old, so it may have changed."},
    out_of_stock: {tone: "", icon: "package", title: "Out of stock", text: "The store had none left when we last checked."},
  }[action];
}

function renderPriceCheck(check, productId) {
  if (!check) return "";
  const cell = (label, verdict) => !verdict ? "" : `
        <div class="check-cell ${verdict.tone}">
          <span class="check-icon">${icon(verdict.icon)}</span>
          <div>
            <p class="stat-label">${label}</p>
            <h4>${verdict.title}</h4>
            <p>${verdict.text}</p>
            ${verdict.link ? `<a class="text-link" href="${verdict.link}">${verdict.linkText} ${icon("arrow-right")}</a>` : ""}
            ${verdict.watch ? `<button type="button" class="button button-secondary" data-product-action="wishlist" data-product-id="${Number(productId)}">${icon("bookmark")}Save to Watchlist</button>` : ""}
          </div>
        </div>`;
  return `
    <section class="price-check" aria-labelledby="priceCheckTitle">
      <h3 id="priceCheckTitle" class="history-subtitle">NEXBUY price check</h3>
      <div class="check-grid">${cell("Is the discount real?", discountVerdict(check))}${cell("Buy now or wait?", buyAdvice(check))}
      </div>
      <p class="check-note">Based only on prices NEXBUY has recorded. It looks back; it doesn’t predict future prices.</p>
    </section>`;
}

async function loadPriceCheckSection() {
  const section = document.getElementById("priceCheckSection");
  if (!section) return;
  try {
    const response = await fetchAgain("/api/price-check");
    const data = await readJson(response);
    if (!response.ok || !data.examples || !data.examples.length) {
      section.hidden = true;
      return;
    }
    document.getElementById("priceCheckExamples").innerHTML = data.examples.map(item => {
      const imageUrl = safeExternalUrl(item.image_url);
      return `
        <li><a class="check-example" href="/price-history.html?id=${Number(item.product_id)}">
          <span class="check-example-head">
            <span class="offer-media">${imageUrl ? `<img src="${imageUrl}" alt="" loading="lazy" decoding="async">` : icon("package")}</span>
            <span class="check-example-name" title="${escapeHtml(item.name)}">${escapeHtml(item.name)}</span>
          </span>
          <span class="check-compare">
            <span><small>${checkStore(item.platform)} shows</small><s>${item.claimed}% off</s></span>
            ${icon("arrow-right")}
            <span class="is-checked"><small>We checked</small><strong>${item.checked}% off</strong></span>
          </span>
          <span class="check-example-why">${smallerReason(item)}</span>
        </a></li>`;
    }).join("");
    document.getElementById("priceCheckCount").innerHTML = `<strong>${Number(data.checked).toLocaleString("en-IN")}</strong> of ${Number(data.discounts).toLocaleString("en-IN")} discounts checked so far. <strong>${data.smaller}</strong> ${data.smaller === 1 ? "is" : "are"} smaller than shown.`;
  } catch {
    section.hidden = true;  // the rest of the home page works without this section
  }
}

function renderProductCard(view, labels = []) {
  const rep = view.group.representative || {};
  const best = view.best;
  const name = rep.name || best.name || "Product";
  const imageUrl = safeExternalUrl(best.image_url) || safeExternalUrl(rep.image_url)
    || view.offers.map(offer => safeExternalUrl(offer.image_url)).find(Boolean);
  const url = safeExternalUrl(best.url);
  const bestId = Number(best.product_id);
  const hasId = Number.isInteger(bestId) && bestId > 0;
  const bestStore = storeLabels[best.platform] || best.platform || "the store";
  const basketIds = view.groupIds && view.groupIds.length ? view.groupIds
    : view.offers.map(offer => Number(offer.product_id)).filter(id => Number.isInteger(id) && id > 0);
  const tracking = url ? `data-product-name="${escapeHtml(best.name || name)}" data-search-query="${escapeHtml(activeSearchQuery)}" data-brand="${escapeHtml(best.brand || "")}" data-category="${escapeHtml(best.category || "")}" data-platform="${escapeHtml(best.platform || "")}"` : "";
  const showBrand = rep.brand && !String(name).toLowerCase().includes(String(rep.brand).toLowerCase());
  // Price alert and history are offered only for products the shopper has put in the basket.
  const inBasket = isInBasket(basketIds);
  // Where else the same product is sold, so one card per store still compares prices.
  const cheaperElsewhere = (view.others || []).filter(isBuyableOffer).sort((a, b) => a.selling_price - b.selling_price)[0];
  let storesNote = "", noteClass = "";
  if (!view.inStock && view.price != null) {
    storesNote = `Out of stock on ${escapeHtml(bestStore)}`;
    noteClass = " is-out";
  } else if (cheaperElsewhere && (view.price == null || cheaperElsewhere.selling_price < view.price)) {
    storesNote = `Cheaper on ${escapeHtml(storeLabels[cheaperElsewhere.platform] || cheaperElsewhere.platform)}: <strong>${formatPrice(cheaperElsewhere.selling_price)}</strong>`;
    noteClass = " is-elsewhere";
  } else if (cheaperElsewhere) {
    storesNote = `Lowest price of ${(view.others || []).length + 1} stores`;
    noteClass = " is-lowest";
  } else if (view.price != null) {
    storesNote = `Sold on ${escapeHtml(bestStore)}`;
  }
  return `
    <article class="product-card${view.inStock || view.price == null ? "" : " is-out"}">
      <div class="product-card-media">
        ${imageUrl ? `<img src="${imageUrl}" alt="" loading="lazy" decoding="async">` : icon("package")}
        ${view.discount >= 1 ? `<span class="card-discount">${view.discount}% off</span>` : ""}
        ${labels.length ? `<span class="card-picks">${labels.map(label => `<span class="card-pick">${label}</span>`).join(" ")}</span>` : ""}
      </div>
      <div class="product-card-body">
        <div class="card-stores"><span class="visually-hidden">Sold on </span>${view.stores.map(store => storeLogoLink(store, "card-store")).join("")}</div>
        ${showBrand ? `<p class="card-brand">${escapeHtml(rep.brand)}</p>` : ""}
        <h3 class="card-title" title="${escapeHtml(name)}">${escapeHtml(name)}</h3>
        ${rep.quantity ? `<p class="card-quantity">${escapeHtml(rep.quantity)}</p>` : ""}
        ${ratingHtml(view)}
        <p class="card-price">${view.price == null ? `<strong class="is-unavailable">Price unavailable</strong>` : `<strong>${formatPrice(view.price)}</strong>${view.mrp ? `<s aria-label="MRP ${formatPrice(view.mrp)}">${formatPrice(view.mrp)}</s>` : ""}`}</p>
        ${view.unit ? `<p class="card-unit">${formatPrice(view.unit.value)} per ${view.unit.unit === "L" ? "litre" : "kg"}</p>` : ""}
        ${searchView.sort === "value" ? valueLine(view) : ""}
        ${checkTag(best.check, bestId, name)}
        ${storesNote ? `<p class="card-best${noteClass}">${storesNote}</p>` : ""}
        <div class="card-actions">
          ${url ? `<a class="button button-primary card-buy offer-link" href="${url}" target="_blank" rel="noopener noreferrer" ${tracking}>${view.price == null ? `View at ${escapeHtml(bestStore)}` : "Buy now"}<span class="visually-hidden"> on ${escapeHtml(bestStore)} (opens in a new tab)</span></a>` : `<span class="card-buy-missing">No store link</span>`}
          ${hasId ? `<button type="button" class="icon-button" data-product-action="wishlist" data-product-id="${bestId}" aria-label="Save ${escapeHtml(name)} to Watchlist" title="Save to Watchlist">${icon("bookmark")}</button>` : ""}
          ${basketIds.length ? (inBasket
            ? `<a class="icon-button is-done" href="/basket.html" aria-label="${escapeHtml(name)} is in your basket" title="In basket">${icon("cart-check")}</a>`
            : `<button type="button" class="icon-button" data-basket-add data-basket-ids="${basketIds.join(",")}" data-basket-name="${escapeHtml(name)}"${view.rating ? ` data-basket-rating="${view.rating}" data-basket-rating-count="${Number(view.ratingCount) || ""}"` : ""} aria-label="Add ${escapeHtml(name)} to basket" title="Add to basket">${icon("cart")}</button>`) : ""}
        </div>
        <details class="card-compare"${inBasket ? "" : " hidden"}>
          <summary>Price alert &amp; details</summary>
          <div class="card-compare-panel">
          <ul class="compare-list">${offerRow(best, false)}</ul>
          ${hasId ? `
          <div class="card-alert">
            <label class="price-input"><span aria-hidden="true">₹</span><input type="number" min="0.01" max="10000000" step="0.01" inputmode="decimal" placeholder="Target price" data-alert-target="${bestId}"${view.price != null ? ` data-current-price="${view.price}"` : ""} aria-label="Alert me when ${escapeHtml(bestStore)}’s price for ${escapeHtml(name)} reaches"></label>
            <button type="button" class="product-action-button" data-product-action="alert" data-product-id="${bestId}">${icon("bell")}Set alert</button>
          </div>
          <p class="card-alert-note">${view.price != null ? `Now ${formatPrice(view.price)} on ${escapeHtml(bestStore)}. Set a lower target and we’ll tell you when it’s reached.` : `Alert for the ${escapeHtml(bestStore)} listing.`}</p>` : ""}
          </div>
        </details>
      </div>
    </article>`;
}

// "Price alert & details" opens as a floating panel: one at a time, closed by Esc or a click outside.
function setupCardPanels() {
  document.addEventListener("toggle", event => {
    const opened = event.target;
    if (!(opened instanceof HTMLDetailsElement) || !opened.classList.contains("card-compare") || !opened.open) return;
    document.querySelectorAll("details.card-compare[open]").forEach(other => { if (other !== opened) other.open = false; });
    const panel = opened.querySelector(".card-compare-panel");
    if (panel && panel.scrollIntoView) panel.scrollIntoView({block: "nearest", behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth"});
  }, true);
  document.addEventListener("click", event => {
    const target = event.target instanceof Element ? event.target : null;
    document.querySelectorAll("details.card-compare[open]").forEach(open => { if (!target || !open.contains(target)) open.open = false; });
  });
  document.addEventListener("keydown", event => {
    if (event.key !== "Escape") return;
    const open = document.querySelector("details.card-compare[open]");
    if (!open) return;
    open.open = false;
    open.querySelector("summary").focus();
  });
}

/* Filter panel */

function filterOption(type, value, label, count, checked, extra = "") {
  return `
    <label class="filter-option">
      <input type="checkbox" data-filter="${type}" value="${escapeHtml(value)}"${checked ? " checked" : ""}>
      <span class="filter-option-label">${extra}${label}</span>
      <span class="filter-option-count">${count}</span>
    </label>`;
}

function countBy(views, keyOf) {
  const counts = new Map();
  for (const view of views) for (const key of [].concat(keyOf(view))) {
    if (!key) continue;
    counts.set(key, (counts.get(key) || 0) + 1);
  }
  return counts;
}

function renderBrandOptions() {
  const box = document.getElementById("brandOptions");
  if (!box) return;
  const f = searchView.filters;
  const labels = new Map();
  for (const view of searchView.groups) if (!labels.has(view.brand.key)) labels.set(view.brand.key, view.brand.label);
  const counts = countBy(searchView.groups, view => view.brand.key);
  const term = searchView.brandQuery.toLowerCase();
  const brands = [...counts.entries()]
    .filter(([key]) => !term || labels.get(key).toLowerCase().includes(term))
    .sort((a, b) => b[1] - a[1] || labels.get(a[0]).localeCompare(labels.get(b[0])));
  box.innerHTML = brands.length
    ? brands.map(([key, count]) => filterOption("brand", key, escapeHtml(labels.get(key)), count, f.brands.has(key))).join("")
    : `<p class="muted filter-none">No brand matches “${escapeHtml(searchView.brandQuery)}”.</p>`;
}

function renderFilterPanel() {
  const container = document.getElementById("filterGroups");
  if (!container) return;
  const views = searchView.groups;
  const f = searchView.filters;
  const prices = views.map(view => view.price).filter(price => price != null);
  const low = prices.length ? Math.floor(Math.min(...prices)) : 0;
  const high = prices.length ? Math.ceil(Math.max(...prices)) : 0;
  const storeCounts = countBy(views, view => view.stores);
  const categoryCounts = countBy(views, view => view.category);
  const ratingCount = min => views.filter(view => view.rating >= min).length;
  const discountCount = min => views.filter(view => view.discount >= min).length;
  const radio = (name, value, label, count, current) => `
    <label class="filter-option">
      <input type="radio" name="${name}" data-filter="${name}" value="${value}"${current === value ? " checked" : ""}>
      <span class="filter-option-label">${label}</span>
      ${count == null ? "" : `<span class="filter-option-count">${count}</span>`}
    </label>`;
  container.innerHTML = `
    <fieldset class="filter-group">
      <legend>Price range</legend>
      <div class="price-range">
        <label><span>Min price</span><input type="number" inputmode="numeric" min="0" step="1" id="filterMinPrice" placeholder="${low}" value="${f.minPrice ?? ""}"></label>
        <label><span>Max price</span><input type="number" inputmode="numeric" min="0" step="1" id="filterMaxPrice" placeholder="${high}" value="${f.maxPrice ?? ""}"></label>
      </div>
      <p class="filter-hint">${prices.length ? `Range: ${formatPrice(low)} – ${formatPrice(high)}` : "No prices in these results"}</p>
    </fieldset>
    <fieldset class="filter-group">
      <legend>Stores</legend>
      ${supportedStores.filter(store => storeCounts.has(store)).map(store => filterOption("store", store, escapeHtml(storeLabels[store] || store), storeCounts.get(store), f.stores.has(store),
        storeLogoPaths[store.toLowerCase()] && store !== "Amazon" ? `<img src="${storeLogoPaths[store.toLowerCase()]}" alt="" decoding="async">` : "")).join("")}
    </fieldset>
    <fieldset class="filter-group">
      <legend>Brands</legend>
      <label class="filter-search"><span class="visually-hidden">Search brands</span>${icon("search")}<input type="search" id="brandSearch" placeholder="Search brands" autocomplete="off" value="${escapeHtml(searchView.brandQuery)}"></label>
      <div class="filter-scroll" id="brandOptions"></div>
    </fieldset>
    ${categoryCounts.size ? `
    <fieldset class="filter-group">
      <legend>Categories</legend>
      <div class="filter-scroll">${[...categoryCounts.entries()].sort((a, b) => b[1] - a[1]).map(([key, count]) => filterOption("category", key, escapeHtml(key), count, f.categories.has(key))).join("")}</div>
    </fieldset>` : ""}
    ${ratingCount(3) || f.minRating ? `
    <fieldset class="filter-group">
      <legend>Customer rating</legend>
      ${radio("rating", "0", "Any rating", null, String(f.minRating))}
      ${[4, 3].filter(min => ratingCount(min) || f.minRating === min).map(min => radio("rating", String(min), `${min}${icon("star", "inline-star")} &amp; above`, ratingCount(min), String(f.minRating))).join("")}
    </fieldset>` : ""}
    ${discountCount(10) || f.minDiscount ? `
    <fieldset class="filter-group">
      <legend>Discount</legend>
      ${radio("discount", "0", "Any discount", null, String(f.minDiscount))}
      ${[10, 25, 50].filter(min => discountCount(min) || f.minDiscount === min).map(min => radio("discount", String(min), `${min}% or more`, discountCount(min), String(f.minDiscount))).join("")}
    </fieldset>` : ""}
    <fieldset class="filter-group">
      <legend>Availability</legend>
      <label class="filter-option">
        <input type="checkbox" data-filter="stock"${f.inStock ? " checked" : ""}>
        <span class="filter-option-label">In stock only</span>
        <span class="filter-option-count">${views.filter(view => view.inStock).length}</span>
      </label>
    </fieldset>`;
  // Sorting by rating means nothing when no result has a rating yet.
  const ratingSort = document.querySelector('#sortSelect option[value="rating"]');
  if (ratingSort) ratingSort.hidden = !ratingCount(0.1) && document.getElementById("sortSelect").value !== "rating";
  // "Price per kg" is offered only when a result has one; another search may have none. The same for "Best value".
  const sortSelect = document.getElementById("sortSelect");
  const valueSort = sortSelect && sortSelect.querySelector('option[value="value"]');
  if (valueSort) {
    valueSort.hidden = valueSort.disabled = !views.some(view => view.value);
    if (valueSort.hidden && searchView.sort === "value") searchView.sort = sortSelect.value = "relevance";
  }
  const unitSort = sortSelect && sortSelect.querySelector('option[value="unit"]');
  if (unitSort) {
    unitSort.hidden = unitSort.disabled = !views.some(view => view.unit);
    if (unitSort.hidden && searchView.sort === "unit") searchView.sort = sortSelect.value = "relevance";
  }
  renderBrandOptions();
}

function setupSearchFilters() {
  const aside = document.getElementById("searchFilters");
  if (!aside) return;
  let priceTimer = null;
  aside.addEventListener("change", event => {
    const input = event.target;
    if (!(input instanceof HTMLInputElement) || !searchView.filters) return;
    const f = searchView.filters;
    const toggle = (set, value) => input.checked ? set.add(value) : set.delete(value);
    switch (input.dataset.filter) {
      case "store": toggle(f.stores, input.value); break;
      case "brand": toggle(f.brands, input.value); break;
      case "category": toggle(f.categories, input.value); break;
      case "rating": f.minRating = Number(input.value) || 0; break;
      case "discount": f.minDiscount = Number(input.value) || 0; break;
      case "stock": f.inStock = input.checked; break;
      default: return;
    }
    renderSearchGrid();
  });
  aside.addEventListener("input", event => {
    const input = event.target;
    if (!(input instanceof HTMLInputElement) || !searchView.filters) return;
    if (input.id === "brandSearch") {
      searchView.brandQuery = input.value.trim();
      renderBrandOptions();
      return;
    }
    if (input.id !== "filterMinPrice" && input.id !== "filterMaxPrice") return;
    clearTimeout(priceTimer);
    priceTimer = setTimeout(() => {
      const read = id => {
        const value = document.getElementById(id).value.trim();
        const number = Number(value);
        return value === "" || !Number.isFinite(number) || number < 0 ? null : number;
      };
      searchView.filters.minPrice = read("filterMinPrice");
      searchView.filters.maxPrice = read("filterMaxPrice");
      renderSearchGrid();
    }, 350);
  });
  const clearAll = () => {
    if (!searchView.filters) return;
    searchView.filters = emptyFilters();
    searchView.brandQuery = "";
    renderFilterPanel();
    renderSearchGrid();
  };
  document.getElementById("clearFilters")?.addEventListener("click", clearAll);
  document.getElementById("results")?.addEventListener("click", event => {
    if (event.target instanceof Element && event.target.closest("[data-clear-filters]")) clearAll();
  });
  document.getElementById("sortSelect")?.addEventListener("change", event => {
    searchView.sort = event.target.value;
    if (searchView.data) renderSearchGrid();
  });
  // On small screens the filters open as a full-screen panel over the results.
  const toggleButton = document.getElementById("filtersToggle");
  const setOpen = open => {
    aside.classList.toggle("is-open", open);
    document.body.classList.toggle("filters-open", open);
    toggleButton?.setAttribute("aria-expanded", String(open));
    if (open) document.getElementById("filtersClose")?.focus();
    else toggleButton?.focus();
  };
  toggleButton?.addEventListener("click", () => setOpen(!aside.classList.contains("is-open")));
  document.getElementById("filtersClose")?.addEventListener("click", () => setOpen(false));
  document.getElementById("filtersDone")?.addEventListener("click", () => setOpen(false));
  document.addEventListener("keydown", event => {
    if (event.key === "Escape" && aside.classList.contains("is-open")) setOpen(false);
  });
}

function skeletonGrid(count = 8) {
  const card = `<div class="product-card skeleton-product" aria-hidden="true"><span class="skeleton product-sk-media"></span><div class="product-card-body"><span class="skeleton w-40"></span><span class="skeleton w-80"></span><span class="skeleton w-80"></span><span class="skeleton price-sk"></span></div></div>`;
  return `<div class="product-grid">${card.repeat(count)}</div>`;
}

function storeLogo(platform) {
  const key = String(platform ?? "").trim().toLowerCase();
  const path = storeLogoPaths[key];
  if (!path) return escapeHtml(platform);
  if (key === "amazon") return `<img class="amazon-wordmark" src="${path}" alt="Amazon" loading="lazy" decoding="async">`;
  return `<img src="${path}" alt="" loading="lazy" decoding="async">${escapeHtml(storeLabels[platform] || platform)}`;
}

// The store’s logo and name, linked to the store’s official website when NEXBUY knows it.
function storeLogoLink(platform, className) {
  const site = storeSites[platform];
  const name = storeLabels[platform] || platform;
  if (!site) return `<span class="${className}">${storeLogo(platform)}</span>`;
  return `<a class="${className} store-site-link" href="${site}" target="_blank" rel="noopener noreferrer" title="Visit ${escapeHtml(name)}">${storeLogo(platform)}<span class="visually-hidden">: ${escapeHtml(name)} official website (opens in a new tab)</span></a>`;
}

/* ---------- Profile ---------- */

/* Shopper preferences: saved on the account, cached on this device for the search page. */
const PREFS_KEY = "nexbuy_prefs";
const DEFAULT_PREFS = {avatar_color: "blue", preferred_stores: [], default_sort: "relevance", in_stock_only: false, city: "Bengaluru"};
const AVATAR_COLORS = [["blue", "Blue"], ["violet", "Violet"], ["green", "Green"], ["amber", "Amber"], ["rose", "Rose"], ["slate", "Slate"]];
const SORT_LABELS = {relevance: "Relevance", value: "Best value", "price-asc": "Price: low to high", "price-desc": "Price: high to low", rating: "Customer rating", discount: "Biggest discount"};
const GENDER_LABELS = {male: "Male", female: "Female", non_binary: "Non-binary", prefer_not_to_say: "Prefer not to say"};

function cachedPrefs() {
  try { return {...DEFAULT_PREFS, ...JSON.parse(localStorage.getItem(PREFS_KEY) || "{}")}; } catch { return {...DEFAULT_PREFS}; }
}
function cachePrefs(prefs) { localStorage.setItem(PREFS_KEY, JSON.stringify({...DEFAULT_PREFS, ...prefs})); }

// On the search page, make sure this account’s preferences are on this device.
async function ensurePrefs() {
  if (!token || (localStorage.getItem(PREFS_KEY) || "").includes('"city"')) return;  // saved before cities existed: ask again
  try {
    const response = await fetch("/api/auth/me", {headers: authHeader});
    if (response.ok) cachePrefs((await response.json()).preferences || {});
  } catch {
    // offline: search without preferences
  }
}

/* ---------- City ---------- */

// "Blinkit and Zepto prices for Chennai", with the way to change it.
function renderCityLine(id, city) {
  const line = document.getElementById(id);
  if (!line) return;
  const link = token
    ? '<a class="text-link" href="/profile.html#shopping">Change city</a>'
    : `<a class="text-link" href="/login.html?next=${encodeURIComponent(location.pathname + location.search)}">Sign in to use your city</a>`;
  line.innerHTML = `${icon("map-pin")}<span>Blinkit and Zepto prices for <strong>${escapeHtml(city || DEFAULT_PREFS.city)}</strong></span>${link}`;
  line.hidden = false;
}

// A typed city is checked when the shopper leaves the box: the place found, or the closest names to pick from.
function setupCityField(input) {
  const hint = input && document.getElementById(`${input.id}-hint`);
  if (!hint) return;
  const usual = hint.textContent;
  let latest = 0;
  const check = async () => {
    const typed = input.value.trim();
    const request = ++latest;
    hint.classList.remove("is-error");
    if (!typed) { hint.textContent = usual; return; }
    try {
      const response = await fetch(`/api/cities?${new URLSearchParams({q: typed})}`);
      const data = await readJson(response);
      if (!response.ok || request !== latest) return;
      if (data.city) {
        hint.innerHTML = `${icon("check")}<span>${escapeHtml(data.city.name)}, ${escapeHtml(data.city.state)}</span>`;
        return;
      }
      hint.classList.add("is-error");
      hint.innerHTML = data.suggestions.length
        ? `<span>We don’t know “${escapeHtml(typed)}”. Did you mean</span>${data.suggestions.map(city =>
          `<button type="button" class="city-suggestion" data-city="${escapeHtml(city.label)}">${escapeHtml(city.name)}, ${escapeHtml(city.state)}</button>`).join("")}`
        : `<span>We don’t know “${escapeHtml(typed)}”. Enter the nearest bigger city.</span>`;
    } catch {
      hint.textContent = usual;  // offline: the city is checked again when the form is sent
    }
  };
  input.addEventListener("change", () => void check());
  hint.addEventListener("click", event => {
    const button = event.target instanceof Element ? event.target.closest("[data-city]") : null;
    if (!button) return;
    input.value = button.dataset.city;
    input.focus();
    void check();
  });
}

function timeAgo(value) {
  const then = new Date(value).getTime();
  if (!then) return "";
  const minutes = Math.round((Date.now() - then) / 60000);
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${hours} ${hours === 1 ? "hour" : "hours"} ago`;
  const days = Math.round(hours / 24);
  return days < 30 ? `${days} ${days === 1 ? "day" : "days"} ago` : formatDate(value);
}

const profileState = {user: null, summary: null};
const PROFILE_TABS = [["details", "Profile", "user"], ["shopping", "Shopping", "cart"], ["security", "Security", "lock"], ["data", "Your data", "shield-check"]];

async function loadProfile() {
  const status = document.getElementById("profileStatus");
  if (!status || !token) return;
  status.innerHTML = `<div class="panel profile-hero is-loading"><span class="skeleton avatar-sk"></span><div><span class="skeleton w-40"></span><span class="skeleton w-80"></span></div></div>`;
  try {
    const [meResponse, summaryResponse] = await Promise.all([
      fetch("/api/auth/me", {headers: authHeader}),
      fetch("/api/auth/me/summary", {headers: authHeader}),
    ]);
    if (meResponse.status === 401 || summaryResponse.status === 401) return expireSession();
    if (!meResponse.ok) throw new Error("Your profile could not be loaded. Please try again.");
    profileState.user = await meResponse.json();
    profileState.summary = summaryResponse.ok ? await summaryResponse.json() : null;
    cachePrefs(profileState.user.preferences || {});
    renderProfile();
  } catch (error) {
    status.innerHTML = emptyState({
      tone: "error",
      title: "We couldn’t load your profile",
      text: error.message,
      action: `<a class="button button-primary" href="/login.html">Sign in again ${icon("arrow-right")}</a>`,
    });
  }
}

function profileHeroHtml(user, summary) {
  const prefs = {...DEFAULT_PREFS, ...(user.preferences || {})};
  const initial = String(user.name || user.email || "?").trim().charAt(0).toUpperCase();
  const number = value => Number(value || 0).toLocaleString("en-IN");
  const stat = (href, iconName, tone, value, label) => `
        <a class="profile-stat" href="${href}"><span class="feature-icon ${tone}">${icon(iconName)}</span><span><strong>${number(value)}</strong><span>${label}</span></span></a>`;
  const chips = [
    user.member_since ? `<span class="profile-chip">${icon("clock")}Member since ${escapeHtml(new Date(user.member_since).toLocaleDateString("en-IN", {month: "long", year: "numeric"}))}</span>` : "",
    `<span class="profile-chip${user.role === "admin" ? " is-admin" : ""}">${icon("shield-check")}${user.role === "admin" ? "Administrator" : "Shopper"}</span>`,
    summary && summary.last_search_at ? `<span class="profile-chip">${icon("search")}Last search ${escapeHtml(timeAgo(summary.last_search_at))}</span>` : "",
  ].join("");
  return `
    <section class="panel profile-hero avatar-${escapeHtml(prefs.avatar_color)}" aria-labelledby="profileName">
      <div class="profile-hero-top">
        <span class="profile-avatar" aria-hidden="true">${escapeHtml(initial)}</span>
        <div class="profile-identity">
          <h2 id="profileName">${escapeHtml(user.name)}</h2>
          <p class="profile-email">${escapeHtml(user.email)}</p>
          <div class="profile-chips">${chips}</div>
        </div>
        <div class="profile-hero-actions">
          ${user.role === "admin" ? `<a class="button button-secondary" href="/admin.html">${icon("bar-chart")}Admin dashboard</a>` : ""}
          <button type="button" class="button button-secondary" data-sign-out>${icon("log-out")}Sign out</button>
        </div>
      </div>
      ${summary ? `
      <div class="profile-stats">
        ${stat("/wishlist.html", "bookmark", "", summary.watchlist, "On your watchlist")}
        ${stat("/wishlist.html", "bell", "tone-amber", summary.active_alerts, "Active price alerts")}
        ${stat("/wishlist.html", "check", "tone-green", summary.alerts_reached, "Alerts that hit target")}
        ${stat("/search.html", "search", "tone-slate", summary.searches, "Searches")}
      </div>` : ""}
    </section>`;
}

function detailsPanelHtml(user) {
  const prefs = {...DEFAULT_PREFS, ...(user.preferences || {})};
  const genders = Object.entries(GENDER_LABELS)
    .map(([value, label]) => `<option value="${value}" ${user.gender === value ? "selected" : ""}>${label}</option>`).join("");
  const swatches = AVATAR_COLORS.map(([value, label]) => `
          <label class="swatch avatar-${value}">
            <input type="radio" name="avatar_color" value="${value}"${prefs.avatar_color === value ? " checked" : ""}>
            <span class="swatch-dot" aria-hidden="true">${icon("check")}</span><span class="visually-hidden">${label}</span>
          </label>`).join("");
  return `
      <form id="profileForm" class="settings-form" novalidate>
        <div class="settings-head"><h3>Personal details</h3><p class="muted">Age and gender preference shape your recommendations. Your email can’t be changed.</p></div>
        <p id="profileFormStatus" class="form-status" role="alert"></p>
        <div class="field-row three">
          <div class="field"><label for="profileNameInput">Full name</label>
            <input id="profileNameInput" name="name" autocomplete="name" required minlength="2" maxlength="120" value="${escapeHtml(user.name)}"></div>
          <div class="field"><label for="profileAge">Age</label>
            <input id="profileAge" name="age" type="number" min="13" max="100" inputmode="numeric" required value="${escapeHtml(user.age ?? "")}"></div>
          <div class="field"><label for="profileGender">Gender preference</label>
            <select id="profileGender" name="gender" required><option value="">Select</option>${genders}</select></div>
        </div>
        <div class="form-actions"><button type="submit" class="button button-primary">Save details</button></div>
      </form>
      <div class="settings-form avatar-picker" id="avatarPicker" role="radiogroup" aria-labelledby="avatarPickerTitle" aria-describedby="avatarPickerHint">
        <div class="settings-head"><h3 id="avatarPickerTitle">Profile colour</h3>
          <p class="muted" id="avatarPickerHint">Colours your initial and the banner on this page. Saved as soon as you pick one.</p></div>
        <div class="swatches">${swatches}</div>
      </div>`;
}

function shoppingPanelHtml(user) {
  const prefs = {...DEFAULT_PREFS, ...(user.preferences || {})};
  const picked = new Set(prefs.preferred_stores || []);
  const stores = supportedStores.map(store => {
    const logo = storeLogoPaths[store.toLowerCase()];
    return `
          <label class="store-choice">
            <input type="checkbox" name="preferred_stores" value="${store}"${picked.has(store) ? " checked" : ""}>
            <span class="store-choice-box">${logo ? `<img src="${logo}" alt="" decoding="async">` : ""}${escapeHtml(storeLabels[store])}<span class="store-choice-check" aria-hidden="true">${icon("check")}</span></span>
          </label>`;
  }).join("");
  const sorts = Object.entries(SORT_LABELS)
    .map(([value, label]) => `<option value="${value}"${prefs.default_sort === value ? " selected" : ""}>${label}</option>`).join("");
  return `
      <form id="shoppingForm" class="settings-form">
        <div class="settings-head"><h3>Search results</h3><p class="muted">Applied to every search you make while signed in. You can still change the filters on the results page.</p></div>
        <p id="shoppingFormStatus" class="form-status" role="alert"></p>
        <div class="field-row two">
          <div class="field"><label for="prefCity">Your city</label>
            <input id="prefCity" name="city" autocomplete="address-level2" required maxlength="120" value="${escapeHtml(prefs.city)}" aria-describedby="prefCity-hint">
            <p class="field-hint city-hint" id="prefCity-hint" role="status">Blinkit and Zepto prices differ by city, so you see the ones for yours.</p></div>
        </div>
        <fieldset class="settings-group">
          <legend>Stores to show first</legend>
          <p class="muted">Pick the stores you shop at. Leave all unticked to see every store.</p>
          <div class="store-choices">${stores}</div>
        </fieldset>
        <div class="field-row two">
          <div class="field"><label for="prefSort">Sort results by</label><select id="prefSort" name="default_sort">${sorts}</select></div>
          <div class="field toggle-field">
            <span class="toggle-label" id="prefStockLabel">Hide out-of-stock offers</span>
            <button type="button" class="switch" role="switch" id="prefStock" aria-checked="${Boolean(prefs.in_stock_only)}" aria-labelledby="prefStockLabel">
              <span class="switch-track" aria-hidden="true"><span class="switch-thumb"></span></span>
              <span class="switch-state" aria-hidden="true">${prefs.in_stock_only ? "On" : "Off"}</span>
            </button>
          </div>
        </div>
        <div class="form-actions"><button type="submit" class="button button-primary">Save shopping preferences</button></div>
      </form>`;
}

function securityPanelHtml() {
  return `
      <form id="passwordForm" class="settings-form" novalidate>
        <div class="settings-head"><h3>Change password</h3><p class="muted">Use at least 8 characters. You’ll stay signed in on this device.</p></div>
        <p id="passwordFormStatus" class="form-status" role="alert"></p>
        <input type="text" name="username" autocomplete="username" value="${escapeHtml(profileState.user.email)}" hidden>
        <div class="field-row three">
          <div class="field"><label for="currentPassword">Current password</label>
            <input id="currentPassword" name="current_password" type="password" autocomplete="current-password" required maxlength="128"></div>
          <div class="field"><label for="newPassword">New password</label>
            <input id="newPassword" name="new_password" type="password" autocomplete="new-password" required minlength="8" maxlength="128" aria-describedby="passwordHint"></div>
          <div class="field"><label for="confirmPassword">Confirm new password</label>
            <input id="confirmPassword" name="confirm_password" type="password" autocomplete="new-password" required minlength="8" maxlength="128"></div>
        </div>
        <p class="password-hint muted" id="passwordHint" aria-live="polite"></p>
        <div class="form-actions"><button type="submit" class="button button-primary">Update password</button></div>
      </form>`;
}

function dataPanelHtml(summary) {
  const searches = summary ? Number(summary.searches) : 0;
  const clicks = summary ? Number(summary.product_clicks) : 0;
  return `
      <div class="settings-form">
        <div class="settings-head"><h3>Search & click history</h3>
          <p class="muted">NEXBUY uses your ${searches.toLocaleString("en-IN")} ${searches === 1 ? "search" : "searches"} and ${clicks.toLocaleString("en-IN")} product ${clicks === 1 ? "click" : "clicks"} to personalise recommendations. Clearing them resets those suggestions; your watchlist and alerts stay.</p></div>
        <div class="form-actions"><button type="button" class="button button-secondary" data-clear-history${searches + clicks ? "" : " disabled"}>${icon("trash")}Clear history</button></div>
      </div>
      <form id="deleteAccountForm" class="settings-form danger-zone" novalidate>
        <div class="settings-head"><h3>Delete account</h3>
          <p class="muted">Removes your account, watchlist, price alerts and preferences for good. This can’t be undone.</p></div>
        <p id="deleteFormStatus" class="form-status" role="alert"></p>
        <input type="text" name="username" autocomplete="username" value="${escapeHtml(profileState.user.email)}" hidden>
        <div class="field danger-field"><label for="deletePassword">Enter your password to confirm</label>
          <input id="deletePassword" name="password" type="password" autocomplete="current-password" required maxlength="128"></div>
        <div class="form-actions"><button type="submit" class="button button-danger">${icon("trash")}Delete my account</button></div>
      </form>`;
}

function renderProfile() {
  const status = document.getElementById("profileStatus");
  const {user, summary} = profileState;
  const current = PROFILE_TABS.some(([id]) => `#${id}` === location.hash) ? location.hash.slice(1) : "details";
  const panels = {details: detailsPanelHtml(user), shopping: shoppingPanelHtml(user), security: securityPanelHtml(), data: dataPanelHtml(summary)};
  status.innerHTML = `
    ${profileHeroHtml(user, summary)}
    <div class="panel settings-card">
      <div class="settings-tabs" role="tablist" aria-label="Account settings">
        ${PROFILE_TABS.map(([id, label, iconName]) => `<button type="button" role="tab" id="tab-${id}" aria-controls="panel-${id}" aria-selected="${id === current}" tabindex="${id === current ? 0 : -1}" data-tab="${id}">${icon(iconName)}${label}</button>`).join("")}
      </div>
      ${PROFILE_TABS.map(([id]) => `<div class="settings-panel" role="tabpanel" id="panel-${id}" aria-labelledby="tab-${id}" tabindex="0"${id === current ? "" : " hidden"}>${panels[id]}</div>`).join("")}
    </div>`;
  setupProfileForms();
}

function selectProfileTab(id, focus = false) {
  for (const tab of document.querySelectorAll("[data-tab]")) {
    const on = tab.dataset.tab === id;
    tab.setAttribute("aria-selected", String(on));
    tab.tabIndex = on ? 0 : -1;
    document.getElementById(`panel-${tab.dataset.tab}`).hidden = !on;
    if (on && focus) tab.focus();
  }
  history.replaceState(null, "", `#${id}`);
}

async function profileRequest(url, method, body) {
  const response = await fetch(url, {
    method,
    headers: {...authHeader, ...(body ? {"Content-Type": "application/json"} : {})},
    ...(body ? {body: JSON.stringify(body)} : {}),
  });
  if (response.status === 401) { expireSession(); throw new Error("Please sign in again."); }
  const data = await readJson(response);
  if (!response.ok) throw new Error(apiErrorMessage(data, "That change could not be saved."));
  return data;
}

function formStatus(id) {
  const box = document.getElementById(id);
  return message => {
    box.className = message ? "form-status is-error" : "form-status";
    box.innerHTML = message ? `${icon("alert-circle")}<span>${escapeHtml(message)}</span>` : "";
  };
}

async function savePrefs(changes) {
  const prefs = await profileRequest("/api/auth/me/preferences", "PATCH", changes);
  profileState.user.preferences = prefs;
  cachePrefs(prefs);
  return prefs;
}

function setupProfileForms() {
  const tabs = document.querySelector(".settings-tabs");
  tabs.addEventListener("click", event => {
    const tab = event.target instanceof Element ? event.target.closest("[data-tab]") : null;
    if (tab) selectProfileTab(tab.dataset.tab);
  });
  tabs.addEventListener("keydown", event => {
    const ids = PROFILE_TABS.map(([id]) => id);
    const at = ids.indexOf(document.activeElement?.dataset?.tab);
    if (at < 0) return;
    const next = {ArrowRight: at + 1, ArrowLeft: at - 1, Home: 0, End: ids.length - 1}[event.key];
    if (next === undefined) return;
    event.preventDefault();
    selectProfileTab(ids[(next + ids.length) % ids.length], true);
  });

  document.getElementById("profileForm").addEventListener("submit", async event => {
    event.preventDefault();
    const form = event.currentTarget;
    const setStatus = formStatus("profileFormStatus");
    const button = form.querySelector("button[type='submit']");
    if (!form.reportValidity()) return;
    const data = Object.fromEntries(new FormData(form));
    const payload = {name: String(data.name).trim(), age: Number(data.age), gender: data.gender};
    if (payload.name.length < 2) return setStatus("Enter your name (at least 2 characters).");
    setStatus("");
    setButtonBusy(button, true, "Saving…");
    try {
      const updated = await profileRequest("/api/auth/me", "PATCH", payload);
      profileState.user = {...profileState.user, ...updated};
      renderProfile();
      selectProfileTab("details");
      showToast("Your details have been updated.", "success");
    } catch (error) {
      setStatus(error.message);
      setButtonBusy(button, false);
    }
  });

  document.getElementById("avatarPicker").addEventListener("change", async event => {
    const input = event.target;
    if (!(input instanceof HTMLInputElement) || input.name !== "avatar_color") return;
    const hero = document.querySelector(".profile-hero");
    const before = [...hero.classList].find(name => name.startsWith("avatar-"));
    hero.classList.replace(before, `avatar-${input.value}`);
    try {
      await savePrefs({avatar_color: input.value});
      showToast("Profile colour saved.", "success");
    } catch (error) {
      hero.classList.replace(`avatar-${input.value}`, before);
      showToast(error.message, "error");
    }
  });

  setupCityField(document.getElementById("prefCity"));
  const stock = document.getElementById("prefStock");
  stock.addEventListener("click", () => {
    const on = stock.getAttribute("aria-checked") !== "true";
    stock.setAttribute("aria-checked", String(on));
    stock.querySelector(".switch-state").textContent = on ? "On" : "Off";
  });
  document.getElementById("shoppingForm").addEventListener("submit", async event => {
    event.preventDefault();
    const form = event.currentTarget;
    const setStatus = formStatus("shoppingFormStatus");
    const button = form.querySelector("button[type='submit']");
    setStatus("");
    setButtonBusy(button, true, "Saving…");
    try {
      await savePrefs({
        city: form.elements.city.value.trim(),
        preferred_stores: [...form.querySelectorAll("input[name='preferred_stores']:checked")].map(input => input.value),
        default_sort: form.elements.default_sort.value,
        in_stock_only: stock.getAttribute("aria-checked") === "true",
      });
      form.elements.city.value = cachedPrefs().city;  // "Madras" is saved as Chennai
      showToast("Shopping preferences saved. They apply to your next search.", "success");
    } catch (error) {
      setStatus(error.message);
    } finally {
      setButtonBusy(button, false);
    }
  });

  const passwordForm = document.getElementById("passwordForm");
  const hint = document.getElementById("passwordHint");
  const updateHint = () => {
    const value = passwordForm.elements.new_password.value;
    const confirm = passwordForm.elements.confirm_password.value;
    hint.textContent = !value ? "" : value.length < 8 ? `${8 - value.length} more ${8 - value.length === 1 ? "character" : "characters"} needed.`
      : confirm && confirm !== value ? "The two new passwords don’t match yet." : confirm ? "Passwords match." : "Long enough.";
  };
  passwordForm.addEventListener("input", updateHint);
  passwordForm.addEventListener("submit", async event => {
    event.preventDefault();
    const setStatus = formStatus("passwordFormStatus");
    const button = passwordForm.querySelector("button[type='submit']");
    const data = Object.fromEntries(new FormData(passwordForm));
    if (!data.current_password) return setStatus("Enter your current password.");
    if (String(data.new_password).length < 8) return setStatus("Your new password needs at least 8 characters.");
    if (data.new_password !== data.confirm_password) return setStatus("The two new passwords don’t match.");
    setStatus("");
    setButtonBusy(button, true, "Updating…");
    try {
      const changed = await profileRequest("/api/auth/me/password", "POST", {current_password: data.current_password, new_password: data.new_password});
      if (changed && typeof changed.access_token === "string") useToken(changed.access_token);  // older sign-ins stop working
      passwordForm.reset();
      hint.textContent = "";
      showToast("Your password has been changed. Other devices have been signed out.", "success");
    } catch (error) {
      setStatus(error.message);
    } finally {
      setButtonBusy(button, false);
    }
  });

  document.querySelector("[data-clear-history]").addEventListener("click", async event => {
    const button = event.currentTarget;
    if (!confirm("Clear your search and click history? Your recommendations will start fresh.")) return;
    setButtonBusy(button, true, "Clearing…");
    try {
      await profileRequest("/api/auth/me/history", "DELETE");
      showToast("Your search and click history has been cleared.", "success");
      await loadProfile();
      selectProfileTab("data");
    } catch (error) {
      showToast(error.message, "error");
      setButtonBusy(button, false);
    }
  });

  document.getElementById("deleteAccountForm").addEventListener("submit", async event => {
    event.preventDefault();
    const form = event.currentTarget;
    const setStatus = formStatus("deleteFormStatus");
    const button = form.querySelector("button[type='submit']");
    const password = form.elements.password.value;
    if (!password) return setStatus("Enter your password to confirm.");
    if (!confirm("Delete your NEXBUY account for good? Your watchlist, alerts and preferences will be removed.")) return;
    setStatus("");
    setButtonBusy(button, true, "Deleting…");
    try {
      await profileRequest("/api/auth/me", "DELETE", {password});
      localStorage.removeItem("nexbuy_token");
      localStorage.removeItem(PREFS_KEY);
      location.href = "/?account=deleted";
    } catch (error) {
      setStatus(error.message);
      setButtonBusy(button, false);
    }
  });
}

// Sign-ins last 7 days. While the page is open and in use, swap the token for a fresh one
// once it is more than a day old, so regular visitors stay signed in.
function tokenExpiry(value) {
  try {
    const part = value.split(".")[1].replace(/-/g, "+").replace(/_/g, "/");
    return Number(JSON.parse(atob(part)).exp) * 1000 || 0;
  } catch {
    return 0;
  }
}

function useToken(value) {
  localStorage.setItem("nexbuy_token", value);
  authHeader.Authorization = `Bearer ${value}`;  // requests made from this page use it at once
}

// Another tab refreshed the sign-in or changed the password: this tab carries on with the new token.
window.addEventListener("storage", event => {
  if (token && event.key === "nexbuy_token" && event.newValue) authHeader.Authorization = `Bearer ${event.newValue}`;
});

async function refreshSessionIfNeeded() {
  const current = localStorage.getItem("nexbuy_token");
  if (!current || document.visibilityState !== "visible") return;
  const left = tokenExpiry(current) - Date.now();
  if (left <= 0 || left > 6 * 24 * 60 * 60 * 1000) return;  // renewed at most once a day
  try {
    const response = await fetch("/api/auth/refresh", {method: "POST", headers: {"Authorization": `Bearer ${current}`}});
    if (!response.ok) return;
    const data = await response.json();
    if (typeof data.access_token !== "string") return;
    useToken(data.access_token);
  } catch {
    // offline: try again at the next check
  }
}

function keepSessionFresh() {
  if (!token) return;
  void refreshSessionIfNeeded();
  setInterval(() => void refreshSessionIfNeeded(), 5 * 60 * 1000);
  document.addEventListener("visibilitychange", () => void refreshSessionIfNeeded());
}

function signOut() {
  localStorage.removeItem("nexbuy_token");
  localStorage.removeItem(PREFS_KEY);
  location.href = "/";
}

/* ---------- Recommendations ---------- */

function pickSkeletons(count) {
  return `<div class="pick-grid pick-skeletons" aria-hidden="true">${`<div class="pick-card"><div class="pick-media"><span class="skeleton"></span></div><div class="pick-body"><span class="skeleton w-40"></span><span class="skeleton w-80"></span><span class="skeleton w-80"></span><span class="skeleton price-sk"></span></div></div>`.repeat(count)}</div>`;
}

async function loadRecommendations(otherParts = null) {
  const section = document.getElementById("recommendationSection");
  const grid = document.getElementById("recommendationGrid");
  if (!section || !grid) return;
  // On the search page the picks fill the empty page; once there are results they would only repeat the home page.
  const resultsShown = () => section.classList.contains("search-recommendations") && Boolean(activeSearchQuery);
  if (resultsShown()) return;
  if (!token) {
    if (section.dataset.authPrompt !== "true") return;
    grid.innerHTML = `
      <article class="recommendation-signin">
        <div class="signin-copy">
          <span class="rec-label">${icon("sparkles")}Personalized picks</span>
          <h3>Recommendations that fit you</h3>
          <p>Sign in to see product ideas tailored to the age range and preferences in your profile.</p>
        </div>
        <div class="signin-actions">
          <a class="button button-primary" href="/register.html">Create account ${icon("arrow-right")}</a>
          <a class="text-link" href="/login.html">Sign in</a>
        </div>
      </article>`;
    section.hidden = resultsShown();
    return;
  }
  const home = Boolean(document.getElementById("memberStrip"));
  if (home) {
    grid.classList.remove("idea-chips-grid");
    grid.innerHTML = `<p class="visually-hidden" role="status">Loading your picks</p>${pickSkeletons(4)}`;
    section.hidden = false;
    await otherParts;  // the picks take the server longest, so the quick parts of the page go first
  }
  try {
    const response = await fetchAgain("/api/recommendations");
    if (response.status === 401) return expireSession();
    if (!response.ok) throw new Error("The site may still be waking up. Please try again in a moment.");
    const data = await response.json();
    if (!Array.isArray(data.items)) throw new Error("The recommendation response was invalid.");
    grid.classList.toggle("idea-chips-grid", data.items.length > 0);
    grid.innerHTML = data.items.length ? `
      <p class="idea-source">${escapeHtml(ideaSource(data.items))}</p>
      <div class="idea-chips">${data.items.map(item => `
        <button type="button" class="idea-chip" data-query="${escapeHtml(item.search_query)}">${icon("search")}<span>${escapeHtml(item.title)}</span></button>`).join("")}
      </div>` : `<article><span class="rec-label">${icon("sparkles")}Recommendations</span><h3>No suggestions yet</h3><p>Update your profile to get more relevant product ideas.</p></article>`;
    renderProductSuggestions(section, grid, Array.isArray(data.products) ? data.products : []);
    const context = section.querySelector(".recommendation-context");
    if (context) {
      const learningNote = data.learning_status === "personalized"
        ? "Based on what you searched for and the products you opened."
        : "Based on your profile for now. Search and open products while signed in to get better picks.";
      context.textContent = `${learningNote} ${data.privacy_notice || ""}`.trim();
    }
    section.hidden = resultsShown();
    grid.querySelectorAll("[data-query]").forEach(button => {
      button.addEventListener("click", () => { location.href = searchUrl(button.dataset.query); });
    });
  } catch (error) {
    const message = error instanceof Error ? error.message : "Please try again later.";
    grid.innerHTML = `<article class="recommendation-error"><span class="rec-label">${icon("alert-circle")}Recommendations unavailable</span><h3>Could not load your suggestions</h3><p>${escapeHtml(message)}</p><button type="button" class="button button-secondary" data-retry>Try again</button></article>`;
    grid.querySelector("[data-retry]").addEventListener("click", () => void loadRecommendations());
    section.hidden = resultsShown();
  }
}

// Why a pick is a good buy: its rating, and its price against similar products when it is clearly lower.
function pickQuality(item) {
  if (!item.rating) return "";
  const votes = Number(item.rating_count) || 0;
  const below = item.value && item.value.below_similar;
  return `<p class="pick-quality"><span class="rating-pill${item.rating < 3 ? " is-low" : ""}" aria-hidden="true">${Number(item.rating).toFixed(1)}${icon("star")}</span><span class="visually-hidden">Rated ${Number(item.rating).toFixed(1)} out of 5</span><span>${votes ? `${votes.toLocaleString("en-IN")} ${votes === 1 ? "rating" : "ratings"}` : ""}</span>${below >= 3 ? `<span class="pick-cheaper">${below}% cheaper than similar</span>` : ""}</p>`;
}

// Tracked products related to the user’s own searches and clicks, priced at the cheapest in-stock store.
function renderProductSuggestions(section, grid, products) {
  let box = section.querySelector(".product-suggestions");
  if (!products.length) {
    if (box) box.remove();
    grid.removeAttribute("aria-labelledby");
    return;
  }
  if (!box) {
    box = document.createElement("div");
    box.className = "product-suggestions";
    grid.before(box);
  }
  box.innerHTML = `
    <h3 class="rec-subheading" id="recProductsTitle">Picked for you from prices we track</h3>
    <div class="pick-grid" aria-labelledby="recProductsTitle">
      ${products.map(item => {
        const ids = (Array.isArray(item.product_ids) ? item.product_ids : [item.product_id]).filter(id => Number.isInteger(id) && id > 0);
        const inBasket = isInBasket(ids);
        const imageUrl = safeExternalUrl(item.image_url);
        const stores = item.store_count > 1 ? `Lowest of ${item.store_count} stores` : `at ${escapeHtml(storeName(item.platform))}`;
        return `
        <article class="pick-card">
          <div class="pick-media">${imageUrl ? `<img src="${imageUrl}" alt="" loading="lazy" decoding="async">` : icon("package")}</div>
          <div class="pick-body">
            ${item.brand ? `<span class="pick-brand">${escapeHtml(item.brand)}</span>` : ""}
            <h4 class="pick-name" title="${escapeHtml(item.name)}">${escapeHtml(item.name)}</h4>${item.is_sample ? sampleTag() : ""}
            <p class="pick-price"><strong>${formatPrice(item.price)}</strong><span>${item.store_count > 1 ? `on ${escapeHtml(storeName(item.platform))} · ` : ""}${stores}</span></p>
            ${pickQuality(item)}
            <div class="pick-actions">
              ${inBasket
                ? `<a class="pick-in-basket" href="/basket.html">${icon("cart-check")}In basket</a>`
                : `<button type="button" data-basket-add data-basket-ids="${ids.join(",")}" data-basket-name="${escapeHtml(item.name)}">${icon("cart")}Add to basket</button>`}
            </div>
          </div>
        </article>`;
      }).join("")}
    </div>
    <h3 class="rec-subheading" id="recIdeasTitle">More to explore</h3>`;
  grid.setAttribute("aria-labelledby", "recIdeasTitle");
  box.querySelectorAll("button[data-basket-add]").forEach(button => button.addEventListener("click", () => {
    if (addToBasket(button.dataset.basketIds.split(","), button.dataset.basketName || "")) {
      button.outerHTML = `<a class="pick-in-basket" href="/basket.html">${icon("cart-check")}In basket</a>`;
    }
  }));
}

// One line saying where the search ideas come from, instead of the same reason on every chip.
function ideaSource(items) {
  const kinds = [];
  if (items.some(item => /your search /i.test(item.reason))) kinds.push("your searches");
  if (items.some(item => /recent searches/i.test(item.reason))) kinds.push("what you searched and opened");
  if (items.some(item => /profile/i.test(item.reason))) kinds.push("your profile");
  if (items.some(item => /other shoppers/i.test(item.reason))) kinds.push("what other shoppers search");
  return kinds.length ? `Search ideas based on ${kinds.join(kinds.length > 2 ? ", " : " and ").replace(/, ([^,]*)$/, " and $1")}.` : "Search ideas for you.";
}

/* ---------- Watchlist & alerts ---------- */

function renderWatchCard(item) {
  const name = item.name || `Product ${item.product_id}`;
  const imageUrl = safeExternalUrl(item.image_url);
  const latest = item.latest;
  const alert = item.alert;
  const priceLine = latest
    ? `<p class="watch-price"><strong>${formatPrice(latest.price)}</strong>${latest.mrp ? `<s aria-label="MRP ${formatPrice(latest.mrp)}">${formatPrice(latest.mrp)}</s>` : ""}</p>
       <p class="watch-meta">${latest.in_stock ? "" : `<span class="watch-out">Out of stock</span> · `}${escapeHtml(storeName(latest.platform))}${latest.observed_at ? ` · recorded ${escapeHtml(formatDate(latest.observed_at))}` : ""}</p>`
    : `<p class="watch-meta">No price recorded yet. Search for it to record one.</p>`;
  let alertLine = "";
  if (alert && !alert.enabled) {
    alertLine = `<p class="watch-alert-state is-reached">${icon("check")}Target ${formatPrice(alert.target_price)} reached${alert.triggered_price != null ? ` at ${formatPrice(alert.triggered_price)}` : ""}${alert.triggered_at ? ` on ${escapeHtml(formatDate(alert.triggered_at))}` : ""}</p>`;
  } else if (alert) {
    const gap = latest && latest.price > alert.target_price ? latest.price - alert.target_price : null;
    alertLine = `<p class="watch-alert-state">${icon("bell")}Alert at ${formatPrice(alert.target_price)}${gap != null ? `<span class="muted"> · ${formatPrice(gap)} to go</span>` : ""}</p>`;
  }
  const label = escapeHtml(name);
  return `
    <article class="watch-card">
      <a class="watch-media" href="/price-history.html?id=${item.product_id}" tabindex="-1" aria-hidden="true">${imageUrl ? `<img src="${imageUrl}" alt="" loading="lazy" decoding="async">` : icon("package")}</a>
      <div class="watch-body">
        ${item.id == null ? `<span class="watch-kind">Price alert only</span>` : ""}
        <h2 class="watch-name"><a href="/price-history.html?id=${item.product_id}" title="${label}">${label}</a></h2>${item.is_sample ? sampleTag() : ""}
        ${priceLine}
        ${alertLine}
        <div class="watch-alert-form">
          <label class="price-input"><span aria-hidden="true">₹</span><input type="number" min="0.01" max="10000000" step="0.01" inputmode="decimal" placeholder="Target price" data-alert-target="${item.product_id}"${latest ? ` data-current-price="${latest.price}"` : ""} value="${alert && alert.enabled ? escapeHtml(alert.target_price) : ""}" aria-label="Target price for ${label}"></label>
          <button type="button" class="product-action-button" data-product-action="alert" data-product-id="${item.product_id}">${icon("bell")}${alert ? "Update alert" : "Set alert"}</button>
        </div>
        <div class="watch-links">
          <a class="text-link" href="/price-history.html?id=${item.product_id}">${icon("trending-up")}Price history</a>
          ${alert ? `<button type="button" class="watch-remove" data-alert-id="${alert.id}" aria-label="Remove the price alert for ${label}">${icon("close")}Remove alert</button>` : ""}
          ${item.id != null ? `<button type="button" class="watch-remove" data-wishlist-id="${item.id}" aria-label="Remove ${label} from Watchlist">${icon("trash")}Remove</button>` : ""}
        </div>
      </div>
    </article>`;
}

async function loadWishlist() {
  const status = document.getElementById("wishlistStatus");
  const results = document.getElementById("wishlistResults");
  if (!status || !results) return;
  const alertStatus = document.getElementById("alertStatus");
  const alertResults = document.getElementById("alertResults");
  if (!token) {
    status.textContent = "";
    results.innerHTML = emptyState({
      iconName: "bookmark",
      title: "Sign in to see your Watchlist",
      text: "Keep your saved products and price alerts together in one place.",
      action: `<a class="button button-primary" href="/login.html">Sign in ${icon("arrow-right")}</a>`,
    });
    if (alertStatus) alertStatus.textContent = "Sign in to create and view price alerts.";
    return;
  }
  if (!results.children.length) results.innerHTML = skeletonCards(2, 0);
  try {
    const [wishlistResponse, alertsResponse] = await Promise.all([
      fetch("/api/wishlist", {headers: authHeader}),
      fetch("/api/alerts", {headers: authHeader}),
    ]);
    if (wishlistResponse.status === 401 || alertsResponse.status === 401) return expireSession();
    const [wishlistData, alertsData] = await Promise.all([readJson(wishlistResponse), readJson(alertsResponse)]);
    if (!wishlistResponse.ok) throw new Error(apiErrorMessage(wishlistData, "Could not load your Watchlist."));
    if (!alertsResponse.ok) throw new Error(apiErrorMessage(alertsData, "Could not load your price alerts."));
    // One card per product: saved products first, then products that only have a price alert.
    const alertsByProduct = new Map(alertsData.items.map(alert => [alert.product_id, alert]));
    const savedIds = new Set(wishlistData.items.map(item => item.product_id));
    const cards = [
      ...wishlistData.items.map(item => ({...item, alert: alertsByProduct.get(item.product_id) || null})),
      ...alertsData.items.filter(alert => !savedIds.has(alert.product_id)).map(alert => ({
        id: null, product_id: alert.product_id, name: alert.product_name, image_url: alert.image_url,
        is_sample: alert.is_sample, latest: alert.latest, alert,
      })),
    ];
    if (alertStatus) alertStatus.textContent = "";
    if (alertResults) alertResults.innerHTML = "";
    if (!cards.length) {
      status.textContent = "";
      results.innerHTML = emptyState({
        iconName: "bookmark",
        title: "Your Watchlist is empty",
        text: "Compare a product and select “Save to Watchlist” to keep it here. You can then set a target price and we’ll tell you when it’s reached.",
        action: `<a class="button button-primary" href="/search.html">Compare prices ${icon("arrow-right")}</a>`,
      });
    } else {
      const alertCount = alertsData.items.length;
      status.innerHTML = `<span><strong>${wishlistData.items.length}</strong> saved ${wishlistData.items.length === 1 ? "product" : "products"}</span>`
        + (alertCount ? `<span><strong>${alertCount}</strong> price ${alertCount === 1 ? "alert" : "alerts"}</span>` : "");
      results.innerHTML = `<div class="watch-grid">${cards.map(renderWatchCard).join("")}</div>`;
    }

    results.querySelectorAll("[data-wishlist-id]").forEach(button => button.addEventListener("click", async () => {
      setButtonBusy(button, true, "Removing…");
      try {
        const removeResponse = await fetch(`/api/wishlist/${button.dataset.wishlistId}`, {method: "DELETE", headers: authHeader});
        const removeData = await readJson(removeResponse);
        if (!removeResponse.ok) throw new Error(apiErrorMessage(removeData, "Could not remove this product."));
        showToast("Removed from your Watchlist.", "success");
        await loadWishlist();
      } catch (error) {
        showToast(error.message, "error");
        setButtonBusy(button, false);
      }
    }));
    results.querySelectorAll("button[data-product-action='alert']").forEach(button => button.addEventListener("click", () => {
      const input = button.closest(".watch-alert-form").querySelector("[data-alert-target]");
      void submitProductAction(button, input);
    }));
    results.querySelectorAll("[data-alert-id]").forEach(button => button.addEventListener("click", async () => {
      setButtonBusy(button, true, "Removing…");
      try {
        const response = await fetch(`/api/alerts/${button.dataset.alertId}`, {method: "DELETE", headers: authHeader});
        const data = await readJson(response);
        if (!response.ok) throw new Error(apiErrorMessage(data, "Could not remove this alert."));
        showToast("Price alert removed.", "success");
        await loadWishlist();
      } catch (error) {
        showToast(error.message, "error");
        setButtonBusy(button, false);
      }
    }));
  } catch (error) {
    status.textContent = "";
    results.innerHTML = emptyState({tone: "error", title: "We couldn’t load your Watchlist", text: error.message});
  }
}

async function submitProductAction(button, targetInput) {
  const productId = Number(button.dataset.productId);
  if (!token) {
    showToast("Sign in to save products or set price alerts.", "info");
    return;
  }
  if (!Number.isInteger(productId) || productId <= 0) {
    showToast("This product could not be identified. Search again and retry.", "error");
    return;
  }
  const action = button.dataset.productAction;
  let url = "/api/wishlist";
  let options = {method: "POST", headers: authHeader};
  if (action === "alert") {
    const targetPrice = Number(targetInput && targetInput.value);
    const current = Number(targetInput && targetInput.dataset.currentPrice);
    let problem = "";
    if (!Number.isFinite(targetPrice) || targetPrice <= 0 || targetPrice > 10000000) {
      problem = "Enter a target price between ₹0.01 and ₹1,00,00,000.";
    } else if (current > 0 && targetPrice >= current) {
      problem = `The latest price is already ${formatPrice(current)}. Choose a lower target.`;
    } else if (current > 0 && targetPrice < current * 0.1) {
      problem = `That’s far below the latest price (${formatPrice(current)}). Choose ${formatPrice(Math.ceil(current * 10) / 100)} or more.`;
    }
    if (problem) {
      showToast(problem, "error");
      if (targetInput) targetInput.focus();
      return;
    }
    url = "/api/alerts";
    options = {
      method: "POST",
      headers: {...authHeader, "Content-Type": "application/json"},
      body: JSON.stringify({product_id: productId, target_price: targetPrice}),
    };
  } else {
    url += `?product_id=${encodeURIComponent(productId)}`;
  }
  setButtonBusy(button, true, "Saving…");
  try {
    const response = await fetch(url, options);
    if (response.status === 401) return expireSession();
    const data = await readJson(response);
    if (!response.ok) throw new Error(apiErrorMessage(data, "Could not save this product action."));
    showToast(action === "alert"
      ? (data.triggered_at ? "This product has already reached your target price." : "Price alert saved. We’ll show it on your Watchlist when a recorded price reaches it.")
      : "Saved to your Watchlist.", "success");
    setButtonBusy(button, false);
    if (action === "alert") void loadBell();
    if (action === "wishlist" && button.classList.contains("icon-button")) {
      button.innerHTML = icon("bookmark-check");
      button.classList.add("is-done");
      button.setAttribute("aria-label", "Saved to Watchlist");
      button.title = "Saved to Watchlist";
    } else if (action === "wishlist") {
      button.innerHTML = `${icon("bookmark-check")}Saved`;
    }
    await loadWishlist();
  } catch (error) {
    showToast(error.message, "error");
    setButtonBusy(button, false);
  }
}

async function trackProductClick(card) {
  try {
    const response = await fetch("/api/recommendations/interactions", {
      method: "POST",
      headers: {...authHeader, "Content-Type": "application/json"},
      body: JSON.stringify({
        search_query: card.dataset.searchQuery || "",
        product_name: card.dataset.productName || "",
        brand: card.dataset.brand || null,
        category: card.dataset.category || null,
        platform: card.dataset.platform || "",
      }),
      keepalive: true,
    });
    if (!response.ok) throw new Error(`Interaction could not be recorded (HTTP ${response.status}).`);
  } catch (error) {
    console.error("Could not record product click for local recommendations.", error);
  }
}

/* ---------- Insights ---------- */

async function loadAnalytics() {
  const container = document.getElementById("analyticsCards");
  if (!container) return;
  const statCard = (iconName, tone, label, value, note = "") =>
    `<article class="stat-card"><span class="feature-icon ${tone}">${icon(iconName)}</span><p class="stat-label">${escapeHtml(label)}</p><p class="stat-value">${escapeHtml(Number(value || 0).toLocaleString("en-IN"))}</p>${note ? `<p class="stat-note">${escapeHtml(note)}</p>` : ""}</article>`;
  const siteWide = async () => {
    try {
      const response = await fetch("/api/analytics/overview");
      const data = await readJson(response);
      if (!response.ok) return "";
      return `<p class="insight-site muted">Across NEXBUY: ${Number(data.tracked_products || 0).toLocaleString("en-IN")} products and ${Number(data.price_observations || 0).toLocaleString("en-IN")} recorded prices from ${Number(data.supported_platforms || 0)} stores.</p>`;
    } catch { return ""; }
  };
  if (!token) {
    container.className = "";
    container.innerHTML = emptyState({
      iconName: "bar-chart",
      title: "Sign in to see your insights",
      text: "See what you search most, where you shop, and how the prices of your saved products have moved.",
      action: `<a class="button button-primary" href="/login.html?next=%2Fanalytics.html">Sign in ${icon("arrow-right")}</a>`,
    }) + await siteWide();
    return;
  }
  container.innerHTML = '<div class="stat-card"><span class="skeleton w-40"></span><span class="skeleton title"></span></div>'.repeat(4);
  try {
    const response = await fetch("/api/auth/me/insights", {headers: authHeader});
    if (response.status === 401) return expireSession();
    const data = await readJson(response);
    if (!response.ok) throw new Error(apiErrorMessage(data, "Insights are unavailable right now."));
    const bars = (rows, labelOf, hrefOf) => {
      const most = Math.max(...rows.map(row => row.count), 1);
      return `<ul class="insight-bars">${rows.map(row => `
        <li><a href="${hrefOf(row)}"><span class="insight-bar-label">${escapeHtml(labelOf(row))}</span><span class="insight-bar-count">${row.count}</span><span class="insight-bar" aria-hidden="true"><span data-bar="${Math.max(6, Math.round(row.count / most * 100))}"></span></span></a></li>`).join("")}</ul>`;
    };
    const moves = data.watchlist_moves || [];
    const moveRow = item => {
      const change = Number(item.change) || 0;
      const tag = change < 0
        ? `<span class="move-tag is-down">${formatPrice(-change)} lower</span>`
        : change > 0 ? `<span class="move-tag is-up">${formatPrice(change)} higher</span>` : `<span class="move-tag">No change</span>`;
      const imageUrl = safeExternalUrl(item.image_url);
      return `<li class="move-row">
        <span class="move-media">${imageUrl ? `<img src="${imageUrl}" alt="" loading="lazy" decoding="async">` : icon("package")}</span>
        <span class="move-text"><a href="/price-history.html?id=${Number(item.product_id)}">${escapeHtml(item.name)}</a>
          <span class="muted">${formatPrice(item.saved_price)} when saved → ${formatPrice(item.latest_price)} on ${escapeHtml(storeName(item.platform))}</span></span>
        ${tag}</li>`;
    };
    const searchHref = query => `/search.html?q=${encodeURIComponent(query)}`;
    const sections = [];
    sections.push(`<section class="panel insight-panel" aria-labelledby="movesTitle">
      <h2 id="movesTitle">Your saved products</h2>
      ${moves.length
        ? `<p class="muted">${data.watchlist_drops ? `${data.watchlist_drops} of ${moves.length} got cheaper since you saved them, ${formatPrice(data.watchlist_drop_total)} lower in total.` : "None of your saved products has got cheaper since you saved it."}</p><ul class="move-list">${moves.map(moveRow).join("")}</ul>`
        : `<p class="muted">Save products to your <a class="text-link" href="/wishlist.html">Watchlist</a> to see how their prices move.</p>`}
    </section>`);
    sections.push(`<section class="panel insight-panel" aria-labelledby="topSearchTitle">
      <h2 id="topSearchTitle">What you search most</h2>
      ${data.top_searches && data.top_searches.length ? bars(data.top_searches, row => row.query, row => searchHref(row.query)) : `<p class="muted">Your searches will show here. <a class="text-link" href="/search.html">Compare prices</a></p>`}
    </section>`);
    sections.push(`<section class="panel insight-panel" aria-labelledby="storesTitle">
      <h2 id="storesTitle">Stores you open most</h2>
      ${data.stores_opened && data.stores_opened.length ? bars(data.stores_opened, row => storeName(row.platform), () => "/search.html") : `<p class="muted">When you open an offer, the store shows here.</p>`}
    </section>`);
    container.className = "";
    container.innerHTML = `
      <div class="stat-grid">
        ${statCard("search", "tone-slate", "Searches", data.searches, `${data.searches_30d || 0} in the last 30 days`)}
        ${statCard("arrow-up-right", "", "Offers opened", data.products_opened)}
        ${statCard("bookmark", "tone-green", "Saved products", data.watchlist)}
        ${statCard("bell", "tone-amber", "Active price alerts", data.active_alerts, data.alerts_reached ? `${data.alerts_reached} reached` : "")}
      </div>
      <div class="insight-grid">${sections.join("")}</div>
      ${await siteWide()}`;
    // The CSP blocks style="" attributes; widths set through the DOM are allowed.
    container.querySelectorAll("[data-bar]").forEach(bar => { bar.style.width = `${bar.dataset.bar}%`; });
  } catch (error) {
    container.className = "spaced-top";
    container.innerHTML = emptyState({tone: "error", title: "We couldn’t load insights", text: error.message});
  }
}

/* ---------- Auth forms ---------- */

function initPasswordToggles() {
  document.querySelectorAll(".password-toggle").forEach(button => button.addEventListener("click", () => {
    const input = document.getElementById(button.getAttribute("aria-controls"));
    if (!input) return;
    const show = input.type === "password";
    input.type = show ? "text" : "password";
    button.setAttribute("aria-pressed", String(show));
    button.setAttribute("aria-label", show ? "Hide password" : "Show password");
  }));
}

function setFormError(message) {
  const status = document.getElementById("authStatus");
  if (!status) return;
  status.className = message ? "form-status is-error" : "form-status";
  status.innerHTML = message ? `${icon("alert-circle")}<span>${escapeHtml(message)}</span>` : "";
}

async function submitAuth(form, endpoint, payload, fallback, busyLabel) {
  const button = form.querySelector("button[type='submit']");
  setFormError("");
  setButtonBusy(button, true, busyLabel);
  try {
    const response = await fetch(endpoint, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(payload)});
    const data = await readJson(response);
    if (!response.ok) throw new Error(apiErrorMessage(data, fallback));
    localStorage.setItem("nexbuy_token", data.access_token);
    localStorage.removeItem(PREFS_KEY);  // the next account’s own preferences are loaded fresh
    location.href = safeNextPath() || "/";
  } catch (error) {
    setFormError(error instanceof TypeError ? "Couldn’t reach NEXBUY. Check your connection and try again." : error.message);
    setButtonBusy(button, false);
  }
}

/* ---------- Assistant ---------- */

const CHAT_KEY = "nexbuy_chat";
const chatState = {turns: [], context: null, busy: false};

function chatOwner() { return token ? token.slice(-16) : "guest"; }

function appendChatMessage(container, text, role) {
  const message = document.createElement("div");
  message.className = `chat-message is-${role}`;
  message.textContent = text;
  container.append(message);
  return message;
}

// Long answers are read from the top, so the question that was asked stays in view above its answer.
function showChatTurn(container, element) {
  container.scrollTop = element.offsetTop - container.offsetTop - 12;
}

function chatCard(product, topic) {
  const id = Number(product.product_id);
  const url = safeExternalUrl(product.url), imageUrl = safeExternalUrl(product.image_url);
  const store = storeLabels[product.platform] || product.platform;
  const unit = product.unit_price ? `${formatPrice(product.unit_price[0])} per ${product.unit_price[1] === "kg" ? "kg" : "litre"}` : "";
  const why = product.why
    ? `<p class="answer-why is-${escapeHtml(product.tone)}">${icon({good: "check", warn: "alert-circle"}[product.tone] || "sparkles")}<span>${escapeHtml(product.why)}</span></p>` : "";
  return `
    <li class="answer-card${product.badge ? " is-first" : ""}">
      <a class="answer-media" href="/price-history.html?id=${id}" tabindex="-1" aria-hidden="true">${imageUrl ? `<img src="${imageUrl}" alt="" loading="lazy" decoding="async">` : icon("package")}</a>
      <div class="answer-body">
        ${product.badge ? `<span class="answer-badge">${escapeHtml(product.badge)}</span>` : ""}
        <button type="button" class="icon-button answer-save" data-product-action="wishlist" data-product-id="${id}" aria-label="Save ${escapeHtml(product.short_name)} to Watchlist" title="Save to Watchlist">${icon("bookmark")}</button>
        <h3 class="answer-name"><a href="/price-history.html?id=${id}" title="${escapeHtml(product.name)}">${escapeHtml(product.short_name)}</a></h3>
        ${product.details || product.is_sample ? `<p class="answer-details">${escapeHtml(product.details)}${product.is_sample ? " (sample data)" : ""}</p>` : ""}
        <p class="answer-price"><strong>${formatPrice(product.price)}</strong>${product.mrp ? `<span class="visually-hidden">MRP </span><s>${formatPrice(product.mrp)}</s><span class="answer-off">${Number(product.discount_percent)}% off</span>` : ""}</p>
        ${unit ? `<p class="answer-details">${unit}</p>` : ""}
        <p class="answer-meta"><span class="answer-store">${storeLogo(product.platform)}</span>${product.rating ? ratingHtml({rating: Number(product.rating), ratingCount: product.rating_count}).replace(/^<p class="card-rating">|<\/p>$/g, "") : ""}</p>
        ${why}
      </div>
      <p class="answer-links">
        <a href="/price-history.html?id=${id}">${icon("trending-up")}Price history<span class="visually-hidden"> of ${escapeHtml(product.short_name)}</span></a>
        ${url ? `<a href="${url}" target="_blank" rel="noopener noreferrer" data-product-name="${escapeHtml(product.name)}" data-search-query="${escapeHtml(topic)}" data-brand="${escapeHtml(product.brand || "")}" data-category="" data-platform="${escapeHtml(product.platform)}">Open ${escapeHtml(store)}${icon("arrow-up-right")}<span class="visually-hidden"> (opens in a new tab)</span></a>` : ""}
      </p>
    </li>`;
}

// One product with its price on each store.
function chatGroup(group) {
  const imageUrl = safeExternalUrl(group.image_url);
  return `
    <li class="answer-group">
      <span class="answer-media">${imageUrl ? `<img src="${imageUrl}" alt="" loading="lazy" decoding="async">` : icon("package")}</span>
      <div class="answer-body">
        <h3 class="answer-name"><a href="/price-history.html?id=${Number(group.product_id)}">${escapeHtml(group.name)}</a></h3>
        <ul class="answer-offers">${group.offers.map((offer, index) => {
          const url = safeExternalUrl(offer.url);
          const best = index === 0 && group.gap > 0;
          return `<li class="${best ? "is-best" : ""}"><span class="answer-store">${storeLogo(offer.platform)}</span><strong>${formatPrice(offer.price)}</strong>${best ? `<span class="answer-badge">Lowest</span>` : ""}${url ? `<a href="${url}" target="_blank" rel="noopener noreferrer">Open${icon("arrow-up-right")}<span class="visually-hidden"> ${escapeHtml(group.name)} on ${escapeHtml(storeLabels[offer.platform] || offer.platform)} (opens in a new tab)</span></a>` : ""}</li>`;
        }).join("")}</ul>
        <p class="answer-why is-${group.gap > 0 ? "good" : "info"}">${icon(group.gap > 0 ? "check" : "scale")}<span>${escapeHtml(group.verdict)}</span></p>
      </div>
    </li>`;
}

function appendChatAnswer(container, data) {
  const answer = document.createElement("article");
  answer.className = "chat-answer";
  const topic = data.context?.topic || "";
  const list = data.groups?.length ? `<ol class="answer-groups">${data.groups.map(chatGroup).join("")}</ol>`
    : data.products?.length ? `<ol class="answer-cards">${data.products.map(product => chatCard(product, topic)).join("")}</ol>` : "";
  const actions = (data.actions || []).filter(action => /^\/(?!\/)/.test(action.href))
    .map(action => `<a class="button button-secondary button-sm" href="${escapeHtml(action.href)}">${escapeHtml(action.label)}${icon("arrow-right")}</a>`).join("");
  const next = (data.suggestions || []).map(text => `<button type="button" class="chip" data-chat-suggestion="${escapeHtml(text)}">${escapeHtml(text)}</button>`).join("");
  answer.innerHTML = `
    <div class="answer-head">
      <h2>${escapeHtml(data.title || data.reply)}</h2>
      ${data.text ? `<p>${escapeHtml(data.text)}</p>` : ""}
    </div>
    ${list}
    ${actions ? `<p class="answer-actions">${actions}</p>` : ""}
    ${data.note ? `<p class="answer-note">${escapeHtml(data.note)}</p>` : ""}
    ${next ? `<div class="answer-next" role="group" aria-label="Ask next">${next}</div>` : ""}`;
  container.append(answer);
  return answer;
}

// The chat is still there after opening a product and coming back; it goes when the tab closes.
function saveChat() {
  try {
    sessionStorage.setItem(CHAT_KEY, JSON.stringify({owner: chatOwner(), turns: chatState.turns.slice(-12), context: chatState.context}));
  } catch { /* storage full or blocked: the chat only lasts until the page closes */ }
}

function restoreChat(container) {
  try {
    const saved = JSON.parse(sessionStorage.getItem(CHAT_KEY));
    if (!saved || saved.owner !== chatOwner() || !Array.isArray(saved.turns) || !saved.turns.length) {
      sessionStorage.removeItem(CHAT_KEY);
      return;
    }
    let last = null;
    for (const turn of saved.turns) {
      last = appendChatMessage(container, turn.question, "user");
      appendChatAnswer(container, turn.answer);
    }
    chatState.turns = saved.turns;
    chatState.context = saved.context || null;
    startedChat();
    showChatTurn(container, last);
  } catch {
    sessionStorage.removeItem(CHAT_KEY);
  }
}

function startedChat() {
  document.getElementById("chatStarters").hidden = true;
  document.getElementById("chatClear").hidden = false;
}

function clearChat() {
  sessionStorage.removeItem(CHAT_KEY);
  Object.assign(chatState, {turns: [], context: null});
  document.querySelectorAll("#chatMessages .chat-message:not([data-greeting]), #chatMessages .chat-answer").forEach(element => element.remove());
  document.getElementById("chatStarters").hidden = false;
  document.getElementById("chatClear").hidden = true;
  document.getElementById("chatStatus").textContent = "New chat started.";
  document.getElementById("chatInput").focus();
}

async function sendChatMessage(text) {
  if (chatState.busy) return;
  const messages = document.getElementById("chatMessages");
  const input = document.getElementById("chatInput");
  const status = document.getElementById("chatStatus");
  const button = document.querySelector("#chatForm button[type='submit']");
  chatState.busy = true;
  startedChat();
  // Older follow-up buttons belong to older answers.
  messages.querySelectorAll(".answer-next").forEach(element => element.remove());
  const question = appendChatMessage(messages, text, "user");
  input.value = "";
  button.disabled = true;
  const typing = document.createElement("div");
  typing.className = "chat-message is-bot";
  typing.innerHTML = '<span class="typing" aria-hidden="true"><i></i><i></i><i></i></span>';
  messages.append(typing);
  status.textContent = "Looking through recorded prices…";
  showChatTurn(messages, question);
  try {
    const ask = context => fetch("/api/ai/chat", {method: "POST", headers: {"Content-Type": "application/json", ...authHeader}, body: JSON.stringify({message: text, context})});
    const response = await ask(chatState.context);
    const data = await readJson(response);
    typing.remove();
    if (!response.ok) throw new Error(apiErrorMessage(data, "The assistant couldn’t answer right now."));
    appendChatAnswer(messages, data);
    if (data.context) chatState.context = data.context;
    chatState.turns.push({question: text, answer: data});
    saveChat();
    const count = data.groups?.length || data.products?.length || 0;
    status.textContent = `${data.title}. ${data.text}${count ? ` ${count} ${count === 1 ? "product" : "products"} shown.` : ""}`;
  } catch (error) {
    typing.remove();
    const problem = error instanceof TypeError ? "Couldn’t reach the assistant. Check your connection and try again." : error.message;
    appendChatMessage(messages, problem, "error");
    status.textContent = problem;
  } finally {
    chatState.busy = false;
    button.disabled = false;
    showChatTurn(messages, question);
    if (matchMedia("(pointer: fine)").matches) input.focus({preventScroll: true});  // no keyboard over the answer on phones
  }
}

/* ---------- Session ---------- */

function expireSession() {
  localStorage.removeItem("nexbuy_token");
  localStorage.removeItem(PREFS_KEY);
  const next = `${location.pathname}${location.search}`;
  location.href = `/login.html?expired=1&next=${encodeURIComponent(next)}`;
}

function safeNextPath() {
  const next = new URLSearchParams(location.search).get("next") || "";
  // Resolve it the way the browser will: "/\evil.example" and "/\t/evil.example" become other sites.
  if (!next.startsWith("/")) return "";
  let url;
  try {
    url = new URL(next, location.origin);
  } catch {
    return "";
  }
  if (url.origin !== location.origin || /[\\\s]/.test(next)) return "";
  const path = url.pathname + url.search + url.hash;
  return path.startsWith("/login.html") || path.startsWith("/register.html") ? "" : path;
}

function sampleTag() {
  return `<span class="sample-tag" title="Demo data added for testing. These are sample prices, not live offers.">Sample data</span>`;
}

function storeName(platform) {
  return storeLabels[platform] || String(platform ?? "");
}

function formatDate(value, withTime = false) {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "—";
  return date.toLocaleDateString("en-IN", withTime
    ? {day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit"}
    : {day: "numeric", month: "short", year: "numeric"});
}

/* ---------- Basket ---------- */

const BASKET_KEY = "nexbuy_basket";
const SAVED_KEY = "nexbuy_saved_later";
const BASKET_LIMIT = 50;
const QTY_MAX = 10;
const basketState = {data: null, store: "all"};

function cleanLines(raw) {
  if (!Array.isArray(raw)) return [];
  return raw
    .filter(line => line && Array.isArray(line.ids))
    .map(line => ({
      ids: line.ids.map(Number).filter(id => Number.isInteger(id) && id > 0),
      name: String(line.name || ""),
      rating: Number(line.rating) > 0 && Number(line.rating) <= 5 ? Number(line.rating) : null,
      ratingCount: Number(line.ratingCount) > 0 ? Math.round(Number(line.ratingCount)) : null,
      qty: Math.min(QTY_MAX, Math.max(1, Math.round(Number(line.qty)) || 1)),
    }))
    .filter(line => line.ids.length);
}

function readList(key) {
  try { return cleanLines(JSON.parse(localStorage.getItem(key) || "[]")); } catch { return []; }
}
function readBasket() { return readList(BASKET_KEY); }
function isInBasket(ids) {
  const wanted = (ids || []).map(Number);
  return wanted.length > 0 && readBasket().some(line => line.ids.some(id => wanted.includes(id)));
}
function writeBasket(lines) { localStorage.setItem(BASKET_KEY, JSON.stringify(lines.slice(0, BASKET_LIMIT))); }
function readSaved() { return readList(SAVED_KEY); }
function writeSaved(lines) { localStorage.setItem(SAVED_KEY, JSON.stringify(lines.slice(0, BASKET_LIMIT))); }

function addToBasket(ids, name, meta = {}) {
  const cleanIds = ids.map(Number).filter(id => Number.isInteger(id) && id > 0);
  if (!cleanIds.length) {
    showToast("This product could not be added. Search again and retry.", "error");
    return false;
  }
  const lines = readBasket();
  if (lines.some(line => line.ids.some(id => cleanIds.includes(id)))) {
    showToast("This product is already in your basket.", "info");
    return false;
  }
  if (lines.length >= BASKET_LIMIT) {
    showToast(`Your basket can hold up to ${BASKET_LIMIT} products.`, "error");
    return false;
  }
  const rating = Number(meta.rating);
  lines.push({ids: cleanIds, name, rating: rating > 0 && rating <= 5 ? rating : null, ratingCount: Number(meta.ratingCount) > 0 ? Number(meta.ratingCount) : null, qty: 1});
  writeBasket(lines);
  writeSaved(readSaved().filter(saved => !saved.ids.some(id => cleanIds.includes(id))));
  showToast(`Added to your basket (${lines.length} ${lines.length === 1 ? "item" : "items"}).`, "success");
  return true;
}

function basketRating(line) {
  if (!line.rating) return "";
  const value = line.rating.toFixed(1);
  const count = line.ratingCount ? line.ratingCount.toLocaleString("en-IN") : "";
  return `<p class="card-rating cart-rating"><span class="visually-hidden">Rated ${value} out of 5${count ? ` from ${count} ratings` : ""}</span><span class="rating-pill${line.rating < 3 ? " is-low" : ""}" aria-hidden="true">${value}${icon("star")}</span>${count ? `<span class="rating-count" aria-hidden="true">(${count})</span>` : ""}</p>`;
}

// Totals for the chosen tab: "all" uses each item’s cheapest store; a store tab uses only that store.
function basketTotals(data, lines, store) {
  let mrp = 0, selling = 0, items = 0, missing = 0;
  data.lines.forEach((line, index) => {
    const qty = (lines[index] && lines[index].qty) || 1;
    const offer = store === "all" ? line.cheapest : line.offers.find(entry => entry.platform === store);
    if (!offer) { missing += 1; return; }
    mrp += (offer.mrp || offer.price) * qty;
    selling += offer.price * qty;
    items += qty;
  });
  return {mrp, selling, discount: Math.max(0, mrp - selling), items, missing};
}

function storeTotals(data, lines) {
  const stores = new Map();
  data.lines.forEach((line, index) => {
    const qty = (lines[index] && lines[index].qty) || 1;
    line.offers.forEach(offer => {
      const entry = stores.get(offer.platform) || {platform: offer.platform, total: 0, lines: new Set()};
      if (!entry.lines.has(index)) { entry.lines.add(index); entry.total += offer.price * qty; }
      stores.set(offer.platform, entry);
    });
  });
  return [...stores.values()]
    .map(entry => ({platform: entry.platform, total: entry.total, count: entry.lines.size, complete: entry.lines.size === data.lines.length}))
    .sort((a, b) => (b.count - a.count) || (a.total - b.total));
}

function renderCartItem(line, meta, index, store) {
  const offer = store === "all" ? line.cheapest : line.offers.find(entry => entry.platform === store);
  const qty = meta.qty || 1;
  const imageUrl = safeExternalUrl((offer && offer.image_url) || line.image_url);
  const first = offer || line.cheapest || line.offers[0] || {};
  const url = offer ? safeExternalUrl(offer.url) : null;
  const off = offer && offer.mrp ? Math.round((offer.mrp - offer.price) / offer.mrp * 100) : 0;
  const others = line.offers.filter(entry => !offer || entry.platform !== offer.platform);
  let storeNote = "";
  if (offer && line.cheapest && line.offers.length > 1) {
    storeNote = offer.platform === line.cheapest.platform
      ? `<span class="cart-tag is-good">${icon("check")}Cheapest of ${line.offers.length} stores</span>`
      : `<span class="cart-tag is-warn">${formatPrice(offer.price - line.cheapest.price)} more than on ${escapeHtml(storeName(line.cheapest.platform))}</span>`;
  }
  const qtyOptions = Array.from({length: QTY_MAX}, (_, i) => `<option value="${i + 1}"${i + 1 === qty ? " selected" : ""}>${i + 1}</option>`).join("");
  return `
    <article class="cart-item${offer ? "" : " is-missing"}">
      <div class="cart-media">${imageUrl ? `<img src="${imageUrl}" alt="" loading="lazy" decoding="async">` : icon("package")}</div>
      <div class="cart-info">
        <h3 class="cart-name"><a href="/price-history.html?id=${Number(first.product_id || line.product_ids[0])}" title="${escapeHtml(line.name)}">${escapeHtml(line.name)}</a></h3>
        ${[first.brand, first.quantity].filter(Boolean).length ? `<p class="cart-meta">${[first.brand, first.quantity].filter(Boolean).map(escapeHtml).join(" · ")}</p>` : ""}
        ${basketRating(meta)}
        ${line.offers.some(entry => entry.is_sample) ? sampleTag() : ""}
      </div>
      <div class="cart-buy-row">
        <label class="qty-select"><span>Qty:</span><select data-basket-qty="${index}" aria-label="Quantity of ${escapeHtml(line.name)}">${qtyOptions}</select></label>
        ${offer ? `
        <p class="cart-price">
          ${off >= 1 ? `<span class="cart-off">${icon("arrow-down-circle")}${off}%</span><s>${formatPrice(offer.mrp)}</s>` : ""}
          <strong>${formatPrice(offer.price)}</strong>
          ${qty > 1 ? `<span class="cart-line-total">${formatPrice(offer.price * qty)} for ${qty}</span>` : ""}
        </p>` : `<p class="cart-price is-missing">${line.offers.length ? `Not sold on ${escapeHtml(storeName(store))}` : "No recent in-stock price"}</p>`}
      </div>
      <div class="cart-stores">
        ${offer ? `<span class="cart-on">on ${storeLogo(offer.platform)}</span>${storeNote}` : ""}
        ${others.length ? `<span class="cart-also">${offer ? "Also:" : "Available on:"} ${others.map(entry => `<span class="cart-also-chip">${escapeHtml(storeName(entry.platform))} ${formatPrice(entry.price)}</span>`).join("")}</span>` : ""}
      </div>
      <div class="cart-actions">
        <button type="button" data-basket-save="${index}">${icon("bookmark")}Save for later</button>
        <button type="button" data-basket-remove="${index}">${icon("trash")}Remove</button>
        <a href="/price-history.html?id=${Number(first.product_id || line.product_ids[0])}">${icon("trending-up")}Price history<span class="visually-hidden"> of ${escapeHtml(line.name)}</span></a>
        ${url ? `<a href="${url}" target="_blank" rel="noopener noreferrer" class="is-primary">${icon("zap")}Buy this now<span class="visually-hidden"> on ${escapeHtml(storeName(offer.platform))} (opens in a new tab)</span></a>`
          : `<span class="cart-action-off">${icon("zap")}No store link</span>`}
      </div>
    </article>`;
}

function renderSavedForLater() {
  const saved = readSaved();
  if (!saved.length) return "";
  return `
    <section class="panel saved-later" aria-labelledby="savedTitle">
      <h2 id="savedTitle">Saved for later <span class="muted">(${saved.length})</span></h2>
      <ul class="saved-list">${saved.map((line, index) => `
        <li class="saved-item">
          <span class="saved-media">${safeExternalUrl(line.image_url) ? `<img src="${safeExternalUrl(line.image_url)}" alt="" loading="lazy" decoding="async">` : icon("package")}</span>
          <span class="saved-text">
            <span class="saved-name">${escapeHtml(line.name || `Product ${line.ids[0]}`)}</span>
            ${line.price != null ? `<span class="saved-price"><strong>${formatPrice(line.price)}</strong>${line.platform ? ` on ${escapeHtml(storeName(line.platform))}` : ""}${line.saved_on ? ` · when saved on ${escapeHtml(formatDate(line.saved_on))}` : ""}</span>` : ""}
          </span>
          <span class="saved-actions">
            <button type="button" class="button button-secondary" data-saved-move="${index}">${icon("cart")}Move to basket</button>
            <button type="button" class="icon-button" data-saved-remove="${index}" aria-label="Delete ${escapeHtml(line.name)} from saved for later" title="Delete">${icon("trash")}</button>
          </span>
        </li>`).join("")}</ul>
    </section>`;
}

function renderBasket() {
  const results = document.getElementById("basketResults");
  const status = document.getElementById("basketStatus");
  const data = basketState.data;
  if (!results || !data) return;
  const lines = readBasket();
  const stores = storeTotals(data, lines);
  if (basketState.store !== "all" && !stores.some(entry => entry.platform === basketState.store)) basketState.store = "all";
  const store = basketState.store;
  const totals = basketTotals(data, lines, store);
  const best = stores.filter(entry => entry.complete).sort((a, b) => a.total - b.total)[0];
  const mix = basketTotals(data, lines, "all").selling;
  if (status) status.innerHTML = `<span><strong>${data.count}</strong> ${data.count === 1 ? "product" : "products"} in your basket</span>`;
  const tabs = [`<button type="button" class="cart-tab" data-basket-store="all" aria-pressed="${store === "all"}">All items <span>(${data.count})</span></button>`]
    .concat(stores.map(entry => `<button type="button" class="cart-tab" data-basket-store="${escapeHtml(entry.platform)}" aria-pressed="${store === entry.platform}">${escapeHtml(storeName(entry.platform))} <span>(${entry.count})</span></button>`)).join("");
  const storeRows = stores.map(entry => `
    <li><button type="button" class="store-total${store === entry.platform ? " is-current" : ""}" data-basket-store="${escapeHtml(entry.platform)}">
      <span class="store-total-name">${storeLogo(entry.platform)}</span>
      <span class="store-total-count">${entry.count} of ${data.count}</span>
      <strong>${formatPrice(entry.total)}</strong>
      ${best && best.platform === entry.platform ? `<span class="cart-tag is-good">Lowest full basket</span>` : ""}
    </button></li>`).join("");
  const scope = store === "all" ? "each item at its cheapest store" : `everything on ${escapeHtml(storeName(store))}`;
  results.innerHTML = `
    <div class="cart-layout">
      <div class="cart-main">
        <div class="panel cart-list" role="region" aria-labelledby="cartItemsTitle">
          <h2 id="cartItemsTitle" class="visually-hidden">Products in your basket</h2>
          <div class="cart-tabs" role="group" aria-label="Show prices for">${tabs}</div>
          <div class="cart-list-head">
            <p class="muted">${store === "all" ? "Showing each item at its cheapest store." : `Showing ${escapeHtml(storeName(store))} prices${totals.missing ? ` · ${totals.missing} ${totals.missing === 1 ? "item isn’t" : "items aren’t"} sold there` : ""}.`}</p>
            <button type="button" class="cart-clear" data-basket-clear>${icon("trash")}Clear basket</button>
          </div>
          <div class="cart-items">${data.lines.map((line, index) => renderCartItem(line, lines[index] || {}, index, store)).join("")}</div>
          <div class="cart-list-foot"><a class="button button-secondary" href="/search.html">${icon("search")}Add more products</a></div>
        </div>
        ${renderSavedForLater()}
      </div>
      <aside class="cart-side" aria-labelledby="priceDetailsTitle">
        <section class="panel price-details" id="priceDetails">
          <h2 id="priceDetailsTitle">Price details</h2>
          <dl class="price-lines">
            <div><dt>MRP <span class="muted">(${totals.items} ${totals.items === 1 ? "item" : "items"})</span></dt><dd>${formatPrice(totals.mrp)}</dd></div>
            <div><dt>Discount</dt><dd class="is-good">${totals.discount ? `− ${formatPrice(totals.discount)}` : formatPrice(0)}</dd></div>
            <div class="price-total"><dt>Total amount</dt><dd>${formatPrice(totals.selling)}</dd></div>
          </dl>
          <p class="price-scope muted">${totals.missing ? `${icon("alert-circle")}${totals.missing} ${totals.missing === 1 ? "item has" : "items have"} no price here and ${totals.missing === 1 ? "isn’t" : "aren’t"} counted. ` : ""}Total for ${scope}.</p>
          ${totals.discount ? `<p class="you-save">${icon("tag")}You’ll save <strong>${formatPrice(totals.discount)}</strong> on this basket</p>` : ""}
        </section>
        <section class="panel store-totals" aria-labelledby="storeTotalsTitle">
          <h2 id="storeTotalsTitle">Basket total by store</h2>
          ${store !== "all" ? "" : `<p class="muted store-best">${best ? `Cheapest single store: <strong>${escapeHtml(storeName(best.platform))}</strong> at ${formatPrice(best.total)}${best.total > mix ? `. Mixing stores saves ${formatPrice(best.total - mix)}.` : "."}` : "No single store sells every item; mixing stores is the only way to buy it all."}</p>`}
          <ul class="store-total-list">${storeRows}</ul>
        </section>
        <section class="panel compare-cta" aria-labelledby="compareCtaTitle">
          <span class="compare-cta-icon">${icon("scale")}</span>
          <div>
            <h2 id="compareCtaTitle">Compare products</h2>
            <p class="muted">${data.count > 1 ? `Price, 30-day history and deal score side by side for up to ${COMPARE_MAX} items.` : "Add one more product to compare items side by side."}</p>
          </div>
          ${data.count > 1 ? `<a class="button button-secondary" href="/compare.html">Compare side by side ${icon("arrow-right")}</a>` : ""}
        </section>
        <p class="cart-trust">${icon("shield-check")}<span>Prices from NEXBUY’s records. You buy each item on the store’s own website; delivery fees aren’t included.</span></p>
      </aside>
    </div>
    <div class="cart-bottom-bar">
      <span><s>${totals.discount ? formatPrice(totals.mrp) : ""}</s><strong>${formatPrice(totals.selling)}</strong></span>
      <a class="button button-primary" href="#priceDetails">View price details</a>
    </div>`;
}

async function loadBasket() {
  const status = document.getElementById("basketStatus");
  const results = document.getElementById("basketResults");
  if (!results) return;
  const lines = readBasket();
  if (!lines.length) {
    if (status) status.textContent = "";
    basketState.data = null;
    results.innerHTML = emptyState({
      iconName: "cart",
      title: "Your basket is empty",
      text: "Search for products and select “Add to basket” on the ones you plan to buy.",
      action: `<a class="button button-primary" href="/search.html">Find products ${icon("arrow-right")}</a>`,
    }) + renderSavedForLater();
    return;
  }
  if (!basketState.data) results.innerHTML = skeletonCards(1, 3);
  try {
    const response = await fetch("/api/compare/basket", {
      method: "POST",
      headers: {"Content-Type": "application/json", ...authHeader},
      body: JSON.stringify({lines: lines.map(line => line.ids)}),
    });
    const data = await readJson(response);
    if (!response.ok) throw new Error(apiErrorMessage(data, "Could not compare your basket."));
    basketState.data = data;
    renderBasket();
  } catch (error) {
    if (status) status.textContent = "";
    results.innerHTML = emptyState({tone: "error", title: "We couldn’t compare your basket", text: error.message});
  }
}

/* ---------- Product comparison (basket items, side by side) ---------- */

const COMPARE_KEY = "nexbuy_compare";
const COMPARE_MAX = 3;

function lineKey(line) { return String(line.ids[0]); }

function compareSelection(lines) {
  let saved = [];
  try { saved = JSON.parse(localStorage.getItem(COMPARE_KEY) || "[]"); } catch { saved = []; }
  const keys = new Set(lines.map(lineKey));
  const chosen = (Array.isArray(saved) ? saved.map(String) : []).filter(key => keys.has(key)).slice(0, COMPARE_MAX);
  if (chosen.length >= 2) return chosen;
  // Nothing usable saved: start with the first products in the basket.
  for (const line of lines) {
    if (chosen.length >= COMPARE_MAX) break;
    if (!chosen.includes(lineKey(line))) chosen.push(lineKey(line));
  }
  return chosen;
}

// Index of the single best value in a row (or -1 when there is nothing to pick or every value ties).
function bestIndex(values, prefer) {
  const known = values.map((value, index) => [value, index]).filter(([value]) => value != null && Number.isFinite(value));
  if (known.length < 2) return -1;
  const target = prefer === "low" ? Math.min(...known.map(([value]) => value)) : Math.max(...known.map(([value]) => value));
  const winners = known.filter(([value]) => value === target);
  return winners.length === known.length || winners.length > 1 ? -1 : winners[0][1];
}

function compareCell(content, isBest) {
  return `<td${isBest ? ` class="is-best"` : ""}>${isBest ? `${icon("check")}<span class="visually-hidden">Best: </span>` : ""}${content}</td>`;
}

function renderComparePicker(lines, chosen) {
  return `
    <fieldset class="compare-picker" id="comparePicker" hidden>
      <legend>Choose 2 or 3 products to compare</legend>
      <div class="compare-options">
        ${lines.map(line => {
          const key = lineKey(line);
          const on = chosen.includes(key);
          return `<label class="compare-option"><input type="checkbox" value="${key}" data-compare-pick${on ? " checked" : ""}${!on && chosen.length >= COMPARE_MAX ? " disabled" : ""}><span>${escapeHtml(line.name || `Product ${key}`)}</span></label>`;
        }).join("")}
      </div>
      <p class="compare-picker-note muted" id="comparePickerNote">${chosen.length} of ${COMPARE_MAX} selected</p>
    </fieldset>`;
}

function renderCompareTable(data, lines) {
  const items = data.items;
  const ratings = items.map(item => {
    const line = lines.find(entry => entry.ids.includes(item.product_id) || entry.ids[0] === item.product_ids[0]);
    return line && line.rating ? {value: line.rating, count: line.ratingCount} : null;
  });
  const units = new Set(items.map(item => item.unit_price && item.unit_price.unit));
  const sameUnit = units.size === 1 && !units.has(null) && !units.has(undefined);
  const row = (label, values, prefer, format) => {
    const best = prefer ? bestIndex(values, prefer) : -1;
    return `<tr><th scope="row">${label}</th>${values.map((value, index) => compareCell(format(value, index), index === best)).join("")}</tr>`;
  };
  const dash = `<span class="muted">—</span>`;
  const noPrice = item => item.stores.length ? "Out of stock" : "No recent price";
  const header = items.map((item, index) => {
    const imageUrl = safeExternalUrl(item.image_url);
    const isBestValue = data.best_value_index === index;
    return `
      <th scope="col" class="compare-product${isBestValue ? " is-best-value" : ""}">
        <span class="compare-media">${imageUrl ? `<img src="${imageUrl}" alt="" loading="lazy" decoding="async">` : icon("package")}</span>
        <span class="compare-name" title="${escapeHtml(item.name)}">${escapeHtml(item.name)}</span>
        <span class="compare-sub">${item.price != null ? `${escapeHtml(storeName(item.platform))} · ${formatPrice(item.price)}` : noPrice(item)}${item.quantity ? ` · ${escapeHtml(item.quantity)}` : ""}</span>
        ${isBestValue ? `<span class="compare-badge">${icon("sparkles")}Best value</span>` : ""}
        ${item.is_sample ? sampleTag() : ""}
      </th>`;
  }).join("");
  const rows = [
    row("Current price", items.map(item => item.price), "low", (value, index) => value == null ? `<span class="muted">${noPrice(items[index])}</span>` : formatPrice(value)),
    row("Discount off MRP", items.map(item => item.discount_percent), "high", (value, index) => value == null ? dash : `${value}% <span class="muted">(MRP ${formatPrice(items[index].mrp)})</span>`),
    row(`Lowest in ${data.history_days} days`, items.map(item => item.lowest_30d), "low", value => value == null ? dash : formatPrice(value)),
    row(`Highest in ${data.history_days} days`, items.map(item => item.highest_30d), null, value => value == null ? dash : formatPrice(value)),
    row("Today vs 30-day low", items.map(item => item.price != null && item.lowest_30d ? item.price - item.lowest_30d : null), null,
      (value, index) => value == null ? dash : items[index].highest_30d <= items[index].lowest_30d ? `<span class="muted">No price change seen</span>`
        : value <= 0 ? `<span class="compare-good">At its lowest</span>` : `${formatPrice(value)} above`),
    sameUnit ? row(`Price per ${escapeHtml(items[0].unit_price.unit)}`, items.map(item => item.unit_price && item.unit_price.value), "low", value => value == null ? dash : formatPrice(value)) : "",
    row("Rating", ratings.map(rating => rating && rating.value), "high", (value, index) => value == null ? dash : `${value.toFixed(1)} / 5${ratings[index].count ? ` <span class="muted">(${Number(ratings[index].count).toLocaleString("en-IN")})</span>` : ""}`),
    row("Stores in stock", items.map(item => item.in_stock_stores), null, (value, index) => {
      const stores = items[index].stores;
      if (!stores.length) return dash;
      return `<span class="compare-stores">${stores.map(store => `<span class="compare-store${store.in_stock ? "" : " is-out"}">${escapeHtml(storeName(store.platform))} ${store.in_stock ? formatPrice(store.price) : "· out of stock"}</span>`).join("")}</span>`;
    }),
    row("Deal score", items.map(item => item.deal_score), "high", value => value == null ? dash
      : `<span class="score"><strong>${value}</strong> / 100<span class="score-bar" aria-hidden="true"><span class="score-fill score-${Math.min(10, Math.max(0, Math.round(value / 10)))}"></span></span></span>`),
  ].join("");
  const buy = items.map(item => {
    const url = safeExternalUrl(item.url);
    return `<td>${url ? `<a class="button button-primary compare-buy" href="${url}" target="_blank" rel="noopener noreferrer">Buy at ${escapeHtml(storeName(item.platform))}<span class="visually-hidden"> (opens in a new tab)</span></a>` : dash}</td>`;
  }).join("");
  return `
    <div class="table-wrap compare-wrap">
      <table class="compare-table">
        <caption class="visually-hidden">Comparison of ${items.length} basket products</caption>
        <thead><tr><td class="compare-corner"></td>${header}</tr></thead>
        <tbody>${rows}<tr class="compare-buy-row"><th scope="row"><span class="visually-hidden">Buy</span></th>${buy}</tr></tbody>
      </table>
    </div>
    <p class="muted compare-note"><span class="compare-note-mark">${icon("check")}</span> marks the best in each row. ${escapeHtml(data.note)}</p>`;
}

async function loadComparison() {
  const section = document.getElementById("compareSection");
  if (!section) return;
  const lines = readBasket();
  const chosen = compareSelection(lines);
  const pickerOpen = section.querySelector("#comparePicker:not([hidden])") !== null;
  section.innerHTML = lines.length < 2 ? `<div id="compareBody" aria-live="polite"></div>` : `
    <div class="compare-head">
      <div>
        <h2 id="compareTitle">${Math.min(chosen.length, COMPARE_MAX)} of ${lines.length} basket ${lines.length === 1 ? "product" : "products"} compared</h2>
        <p class="muted">Pick up to ${COMPARE_MAX} with “Manage products”.</p>
      </div>
      ${lines.length > 1 ? `<button type="button" class="button button-primary" data-compare-manage aria-expanded="${pickerOpen}" aria-controls="comparePicker">${icon("scale")}Manage products</button>` : ""}
    </div>
    ${lines.length > 1 ? renderComparePicker(lines, chosen) : ""}
    <div id="compareBody" aria-live="polite"></div>`;
  const picker = section.querySelector("#comparePicker");
  if (pickerOpen && picker) picker.hidden = false;
  const body = section.querySelector("#compareBody");
  if (lines.length < 2 || chosen.length < 2) {
    body.innerHTML = lines.length < 2
      ? emptyState({iconName: "scale", title: lines.length ? "Add one more product to compare" : "Your basket is empty",
          text: "Compare works on products in your basket. Add at least 2 from your search results.",
          action: `<a class="button button-primary" href="/search.html">Find products ${icon("arrow-right")}</a>`})
      : `<p class="compare-empty">${icon("scale")}Choose at least 2 products with “Manage products”.</p>`;
    return;
  }
  const picked = chosen.map(key => lines.find(line => lineKey(line) === key)).filter(Boolean);
  body.innerHTML = `<div class="skeleton compare-sk"></div>`;
  try {
    const response = await fetch("/api/compare/products", {
      method: "POST",
      headers: {"Content-Type": "application/json", ...authHeader},
      body: JSON.stringify({lines: picked.map(line => line.ids)}),
    });
    const data = await readJson(response);
    if (!response.ok) throw new Error(apiErrorMessage(data, "Could not compare these products."));
    body.innerHTML = renderCompareTable(data, picked);
  } catch (error) {
    body.innerHTML = `<p class="compare-empty is-error">${icon("alert-circle")}${escapeHtml(error.message)}</p>`;
  }
}

function initBasketPage() {
  const results = document.getElementById("basketResults");
  if (!results) return;
  const refocus = selector => requestAnimationFrame(() => document.querySelector(selector)?.focus());
  results.addEventListener("click", event => {
    const target = event.target instanceof Element ? event.target : null;
    if (!target) return;
    const tab = target.closest("[data-basket-store]");
    if (tab) {
      basketState.store = tab.dataset.basketStore;
      renderBasket();
      refocus(`.cart-tab[data-basket-store="${CSS.escape(basketState.store)}"]`);
      return;
    }
    const remove = target.closest("[data-basket-remove]");
    const save = target.closest("[data-basket-save]");
    if (remove || save) {
      const lines = readBasket();
      const index = Number((remove || save).dataset[remove ? "basketRemove" : "basketSave"]);
      const [line] = lines.splice(index, 1);
      writeBasket(lines);
      if (save && line) {
        // Keep a picture and the price it had, so the saved list still shows what the product was.
        const shown = basketState.data && basketState.data.lines[index];
        const best = shown && (shown.cheapest || shown.offers[0]);
        const snapshot = best ? {image_url: best.image_url || shown.image_url || null, price: best.price ?? null,
          platform: best.platform || null, saved_on: new Date().toISOString()} : {};
        writeSaved([{...line, ...snapshot}, ...readSaved().filter(saved => saved.ids[0] !== line.ids[0])]);
      }
      showToast(save ? "Saved for later. You’ll find it below your basket." : "Removed from your basket.", "success");
      basketState.data = null;
      void loadBasket().then(() => refocus(".cart-tab[aria-pressed='true'], #savedTitle"));
      return;
    }
    const move = target.closest("[data-saved-move]");
    if (move) {
      const saved = readSaved();
      const [line] = saved.splice(Number(move.dataset.savedMove), 1);
      const lines = readBasket();
      if (lines.length >= BASKET_LIMIT) { showToast(`Your basket can hold up to ${BASKET_LIMIT} products.`, "error"); return; }
      writeSaved(saved);
      if (line && !lines.some(entry => entry.ids[0] === line.ids[0])) writeBasket([...lines, line]);
      showToast("Moved to your basket.", "success");
      basketState.data = null;
      void loadBasket();
      return;
    }
    const deleteSaved = target.closest("[data-saved-remove]");
    if (deleteSaved) {
      const saved = readSaved();
      saved.splice(Number(deleteSaved.dataset.savedRemove), 1);
      writeSaved(saved);
      showToast("Deleted from saved for later.", "success");
      if (basketState.data) renderBasket(); else void loadBasket();
      return;
    }
    if (target.closest("[data-basket-clear]")) {
      if (!confirm("Remove every product from your basket?")) return;
      writeBasket([]);
      showToast("Your basket is now empty.", "success");
      basketState.data = null;
      void loadBasket();
    }
  });
  results.addEventListener("change", event => {
    const box = event.target;
    if (box instanceof HTMLSelectElement && box.matches("[data-basket-qty]")) {
      const index = Number(box.dataset.basketQty);
      const lines = readBasket();
      if (lines[index]) { lines[index].qty = Number(box.value); writeBasket(lines); }
      renderBasket();
      refocus(`[data-basket-qty="${index}"]`);
      return;
    }
  });
  void loadBasket();
}

// Compare page (/compare.html): 2-3 products from the basket, side by side.
function initComparePage() {
  const section = document.getElementById("compareSection");
  if (!section) return;
  section.addEventListener("click", event => {
    const manage = event.target instanceof Element && event.target.closest("[data-compare-manage]");
    if (!manage) return;
    const picker = document.getElementById("comparePicker");
    if (!picker) return;
    picker.hidden = !picker.hidden;
    manage.setAttribute("aria-expanded", String(!picker.hidden));
    if (!picker.hidden) picker.querySelector("input:not(:disabled)")?.focus();
  });
  section.addEventListener("change", event => {
    const box = event.target;
    if (!(box instanceof HTMLInputElement) || !box.matches("[data-compare-pick]")) return;
    const picker = box.closest("#comparePicker");
    const chosen = Array.from(picker.querySelectorAll("[data-compare-pick]:checked"), input => input.value);
    localStorage.setItem(COMPARE_KEY, JSON.stringify(chosen));
    picker.querySelectorAll("[data-compare-pick]").forEach(input => { input.disabled = !input.checked && chosen.length >= COMPARE_MAX; });
    const note = document.getElementById("comparePickerNote");
    if (note) note.textContent = `${chosen.length} of ${COMPARE_MAX} selected`;
    if (chosen.length >= 2) void loadComparison().then(() => document.querySelector(`[data-compare-pick][value="${box.value}"]`)?.focus());
    else {
      const body = document.getElementById("compareBody");
      if (body) body.innerHTML = `<p class="compare-empty">${icon("scale")}Choose at least 2 products to compare.</p>`;
    }
  });
  void loadComparison();
}

/* ---------- Price history ---------- */

// Store colours (checked with the palette validator); each store also gets its own marker shape and a
// direct label, so the lines never rely on colour alone.
const chartColors = {Amazon: "#c2410c", Flipkart: "#2f5fe3", BlinkIt: "#15803d", Zepto: "#7c3aed"};
const fallbackChartColors = ["#0f766e", "#be185d", "#4d7c0f", "#475569"];
const chartShapes = {Amazon: "circle", Flipkart: "square", BlinkIt: "diamond", Zepto: "triangle"};
const HISTORY_RANGES = [["7", "7D", "Last 7 days"], ["30", "30D", "Last 30 days"], ["90", "90D", "Last 90 days"], ["365", "1Y", "Last year"], ["all", "All", "All time"]];

// Short axis prices: ₹850, ₹2.5k, ₹28k, ₹1.4L.
function compactPrice(value) {
  const trim = number => String(Number(number.toFixed(number < 10 ? 1 : 0)));
  if (value >= 100000) return `₹${Number((value / 100000).toFixed(2))}L`;
  if (value >= 1000) return `₹${trim(value / 1000)}k`;
  return `₹${Math.round(value)}`;
}
const DAY_MS = 24 * 60 * 60 * 1000;

function historyPoints(history) {
  return history
    .map(row => ({time: new Date(row.observed_at).getTime(), price: Number(row.selling_price), mrp: Number(row.mrp) || null, platform: row.platform, row}))
    .filter(point => Number.isFinite(point.time) && Number.isFinite(point.price) && point.price > 0)
    .sort((a, b) => a.time - b.time);
}

function chartColorFor(platform, index) { return chartColors[platform] || fallbackChartColors[index % fallbackChartColors.length]; }
function chartShapeFor(platform, index) { return chartShapes[platform] || ["circle", "square", "diamond", "triangle"][index % 4]; }

// An 8px marker with a 2px white ring, in the store’s shape.
function chartMarker(shape, cx, cy, color, extra = "") {
  const ring = `stroke="#fff" stroke-width="2" fill="${color}"${extra}`;
  const X = cx.toFixed(1), Y = cy.toFixed(1);
  if (shape === "square") return `<rect x="${(cx - 4).toFixed(1)}" y="${(cy - 4).toFixed(1)}" width="8" height="8" rx="1.5" ${ring}/>`;
  if (shape === "diamond") return `<path d="M${X} ${(cy - 5.5).toFixed(1)}L${(cx + 5.5).toFixed(1)} ${Y}L${X} ${(cy + 5.5).toFixed(1)}L${(cx - 5.5).toFixed(1)} ${Y}Z" ${ring}/>`;
  if (shape === "triangle") return `<path d="M${X} ${(cy - 5.5).toFixed(1)}L${(cx + 5).toFixed(1)} ${(cy + 4).toFixed(1)}L${(cx - 5).toFixed(1)} ${(cy + 4).toFixed(1)}Z" ${ring}/>`;
  return `<circle cx="${X}" cy="${Y}" r="4.5" ${ring}/>`;
}

function niceSteps(low, high, count = 4) {
  const rawStep = Math.max((high - low) / count, high * 0.005, 1);
  const magnitude = 10 ** Math.floor(Math.log10(rawStep));
  const step = [1, 2, 2.5, 5, 10].map(m => m * magnitude).find(s => s >= rawStep);
  let min = Math.floor(low / step) * step, max = Math.ceil(high / step) * step;
  if (min === max) { min -= step; max += step; }
  return {min: Math.max(0, min), max, step};
}

// Line chart of recorded prices, one line per store, with a dot on each line’s latest price.
function drawPriceChart(host, points) {
  const width = Math.round(Math.max(300, host.clientWidth || 760));
  const narrow = width < 560;
  const height = narrow ? 240 : 300, top = 16, bottom = 36, left = narrow ? 50 : 60;
  const platforms = [...new Set(points.map(point => point.platform))];
  const multi = platforms.length > 1;
  const right = 24;
  const minTime = points[0].time, maxTime = points[points.length - 1].time;
  const prices = points.map(point => point.price);
  const base = niceSteps(Math.min(...prices), Math.max(...prices), 2);
  // One step of breathing room above and below the lines.
  const scale = {step: base.step, min: Math.max(0, base.min - base.step), max: base.max + base.step};
  const plotW = width - left - right, plotH = height - top - bottom;
  const x = time => left + (maxTime === minTime ? plotW / 2 : (time - minTime) / (maxTime - minTime) * plotW);
  const y = price => top + (scale.max - price) / (scale.max - scale.min) * plotH;
  const yTicks = [];
  for (let value = scale.min; value <= scale.max + scale.step / 2; value += scale.step) yTicks.push(value);
  const span = maxTime - minTime;
  const tickCount = narrow ? 3 : 5;
  const xTicks = span === 0 ? [minTime] : Array.from({length: tickCount}, (_, i) => minTime + span * i / (tickCount - 1));
  const label = time => span < 2 * DAY_MS
    ? new Date(time).toLocaleString("en-US", {month: "short", day: "numeric", hour: "numeric", minute: "2-digit"})
    : new Date(time).toLocaleDateString("en-US", {month: "short", day: "numeric", ...(span > 300 * DAY_MS ? {year: "2-digit"} : {})});
  const anchor = () => "middle";
  const series = platforms.map((platform, index) => {
    const own = points.filter(point => point.platform === platform);
    const color = chartColorFor(platform, index), shape = chartShapeFor(platform, index);
    const d = own.map((point, i) => `${i === 0 ? "M" : "L"}${x(point.time).toFixed(1)} ${y(point.price).toFixed(1)}`).join("");
    const last = own[own.length - 1];
    const marker = chartMarker(multi ? shape : "circle", x(last.time), y(last.price), color);
    return `<g class="chart-series">${own.length > 1 ? `<path d="${d}" fill="none" stroke="${color}" stroke-width="2.5" stroke-linejoin="round" stroke-linecap="round"/>` : ""}${marker}</g>`;
  }).join("");
  host.innerHTML = `
    <figure class="price-chart">
      <div class="chart-stage">
        <svg class="chart-svg" viewBox="0 0 ${width} ${height}" width="${width}" height="${height}" tabindex="0" role="img"
          aria-label="Price over time for ${escapeHtml(platforms.map(storeName).join(", "))}, ${escapeHtml(formatDate(minTime))} to ${escapeHtml(formatDate(maxTime))}. Use the left and right arrow keys to read each price; the table below lists them all.">
          ${yTicks.map(value => `<line x1="${left}" x2="${width - right}" y1="${y(value).toFixed(1)}" y2="${y(value).toFixed(1)}" class="chart-grid"/>
            <text x="${left - 10}" y="${(y(value) + 4).toFixed(1)}" text-anchor="end" class="chart-label">${escapeHtml(compactPrice(value))}</text>`).join("")}
          ${xTicks.map((time, i) => `<text x="${x(time).toFixed(1)}" y="${height - 10}" text-anchor="${anchor(time, i)}" class="chart-label">${escapeHtml(label(time))}</text>`).join("")}
          <line class="chart-crosshair" x1="0" x2="0" y1="${top}" y2="${height - bottom}" visibility="hidden"/>
          ${series}
          <g class="chart-focus"></g>
          <rect class="chart-hit" x="${left}" y="${top}" width="${plotW}" height="${plotH}" fill="transparent"/>
        </svg>
        <div class="chart-tooltip" role="presentation" hidden></div>
      </div>
      <figcaption><ul class="chart-legend">${platforms.map((platform, index) => `<li><svg class="legend-key" viewBox="0 0 14 14" aria-hidden="true" focusable="false">${chartMarker(multi ? chartShapeFor(platform, index) : "circle", 7, 7, chartColorFor(platform, index))}</svg>${escapeHtml(storeName(platform))}</li>`).join("")}</ul></figcaption>
    </figure>`;

  // Hover / keyboard readout: one tooltip listing every store’s price at the nearest reading.
  const svg = host.querySelector(".chart-svg"), tooltip = host.querySelector(".chart-tooltip");
  const crosshair = svg.querySelector(".chart-crosshair"), focusLayer = svg.querySelector(".chart-focus");
  const times = [...new Set(points.map(point => point.time))];
  let active = -1;
  const show = index => {
    active = Math.max(0, Math.min(times.length - 1, index));
    const time = times[active];
    const cx = x(time);
    crosshair.setAttribute("x1", cx.toFixed(1)); crosshair.setAttribute("x2", cx.toFixed(1)); crosshair.setAttribute("visibility", "visible");
    tooltip.replaceChildren();
    const head = document.createElement("p"); head.className = "chart-tooltip-date"; head.textContent = formatDate(time, true); tooltip.append(head);
    let focusMarks = "";
    platforms.forEach((platform, index) => {
      const atTime = points.filter(point => point.platform === platform && point.time <= time);
      if (!atTime.length) return;
      const point = atTime[atTime.length - 1];
      const row = document.createElement("p"); row.className = "chart-tooltip-row";
      const key = document.createElement("span"); key.className = "chart-tooltip-key"; key.style.setProperty("--key", chartColorFor(platform, index));
      const value = document.createElement("strong"); value.textContent = formatPrice(point.price);
      const name = document.createElement("span"); name.textContent = storeName(platform) + (point.time === time ? "" : " (earlier)");
      row.append(key, value, name); tooltip.append(row);
      focusMarks += chartMarker(chartShapeFor(platform, index), cx, y(point.price), chartColorFor(platform, index), ` class="chart-focus-mark"`);
    });
    focusLayer.innerHTML = focusMarks;
    tooltip.hidden = false;
    const scaleX = svg.getBoundingClientRect().width / width;
    const px = cx * scaleX, stageW = svg.getBoundingClientRect().width;
    let tipLeft = px + 14;
    if (tipLeft + tooltip.offsetWidth > stageW) tipLeft = Math.max(4, px - tooltip.offsetWidth - 14);
    tooltip.style.left = `${tipLeft}px`;
    tooltip.style.top = `${top * scaleX}px`;
  };
  const hide = () => { active = -1; tooltip.hidden = true; crosshair.setAttribute("visibility", "hidden"); focusLayer.innerHTML = ""; };
  const nearest = clientX => {
    const box = svg.getBoundingClientRect();
    const sx = (clientX - box.left) * width / box.width;
    let best = 0;
    times.forEach((time, i) => { if (Math.abs(x(time) - sx) < Math.abs(x(times[best]) - sx)) best = i; });
    return best;
  };
  svg.addEventListener("pointermove", event => show(nearest(event.clientX)));
  svg.addEventListener("pointerdown", event => show(nearest(event.clientX)));
  svg.addEventListener("pointerleave", () => { if (document.activeElement !== svg) hide(); });
  svg.addEventListener("focus", () => show(times.length - 1));
  svg.addEventListener("blur", hide);
  svg.addEventListener("keydown", event => {
    const moves = {ArrowLeft: -1, ArrowRight: 1, Home: -Infinity, End: Infinity};
    if (!(event.key in moves)) { if (event.key === "Escape") hide(); return; }
    event.preventDefault();
    const step = moves[event.key];
    show(Number.isFinite(step) ? (active < 0 ? times.length - 1 : active + step) : step < 0 ? 0 : times.length - 1);
  });
}

function historyStats(points) {
  const prices = points.map(point => point.price);
  const latestByStore = new Map();
  points.forEach(point => latestByStore.set(point.platform, point));
  const latest = [...latestByStore.values()].sort((a, b) => a.price - b.price)[0];
  const lowPoint = points.reduce((best, point) => point.price < best.price ? point : best, points[0]);
  const highPoint = points.reduce((best, point) => point.price > best.price ? point : best, points[0]);
  const sameStore = points.filter(point => point.platform === latest.platform);
  const previous = sameStore.length > 1 ? sameStore[sameStore.length - 2] : null;
  return {
    latest, previous, lowPoint, highPoint,
    average: prices.reduce((sum, price) => sum + price, 0) / prices.length,
    count: points.length,
    first: points[0],
  };
}

function renderPriceNow(stats) {
  const {latest, previous, lowPoint, highPoint} = stats;
  const mrp = latest.mrp && latest.mrp > latest.price ? latest.mrp : null;
  const off = mrp ? Math.round((mrp - latest.price) / mrp * 100) : 0;
  let status;
  if (stats.count === 1) status = `<span class="price-status">${icon("clock")}First price recorded</span>`;
  else if (latest.price <= lowPoint.price) status = `<span class="price-status is-good">${icon("check")}Lowest price we’ve recorded</span>`;
  else status = `<span class="price-status is-warn">${icon("trending-up")}${formatPrice(latest.price - lowPoint.price)} above the lowest (${escapeHtml(formatDate(lowPoint.time))})</span>`;
  const change = previous && previous.price !== latest.price
    ? `<span class="price-change ${latest.price < previous.price ? "is-down" : "is-up"}">${icon(latest.price < previous.price ? "arrow-down-circle" : "trending-up")}${latest.price < previous.price ? "Down" : "Up"} ${formatPrice(Math.abs(latest.price - previous.price))} since ${escapeHtml(formatDate(previous.time))}</span>`
    : previous ? `<span class="price-change">No change since ${escapeHtml(formatDate(previous.time))}</span>` : "";
  const range = highPoint.price - lowPoint.price;
  const position = range > 0 ? Math.round((latest.price - lowPoint.price) / range * 100) : 50;
  return `
    <section class="price-now" aria-label="Current price">
      <div class="price-now-main">
        <p class="stat-label">Current lowest price</p>
        <p class="price-now-value">${formatPrice(latest.price)}${mrp ? `<s>${formatPrice(mrp)}</s><span class="price-now-off">${off}% off</span>` : ""}</p>
        <p class="price-now-store">${storeLogo(latest.platform)}<span class="muted">· seen ${escapeHtml(formatDate(latest.time, true))}</span></p>
        <div class="price-now-tags">${status}${change}</div>
      </div>
      <div class="price-range-card">
        <p class="stat-label">Where today’s price sits</p>
        ${range > 0 ? `
        <div class="price-range-bar" role="img" aria-label="Today’s price ${formatPrice(latest.price)} is ${position}% of the way from the lowest ${formatPrice(lowPoint.price)} to the highest ${formatPrice(highPoint.price)}">
          <span class="price-range-track"></span>
          <span class="price-range-dot pos-${Math.round(position / 5) * 5}"></span>
        </div>
        <div class="price-range-ends">
          <span><strong>${formatPrice(lowPoint.price)}</strong>Lowest · ${escapeHtml(formatDate(lowPoint.time))}</span>
          <span><strong>${formatPrice(highPoint.price)}</strong>Highest · ${escapeHtml(formatDate(highPoint.time))}</span>
        </div>` : `
        <p class="price-range-flat">${icon("check")}${stats.count === 1 ? "Only one price so far, so there’s no range yet." : `The same ${formatPrice(latest.price)} every time we checked.`}</p>`}
      </div>
    </section>`;
}

function renderHistoryTable(container, history) {

  const pageSize = 15;
  let sortKey = "observed_at", sortDir = -1, page = 0;
  const draw = () => {
    const rows = [...history].sort((a, b) => {
      const av = sortKey === "selling_price" ? Number(a[sortKey]) : sortKey === "observed_at" ? new Date(a[sortKey]).getTime() : storeName(a[sortKey]);
      const bv = sortKey === "selling_price" ? Number(b[sortKey]) : sortKey === "observed_at" ? new Date(b[sortKey]).getTime() : storeName(b[sortKey]);
      return (av > bv ? 1 : av < bv ? -1 : 0) * sortDir;
    });
    const pages = Math.max(1, Math.ceil(rows.length / pageSize));
    page = Math.min(page, pages - 1);
    const visible = rows.slice(page * pageSize, page * pageSize + pageSize);
    const header = (key, label, extra = "") => {
      const active = sortKey === key;
      const sortState = active ? (sortDir === 1 ? "ascending" : "descending") : "none";
      return `<th scope="col" aria-sort="${sortState}" class="${extra}"><button type="button" class="sort-button" data-sort="${key}">${label}<span aria-hidden="true">${active ? (sortDir === 1 ? " ▲" : " ▼") : ""}</span></button></th>`;
    };
    container.innerHTML = `
      <div class="table-wrap">
        <table class="data-table">
          <caption class="visually-hidden">Recorded prices. Select a column heading to sort.</caption>
          <thead><tr>${header("observed_at", "Date seen")}${header("platform", "Store")}${header("selling_price", "Price", "num")}<th scope="col" class="num">MRP</th><th scope="col">Stock</th></tr></thead>
          <tbody>${visible.map(row => `
            <tr>
              <td>${escapeHtml(formatDate(row.observed_at, true))}</td>
              <td>${escapeHtml(storeName(row.platform))}</td>
              <td class="num">${formatPrice(row.selling_price)}</td>
              <td class="num muted">${row.mrp ? formatPrice(row.mrp) : "—"}</td>
              <td>${(stock => stock ? `<span class="${stock.out ? "stock-out" : "muted"}">${escapeHtml(stock.text)}</span>` : `<span class="muted">—</span>`)(stockLabel(row.availability))}</td>
            </tr>`).join("")}</tbody>
        </table>
      </div>
      ${pages > 1 ? `
      <nav class="pagination" aria-label="Price table pages">
        <button type="button" class="button button-secondary" data-page="prev" ${page === 0 ? "disabled" : ""}>Previous</button>
        <span>Page ${page + 1} of ${pages}</span>
        <button type="button" class="button button-secondary" data-page="next" ${page >= pages - 1 ? "disabled" : ""}>Next</button>
      </nav>` : ""}`;
  };
  container.addEventListener("click", event => {
    const target = event.target instanceof Element ? event.target : null;
    const sort = target && target.closest("[data-sort]");
    if (sort) {
      const key = sort.dataset.sort;
      sortDir = sortKey === key ? -sortDir : (key === "observed_at" ? -1 : 1);
      sortKey = key;
      page = 0;
      draw();
      container.querySelector(`[data-sort="${key}"]`)?.focus();
      return;
    }
    const pager = target && target.closest("[data-page]");
    if (pager) {
      page += pager.dataset.page === "next" ? 1 : -1;
      draw();
      container.querySelector(`[data-page="${pager.dataset.page}"]`)?.focus();
    }
  });
  draw();
}

/* ---------- Share card: the price check as a picture for WhatsApp ---------- */

const SHARE_SIZE = 1080;
const SHARE_TONES = {
  good: {ink: "#166534", soft: "#ecfdf3", line: "#bbf7d0"},
  warn: {ink: "#92400e", soft: "#fffbeb", line: "#fde68a"},
  info: {ink: "#1d4ed8", soft: "#eff6ff", line: "#bfdbfe"},
};

// What the card says, in plain text. It follows the page’s own price check and never claims more than it does.
function shareFacts(data, stats) {
  const {latest} = stats;
  const check = data.check;
  const store = storeName(latest.platform);
  const local = ["BlinkIt", "Zepto"].includes(latest.platform) && data.city ? ` in ${data.city}` : "";
  const mrp = latest.mrp && latest.mrp > latest.price ? latest.mrp : null;
  // Friends don’t see the product page, so the brand and pack size go with the name.
  const has = part => String(data.name).toLowerCase().replace(/\s/g, "").includes(String(part).toLowerCase().replace(/\s/g, ""));
  const facts = {
    name: data.brand && !has(data.brand) ? `${data.brand} ${data.name}` : data.name,
    pack: data.quantity && !has(data.quantity) && !/^1 (pc|unit|piece)s?$/i.test(data.quantity) ? data.quantity : "", store: `${store}${local}`, price: formatPrice(latest.price), was: mrp ? `MRP ${formatPrice(mrp)}` : "",
    seen: `Price seen on ${formatDate(latest.time)}`, tone: "info", title: "Latest price recorded", text: "Prices change often, so check the store.",
  };
  if (!check) return facts;
  const {action, price, at, platform, difference} = check.advice;
  const say = (tone, title, text) => ({...facts, tone, title, text});
  if (action === "out_of_stock") return say("warn", "Out of stock", "The store had none left when we last checked.");
  if (action === "stale") return say("warn", "This price may have changed", "It was recorded more than 30 days ago.");
  if (check.verdict === "smaller") {
    const reason = check.lowest_mrp_platform
      ? `${storeName(check.lowest_mrp_platform)} shows an MRP of ${formatPrice(check.lowest_mrp)} for the same product, not ${formatPrice(check.mrp)}.`
      : `The MRP was ${formatPrice(check.lowest_mrp)} on ${formatDate(check.lowest_mrp_at)}. Later it was ${formatPrice(check.mrp)}.`;
    return say("warn", check.checked > 0 ? `Checked: ${check.checked}% off, not ${check.claimed}%` : `No real saving, though it says ${check.claimed}% off`, reason);
  }
  if (action === "buy") return {...say("good", `Real price drop: ${Math.round(difference / price * 100)}% lower`,
    `We recorded ${formatPrice(price)} on ${formatDate(at)}.`), was: formatPrice(price), struck: true};
  if (action === "switch") return say("warn", `Cheaper on ${storeName(platform)}: ${formatPrice(price)}`, `Same product, ${formatPrice(difference)} less there on ${formatDate(at)}.`);
  if (action === "wait") return say("warn", "Wait if you can", `It was ${formatPrice(price)} on ${formatDate(at)}, ${formatPrice(difference)} less than this.`);
  if (action === "steady") return say("info", "No need to rush", `The price was about the same on the ${check.days} days we recorded it.`);
  if (check.verdict === "confirmed") return say("info", "No sign of a raised MRP", `${check.claimed}% off the MRP. The highest price we’ve recorded is ${formatPrice(check.highest_price)}.`);
  if (check.verdict === "unchecked") return say("info", `${check.claimed}% off, not checked yet`, "We’ve recorded this on one day only, so there’s nothing to compare the MRP with yet.");
  return facts;
}

function shareText(facts) {
  const online = !["localhost", "127.0.0.1"].includes(location.hostname);  // a link to this computer opens nowhere else
  return [`${facts.name}${facts.pack ? `, ${facts.pack}` : ""}`, `${facts.price} on ${facts.store}`, "", `*${facts.title}*`, facts.text, "",
    `${facts.seen}. Checked with NEXBUY: check before you buy.`, ...(online ? [location.href] : [])].join("\n");
}

function loadCanvasImage(url) {
  return new Promise(resolve => {
    const image = new Image();
    const done = value => { clearTimeout(timer); resolve(value); };
    const timer = setTimeout(() => done(null), 6000);
    image.crossOrigin = "anonymous";  // without this the finished picture could not be saved
    image.onload = () => done(image);
    image.onerror = () => done(null);  // the card is still useful without the photo
    image.src = url;
  });
}

// The page has already loaded this photo in a way a picture can’t reuse, so it is asked for under its own address.
async function loadSharePhoto(url) {
  const own = new URL(url);
  own.searchParams.set("share", "1");
  return await loadCanvasImage(own.href) || loadCanvasImage(url);
}

// Break text into lines that fit; the last line allowed gets "…" when there is more.
function wrapCanvasText(context, text, width, maxLines) {
  const lines = [];
  let line = "";
  const words = String(text).split(/\s+/).filter(Boolean);
  for (let index = 0; index < words.length; index++) {
    const next = line ? `${line} ${words[index]}` : words[index];
    if (!line || context.measureText(next).width <= width) { line = next; continue; }
    if (lines.length === maxLines - 1) { line = `${line}…`; break; }
    lines.push(line);
    line = words[index];
  }
  while (line.length > 2 && context.measureText(line).width > width) line = `${line.replace(/…$/, "").slice(0, -1)}…`;
  if (line) lines.push(line);
  return lines;
}

async function drawShareCard(canvas, facts, imageUrl) {
  const [photo, mark] = await Promise.all([
    imageUrl ? loadSharePhoto(imageUrl) : null, loadCanvasImage("/assets/nexbuy-mark.svg?v=2"),
    ...["500", "700", "800"].map(weight => document.fonts.load(`${weight} 40px Inter`, "Price ₹1").catch(() => null)),
    document.fonts.load("700 40px Unbounded", "NEXBUY").catch(() => null),
  ]);
  const size = SHARE_SIZE, pad = 72, inner = size - pad * 2;
  const context = canvas.getContext("2d");
  const tone = SHARE_TONES[facts.tone];
  const font = (weight, pixels) => { context.font = `${weight} ${pixels}px Inter, "Segoe UI", Arial, sans-serif`; };
  const box = (x, y, width, height, radius, fill, stroke) => {
    context.beginPath();
    context.roundRect(x, y, width, height, radius);
    context.fillStyle = fill;
    context.fill();
    if (stroke) { context.strokeStyle = stroke; context.lineWidth = 2; context.stroke(); }
  };
  canvas.width = canvas.height = size;
  context.textBaseline = "alphabetic";
  const background = context.createLinearGradient(0, 0, size, size);
  background.addColorStop(0, "#eaf1ff");
  background.addColorStop(.45, "#ffffff");
  background.addColorStop(1, "#eef2ff");
  context.fillStyle = background;
  context.fillRect(0, 0, size, size);

  // Header: logo, name and what this is
  if (mark) context.drawImage(mark, pad, 60, 76, 76);
  context.font = '700 42px Unbounded, Inter, "Segoe UI", Arial, sans-serif';
  context.fillStyle = "#0f172a";
  context.fillText("NEX", pad + 96, 114);
  const nexWidth = context.measureText("NEX").width;
  context.fillStyle = "#3b4fe0";
  context.fillText("BUY", pad + 96 + nexWidth, 114);
  font(700, 28);
  context.fillStyle = "#1d4ed8";
  context.textAlign = "right";
  context.fillText("PRICE CHECK", size - pad, 109);
  context.textAlign = "left";

  // Product: photo, name, store
  const top = 184, photoSize = 300;
  box(pad, top, photoSize, photoSize, 28, "#ffffff", "#dbe3f0");
  if (photo) {
    const scale = Math.min((photoSize - 40) / photo.width, (photoSize - 40) / photo.height);
    const width = photo.width * scale, height = photo.height * scale;
    context.drawImage(photo, pad + (photoSize - width) / 2, top + (photoSize - height) / 2, width, height);
  } else if (mark) context.drawImage(mark, pad + 90, top + 90, 120, 120);
  const textX = pad + photoSize + 40, textWidth = size - pad - textX;
  font(700, 44);
  context.fillStyle = "#0f172a";
  const nameLines = wrapCanvasText(context, facts.name, textWidth, 4);
  nameLines.forEach((line, index) => context.fillText(line, textX, top + 46 + index * 56));
  font(500, 34);
  context.fillStyle = "#475569";
  context.fillText(wrapCanvasText(context, `${facts.pack ? `${facts.pack} · ` : ""}on ${facts.store}`, textWidth, 1)[0], textX, top + 46 + nameLines.length * 56 + 6);

  // Price
  font(800, 124);
  context.fillStyle = "#0f172a";
  context.fillText(facts.price, pad - 4, 624);
  const priceWidth = context.measureText(facts.price).width;
  if (facts.was) {
    font(500, 46);
    context.fillStyle = "#64748b";
    const wasX = pad + priceWidth + 32, wasWidth = context.measureText(facts.was).width;
    if (wasX + wasWidth <= size - pad) {
      context.fillText(facts.was, wasX, 618);
      if (facts.struck) context.fillRect(wasX - 4, 600, wasWidth + 8, 4);
    }
  }

  // The verdict
  font(800, 50);
  const titleLines = wrapCanvasText(context, facts.title, inner - 80, 2);
  font(500, 35);
  const detailLines = wrapCanvasText(context, facts.text, inner - 80, 3);
  const panelHeight = 72 + titleLines.length * 60 + detailLines.length * 48;
  box(pad, 684, inner, panelHeight, 32, tone.soft, tone.line);
  font(800, 50);
  context.fillStyle = tone.ink;
  titleLines.forEach((line, index) => context.fillText(line, pad + 40, 756 + index * 60));
  font(500, 35);
  context.fillStyle = "#334155";
  detailLines.forEach((line, index) => context.fillText(line, pad + 40, 756 + titleLines.length * 60 + index * 48 - 6));

  // Footer
  font(700, 34);
  context.fillStyle = "#0f172a";
  context.fillText("Check before you buy.", pad, size - 48);
  font(500, 28);
  context.fillStyle = "#475569";
  context.textAlign = "right";
  context.fillText(facts.seen, size - pad, size - 49);
  context.textAlign = "left";
}

async function openShareCard(data, stats, opener) {
  const facts = shareFacts(data, stats);
  const text = shareText(facts);
  const dialog = document.createElement("dialog");
  dialog.className = "share-dialog";
  dialog.setAttribute("aria-labelledby", "shareTitle");
  dialog.innerHTML = `
    <div class="share-head">
      <h2 id="shareTitle">Share this price</h2>
      <button type="button" class="icon-button" data-share="close" aria-label="Close">${icon("close")}</button>
    </div>
    <div class="share-preview is-loading"><canvas role="img"></canvas></div>
    <div class="share-actions">
      <button type="button" class="button button-primary" data-share="picture" hidden>${icon("share")}Share picture</button>
      <button type="button" class="button button-secondary" data-share="download" disabled>${icon("arrow-down-circle")}Download picture</button>
      <a class="button button-secondary" href="https://wa.me/?text=${encodeURIComponent(text)}" target="_blank" rel="noopener noreferrer">${icon("message")}Send text on WhatsApp<span class="visually-hidden"> (opens in a new tab)</span></a>
      <button type="button" class="button button-secondary" data-share="copy">${icon("inbox")}Copy text</button>
    </div>
    <p class="share-note" role="status"></p>`;
  document.body.append(dialog);
  const canvas = dialog.querySelector("canvas");
  const note = dialog.querySelector(".share-note");
  const button = name => dialog.querySelector(`[data-share="${name}"]`);
  canvas.setAttribute("aria-label", `Picture to share. ${facts.name}${facts.pack ? `, ${facts.pack}` : ""}, ${facts.price} on ${facts.store}. ${facts.title}. ${facts.text} ${facts.seen}.`);
  let file = null;
  dialog.addEventListener("close", () => { dialog.remove(); opener?.focus(); });
  dialog.addEventListener("click", async event => {
    if (event.target === dialog) return dialog.close();  // a click outside the box
    const action = event.target instanceof Element ? event.target.closest("[data-share]")?.dataset.share : "";
    if (action === "close") dialog.close();
    else if (action === "picture" && file) {
      try {
        await navigator.share({files: [file], text});
      } catch (error) {
        if (error.name !== "AbortError") note.textContent = "Sharing didn’t work here. Download the picture instead.";
      }
    } else if (action === "download" && file) {
      const link = document.createElement("a");
      link.href = URL.createObjectURL(file);
      link.download = file.name;
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 10000);
      note.textContent = "Picture saved. In WhatsApp, choose Attach and pick it from your downloads.";
    } else if (action === "copy") {
      try {
        await navigator.clipboard.writeText(text);
        note.textContent = "Text copied. Paste it into any chat.";
      } catch {
        note.textContent = "Your browser blocked copying. Use “Send text on WhatsApp” instead.";
      }
    }
  });
  dialog.showModal();
  try {
    await drawShareCard(canvas, facts, data.image_url && safeExternalUrl(data.image_url) ? data.image_url : "");
    const blob = await new Promise(resolve => canvas.toBlob(resolve, "image/png"));
    if (!blob) throw new Error("no picture");
    file = new File([blob], `nexbuy-price-check-${Number(data.id)}.png`, {type: "image/png"});
    button("download").disabled = false;
    if (navigator.canShare && navigator.canShare({files: [file]})) button("picture").hidden = false;
  } catch {
    dialog.querySelector(".share-preview").hidden = true;
    button("download").hidden = true;
    note.textContent = "The picture couldn’t be made in this browser. You can still send the text.";
  }
  dialog.querySelector(".share-preview").classList.remove("is-loading");
}

async function loadHistoryDetail(productId) {
  const detail = document.getElementById("historyDetail");
  if (!detail) return;
  detail.innerHTML = skeletonCards(1, 2);
  try {
    const response = await fetch(`/api/products/${encodeURIComponent(productId)}`, {headers: authHeader});
    const data = await readJson(response);
    if (response.status === 404) throw new Error("This product isn’t tracked. Pick one from the list of tracked products.");
    if (!response.ok) throw new Error(apiErrorMessage(data, "Could not load this product’s prices."));
    const history = Array.isArray(data.history) ? data.history : [];
    const points = historyPoints(history);
    const imageUrl = safeExternalUrl(data.image_url);
    const stats = points.length ? historyStats(points) : null;
    const days = points.length ? Math.max(1, Math.ceil((Date.now() - points[0].time) / DAY_MS)) : 0;
    detail.innerHTML = `
      <a class="text-link history-back" href="/price-history.html">${icon("arrow-right")}All tracked products</a>
      <article class="panel history-card">
        <header class="history-head">
          <div class="offer-media history-media">${imageUrl ? `<img src="${imageUrl}" alt="" loading="lazy" decoding="async">` : icon("package")}</div>
          <div>
            <h2>${escapeHtml(data.name)}</h2>
            ${data.brand || data.quantity ? `<p class="muted">${[data.brand, data.quantity].filter(Boolean).map(escapeHtml).join(" · ")}</p>` : ""}
            ${data.is_sample ? sampleTag() : ""}
          </div>
          <div class="history-actions">
            ${stats && !data.is_sample ? `<button type="button" class="button button-primary" id="shareButton">${icon("share")}Share</button>` : ""}
            <a class="button button-secondary" href="${searchUrl(data.name)}">${icon("search")}Compare prices now</a>
          </div>
        </header>
        ${stats ? `
          ${renderPriceNow(stats)}
          ${renderPriceCheck(data.check, data.id)}
          ${stats.count > 1 ? `
          <div class="stat-grid history-stats">
            <article class="stat-card"><p class="stat-label">Lowest recorded</p><p class="stat-value">${formatPrice(stats.lowPoint.price)}</p><p class="muted">${escapeHtml(storeName(stats.lowPoint.platform))} · ${escapeHtml(formatDate(stats.lowPoint.time))}</p></article>
            <article class="stat-card"><p class="stat-label">Highest recorded</p><p class="stat-value">${formatPrice(stats.highPoint.price)}</p><p class="muted">${escapeHtml(storeName(stats.highPoint.platform))} · ${escapeHtml(formatDate(stats.highPoint.time))}</p></article>
            <article class="stat-card"><p class="stat-label">Average price</p><p class="stat-value">${formatPrice(Math.round(stats.average))}</p><p class="muted">Across all readings</p></article>
            <article class="stat-card"><p class="stat-label">Prices recorded</p><p class="stat-value">${stats.count.toLocaleString("en-IN")}</p><p class="muted">Since ${escapeHtml(formatDate(stats.first.time))}</p></article>
          </div>` : ""}
          <section class="history-trend trend-card" aria-labelledby="trendTitle">
            <header class="trend-head">
              <div class="trend-title">
                <h3 id="trendTitle">Price trend</h3>
                <p class="trend-sub" id="trendSub"></p>
              </div>
              ${stats.count > 1 ? `<div class="range-buttons" role="group" aria-label="Time range">${HISTORY_RANGES.map(([value, short, long]) =>
                `<button type="button" class="range-button" data-range="${value}" aria-pressed="false" ${value === "all" && days <= 365 ? "hidden" : ""}><span aria-hidden="true">${short}</span><span class="visually-hidden">${long}</span></button>`).join("")}</div>` : ""}
            </header>
            <div id="historyChart" class="history-chart"></div>
          </section>
          <section aria-labelledby="readingsTitle">
            <h3 id="readingsTitle" class="history-subtitle">Every price recorded</h3>
            <div id="historyTable"></div>
          </section>`
        : emptyState({iconName: "clock", title: `No prices for ${data.city || "your city"} yet`, text: "NEXBUY tracks this product, but hasn’t recorded a price for it in this city. Compare prices to check the stores."})}
      </article>`;
    document.title = `${data.name} – Price history – NEXBUY`;
    const shareButton = document.getElementById("shareButton");
    if (shareButton) shareButton.addEventListener("click", () => void openShareCard(data, stats, shareButton));
    const watchButton = detail.querySelector("button[data-product-action]");
    if (watchButton) watchButton.addEventListener("click", () => void submitProductAction(watchButton, null));
    if (!stats) return;
    const chartHost = document.getElementById("historyChart");
    const tableHost = document.getElementById("historyTable");
    // Start on the shortest range that still shows every reading.
    let range = (HISTORY_RANGES.find(([value]) => value !== "all" && Number(value) >= days) || ["all"])[0];
    detail.querySelectorAll("[data-range]").forEach(button => button.setAttribute("aria-pressed", String(button.dataset.range === range)));
    const render = () => {
      const since = range === "all" ? -Infinity : Date.now() - Number(range) * DAY_MS;
      const shown = points.filter(point => point.time >= since);
      const storeCount = new Set(shown.map(point => point.platform)).size;
      const sub = document.getElementById("trendSub");
      if (sub) sub.textContent = [data.is_sample ? "Sample history" : "Price history",
        (HISTORY_RANGES.find(([value]) => value === range) || [, "All"])[1],
        `${storeCount || 1} ${storeCount === 1 ? "store" : "stores"}`, `${shown.length} ${shown.length === 1 ? "price" : "prices"}`].join(" · ");
      if (shown.length > 1) drawPriceChart(chartHost, shown);
      else chartHost.innerHTML = `<div class="chart-empty">${icon("trending-up")}<div><strong>${points.length === 1 ? "The trend appears after the next price check" : "Only one price in this period"}</strong><p class="muted">${points.length === 1
        ? `NEXBUY recorded ${formatPrice(points[0].price)} on ${escapeHtml(storeName(points[0].platform))} on ${escapeHtml(formatDate(points[0].time))}. A new price is recorded each time this product is searched, so the chart fills in over time.`
        : "Choose a longer time range to see how the price changed."}</p></div></div>`;
      // The table follows the same range; a fresh element so its click handler is attached once.
      const table = document.createElement("div");
      tableHost.replaceChildren(table);
      renderHistoryTable(table, shown.map(point => point.row));
    };
    detail.querySelectorAll("[data-range]").forEach(button => button.addEventListener("click", () => {
      range = button.dataset.range;
      detail.querySelectorAll("[data-range]").forEach(other => other.setAttribute("aria-pressed", String(other === button)));
      render();
    }));
    render();
    let resizeTimer;
    window.addEventListener("resize", () => {
      clearTimeout(resizeTimer);
      resizeTimer = setTimeout(() => { if (chartHost.isConnected && chartHost.querySelector(".chart-svg")) render(); }, 200);
    });
  } catch (error) {
    detail.innerHTML = `<a class="text-link history-back" href="/price-history.html">${icon("arrow-right")}All tracked products</a>`
      + emptyState({tone: "error", title: "We couldn’t show this price history", text: error.message});
  }
}

async function loadHistoryList(query, offset = 0, append = false) {
  const list = document.getElementById("historyList");
  if (!list) return;
  const pageSize = 12;
  if (!append) list.innerHTML = `<h2 class="section-title">Tracked products</h2>${skeletonCards(1, 2)}`;
  try {
    const params = new URLSearchParams({q: query, limit: String(pageSize), offset: String(offset)});
    const response = await fetch(`/api/products?${params}`, {headers: authHeader});
    const data = await readJson(response);
    if (!response.ok) throw new Error(apiErrorMessage(data, "Could not load tracked products."));
    const cards = data.items.map(item => `
      <li>
        <a class="history-item" href="/price-history.html?id=${item.id}">
          <span class="offer-media">${safeExternalUrl(item.image_url) ? `<img src="${safeExternalUrl(item.image_url)}" alt="" loading="lazy" decoding="async">` : icon("package")}</span>
          <span class="history-item-text">
            <strong>${escapeHtml(item.name)}</strong>
            <span class="muted">${item.observations} ${item.observations === 1 ? "price" : "prices"} · lowest ${formatPrice(item.lowest_price)} · last seen ${escapeHtml(formatDate(item.last_seen))}</span>
            ${item.is_sample ? sampleTag() : ""}
          </span>
          ${icon("arrow-right")}
        </a>
      </li>`).join("");
    const shown = offset + data.items.length;
    const more = shown < data.total
      ? `<button type="button" class="button button-secondary history-more" data-history-more="${shown}">Show more (${data.total - shown} left)</button>`
      : "";
    if (append) {
      list.querySelector(".history-items")?.insertAdjacentHTML("beforeend", cards);
      list.querySelector(".history-more")?.remove();
      if (more) list.insertAdjacentHTML("beforeend", more);
      return;
    }
    list.innerHTML = data.total
      ? `<h2 class="section-title">Tracked products <span class="muted">(${data.total.toLocaleString("en-IN")})</span></h2><ul class="history-items">${cards}</ul>${more}`
      : `<h2 class="section-title">Tracked products</h2>${emptyState({
          iconName: "trending-up",
          title: query ? `No tracked products match “${query}”` : "No price history yet",
          text: query ? "Try a shorter name, or search for it to start tracking it." : "Prices are recorded each time someone compares products.",
          action: `<a class="button button-primary" href="${query ? searchUrl(query) : "/search.html"}">Compare prices ${icon("arrow-right")}</a>`,
        })}`;
  } catch (error) {
    list.innerHTML = emptyState({tone: "error", title: "We couldn’t load tracked products", text: error.message});
  }
}

function initPriceHistory() {
  const form = document.getElementById("historySearch");
  const list = document.getElementById("historyList");
  if (!form || !list) return;
  const input = document.getElementById("historyQuery");
  const params = new URLSearchParams(location.search);
  input.value = params.get("q") || "";
  form.addEventListener("submit", event => {
    event.preventDefault();
    const query = input.value.trim();
    const url = new URL(location.href);
    url.searchParams.delete("id");
    if (query) url.searchParams.set("q", query); else url.searchParams.delete("q");
    history.replaceState(null, "", url);
    document.getElementById("historyDetail").innerHTML = "";
    void loadHistoryList(query);
  });
  list.addEventListener("click", event => {
    const more = event.target instanceof Element && event.target.closest("[data-history-more]");
    if (!more) return;
    setButtonBusy(more, true, "Loading…");
    void loadHistoryList(input.value.trim(), Number(more.dataset.historyMore), true);
  });
  const id = Number(params.get("id"));
  if (Number.isInteger(id) && id > 0) {
    // One product’s page: show its history only; the full list is one click away.
    list.hidden = true;
    form.hidden = true;
    void loadHistoryDetail(id);
    return;
  }
  void loadHistoryList(input.value.trim());
}

/* ---------- Deals ---------- */

const DEAL_PREVIEW = 6;
const dealFilters = {
  "all": () => true,
  "checked": deal => Boolean(deal.check) && (deal.check.verdict === "confirmed" || deal.check.verdict === "smaller"),
  "off-10": deal => deal.discount_percent >= 10,
  "off-25": deal => deal.discount_percent >= 25,
  "off-40": deal => deal.discount_percent >= 40,
  "off-50": deal => deal.discount_percent >= 50,
  "under-99": deal => deal.price < 100,
  "under-199": deal => deal.price < 200,
  "under-499": deal => deal.price < 500,
  "under-999": deal => deal.price < 1000,
};
const dealState = {data: null, filter: "all", expanded: new Set()};

function dealStoreMark(platform) {
  const name = storeLabels[platform] || platform;
  const path = storeLogoPaths[String(platform || "").toLowerCase()];
  if (!path) return `<span class="deal-store-name">${escapeHtml(name)}</span>`;
  return `<img class="deal-store${String(platform).toLowerCase() === "amazon" ? " is-wordmark" : ""}" src="${path}" alt="${escapeHtml(name)}" loading="lazy" decoding="async">`;
}

function renderDealCard(deal) {
  const url = safeExternalUrl(deal.url);
  const imageUrl = safeExternalUrl(deal.image_url);
  const store = storeLabels[deal.platform] || deal.platform;
  const external = ` target="_blank" rel="noopener noreferrer"`;
  const tracking = url ? ` data-product-name="${escapeHtml(deal.name)}" data-search-query="" data-brand="${escapeHtml(deal.brand || "")}" data-category="${escapeHtml(deal.section || "")}" data-platform="${escapeHtml(deal.platform)}"` : "";
  return `
    <article class="deal-card">
      ${url ? `<a class="deal-link" href="${url}"${external}${tracking}>` : `<div class="deal-link">`}
        <span class="deal-media">${imageUrl ? `<img src="${imageUrl}" alt="" loading="lazy" decoding="async">` : icon("package")}</span>
        <span class="deal-name" title="${escapeHtml(deal.name)}">${escapeHtml(deal.name)}</span>
        ${url ? `<span class="visually-hidden"> on ${escapeHtml(store)} (opens in a new tab)</span>` : ""}
      ${url ? "</a>" : "</div>"}
      <p class="deal-price">${dealStoreMark(deal.platform)}<strong>${formatPrice(deal.price)}</strong></p>
      <p class="deal-off">${icon("arrow-down-circle")}<strong>${deal.discount_percent}%</strong><span>(${formatPrice(deal.saved)}) off</span></p>
      ${checkTag(deal.check, deal.product_id, deal.name)}
    </article>`;
}

const DEAL_SEARCH_HINTS = {
  "Fashion": {icon: "tag", text: "No fashion deals recorded yet.", searches: ["T-shirt", "Jeans", "Kurta"]},
  "Shoes & footwear": {icon: "package", text: "No shoe deals recorded yet.", searches: ["Sneakers", "Sandals", "Slippers"]},
  "Accessories": {icon: "bookmark", text: "No accessory deals recorded yet.", searches: ["Watch", "Wallet", "Sunglasses"]},
};

function renderEmptyDealPanel(name) {
  const hint = DEAL_SEARCH_HINTS[name] || {icon: "tag", text: "No deals recorded yet.", searches: []};
  return `
    <div class="deal-panel-empty">
      <span class="deal-empty-icon">${icon(hint.icon)}</span>
      <p><strong>${escapeHtml(hint.text)}</strong> Deals show up here once NEXBUY records a discounted price. Search to start tracking:</p>
      <div class="deal-empty-searches">${hint.searches.map(query => `<a class="deal-chip" href="${searchUrl(query)}">${icon("search")}${escapeHtml(query)}</a>`).join("")}</div>
    </div>`;
}

function renderDeals() {
  const container = document.getElementById("dealSections");
  const status = document.getElementById("dealStatus");
  if (!container || !dealState.data) return;
  const keep = dealFilters[dealState.filter] || dealFilters.all;
  const deals = dealState.data.deals.filter(keep);
  for (const chip of document.querySelectorAll("#dealChips [data-deal]")) {
    chip.setAttribute("aria-pressed", String(chip.dataset.deal === dealState.filter));
  }
  if (!deals.length) {
    if (status) status.textContent = "";
    container.innerHTML = emptyState({
      iconName: "tag",
      title: dealState.data.deals.length ? "No deals match this filter" : "No deals recorded yet",
      text: dealState.data.deals.length
        ? "Try another filter, or see all deals."
        : "Deals appear here once NEXBUY has recorded discounted prices. Search for products to start tracking them.",
      action: dealState.data.deals.length
        ? `<button type="button" class="button button-secondary" data-deal="all">Show all deals</button>`
        : `<a class="button button-primary" href="/search.html">Compare prices ${icon("arrow-right")}</a>`,
    });
    return;
  }
  const order = dealState.data.sections.map(section => section.name);
  const bySection = new Map(order.map(name => [name, []]));
  for (const deal of deals) (bySection.get(deal.section) || bySection.set(deal.section, []).get(deal.section)).push(deal);
  const sections = [...bySection.entries()].filter(([, items]) => items.length);
  // Fashion, shoes and accessories always get a panel; an empty one invites a search to start tracking.
  if (dealState.filter === "all") {
    const more = sections.findIndex(([name]) => name === "More deals");
    const missing = (dealState.data.featured || []).filter(name => !sections.some(([section]) => section === name)).map(name => [name, []]);
    sections.splice(more < 0 ? sections.length : more, 0, ...missing);
  }
  const filled = sections.filter(([, items]) => items.length).length;
  if (status) status.innerHTML = `<span><strong>${deals.length}</strong> ${deals.length === 1 ? "deal" : "deals"} in ${filled} ${filled === 1 ? "section" : "sections"}</span>`;
  container.innerHTML = sections.map(([name, items], index) => {
    const open = dealState.expanded.has(name);
    const id = `deal-section-${index}`;
    const shown = open ? items : items.slice(0, DEAL_PREVIEW);
    return `
      <section class="deal-panel${open ? " is-expanded" : ""}" aria-labelledby="${id}">
        <div class="deal-panel-head">
          <h2 id="${id}">${escapeHtml(name)}</h2>
          ${items.length > DEAL_PREVIEW ? `<button type="button" class="deal-view-all" data-deal-section="${escapeHtml(name)}" aria-expanded="${open}" aria-controls="${id}-grid">${open ? "Show less" : `View all ${items.length}`}${icon("arrow-right")}</button>` : ""}
        </div>
        ${items.length ? `<div class="deal-grid" id="${id}-grid">${shown.map(renderDealCard).join("")}</div>` : renderEmptyDealPanel(name)}
      </section>`;
  }).join("");
}

async function loadDeals() {
  const container = document.getElementById("dealSections");
  if (!container) return;
  const requested = new URLSearchParams(location.search).get("deal");
  if (requested && dealFilters[requested]) dealState.filter = requested;
  container.innerHTML = `<div class="deal-panel"><div class="deal-grid">${'<div class="deal-card" aria-hidden="true"><span class="skeleton deal-sk"></span><span class="skeleton w-80"></span><span class="skeleton w-40"></span></div>'.repeat(4)}</div></div>`;
  try {
    const response = await fetch("/api/deals", {headers: authHeader});
    const data = await readJson(response);
    if (!response.ok) throw new Error(apiErrorMessage(data, "Deals could not be loaded."));
    dealState.data = data;
    renderDeals();
    renderCityLine("dealCity", data.city);
  } catch (error) {
    container.innerHTML = emptyState({tone: "error", title: "We couldn’t load the deals", text: error.message});
  }
}

// Home page: an animated "Search for ___" hint in place of a placeholder. It hides while there is text in the box.
function setupSearchHint() {
  const hint = document.getElementById("searchHint");
  const input = document.getElementById("searchInput");
  const form = hint && hint.closest("form");
  if (!hint || !input || !form) return;
  const word = hint.querySelector(".search-hint-word");
  const words = ["milk", "iPhone", "basmati rice", "coffee", "laptops", "earbuds", "atta", "biscuits"];
  const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  let index = 0;
  const syncValue = () => form.classList.toggle("has-value", input.value.trim() !== "");
  ["input", "change"].forEach(type => input.addEventListener(type, syncValue));
  syncValue();
  setInterval(() => {
    if (document.hidden || form.classList.contains("has-value")) return;
    index = (index + 1) % words.length;
    if (reduceMotion) { word.textContent = words[index]; return; }
    word.classList.remove("is-entering");
    word.classList.add("is-leaving");
    setTimeout(() => {
      word.textContent = words[index];
      word.classList.remove("is-leaving");
      void word.offsetWidth;  // restart the enter animation
      word.classList.add("is-entering");
    }, 220);
  }, 2600);
}

// Home page: a live card with today’s biggest recorded discount, linking to the Deals page.
async function loadHeroDeal() {
  const card = document.getElementById("heroDeal");
  if (!card) return;
  try {
    const response = await fetchAgain("/api/deals/top");
    const data = await readJson(response);
    const deal = response.ok && data ? data.deal : null;
    if (!deal) {
      card.hidden = true;
      return;
    }
    const fell = deal.kind === "price_drop";
    const imageUrl = safeExternalUrl(deal.image_url);
    const store = storeLabels[deal.platform] || deal.platform;
    card.innerHTML = `
      <span class="hero-deal-media">${imageUrl ? `<img src="${imageUrl}" alt="" decoding="async">` : icon("package")}</span>
      <span class="hero-deal-body">
        <span class="hero-deal-eyebrow">${icon("zap")}${fell ? "Real price drop" : "Top checked deal"}</span>
        <span class="hero-deal-name" title="${escapeHtml(deal.name)}">${escapeHtml(deal.name)}</span>
        <span class="hero-deal-price">${dealStoreMark(deal.platform)}<strong>${formatPrice(deal.price)}</strong>${fell ? `<s><span class="visually-hidden">was </span>${formatPrice(deal.was)}</s>` : ""}<span class="hero-deal-off">${icon("arrow-down-circle")}${fell ? `${deal.drop_percent}% lower` : `${deal.discount_percent}% off MRP`}</span></span>
        <span class="hero-deal-proof">${fell ? `We recorded ${formatPrice(deal.was)} on ${escapeHtml(formatDate(deal.was_at))}` : "We found no sign of a raised MRP"}</span>
      </span>
      <span class="hero-deal-more"><strong>${Number(data.count).toLocaleString("en-IN")}${data.more ? "+" : ""}</strong><span>${data.count === 1 ? "deal" : "deals"} found</span>${icon("arrow-right")}</span>
      <span class="visually-hidden">: ${escapeHtml(store)}. See all of today’s deals</span>`;
  } catch (error) {
    card.hidden = true;  // the card is a bonus: the search still works without it
  }
}

function setupDeals() {
  const page = document.getElementById("dealSections");
  if (!page) return;
  document.addEventListener("click", event => {
    const target = event.target instanceof Element ? event.target : null;
    if (!target) return;
    const chip = target.closest("[data-deal]");
    if (chip && dealState.data) {
      dealState.filter = chip.dataset.deal;
      dealState.expanded.clear();
      const url = new URL(location.href);
      if (dealState.filter === "all") url.searchParams.delete("deal"); else url.searchParams.set("deal", dealState.filter);
      history.replaceState(null, "", url);
      renderDeals();
      return;
    }
    const more = target.closest("[data-deal-section]");
    if (more) {
      const name = more.dataset.dealSection;
      if (dealState.expanded.has(name)) dealState.expanded.delete(name); else dealState.expanded.add(name);
      renderDeals();
      document.querySelector(`[data-deal-section="${CSS.escape(name)}"]`)?.focus();
      return;
    }
    const link = target.closest("a.deal-link[data-product-name]");
    if (link instanceof HTMLAnchorElement && token) void trackProductClick(link);
  });
  void loadDeals();
}

/* ---------- Admin ---------- */

// Store API credits as the API last reported them, and today’s paid calls against the daily limit.
// The midnight refresh re-searches watched products, which spends store API credits.
function nightlyRefreshRow(nightly) {
  if (!nightly) return "";
  const on = Boolean(nightly.enabled);
  return `
        <div class="nightly-refresh" id="nightlyRefresh">
          <div class="nightly-refresh-text">
            <p class="nightly-refresh-title" id="nightlyRefreshLabel">Nightly price refresh</p>
            <p class="muted" id="nightlyRefreshHint">${on
              ? `On: at midnight NEXBUY re-searches up to ${Number(nightly.max_queries)} watched products (up to ${Number(nightly.max_credits)} credits a night).`
              : "Off: no credits are used at night. Prices update only when someone searches."}</p>
          </div>
          <button type="button" class="switch" role="switch" aria-checked="${on}" aria-labelledby="nightlyRefreshLabel" aria-describedby="nightlyRefreshHint" data-nightly-toggle>
            <span class="switch-track" aria-hidden="true"><span class="switch-thumb"></span></span>
            <span class="switch-state" aria-hidden="true">${on ? "On" : "Off"}</span>
          </button>
        </div>`;
}

function setupNightlyToggle() {
  const box = document.getElementById("nightlyRefresh");
  if (!box) return;
  box.addEventListener("click", async event => {
    const button = event.target instanceof Element ? event.target.closest("[data-nightly-toggle]") : null;
    if (!(button instanceof HTMLButtonElement) || button.disabled) return;
    const enabled = button.getAttribute("aria-checked") !== "true";
    button.disabled = true;
    try {
      const response = await fetch("/api/admin/nightly-refresh", {
        method: "PATCH",
        headers: {...authHeader, "Content-Type": "application/json"},
        body: JSON.stringify({enabled}),
      });
      if (response.status === 401) return expireSession();
      const data = await readJson(response);
      if (!response.ok) throw new Error(apiErrorMessage(data, "The nightly refresh could not be changed."));
      box.outerHTML = nightlyRefreshRow(data);
      setupNightlyToggle();
      document.querySelector("[data-nightly-toggle]")?.focus();
      showToast(data.enabled ? "Nightly price refresh turned on." : "Nightly price refresh turned off.", "success");
    } catch (error) {
      button.disabled = false;
      showToast(error.message, "error");
    }
  });
}

function creditPanel(credits, nightly) {
  if (!credits) return "";
  const left = credits.credits_remaining;
  const low = left != null && left <= credits.reserve;
  const capped = credits.daily_limit > 0 && credits.calls_today >= credits.daily_limit;  // 0: no daily limit
  const state = low ? "Live search paused: credits are at the reserve."
    : capped ? "Live search paused until tomorrow: daily limit reached."
    : "Live search available.";
  return `
      <section class="panel credit-panel${low || capped ? " is-paused" : ""}" aria-labelledby="creditTitle">
        <h2 class="section-title" id="creditTitle">Store API credits</h2>
        <div class="credit-figures">
          <p><span class="stat-label">Credits left</span><strong class="stat-value">${left == null ? "Not known yet" : Number(left).toLocaleString("en-IN")}</strong></p>
          <p><span class="stat-label">Live searches today</span><strong class="stat-value">${Number(credits.calls_today)}${credits.daily_limit > 0 ? ` of ${Number(credits.daily_limit)}` : ""}</strong></p>
          <p><span class="stat-label">Kept in reserve</span><strong class="stat-value">${Number(credits.reserve)}</strong></p>
        </div>
        <p class="credit-state">${icon(low || capped ? "alert-circle" : "check")}${state}${credits.checked_at ? ` <span class="muted">Credits last reported ${escapeHtml(formatDate(credits.checked_at, true))}.</span>` : ""}</p>
        ${nightlyRefreshRow(nightly)}
      </section>`;
}

async function loadAdmin() {
  const container = document.getElementById("adminDashboard");
  if (!container) return;
  if (!token) {
    container.innerHTML = emptyState({
      iconName: "lock",
      title: "Administrator access required",
      text: "Sign in with an administrator account to continue.",
      action: `<a class="button button-primary" href="/login.html?next=%2Fadmin.html">Sign in ${icon("arrow-right")}</a>`,
    });
    return;
  }
  container.innerHTML = `<div class="stat-grid">${'<div class="stat-card"><span class="skeleton w-40"></span><span class="skeleton title"></span></div>'.repeat(4)}</div>`;
  try {
    const response = await fetch("/api/admin/dashboard", {headers: authHeader});
    if (response.status === 401) return expireSession();
    const data = await readJson(response);
    if (response.status === 403) {
      container.innerHTML = emptyState({
        iconName: "lock",
        title: "Administrator access required",
        text: "You’re signed in with an account that doesn’t have administrator access.",
        action: `<a class="button button-secondary" href="/profile.html">Go to your profile</a>`,
      });
      return;
    }
    if (!response.ok) throw new Error(apiErrorMessage(data, "The dashboard could not be loaded."));
    const number = value => Number(value || 0).toLocaleString("en-IN");
    const stat = (label, value, iconName, tone = "", note = "") => `
      <article class="stat-card"><span class="feature-icon ${tone}">${icon(iconName)}</span><p class="stat-label">${label}</p><p class="stat-value">${number(value)}</p>${note ? `<p class="muted">${note}</p>` : ""}</article>`;
    container.innerHTML = `
      <div class="stat-grid">
        ${stat("Accounts", data.users, "user", "", `${number(data.admins)} ${data.admins === 1 ? "administrator" : "administrators"}`)}
        ${stat("Tracked products", data.products, "package", "tone-green")}
        ${stat("Price observations", data.price_observations, "trending-up", "tone-amber")}
        ${stat("Searches", data.searches, "search", "tone-slate")}
      </div>
      ${creditPanel(data.api_credits, data.nightly_refresh)}
      <div class="stat-grid cols-3">
        ${stat("Watchlist items", data.watchlist_items, "bookmark")}
        ${stat("Active price alerts", data.active_alerts, "bell", "tone-amber")}
        ${stat("Alerts that reached target", data.triggered_alerts, "check", "tone-green")}
      </div>
      <section class="panel admin-accounts" aria-labelledby="accountsTitle">
        <div class="admin-accounts-head">
          <h2 class="section-title" id="accountsTitle">Accounts</h2>
          <form class="admin-account-search" id="adminUserSearch" role="search">
            <label class="visually-hidden" for="adminUserQuery">Search accounts by name or email</label>
            <input class="input" id="adminUserQuery" type="search" placeholder="Search by name or email" maxlength="120" autocomplete="off">
            <button class="button button-secondary" type="submit">Search</button>
          </form>
        </div>
        <div id="adminUserList" aria-live="polite"></div>
      </section>
      <div class="admin-tables is-single">
        <section class="panel">
          <h2 class="section-title">Most searched</h2>
          ${data.top_searches.length ? `
          <div class="table-wrap">
            <table class="data-table">
              <thead><tr><th scope="col">Search</th><th scope="col" class="num">Times</th></tr></thead>
              <tbody>${data.top_searches.map(row => `<tr><td><a href="${searchUrl(row.query)}">${escapeHtml(row.query)}</a></td><td class="num">${number(row.count)}</td></tr>`).join("")}</tbody>
            </table>
          </div>` : `<p class="muted">No searches yet.</p>`}
        </section>
      </div>`;
    setupAdminUsers();
    setupNightlyToggle();
  } catch (error) {
    container.innerHTML = emptyState({tone: "error", title: "We couldn’t load the dashboard", text: error.message});
  }
}

const adminUsers = {query: "", offset: 0, limit: 25};

function setupAdminUsers() {
  const form = document.getElementById("adminUserSearch");
  const list = document.getElementById("adminUserList");
  if (!form || !list) return;
  form.addEventListener("submit", event => {
    event.preventDefault();
    adminUsers.query = document.getElementById("adminUserQuery").value.trim();
    adminUsers.offset = 0;
    void loadAdminUsers();
  });
  list.addEventListener("click", event => {
    const button = event.target.closest("button[data-action]");
    if (!button || button.disabled) return;
    const {action, id, name} = button.dataset;
    if (action === "page") {
      adminUsers.offset = Math.max(0, Number(button.dataset.offset) || 0);
      void loadAdminUsers();
    } else if (action === "role") {
      void changeAdminRole(button, id, button.dataset.role, name);
    } else if (action === "delete") {
      void deleteAdminUser(button, id, name);
    }
  });
  void loadAdminUsers();
}

async function loadAdminUsers() {
  const list = document.getElementById("adminUserList");
  if (!list) return;
  list.setAttribute("aria-busy", "true");
  try {
    const params = new URLSearchParams({q: adminUsers.query, offset: adminUsers.offset, limit: adminUsers.limit});
    const response = await fetch(`/api/admin/users?${params}`, {headers: authHeader});
    if (response.status === 401) return expireSession();
    const data = await readJson(response);
    if (!response.ok) throw new Error(apiErrorMessage(data, "Accounts could not be loaded."));
    if (!data.users.length) {
      list.innerHTML = `<p class="muted">${adminUsers.query ? `No accounts match “${escapeHtml(adminUsers.query)}”.` : "No accounts yet."}</p>`;
      return;
    }
    const first = data.offset + 1;
    const last = data.offset + data.users.length;
    const rows = data.users.map(user => {
      const self = user.id === data.me;
      const nextRole = user.role === "admin" ? "user" : "admin";
      const name = escapeHtml(user.name);
      return `
        <tr>
          <td>${name}${self ? ' <span class="muted">(you)</span>' : ""}</td>
          <td>${escapeHtml(user.email)}</td>
          <td><span class="role-tag${user.role === "admin" ? " is-admin" : ""}">${escapeHtml(user.role)}</span></td>
          <td class="num">${Number(user.watchlist_items).toLocaleString("en-IN")}</td>
          <td class="num">${Number(user.alerts).toLocaleString("en-IN")}</td>
          <td>${escapeHtml(formatDate(user.created_at))}</td>
          <td class="admin-actions">${self ? '<span class="muted">—</span>' : `
            <button class="button button-secondary button-sm" type="button" data-action="role" data-id="${user.id}" data-role="${nextRole}" data-name="${name}">${nextRole === "admin" ? "Make admin" : "Remove admin"}</button>
            <button class="button button-danger button-sm" type="button" data-action="delete" data-id="${user.id}" data-name="${name}">Delete</button>`}
          </td>
        </tr>`;
    }).join("");
    const prev = data.offset > 0;
    const next = last < data.total;
    list.innerHTML = `
      <div class="table-wrap">
        <table class="data-table">
          <caption class="visually-hidden">Accounts ${first} to ${last} of ${data.total}</caption>
          <thead><tr><th scope="col">Name</th><th scope="col">Email</th><th scope="col">Role</th><th scope="col" class="num">Watchlist</th><th scope="col" class="num">Alerts</th><th scope="col">Joined</th><th scope="col">Actions</th></tr></thead>
          <tbody>${rows}</tbody>
        </table>
      </div>
      <div class="admin-pager">
        <p class="muted">Showing ${first}–${last} of ${Number(data.total).toLocaleString("en-IN")}</p>
        <div>
          <button class="button button-secondary button-sm" type="button" data-action="page" data-offset="${data.offset - data.limit}"${prev ? "" : " disabled"}>Previous</button>
          <button class="button button-secondary button-sm" type="button" data-action="page" data-offset="${data.offset + data.limit}"${next ? "" : " disabled"}>Next</button>
        </div>
      </div>`;
  } catch (error) {
    list.innerHTML = emptyState({tone: "error", title: "We couldn’t load the accounts", text: error.message});
  } finally {
    list.removeAttribute("aria-busy");
  }
}

async function changeAdminRole(button, id, role, name) {
  const question = role === "admin"
    ? `Give ${name} administrator access? They will be able to manage every account.`
    : `Remove administrator access from ${name}?`;
  if (!confirm(question)) return;
  button.disabled = true;
  try {
    const response = await fetch(`/api/admin/users/${encodeURIComponent(id)}`, {
      method: "PATCH", headers: {...authHeader, "Content-Type": "application/json"}, body: JSON.stringify({role}),
    });
    if (response.status === 401) return expireSession();
    const data = await readJson(response);
    if (!response.ok) throw new Error(apiErrorMessage(data, "The role could not be changed."));
    showToast(role === "admin" ? `${name} is now an administrator.` : `${name} is no longer an administrator.`, "success");
    await loadAdminUsers();
  } catch (error) {
    showToast(error.message, "error");
    button.disabled = false;
  }
}

async function deleteAdminUser(button, id, name) {
  if (!confirm(`Delete ${name}’s account? Their watchlist, alerts and activity are removed too. This can’t be undone.`)) return;
  button.disabled = true;
  try {
    const response = await fetch(`/api/admin/users/${encodeURIComponent(id)}`, {method: "DELETE", headers: authHeader});
    if (response.status === 401) return expireSession();
    const data = await readJson(response);
    if (!response.ok) throw new Error(apiErrorMessage(data, "The account could not be deleted."));
    showToast(`${name}’s account was deleted.`, "success");
    await loadAdminUsers();
  } catch (error) {
    showToast(error.message, "error");
    button.disabled = false;
  }
}

/* ---------- Profile editing ---------- */


/* ---------- Home: what a signed-in shopper needs first ---------- */

const memberSkeleton = `
  <div class="member-head"><h2 id="member-title">Welcome back</h2><p class="visually-hidden" role="status">Loading your Watchlist and searches</p></div>
  <div class="member-grid" aria-hidden="true">
    <div class="member-card"><span class="skeleton title"></span><span class="skeleton w-80"></span><span class="skeleton w-40"></span></div>
    <div class="member-card"><div class="member-card-head"><span class="skeleton title"></span></div><div class="member-watch-list">${`<div class="member-watch"><span class="skeleton member-watch-media"></span><span class="skeleton w-80"></span></div>`.repeat(3)}</div></div>
  </div>`;

async function loadMemberStrip() {
  const section = document.getElementById("memberStrip");
  const inner = document.getElementById("memberStripInner");
  if (!section || !inner || !token) return;
  // The personal picks come right after this strip, above the general "how it works" sections.
  const picks = document.getElementById("recommendationSection");
  if (picks) section.after(picks);
  inner.innerHTML = memberSkeleton;
  section.hidden = false;
  try {
    const [meResponse, summaryResponse, wishlistResponse, alertsResponse] = await Promise.all([
      fetchAgain("/api/auth/me"),
      fetchAgain("/api/auth/me/summary"),
      fetchAgain("/api/wishlist"),
      fetchAgain("/api/alerts"),
    ]);
    const responses = [meResponse, summaryResponse, wishlistResponse, alertsResponse];
    if (responses.some(response => response.status === 401)) return expireSession();
    if (!responses.every(response => response.ok)) throw new Error("Part of the account could not be loaded.");
    const [me, summary, wishlist, alerts] = await Promise.all([meResponse.json(), summaryResponse.json(), wishlistResponse.json(), alertsResponse.json()]);
    const firstName = String(me.name || "").trim().split(/\s+/)[0];
    const recent = summary.recent_searches || [];
    const alertByProduct = new Map((alerts.items || []).map(alert => [alert.product_id, alert]));
    // Reached alerts first, then those closest to their target, then the other saved products.
    const watched = [...(wishlist.items || [])].map(item => {
      const alert = alertByProduct.get(item.product_id);
      const price = item.latest ? item.latest.price : null;
      const gap = alert && alert.enabled && price != null ? (price - alert.target_price) / price : null;
      return {...item, alert, price, rank: alert && !alert.enabled ? -1 : gap != null ? gap : 2};
    }).sort((a, b) => a.rank - b.rank).slice(0, 3);
    const watchRow = item => {
      const imageUrl = safeExternalUrl(item.image_url);
      let note = item.price != null ? `${escapeHtml(storeName(item.latest.platform))}` : "No price recorded yet";
      if (item.alert && !item.alert.enabled) note = `<span class="is-good">Target ${formatPrice(item.alert.target_price)} reached</span>`;
      else if (item.alert && item.price != null) note = `Alert at ${formatPrice(item.alert.target_price)} · ${formatPrice(Math.max(0, item.price - item.alert.target_price))} to go`;
      return `<li><a class="member-watch" href="/price-history.html?id=${Number(item.product_id)}">
        <span class="member-watch-media">${imageUrl ? `<img src="${imageUrl}" alt="" loading="lazy" decoding="async">` : icon("package")}</span>
        <span class="member-watch-text"><span class="member-watch-name">${escapeHtml(item.name)}</span><span class="member-watch-note">${note}</span></span>
        ${item.price != null ? `<strong>${formatPrice(item.price)}</strong>` : ""}
      </a></li>`;
    };
    inner.innerHTML = `
      <div class="member-head">
        <h2 id="member-title">${firstName ? `Welcome back, ${escapeHtml(firstName)}` : "Welcome back"}</h2>
        <p class="muted">${summary.watchlist ? `${summary.watchlist} saved ${summary.watchlist === 1 ? "product" : "products"}` : "No saved products yet"}${summary.active_alerts ? ` · ${summary.active_alerts} price ${summary.active_alerts === 1 ? "alert" : "alerts"} on` : ""}${summary.alerts_reached ? ` · <a class="text-link" href="/wishlist.html">${summary.alerts_reached} reached</a>` : ""}</p>
      </div>
      <div class="member-grid">
        <div class="member-card">
          <h3>Pick up where you left off</h3>
          ${recent.length
            ? `<ul class="member-chips">${recent.map(query => `<li><a href="/search.html?q=${encodeURIComponent(query)}">${icon("clock")}${escapeHtml(query)}</a></li>`).join("")}</ul>`
            : `<p class="muted">Your recent searches will show here.</p>`}
        </div>
        <div class="member-card">
          <div class="member-card-head"><h3>Your Watchlist</h3>${watched.length ? `<a class="text-link" href="/wishlist.html">See all ${icon("arrow-right")}</a>` : ""}</div>
          ${watched.length
            ? `<ul class="member-watch-list">${watched.map(watchRow).join("")}</ul>`
            : `<p class="muted">Save a product while comparing prices to follow its price here.</p>`}
        </div>
      </div>`;
  } catch {
    inner.innerHTML = `
      <div class="member-head"><h2 id="member-title">Welcome back</h2></div>
      <div class="member-card member-error" role="alert"><p>Your Watchlist and recent searches didn’t load. The site may still be waking up.</p><button type="button" class="button button-secondary" data-retry>Try again</button></div>`;
    inner.querySelector("[data-retry]").addEventListener("click", () => void loadMemberStrip());
  }
}

function setupSearchStores() {
  const box = document.getElementById("searchStores");
  if (!box) return;
  searchStores = loadSearchStores();
  syncStoreChecks();
  box.addEventListener("change", event => {
    const input = event.target;
    if (!(input instanceof HTMLInputElement) || input.name !== "search_store") return;
    if (input.checked) searchStores.add(input.value);
    else if (searchStores.size === 1) {
      input.checked = true;
      showToast("Choose at least one store.", "info");
      return;
    } else searchStores.delete(input.value);
    saveSearchStores();
    if (searchView.data && searchView.filters) {
      searchView.filters.stores = storeFilterFromChoice();
      renderFilterPanel();
      renderSearchGrid();
    }
  });
}

/* ---------- Boot ---------- */

setAuthActions();
initBell();
initNavigation();
initFooterYear();
keepSessionFresh();
initPasswordToggles();
setupSearchFilters();
setupSearchStores();
setupDeals();
setupCardPanels();
setupSearchHint();
loadRecommendations(Promise.allSettled([loadHeroDeal(), loadPriceCheckSection(), loadMemberStrip()]));
loadProfile();
loadWishlist();
loadAnalytics();
initBasketPage();
initComparePage();
initPriceHistory();
loadAdmin();
if (document.getElementById("authForm") && new URLSearchParams(location.search).get("expired")) {
  setFormError("Your session has expired. Please sign in again.");
}

document.querySelectorAll("[data-query]").forEach(button => button.addEventListener("click", () => {
  location.href = searchUrl(button.dataset.query);
}));

document.addEventListener("click", event => {
  if (event.target instanceof Element && event.target.closest("[data-sign-out]")) signOut();
});

const searchForm = document.getElementById("searchForm");
const results = document.getElementById("results");
if (results) results.addEventListener("click", event => {
  const target = event.target;
  if (!(target instanceof Element)) return;
  const moreButton = target.closest("button[data-show-more]");
  if (moreButton) {
    const firstNew = searchView.limit;
    searchView.limit += SEARCH_PAGE_SIZE;
    renderSearchGrid();
    // Keep keyboard users in place: focus the first newly shown card’s title link or buy button.
    const card = results.querySelectorAll(".product-grid > .product-card")[firstNew];
    const focusable = card && (card.querySelector(".card-buy, button") || card.querySelector("a"));
    if (focusable) focusable.focus();
    return;
  }
  const basketButton = target.closest("button[data-basket-add]");
  if (basketButton instanceof HTMLButtonElement) {
    if (addToBasket(basketButton.dataset.basketIds.split(","), basketButton.dataset.basketName || "",
      {rating: basketButton.dataset.basketRating, ratingCount: basketButton.dataset.basketRatingCount})) {
      if (basketButton.classList.contains("icon-button")) {
        basketButton.innerHTML = icon("cart-check");
        basketButton.classList.add("is-done");
        basketButton.setAttribute("aria-label", "In basket");
        basketButton.title = "In basket";
        const panel = basketButton.closest(".product-card")?.querySelector("details.card-compare[hidden]");
        if (panel) panel.hidden = false;
      } else {
        basketButton.innerHTML = `${icon("cart-check")}In basket`;
      }
    }
    return;
  }
  const actionButton = target.closest("button[data-product-action]");
  if (actionButton instanceof HTMLButtonElement) {
    const card = actionButton.closest(".product-card, .offer-card");
    const targetInput = card && card.querySelector(`[data-alert-target="${actionButton.dataset.productId}"]`);
    void submitProductAction(actionButton, targetInput);
    return;
  }
  const link = target.closest("a.offer-link[data-product-name]");
  if (!(link instanceof HTMLAnchorElement) || !token) return;
  void trackProductClick(link);
});

if (searchForm) searchForm.addEventListener("submit", event => {
  event.preventDefault();
  const input = document.getElementById("searchInput");
  const query = input.value.trim();
  if (!query) {
    if (document.getElementById("results")) {
      input.focus();
      const status = document.getElementById("status");
      if (status) status.textContent = "Enter a product name to start comparing.";
    } else {
      location.href = "/search.html";
    }
    return;
  }
  activeSearchButton = searchForm.querySelector("button[type='submit']");
  if (document.getElementById("results")) {
    const url = new URL(location.href);
    url.searchParams.set("q", query);
    history.replaceState(null, "", url);
    runSearch(query);
  } else {
    location.href = searchUrl(query);
  }
});

const params = new URLSearchParams(location.search);
if (document.getElementById("results")) {
  // Load this account’s search preferences (once per device) before the first results are drawn.
  const firstQuery = params.get("q");
  if (firstQuery) {
    document.getElementById("searchInput").value = firstQuery;
    activeSearchButton = searchForm && searchForm.querySelector("button[type='submit']");
  }
  void ensurePrefs().then(() => {
    applySortPreference();
    renderCityLine("searchCity", token ? cachedPrefs().city : "");
    if (firstQuery) runSearch(firstQuery);
  });
}
if (params.get("account") === "deleted") showToast("Your account has been deleted.", "success");

const authForm = document.getElementById("authForm");
if (authForm) authForm.addEventListener("submit", event => {
  event.preventDefault();
  const payload = Object.fromEntries(new FormData(authForm));
  void submitAuth(authForm, "/api/auth/login", payload, "Could not sign in. Please check your details.", "Signing in…");
});

const registerForm = document.getElementById("registerForm");
setupCityField(document.getElementById("regCity"));
if (registerForm) registerForm.addEventListener("submit", event => {
  event.preventDefault();
  const payload = Object.fromEntries(new FormData(registerForm));
  payload.age = Number(payload.age);
  void submitAuth(registerForm, "/api/auth/register", payload, "Could not create your account. Please check your details.", "Creating account…");
});

// Sign-in and sign-up pages: someone already signed in gets their way back instead of the form again.
const signedInForm = token ? (authForm || registerForm) : null;
if (signedInForm) {
  const panel = document.createElement("div");
  panel.className = "signed-in-panel";
  panel.setAttribute("role", "status");
  panel.innerHTML = `
    <span class="empty-icon">${icon("check")}</span>
    <h2>You’re already signed in</h2>
    <p class="muted">${registerForm ? "You don’t need another account. " : ""}Carry on shopping, or sign out to use a different account.</p>
    <div class="signed-in-actions">
      <a class="button button-primary" href="/profile.html">Go to your account ${icon("arrow-right")}</a>
      <a class="button button-secondary" href="/search.html">Compare prices</a>
      <button type="button" class="text-link" data-switch-account>Sign out and use another account</button>
    </div>`;
  signedInForm.hidden = true;
  signedInForm.before(panel);
  panel.querySelector("[data-switch-account]").addEventListener("click", () => {
    localStorage.removeItem("nexbuy_token");
    localStorage.removeItem(PREFS_KEY);
    location.reload();
  });
}

const chatForm = document.getElementById("chatForm");
if (chatForm) {
  chatForm.addEventListener("submit", event => {
    event.preventDefault();
    const text = document.getElementById("chatInput").value.trim();
    if (text) void sendChatMessage(text);
  });
  // Covers the starter questions and the follow-up buttons inside answers.
  document.addEventListener("click", event => {
    if (!(event.target instanceof Element)) return;
    const chip = event.target.closest("[data-chat-suggestion]");
    if (chip) void sendChatMessage(chip.dataset.chatSuggestion);
    const save = event.target.closest(".answer-save");
    if (save) void submitProductAction(save, null);
    const link = event.target.closest(".answer-links a[data-product-name]");
    if (link && token) void trackProductClick(link);
  });
  document.getElementById("chatClear").addEventListener("click", clearChat);
  restoreChat(document.getElementById("chatMessages"));
}
