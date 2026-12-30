# Household Deal & Price Intelligence Umbrella App — Technical Specification

## 1. System Architecture
This application ("Umbrella") is a lightweight, self-hosted household shopping intelligence layer running on a Synology DiskStation (Docker / Container Manager). It sits in front of **PriceBuddy** (`jez500/pricebuddy`), delegating URL scraping, browser rendering, and selector maintenance to PriceBuddy while owning:

1. **Canonical Household Catalog:** Grouping multi-retailer listings and varying pack sizes under one household product.
2. **Unified Historical Price Warehouse (PostgreSQL):** Append-only ledger combining scraped prices, storewide promos, filtered community deals (Slickdeals), and manual/receipt entries.
3. **Deal-Truth Scoring Engine:** Rolling medians, empirical percentiles, shrinkflation detection, and virtual promo stacking to separate genuine discounts from fake sales.
4. **Low-Noise Ingestion Sidecars:** IMAP promo-email ingestion, Slickdeals RSS filtering, and SearXNG cross-retailer discovery.
5. **Mobile-First Household Web UI (PWA):** Single bookmarkable app for checking staples, reviewing active watched-retailer promos, and triaging newly discovered listings.

## 2. Hard Constraints (Synology & Maintainability)
- **Single Umbrella Container:** FastAPI serves both the REST API and the frontend (HTMX + Jinja2 + Tailwind CDN/compiled CSS, OR a Vite/React PWA built via multi-stage Docker build into FastAPI static assets). Background jobs run via APScheduler inside the same container.
- **100% Env-Driven Configuration:** Use `pydantic-settings` backed by `.env`. Zero hardcoded IPs, domains, or credentials.
- **Exact Decimal Math:** Use PostgreSQL `NUMERIC` and Python `Decimal` for all monetary amounts, quantities, and unit prices. Never use IEEE floats for money.
- **Adapter Pattern & Testability:** All external dependencies (`PriceBuddyClient`, `LLMClient`, `IMAPClient`, `RSSClient`, `SearXNGClient`, `Notifier`) must sit behind clean Python interfaces with deterministic mock fixtures for `pytest`.
- **Resilient LLM Queueing (Outpost / LAN Awareness):** The LLM endpoint is OpenAI-compatible (`/v1/chat/completions`) and may be accessed via an outpost worker during development or over LAN in production. Always persist raw ingested items (emails, RSS posts) to Postgres first with `parse_status = 'pending'`, then process asynchronously with exponential backoff so a busy or offline GPU host never drops data.
- **Outpost Integration Testing:** Unit tests in CI must run offline using mocks. Add an opt-in pytest marker (`@pytest.mark.live_llm`) for verifying structured JSON extraction directly against the configured `LLM_BASE_URL` when an outpost/LAN worker is available.
- **Operational Hooks:**
  - Run Alembic migrations automatically on container boot (idempotent).
  - Expose `GET /health` (liveness) and `GET /ready` (verifies Postgres connectivity).
  - Emit structured logs to `stdout`.

## 3. Tech Stack
- **Backend:** Python 3.12, FastAPI, Uvicorn, SQLAlchemy 2.0 (async via `asyncpg`), Alembic, `httpx`, `pydantic-settings`, `APScheduler`.
- **Database:** PostgreSQL 16 (shared container with PriceBuddy, separate logical database `umbrella`).
- **Notifications:** `ntfy` (primary) and Telegram Bot API (optional) behind a unified `Notifier` interface.

## 4. PostgreSQL Schema (`umbrella` database)

