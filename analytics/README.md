# 📊 DailyDrop Quick-Commerce Data Analytics & BI Suite

> **Note:** Results are computed on a deterministic synthetic dataset (`generate_demo_data.py`, seed=20261202) to demonstrate the pipeline; they are not production traffic.

Welcome to the **DailyDrop Data Analytics Suite** — an SQL analytics pipeline running directly against PostgreSQL 16 to demonstrate executive KPIs, RFM segmentation, right-censored cohort retention, market basket analysis, delivery SLA metrics, and ABC inventory stratification.

---

## 🚀 Quick Start

Ensure PostgreSQL 16 is running (for example via `docker compose up -d postgres`) and catalog products are seeded (`python seed.py`):

### 1. Generate Deterministic Synthetic Demo Data (Idempotent)
```bash
python analytics/generate_demo_data.py
```
*Inserts 1,500 synthetic users (`@demo.dailydrop.local`) across 6 uneven monthly cohorts (`2026-06`–`2026-11`) and 6,025 synthetic orders (5,714 delivered) with realistic retention decay, evening/weekend peaks, and co-purchase bundles. Re-running is idempotent and will not duplicate rows.*

To remove **only** the marked `@demo.dailydrop.local` synthetic rows (never touching real or admin accounts):
```bash
python analytics/generate_demo_data.py --reset
```

### 2. Run the SQL Analytics Suite & Regenerate `ANALYSIS_RESULTS.md`
```bash
python analytics/run_analytics.py
```
*Executes all 6 SQL modules against PostgreSQL and writes the full Markdown report (including the right-censored `M0`–`M5` cohort pivot table) to [`analytics/ANALYSIS_RESULTS.md`](./ANALYSIS_RESULTS.md).*

### 3. Open the Jupyter Notebook (Optional)
```bash
jupyter notebook analytics/notebooks/DailyDrop_Analytics_Portfolio.ipynb
```

---

## 📁 Repository Structure

```text
analytics/
├── CASE_STUDY.md                      # Pipeline overview & SQL architecture notes
├── ANALYSIS_RESULTS.md                # Regenerated Markdown tables from all 6 SQL modules
├── requirements-analytics.txt         # Data science dependencies (pandas, matplotlib, etc.)
├── generate_demo_data.py              # Deterministic synthetic data generator (--seed, --reset)
├── run_analytics.py                   # PostgreSQL analytics runner & Markdown reporter
├── build_notebook.py                  # Programmatic Jupyter Notebook builder
├── notebooks/                         # Exploratory notebook
│   └── DailyDrop_Analytics_Portfolio.ipynb
└── sql/                               # 6 PostgreSQL analytical SQL modules
    ├── 01_executive_kpis.sql          # Monthly GMV, AOV, MoM growth via LAG()
    ├── 02_customer_rfm_segmentation.sql # Recency, Frequency, Monetary via NTILE(5)
    ├── 03_monthly_cohort_retention.sql  # Right-censored M0–M5 cohort pivot + revenue/user
    ├── 04_market_basket_analysis.sql    # Self-joins identifying product co-purchases
    ├── 05_dispatch_and_sla_logistics.sql# Hourly rush windows & city 10-min SLA adherence
    └── 06_abc_inventory_pareto.sql      # Pareto 80/20 cumulative revenue classification
```

---

## 📖 Documentation

See [`CASE_STUDY.md`](./CASE_STUDY.md) for the analytical framing and [`ANALYSIS_RESULTS.md`](./ANALYSIS_RESULTS.md) for the regenerated query outputs from the synthetic dataset.
