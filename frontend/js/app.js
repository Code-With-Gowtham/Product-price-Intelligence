const token = localStorage.getItem("nexbuy_token");
const authHeader = token ? {"Authorization": `Bearer ${token}`} : {};
let activeSearchController = null;
let activeSearchButton = null;
let activeSearchQuery = new URLSearchParams(location.search).get("q") || "";
const browserSearchCache = new Map();
const supportedStores = ["Amazon", "Flipkart", "BlinkIt", "Zepto"];
const storeLogoPaths = {
  amazon: "/assets/stores/amazon.svg",
  flipkart: "/assets/stores/flipkart.png",
  blinkit: "/assets/stores/blinkit.png",
  zepto: "/assets/stores/zepto.png",
};

function setAuthActions() {
  const el = document.getElementById("authActions");
  if (!el) return;
  el.innerHTML = `<a class="brand" href="${token ? "/profile.html" : "/login.html"}">Account</a>`;
}

async function loadPlatforms() {
  const grid = document.getElementById("platformGrid");
  if (!grid) return;
  const platforms = ["Amazon", "Flipkart", "BlinkIt", "Zepto"];
  grid.innerHTML = platforms.map(name => `<div class="platform-chip">${name}</div>`).join("");
}

function searchUrl(query) {
  return `/search.html?q=${encodeURIComponent(query)}`;
}

async function runSearch(query) {
  const status = document.getElementById("status");
  const results = document.getElementById("results");
  if (!query) return;
  activeSearchQuery = query.trim();
  const normalizedQuery = query.trim().toLowerCase();
  const platforms = selectedPlatforms();
  if (!platforms.length) {
    if (status) status.textContent = "Choose at least one store to compare.";
    return;
  }
  const cacheKey = `${normalizedQuery}|${platforms.join(",")}`;
  if (browserSearchCache.has(cacheKey)) {
    renderSearchResult(browserSearchCache.get(cacheKey), status, results);
    return;
  }
  if (activeSearchController) activeSearchController.abort();
  const controller = new AbortController();
  activeSearchController = controller;
  if (activeSearchButton) {
    activeSearchButton.disabled = true;
    activeSearchButton.textContent = "Searching...";
  }
  if (status) status.textContent = "Searching verified platforms...";
  if (results) results.innerHTML = "";
  try {
    const params = new URLSearchParams({q: query, limit: "30", platforms: platforms.join(",")});
    const response = await fetch(`/api/products/search?${params}`, {signal: controller.signal, headers: authHeader});
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || "Search failed");
    browserSearchCache.set(cacheKey, data);
    if (browserSearchCache.size > 20) browserSearchCache.delete(browserSearchCache.keys().next().value);
    renderSearchResult(data, status, results);
  } catch (error) {
    if (error.name !== "AbortError" && status) status.textContent = error.message;
  } finally {
    if (activeSearchController === controller && activeSearchButton) {
      activeSearchButton.disabled = false;
      activeSearchButton.textContent = "Search";
    }
    if (activeSearchController === controller) activeSearchController = null;
  }
}

function renderSearchResult(data, status, results) {
  if (status) status.textContent = data.count
    ? `${data.count} live offers · ${data.groups.length} product matches`
    : "No offers were returned for this search. Try another product or store.";
  if (!results) return;
  if (!data.groups.length) {
    results.innerHTML = `<div class="empty-state"><strong>No matching offers yet</strong><p>Try a broader product name or choose another store.</p></div>`;
    return;
  }
  results.innerHTML = data.groups.map((group) => `
    <article class="group-card">
      <div style="display:flex;justify-content:space-between;gap:12px">
        <div><h2 style="margin:0">${escapeHtml(group.representative.name)}</h2><p class="muted">${escapeHtml(group.representative.quantity || "Quantity not provided")} · Match confidence ${group.confidence}%</p></div>
        <strong style="color:#b64c26">Lowest ₹${group.lowest_price ?? "—"}</strong>
      </div>
      <div class="group-offers">${group.offers.map(renderOfferCard).join("")}</div>
    </article>`).join("");
}