### `retailers`
Watched stores and their household checkout economics.
- `id`: `BIGSERIAL PRIMARY KEY`
- `name`: `TEXT NOT NULL UNIQUE`
- `domain`: `TEXT NOT NULL UNIQUE` (normalized apex domain, e.g., `target.com`)
- `shipping_threshold`: `NUMERIC(10, 2)` (free shipping minimum; `0` if free with membership)
- `flat_shipping`: `NUMERIC(10, 2) NOT NULL DEFAULT 0`
- `estimated_tax_rate`: `NUMERIC(5, 4) NOT NULL DEFAULT 0` (e.g., `0.0550` for 5.5%)
- `membership_active`: `BOOLEAN NOT NULL DEFAULT FALSE`
- `watch_storewide_promos`: `BOOLEAN NOT NULL DEFAULT TRUE`
- `sender_domains`: `TEXT[] NOT NULL DEFAULT '{}'` (email domains for promo newsletter matching)
- `slickdeals_aliases`: `TEXT[] NOT NULL DEFAULT '{}'` (store names as they appear in Slickdeals titles/feeds)
- `created_at` / `updated_at`: `TIMESTAMPTZ NOT NULL DEFAULT NOW()`

### `canonical_products`
Household staples independent of retailer or pack size.
- `id`: `BIGSERIAL PRIMARY KEY`
- `name`: `TEXT NOT NULL`
- `category`: `TEXT NOT NULL DEFAULT 'general'`
- `upc_gtin`: `TEXT` (nullable, indexed)
- `base_unit`: `TEXT NOT NULL` (one of: `oz`, `lb`, `g`, `fl_oz`, `ml`, `count`, `sheet`)
- `target_unit_price`: `NUMERIC(12, 4)` (manual stock-up threshold in `$/base_unit`)
- `restock_urgency`: `TEXT NOT NULL DEFAULT 'watch'` (`need_soon`, `watch`, `stocked`)
- `brand_keywords`: `TEXT[] NOT NULL DEFAULT '{}'`
- `notes`: `TEXT`
- `active`: `BOOLEAN NOT NULL DEFAULT TRUE`
- `created_at` / `updated_at`: `TIMESTAMPTZ NOT NULL DEFAULT NOW()`

### `tracked_listings`
Specific store URLs mapped to a canonical product and synced with PriceBuddy.
- `id`: `BIGSERIAL PRIMARY KEY`
- `canonical_product_id`: `BIGINT NOT NULL REFERENCES canonical_products(id) ON DELETE CASCADE`
- `retailer_id`: `BIGINT NOT NULL REFERENCES retailers(id)`
- `url`: `TEXT NOT NULL UNIQUE`
- `pricebuddy_product_id`: `TEXT` (external ID in PriceBuddy, indexed)
- `pricebuddy_link_id`: `TEXT` (external store-link ID in PriceBuddy if distinct)
- `pack_qty`: `NUMERIC(12, 4) NOT NULL` (e.g., `84` for an 84-count tub)
- `pack_unit`: `TEXT NOT NULL` (must be convertible to `canonical_products.base_unit`)
- `ignore_price_below`: `NUMERIC(10, 2)` (sanity floor to reject bogus badge scrapes)
- `ignore_price_above`: `NUMERIC(10, 2)` (sanity ceiling to reject third-party scalp spikes)
- `active`: `BOOLEAN NOT NULL DEFAULT TRUE`
- `last_synced_at`: `TIMESTAMPTZ`
- `created_at` / `updated_at`: `TIMESTAMPTZ NOT NULL DEFAULT NOW()`

