# 📊 DailyDrop Quick-Commerce Analytics Case Study

> **Note:** Results are computed on a deterministic synthetic dataset (`generate_demo_data.py`, seed=20261202) to demonstrate the pipeline; they are not production traffic.

**Project:** DailyDrop (10-Minute Micro-Fulfillment & Grocery Delivery Backend)  
**Analysis Window:** June 2026 – November 2026 (6 Monthly Signup Cohorts, Right-Censored)  
**Primary Tech Stack:** Python 3, PostgreSQL 16, Advanced SQL (CTEs, Window Functions, Self-Joins), Pandas  

---

## 1. Overview

This case study documents the SQL analytics pipeline built on top of DailyDrop's PostgreSQL 16 schema (`users`, `products`, `orders`, `order_items`). Rather than using hand-written or toy figures, every table in [`ANALYSIS_RESULTS.md`](./ANALYSIS_RESULTS.md) is regenerated directly from PostgreSQL queries run against a deterministic synthetic dataset (`analytics/generate_demo_data.py`, `seed=20261202`, `@demo.dailydrop.local` marker domain) covering **1,500 synthetic users across 6 uneven monthly cohorts (`2026-06` through `2026-11`)** and **6,025 synthetic orders (5,714 delivered, ₹2,426,471.00 cumulative GMV)** across 5 Indian metro hubs.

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

- **Executive Growth Trajectory:** Delivered order volume scales from **411 orders (₹178,956.00 GMV)** in `2026-06` to a peak in **`2026-10` with 1,386 delivered orders (₹585,586.00 GMV)** and **1,242 orders (₹531,834.00 GMV)** in `2026-11`, totaling **5,714 delivered orders** and **₹2,426,471.00 cumulative GMV**.
- **Cohort Retention Decay:** In the synthetic dataset, cohorts start at 100.0% in `M0`, decay monotonically into **34.7%–36.8%** in `M1`, **25.8%–27.2%** in `M2`, **17.8%–20.6%** in `M3`, **13.8%–15.0%** in `M4`, and **12.2%** in `M5` (`2026-06` cohort), while right-censoring unobserved future months as `-`.
- **Order Concentration (RFM):** In the synthetic dataset, most users place 1–2 orders while the top **`Champions (VIP)`** segment (led by `555` RFM-cell customers up to **₹13,536.00** total spend across 23 orders) accounts for a disproportionate share of cumulative GMV under `NTILE(5)` percentile scoring.
- **Market Basket Pairs:** In the synthetic dataset, configured co-purchase bundles produce hundreds of co-occurrences across both cross-category and within-category pairs, led by **232** co-occurrences (`4.06%` support) for *Aashirvaad Iodised Salt + Organic Blueberry Cinnamon Flax Cereal* and **230** (`4.03%`) for *Royal Gala Fresh Apples + Fresh Robusta Bananas*.
- **Hourly & City Logistics:** Operating hours (`07:00`–`22:00`) stay above 160 delivered orders/hour (minimum **166** at `22:00`, midday `12:00`–`15:00` floor of **224–257**) while peaking during morning (`09:00`: **510** orders) and evening (`19:00`: **564** orders) rush windows across Bangalore (**2,022** deliveries, **99.0%** SLA adherence), Delhi NCR (**1,417**, **98.3%**), Mumbai (**1,020**, **97.7%**), Hyderabad (**768**, **97.4%**), and Pune (**487**, **97.7%**).
- **Pareto Inventory Stratification:** Weighted SKU demand produces a sharp Class A / B / C curve under `SUM() OVER`, with the top 25 Class A SKUs alone driving **55.33%** of catalog revenue.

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