function renderOfferCard(offer, index) {
  const url = safeExternalUrl(offer.url);
  const productId = Number(offer.product_id);
  const interactionAttributes = url
    ? `data-product-name="${escapeHtml(offer.name)}" data-search-query="${escapeHtml(activeSearchQuery)}" data-brand="${escapeHtml(offer.brand || "")}" data-category="${escapeHtml(offer.category || "")}" data-platform="${escapeHtml(offer.platform)}"`
    : "";
  return `
    <article class="offer-card">
      ${safeExternalUrl(offer.image_url) ? `<img src="${safeExternalUrl(offer.image_url)}" alt="" loading="lazy" decoding="async">` : `<div style="width:80px;height:80px;background:#eef2ef;border-radius:10px"></div>`}
      <div><span class="platform">${storeLogo(offer.platform)}</span>${index === 0 ? `<span class="lowest-badge">Lowest listed</span>` : ""}<h3>${escapeHtml(offer.name)}</h3><span>${escapeHtml(offer.availability)}</span>${url ? `<a class="offer-link" href="${url}" target="_blank" rel="noopener noreferrer" ${interactionAttributes}>View at store ↗</a>` : ""}</div>
      <div style="text-align:right"><div class="price">${offer.selling_price == null ? "Price unavailable" : `₹${offer.selling_price}`}</div>${offer.mrp ? `<div class="muted">MRP ₹${offer.mrp}</div>` : ""}<div class="discount">${offer.discount_percent ? `${offer.discount_percent}% off` : ""}</div></div>
      ${Number.isInteger(productId) && productId > 0 ? `
        <div class="offer-actions">
          <button type="button" class="product-action-button" data-product-action="wishlist" data-product-id="${productId}">Add to Watchlist</button>
          <div class="price-alert-form">
            <label>Target price <span>₹</span><input type="number" min="0.01" step="0.01" data-alert-target="${productId}" aria-label="Price alert target for ${escapeHtml(offer.name)}"></label>
            <button type="button" class="product-action-button" data-product-action="alert" data-product-id="${productId}">Set alert</button>
          </div>
        </div>` : ""}
    </article>`;
}

function storeLogo(platform) {
  const key = String(platform ?? "").trim().toLowerCase();
  const path = storeLogoPaths[key];
  if (!path) return escapeHtml(platform);
  const isAmazon = key === "amazon";
  const label = isAmazon ? "" : escapeHtml(platform);
  const className = isAmazon ? " class=\"amazon-wordmark\"" : "";
  const alt = isAmazon ? "Amazon" : "";
  return `<img${className} src="${path}" alt="${alt}" loading="lazy" decoding="async">${label}`;
}

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, char => ({ "&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#039;" })[char]);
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

function selectedPlatforms() {
  const container = document.getElementById("platformFilters");
  if (!container) return supportedStores;
  return Array.from(container.querySelectorAll("input[name='platform']:checked"), input => input.value);
}

function renderPlatformFilters() {
  const container = document.getElementById("platformFilters");
  if (!container) return;
  const requested = new URLSearchParams(location.search).get("platforms");
  const selected = requested ? requested.split(",") : supportedStores;
  container.innerHTML = supportedStores.map(store => `
    <label class="platform-filter">
      <input type="checkbox" name="platform" value="${store}" ${selected.includes(store) ? "checked" : ""}>
      <span>${store}</span>
    </label>`).join("");
}

async function loadProfile() {
  const status = document.getElementById("profileStatus");
  if (!status || !token) return;
  try {
    const response = await fetch("/api/auth/me", {headers: authHeader});
    if (!response.ok) throw new Error("Please sign in again.");
    const user = await response.json();
    const genderLabels = {male:"Male", female:"Female", non_binary:"Non-binary", prefer_not_to_say:"Prefer not to say"};
    status.innerHTML = `
      <div class="feature-grid">
        <article><b>${escapeHtml(user.name)}</b><h3>Account</h3><p>${escapeHtml(user.email)}</p></article>
        <article><b>${escapeHtml(user.age ?? "Not set")}</b><h3>Age</h3></article>
        <article><b>${escapeHtml(genderLabels[user.gender] || "Not set")}</b><h3>Gender</h3></article>
      </div>`;
  } catch (error) {
    status.textContent = error.message;
  }
}