### `price_observations` (Append-Only Historical Ledger)
Every observed price point from PriceBuddy, Slickdeals, email promos, or manual receipts.
- `id`: `BIGSERIAL PRIMARY KEY`
- `observed_at`: `TIMESTAMPTZ NOT NULL DEFAULT NOW()` (indexed)
- `canonical_product_id`: `BIGINT NOT NULL REFERENCES canonical_products(id) ON DELETE CASCADE`
- `listing_id`: `BIGINT REFERENCES tracked_listings(id) ON DELETE SET NULL`
- `retailer_id`: `BIGINT NOT NULL REFERENCES retailers(id)`
- `raw_price`: `NUMERIC(10, 2) NOT NULL`
- `pack_qty`: `NUMERIC(12, 4) NOT NULL` *(captured per observation to detect shrinkflation)*
- `pack_unit`: `TEXT NOT NULL`
- `base_unit_qty`: `NUMERIC(12, 4) NOT NULL` *(converted into canonical product's `base_unit`)*
- `shipping_cost`: `NUMERIC(10, 2) NOT NULL DEFAULT 0`
- `tax_cost`: `NUMERIC(10, 2) NOT NULL DEFAULT 0`
- `landed_price`: `NUMERIC(10, 2) NOT NULL`
- `effective_unit_price`: `NUMERIC(12, 4) NOT NULL` (`landed_price / base_unit_qty`)
- `price_type`: `TEXT NOT NULL` (`standard`, `sale`, `member_only`, `promo_stacked`, `community_deal`, `manual_receipt`)
- `in_stock`: `BOOLEAN NOT NULL DEFAULT TRUE`
- `source`: `TEXT NOT NULL` (`pricebuddy_webhook`, `pricebuddy_sync`, `slickdeals`, `email_promo`, `manual`)
- `metadata_json`: `JSONB NOT NULL DEFAULT '{}'` (raw payload snippet, coupon text, PriceBuddy insights snapshot)
- Composite index on `(canonical_product_id, observed_at DESC)` and `(listing_id, observed_at DESC)`.

### `promo_events`
Storewide/category promotions parsed from newsletters or filtered community feeds.
- `id`: `BIGSERIAL PRIMARY KEY`
- `retailer_id`: `BIGINT REFERENCES retailers(id)`
- `source`: `TEXT NOT NULL` (`email`, `slickdeals`, `manual`)
- `external_ref`: `TEXT UNIQUE` (Message-ID or RSS item GUID for idempotency)
- `raw_title`: `TEXT NOT NULL`
- `raw_body`: `TEXT`
- `parse_status`: `TEXT NOT NULL DEFAULT 'pending'` (`pending`, `parsed`, `failed`, `ignored`)
- `parse_attempts`: `INTEGER NOT NULL DEFAULT 0`
- `discount_type`: `TEXT` (`percent_off`, `fixed_off`, `bogo`, `threshold_off`, `other`)
- `discount_value`: `NUMERIC(10, 2)`
- `min_spend`: `NUMERIC(10, 2)`
- `scope_type`: `TEXT` (`sitewide`, `category`, `brand`, `specific_product`)
- `scope_keywords`: `TEXT[] NOT NULL DEFAULT '{}'`
- `promo_code`: `TEXT`
- `starts_at`: `TIMESTAMPTZ`
- `expires_at`: `TIMESTAMPTZ`
- `confidence`: `NUMERIC(3, 2)` (LLM extraction confidence `0.00`–`1.00`)
- `created_at`: `TIMESTAMPTZ NOT NULL DEFAULT NOW()`

### `approval_queue`
Human-in-the-loop queue for discovered store URLs and low-confidence LLM parses.
- `id`: `BIGSERIAL PRIMARY KEY`
- `item_type`: `TEXT NOT NULL` (`discovered_listing`, `low_confidence_promo`)
- `canonical_product_id`: `BIGINT REFERENCES canonical_products(id) ON DELETE CASCADE`
- `retailer_id`: `BIGINT REFERENCES retailers(id)`
- `payload_json`: `JSONB NOT NULL` (candidate URL, title, extracted price, inferred pack size)
- `status`: `TEXT NOT NULL DEFAULT 'pending'` (`pending`, `approved`, `rejected`)
- `created_at` / `resolved_at`: `TIMESTAMPTZ`

### `notification_log`
Prevents alert fatigue via per-product/per-promo cooldowns.
- `id`: `BIGSERIAL PRIMARY KEY`
- `dedupe_key`: `TEXT NOT NULL` (indexed with `sent_at DESC`)
- `tier`: `TEXT NOT NULL` (`instant`, `digest`)
- `channel`: `TEXT NOT NULL` (`ntfy`, `telegram`)
- `title`: `TEXT NOT NULL`
- `body`: `TEXT NOT NULL`
- `sent_at`: `TIMESTAMPTZ NOT NULL DEFAULT NOW()`

## 5. PriceBuddy Integration Contract
Use **Event Push + Reconciliation Poll**:
1. **Webhook Receiver (`POST /hooks/pricebuddy`):**
   - Secured by a shared header token (`X-Webhook-Secret` matching `WEBHOOK_SECRET`).
   - Accepts flexible JSON/form payloads from PriceBuddy's Apprise notification target (`json://` or `post://`).
   - Extracts the referenced product/URL identifier (or falls back to syncing recently updated listings if the Apprise payload only carries title/message text), calls PriceBuddy's REST API (`GET /api/products/{id}?include=insights`) to fetch authoritative price/stock data, records a `price_observations` row, and triggers deal scoring.
2. **Reconciliation Job (every 6 hours via APScheduler):**
   - Calls PriceBuddy `GET /api/products` to catch any missed webhooks or listings added directly via the PriceBuddy browser extension.
   - Deduplicates observations: only insert a new `price_observations` row if the price, stock status, or pack size changed—or if more than 24 hours have elapsed since the last observation for that listing (ensuring a clean daily time series for percentile math).
3. **Preview Extraction:**
   - Expose adapter method wrapping PriceBuddy `POST /api/meta-extraction` so Milestone 4 discovery jobs can preview candidate URLs before adding them to PriceBuddy.

## 6. Unit Normalization & Deal-Truth Scoring
### Unit Normalization
Support deterministic conversion within compatible dimensions:
- Mass: `lb` = 16 `oz`, `kg` = 1000 `g`, `oz` = 28.3495 `g`
- Volume: `gal` = 128 `fl_oz`, `qt` = 32 `fl_oz`, `l` = 1000 `ml`, `fl_oz` = 29.5735 `ml`
- Discrete: `count`, `sheet` (1:1 within same unit)

### Virtual Promo Stacking
When evaluating a listing's current price, check active `promo_events` (`NOW() BETWEEN COALESCE(starts_at, created_at) AND expires_at`) matching the listing's `retailer_id` where `scope_type = 'sitewide'` or `scope_keywords` intersect the canonical product's `category` or `brand_keywords`. Compute `virtual_stacked_unit_price` separately from `standard` scraped observations so baseline history stays unpolluted.

### Scoring Rules (Computed per `canonical_product`)
- **Baseline Pool:** In-stock observations from the last **90 days** where `price_type IN ('standard', 'sale')` (excluding `member_only` unless retailer `membership_active = TRUE`, and excluding values outside listing sanity bounds).
- **Rolling Baseline:** 90-day median `effective_unit_price` (`PERCENTILE_CONT(0.5)`).
- **Empirical Percentile:** Position of current best `effective_unit_price` (or `virtual_stacked_unit_price`) within the 180-day in-stock distribution.
- **Verdict Tiers:**
  - `stock_up` (**Instant Push**, subject to 24h dedupe cooldown): Beats manual `target_unit_price`, OR (at least 10 historical observations exist AND current unit price is at or below the 10th percentile AND at least 15% below the 90-day median).
  - `good_buy` (**Scheduled Digest**): At or below the 25th percentile OR 10%–14.9% below the 90-day median.
  - `fake_sale` (**Suppress**): Listed as `sale`, yet `effective_unit_price` is at or above the 90-day median.
  - `normal`: Everything else.

## 7. Milestone Roadmap
- **Milestone 1:** Repo skeleton, Postgres/Alembic schema, unit normalization, PriceBuddy client + webhook + reconciliation sync, health endpoints, full mock test suite.
- **Milestone 2:** Deal-truth scoring engine (SQL + service layer), virtual promo stacking, notification router (`ntfy`/Telegram) with instant vs. scheduled digest and cooldown deduplication.
- **Milestone 3:** Mobile-first Household Web UI (Staples Dashboard with price history charts, Watched Retailers promo feed, Approval Queue, Quick-Add forms).
- **Milestone 4:** Sidecar workers (IMAP promo poller, Slickdeals RSS filter, OpenAI-compatible LLM JSON extractor with retry queue + `@pytest.mark.live_llm` outpost tests, SearXNG discovery worker).
- **Milestone 5:** Production multi-stage `Dockerfile`, final Synology `docker-compose.yml`, backup script, and `DEPLOYMENT.md`.
