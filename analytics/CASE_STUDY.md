# 📊 DailyDrop Quick-Commerce Analytics Case Study

> **Note:** Results are computed on a deterministic synthetic dataset (`generate_demo_data.py`, seed=20261202) to demonstrate the pipeline; they are not production traffic.

**Project:** DailyDrop (10-Minute Micro-Fulfillment & Grocery Delivery Backend)  
**Analysis Window:** June 2026 – November 2026 (6 Monthly Signup Cohorts, Right-Censored)  
**Primary Tech Stack:** Python 3, PostgreSQL 16, Advanced SQL (CTEs, Window Functions, Self-Joins), Pandas  

---

## 1. Overview

This case study documents the SQL analytics pipeline built on top of DailyDrop's PostgreSQL 16 schema (`users`, `products`, `orders`, `order_items`). Rather than using hand-written or toy figures, every table in [`ANALYSIS_RESULTS.md`](./ANALYSIS_RESULTS.md) is regenerated directly from PostgreSQL queries run against a deterministic synthetic dataset (`analytics/generate_demo_data.py`, `seed=20261202`, `@demo.dailydrop.local` marker domain) covering **1,500 synthetic users across 6 uneven monthly cohorts (`2026-06` through `2026-11`)** and **~7,000+ synthetic orders** across 5 Indian metro hubs.

All metrics, cohort percentages, and top co-purchase pairs are read straight from [`ANALYSIS_RESULTS.md`](./ANALYSIS_RESULTS.md) after running:
```bash
python analytics/generate_demo_data.py
python analytics/run_analytics.py
```

---

## 2. Analytical Objectives

The 6 SQL modules in `analytics/sql/` model the core analytical questions for a quick-commerce backend:
1. **Executive KPIs & MoM Growth (`01_executive_kpis.sql`):** Track monthly delivered order volume, active synthetic users, GMV, AOV, and month-over-month growth using `LAG()` and cumulative `SUM() OVER`.
2. **RFM Segmentation (`02_customer_rfm_segmentation.sql`):** Score synthetic accounts across Recency (anchored to `MAX(order_date)`), Frequency, and Monetary spend via `NTILE(5)` window functions.
3. **Monthly Cohort Retention (`03_monthly_cohort_retention.sql`):** Pivot first-purchase cohorts (`2026-06`–`2026-11`) across `M0`–`M5` with right-censoring (unobserved future months render as `-`, never `0%`) alongside `cohort_size` and `revenue_per_user`.
4. **Market Basket Analysis (`04_market_basket_analysis.sql`):** Identify frequent product co-occurrences using canonical self-joins (`oi1.product_id < oi2.product_id`) to avoid mirror duplicates.
5. **Dispatch & 10-Minute SLA Logistics (`05_dispatch_and_sla_logistics.sql`):** Evaluate hourly demand windows (morning rush, midday floor, evening peak) and city-level delivery times and SLA adherence.
6. **ABC Inventory Pareto (`06_abc_inventory_pareto.sql`):** Classify catalog SKUs into Class A (80% cumulative revenue), Class B (15%), and Class C (5%) using running window sums.

---

## 3. Data Model

```mermaid
erDiagram
    USERS ||--o{ ORDERS : places
    ORDERS ||--|{ ORDER_ITEMS : contains
    PRODUCTS ||--o{ ORDER_ITEMS : included_in
```

- **`users`:** Synthetic demo users tagged with `@demo.dailydrop.local` (removable via `--reset` without affecting real or admin accounts).
- **`orders`:** Delivered (~95%) and cancelled (~5%) orders with city, delivery duration, payment method, and timestamps exhibiting weekend and evening peaks.
- **`order_items`:** Normalized line items referencing `products(product_id)` with unit prices and subtotals.

---

## 4. Pipeline Behavior Observed in the Synthetic Dataset

*Exact figures for every query are regenerated into [`ANALYSIS_RESULTS.md`](./ANALYSIS_RESULTS.md); do not treat synthetic outputs as live production metrics.*

- **Cohort Retention Decay:** In the synthetic dataset, cohorts start at 100% in `M0`, decay realistically into the ~30–40% range in `M1` and ~15–25% by `M3`, and right-censor unobserved future months as `-`.
- **Order Concentration (RFM):** In the synthetic dataset, most users place 1–2 orders while a smaller repeat/VIP tier accounts for a disproportionate share of cumulative GMV, demonstrating `NTILE(5)` percentile scoring.
- **Market Basket Pairs:** In the synthetic dataset, configured co-purchase bundles produce hundreds of co-occurrences across both within-category and cross-category pairs.
- **Hourly & City Logistics:** In the synthetic dataset, operating hours (`07:00`–`22:00`) maintain substantial midday volume while peaking during morning (`08:00`–`10:00`) and evening (`18:00`–`20:00`) windows across Bangalore, Delhi NCR, Mumbai, Hyderabad, and Pune.
- **Pareto Inventory Stratification:** In the synthetic dataset, weighted SKU demand produces a clear Class A / B / C revenue curve under `SUM() OVER`.

---

## 5. SQL Architecture Notes

- **Pure-SQL RFM Scoring:** Recency is computed relative to `(SELECT MAX(order_date) FROM orders)` rather than a hardcoded date, keeping the query valid across any dataset window.
- **Canonical Self-Joins:** `oi1.product_id < oi2.product_id` eliminates mirror pairs (`A+B` vs `B+A`) and self-joins (`A+A`).
- **Right-Censored Cohort Pivot:** `CASE WHEN max_observable_offset >= k THEN ... ELSE NULL END` ensures recent cohorts (such as `2026-11`) never display misleading `0.0%` retention for months that have not occurred yet.

---

## 6. Analytics Files

- [`analytics/ANALYSIS_RESULTS.md`](./ANALYSIS_RESULTS.md) — Regenerated SQL query outputs
- [`analytics/generate_demo_data.py`](./generate_demo_data.py) — Deterministic synthetic data generator (`--seed`, `--reset`)
- [`analytics/run_analytics.py`](./run_analytics.py) — PostgreSQL query runner and Markdown report builder
- [`analytics/sql/`](./sql/) — 6 PostgreSQL analytical SQL modules
- [`analytics/notebooks/DailyDrop_Analytics_Portfolio.ipynb`](./notebooks/DailyDrop_Analytics_Portfolio.ipynb) — Exploratory Jupyter notebook