async function loadRecommendations() {
  const section = document.getElementById("recommendationSection");
  const grid = document.getElementById("recommendationGrid");
  if (!section || !grid) return;
  if (!token) {
    if (section.dataset.authPrompt !== "true") return;
    grid.innerHTML = `
      <article class="recommendation-signin">
        <b>PERSONALIZED PICKS</b>
        <h3>Recommendations that fit you</h3>
        <p>Sign in to see product ideas tailored to the age range and preferences in your profile.</p>
        <a class="button button-green" href="/register.html">Create account <span>→</span></a>
        <a class="recommendation-login" href="/login.html">Already have an account? Sign in</a>
      </article>`;
    section.hidden = false;
    return;
  }
  try {
    const response = await fetch("/api/recommendations", {headers: authHeader});
    if (!response.ok) throw new Error(`Recommendations could not be loaded (HTTP ${response.status}).`);
    const data = await response.json();
    if (!Array.isArray(data.items)) throw new Error("The recommendation response was invalid.");
    grid.innerHTML = data.items.length ? data.items.map(item => `
      <article>
        <b>Recommended</b>
        <h3>${escapeHtml(item.title)}</h3>
        <p>${escapeHtml(item.reason)}</p>
        <button type="button" data-query="${escapeHtml(item.search_query)}">View prices</button>
      </article>`).join("") : `<article><b>Recommendations</b><h3>No suggestions yet</h3><p>Update your profile to get more relevant product ideas.</p></article>`;
    const context = section.querySelector(".recommendation-context");
    if (context) {
      const learningNote = data.learning_status === "personalized"
        ? "Ranked from your recent searches and product clicks."
        : "Starting from your profile; signed-in searches and product clicks will tune future suggestions.";
      context.textContent = `${learningNote} ${data.privacy_notice || "Your activity stays within NEXBUY."}`;
    }
    section.hidden = false;
    grid.querySelectorAll("[data-query]").forEach(button => {
      button.addEventListener("click", () => { location.href = searchUrl(button.dataset.query); });
    });
  } catch (error) {
    const message = error instanceof Error ? error.message : "Please try again later.";
    grid.innerHTML = `<article class="recommendation-error"><b>Recommendations unavailable</b><h3>Could not load your suggestions</h3><p>${escapeHtml(message)}</p></article>`;
    section.hidden = false;
  }
}

