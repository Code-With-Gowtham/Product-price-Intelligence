# Buyhatke Functional Reference Analysis

## Observed publicly accessible experience

Buyhatke presents a conversion-focused shopping companion with a direct price-comparison proposition, extension/app calls to action, cross-store search, and feature cards for price alerts, look-alike products, coupons, and spending insights.

## Relevant NEXBUY patterns

- A prominent single-search entry point with quick commerce relevance.
- Feature discovery organized into clear product journeys.
- Side-by-side platform choices and a lowest-price decision.
- Target-price alerts and saved lists.
- Visible trust, provenance, and call-to-action sections.
- Responsive navigation and compact mobile search layouts.

## Original NEXBUY implementation decisions

NEXBUY uses a premium green-and-cream visual identity rather than Buyhatke assets or branding. It is API-first, records every QuickCommerce retrieval as external data, and presents only returned prices. It does not fabricate historical observations or predicted prices.

## Core journeys

1. Search once from the homepage or search page.
2. Receive normalized offers by platform.
3. Review RapidFuzz/attribute-based equivalent-product groups.
4. Compare MRP, selling price, discount, quantity, availability, and source.
5. Save to wishlist or configure a target alert after authentication.
6. Build and compare a basket across selected product IDs.