async function loadWishlist() {
  const status = document.getElementById("wishlistStatus");
  const results = document.getElementById("wishlistResults");
  if (!status || !results) return;
  const alertStatus = document.getElementById("alertStatus");
  const alertResults = document.getElementById("alertResults");
  if (!token) {
    status.innerHTML = `<div class="empty-state"><strong>Sign in to see your Watchlist</strong><p>Sign in to keep your saved products together.</p><a class="button button-green" href="/login.html">Sign in <span>→</span></a></div>`;
    if (alertStatus) alertStatus.textContent = "Sign in to create and view price alerts.";
    return;
  }
  status.textContent = "Loading your Watchlist...";
  try {
    const [wishlistResponse, alertsResponse] = await Promise.all([
      fetch("/api/wishlist", {headers: authHeader}),
      fetch("/api/alerts", {headers: authHeader}),
    ]);
    const [wishlistData, alertsData] = await Promise.all([wishlistResponse.json(), alertsResponse.json()]);
    if (!wishlistResponse.ok) throw new Error(wishlistData.detail || "Could not load your Watchlist.");
    if (!alertsResponse.ok) throw new Error(alertsData.detail || "Could not load your price alerts.");
    const alertsByProduct = new Map(alertsData.items.map(alert => [alert.product_id, alert]));
    if (!wishlistData.items.length) {
      status.innerHTML = `<div class="empty-state"><strong>Your Watchlist is ready</strong><p>Compare a product to get started. Your saved products will appear here.</p><a class="button button-green" href="/search.html">Compare prices <span>→</span></a></div>`;
    } else {
      status.textContent = `${wishlistData.items.length} saved ${wishlistData.items.length === 1 ? "product" : "products"}`;
      results.innerHTML = wishlistData.items.map(item => {
        const alert = alertsByProduct.get(item.product_id);
        return `
          <article class="group-card watchlist-item">
            <div><span class="eyebrow">SAVED PRODUCT</span><h2>${escapeHtml(item.name || `Product ${item.product_id}`)}</h2></div>
            <div class="watchlist-controls">
              <label>Alert at ₹<input type="number" min="0.01" step="0.01" data-alert-target="${item.product_id}" value="${alert ? escapeHtml(alert.target_price) : ""}" aria-label="Price alert target for ${escapeHtml(item.name)}"></label>
              <button type="button" class="product-action-button" data-product-action="alert" data-product-id="${item.product_id}">Set alert</button>
              <button type="button" class="remove-watchlist" data-wishlist-id="${item.id}">Remove</button>
            </div>
          </article>`;
      }).join("");
    }

    if (alertStatus && alertResults) {
      const alertItems = alertsData.items;
      alertStatus.textContent = alertItems.length
        ? `${alertItems.length} price ${alertItems.length === 1 ? "alert" : "alerts"}`
        : "Set a target price to start monitoring a product.";
      alertResults.innerHTML = alertItems.length ? alertItems.map(alert => `
        <article class="group-card alert-item">
          <div>
            <span class="eyebrow">${alert.enabled ? "MONITORING" : "ALERT TRIGGERED"}</span>
            <h2>${escapeHtml(alert.product_name)}</h2>
            <p class="muted">Target ₹${escapeHtml(alert.target_price)}${alert.triggered_price != null ? ` · Reached at ₹${escapeHtml(alert.triggered_price)}` : ""}</p>
            ${alert.triggered_at ? `<p class="muted">Triggered ${escapeHtml(new Date(alert.triggered_at).toLocaleString())}</p>` : ""}
          </div>
          <button type="button" class="remove-watchlist" data-alert-id="${alert.id}">Remove alert</button>
        </article>`).join("") : "";
    }

    results.querySelectorAll("[data-wishlist-id]").forEach(button => button.addEventListener("click", async () => {
      button.disabled = true;
      try {
        const removeResponse = await fetch(`/api/wishlist/${button.dataset.wishlistId}`, {method: "DELETE", headers: authHeader});
        const removeData = await removeResponse.json();
        if (!removeResponse.ok) throw new Error(removeData.detail || "Could not remove this product.");
        await loadWishlist();
      } catch (error) {
        status.textContent = error.message;
        button.disabled = false;
      }
    }));
    results.querySelectorAll("button[data-product-action='alert']").forEach(button => button.addEventListener("click", () => {
      const input = button.closest(".watchlist-controls").querySelector("[data-alert-target]");
      void submitProductAction(button, input);
    }));
    if (alertResults) {
      alertResults.querySelectorAll("[data-alert-id]").forEach(button => button.addEventListener("click", async () => {
        button.disabled = true;
        try {
          const response = await fetch(`/api/alerts/${button.dataset.alertId}`, {method: "DELETE", headers: authHeader});
          const data = await response.json();
          if (!response.ok) throw new Error(data.detail || "Could not remove this alert.");
          await loadWishlist();
        } catch (error) {
          if (alertStatus) alertStatus.textContent = error.message;
          button.disabled = false;
        }
      }));
    }
  } catch (error) {
    status.textContent = error.message;
  }
}

function productActionStatus(message) {
  const status = document.getElementById("alertStatus")
    || document.getElementById("status")
    || document.getElementById("wishlistStatus");
  if (status) status.textContent = message;
}

async function submitProductAction(button, targetInput) {
  const productId = Number(button.dataset.productId);
  if (!token) {
    productActionStatus("Sign in to save products or set price alerts.");
    return;
  }
  if (!Number.isInteger(productId) || productId <= 0) {
    productActionStatus("This product could not be identified. Search again and retry.");
    return;
  }
  const action = button.dataset.productAction;
  let url = "/api/wishlist";
  let options = {method: "POST", headers: authHeader};
  if (action === "alert") {
    const targetPrice = Number(targetInput && targetInput.value);
    if (!Number.isFinite(targetPrice) || targetPrice <= 0) {
      productActionStatus("Enter a target price greater than zero.");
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
  button.disabled = true;
  try {
    const response = await fetch(url, options);
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || "Could not save this product action.");
    productActionStatus(action === "alert"
      ? (data.triggered_at ? "This product has already reached your target price." : "Price alert saved.")
      : "Product added to your Watchlist.");
    await loadWishlist();
  } catch (error) {
    productActionStatus(error.message);
  } finally {
    button.disabled = false;
  }
}

setAuthActions();
loadPlatforms();
loadRecommendations();
loadProfile();
loadWishlist();
renderPlatformFilters();

document.querySelectorAll("[data-query]").forEach(button => button.addEventListener("click", () => {
  location.href = searchUrl(button.dataset.query);
}));

const searchForm = document.getElementById("searchForm");
const results = document.getElementById("results");
if (results) results.addEventListener("click", event => {
  const target = event.target;
  if (!(target instanceof Element)) return;
  const actionButton = target.closest("button[data-product-action]");
  if (actionButton instanceof HTMLButtonElement) {
    const card = actionButton.closest(".offer-card");
    const targetInput = card && card.querySelector(`[data-alert-target="${actionButton.dataset.productId}"]`);
    void submitProductAction(actionButton, targetInput);
    return;
  }
  const link = target.closest("a.offer-link[data-product-name]");
  if (!(link instanceof HTMLAnchorElement) || !token) return;
  void trackProductClick(link);
});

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
    runSearch(query);
  } else {
    location.href = searchUrl(query);
  }
});

const params = new URLSearchParams(location.search);
if (document.getElementById("results") && params.get("q")) {
  document.getElementById("searchInput").value = params.get("q");
  runSearch(params.get("q"));
}

const authForm = document.getElementById("authForm");
if (authForm) authForm.addEventListener("submit", async event => {
  event.preventDefault();
  const form = new FormData(authForm);
  const response = await fetch("/api/auth/login", {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(Object.fromEntries(form))});
  const data = await response.json();
  if (!response.ok) document.getElementById("authStatus").textContent = apiErrorMessage(data, "Could not sign in. Please check your details.");
  else {localStorage.setItem("nexbuy_token", data.access_token); location.href="/";}
});

const registerForm = document.getElementById("registerForm");
if (registerForm) registerForm.addEventListener("submit", async event => {
  event.preventDefault();
  const form = new FormData(registerForm);
  const payload = Object.fromEntries(form);
  payload.age = Number(payload.age);
  const response = await fetch("/api/auth/register", {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(payload)});
  const data = await response.json();
  if (!response.ok) document.getElementById("authStatus").textContent = apiErrorMessage(data, "Could not create your account. Please check your details.");
  else {localStorage.setItem("nexbuy_token", data.access_token); location.href="/";}
});

const chatForm = document.getElementById("chatForm");
if (chatForm) chatForm.addEventListener("submit", async event => {
  event.preventDefault();
  const input = document.getElementById("chatInput");
  const messages = document.getElementById("chatMessages");
  const text = input.value.trim();
  messages.insertAdjacentHTML("beforeend", `<div class="chat-message">${escapeHtml(text)}</div>`);
  const response = await fetch("/api/ai/chat", {method:"POST",headers:{"Content-Type":"application/json",...authHeader},body:JSON.stringify({message:text})});
  const data = await response.json();
  messages.insertAdjacentHTML("beforeend", `<div class="chat-message">${escapeHtml(data.reply || data.detail)}</div>`);
  input.value = "";
});
