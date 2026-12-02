"""
DailyDrop SQL Analytics Runner & Report Generator.
Executes the full suite of analytical SQL queries against PostgreSQL
and writes formatted Markdown tables to analytics/ANALYSIS_RESULTS.md.
"""

import os
import sys
from typing import Any, List, Tuple

import pandas as pd

# Ensure project root is in sys.path
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from analytics.generate_demo_data import DEFAULT_SEED
from core.database import get_db_connection
from psycopg2.extras import RealDictCursor

ANALYTICS_DIR = os.path.dirname(os.path.abspath(__file__))
SQL_DIR = os.path.join(ANALYTICS_DIR, "sql")

SYNTHETIC_DISCLAIMER = (
    f"> **Note:** Results are computed on a deterministic synthetic dataset "
    f"(`generate_demo_data.py`, seed={DEFAULT_SEED}) to demonstrate the pipeline; "
    f"they are not production traffic."
)

# Queries with potentially hundreds of rows (RFM per-customer, ABC per-SKU) display top N in Markdown;
# cohort, KPI, hourly, city SLA, and basket tables always display ALL rows (no truncation).
TOP_N_LIMITS = {
    "02_customer_rfm_segmentation.sql": 25,
    "04_market_basket_analysis.sql": 20,
    "06_abc_inventory_pareto.sql": 25,
}


def _fmt_cell(val: Any) -> str:
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return "-"
    return str(val)


def run_suite() -> None:
    print("=" * 80)
    print("🚀 Running DailyDrop SQL Analytics Suite on PostgreSQL")
    print("=" * 80)

    print("📥 Connecting to PostgreSQL...")
    with get_db_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""
                SELECT
                    (SELECT COUNT(*) FROM orders) AS total_orders,
                    (SELECT COUNT(*) FROM order_items) AS total_order_items,
                    (SELECT COUNT(*) FROM products) AS total_products,
                    (SELECT COUNT(*) FROM users) AS total_users;
            """)
            counts = cur.fetchone()
            print(f"   • Orders in PostgreSQL       : {counts['total_orders']:,}")
            print(f"   • Order Items in PostgreSQL  : {counts['total_order_items']:,}")
            print(f"   • Products in PostgreSQL     : {counts['total_products']:,}")
            print(f"   • Customers in PostgreSQL    : {counts['total_users']:,}")
            print("-" * 80)

            sql_files: List[Tuple[str, str]] = [
                ("01_executive_kpis.sql", "📈 Executive Revenue & Monthly MoM Growth KPIs"),
                ("02_customer_rfm_segmentation.sql", "🎯 Customer RFM Segmentation & Lifecycle Clusters"),
                ("03_monthly_cohort_retention.sql", "🔄 Monthly Cohort Retention Matrix (Right-Censored M0–M5)"),
                ("04_market_basket_analysis.sql", "🛒 Market Basket Analysis & Product Co-Purchases"),
                ("05_dispatch_and_sla_logistics.sql", "⚡ Quick-Commerce 10-Minute SLA & Hourly Rush Analysis"),
                ("06_abc_inventory_pareto.sql", "📦 ABC Inventory Classification (Pareto 80/20 Rule)"),
            ]

            report_sections: List[str] = []

            for filename, title in sql_files:
                filepath = os.path.join(SQL_DIR, filename)
                if not os.path.exists(filepath):
                    continue

                with open(filepath, "r", encoding="utf-8") as f:
                    query = f.read()

                print(f"\n{title}")
                print("=" * 80)

                cleaned_query = "\n".join(line for line in query.splitlines() if not line.strip().startswith("--"))
                sub_queries = [q.strip() for q in cleaned_query.split(";") if q.strip()]

                for idx, sq in enumerate(sub_queries):
                    try:
                        cur.execute(sq)
                        rows = cur.fetchall()
                        if not rows:
                            print("(No rows returned)")
                            continue

                        res_df = pd.DataFrame([dict(r) for r in rows])
                        max_rows = TOP_N_LIMITS.get(filename)
                        display_df = res_df.head(max_rows) if max_rows else res_df

                        print(display_df.to_string(index=False))
                        if max_rows and len(res_df) > max_rows:
                            print(f"... [{len(res_df) - max_rows} additional rows computed]")

                        headers = list(display_df.columns)
                        formatted_rows = [[_fmt_cell(r[h]) for h in headers] for _, r in display_df.iterrows()]
                        col_widths = {
                            h: max(len(str(h)), *(len(row[i]) for row in formatted_rows)) for i, h in enumerate(headers)
                        }
                        header_row = "| " + " | ".join(str(h).ljust(col_widths[h]) for h in headers) + " |"
                        separator_row = "| " + " | ".join("-" * col_widths[h] for h in headers) + " |"
                        data_rows = [
                            "| " + " | ".join(row[i].ljust(col_widths[h]) for i, h in enumerate(headers)) + " |"
                            for row in formatted_rows
                        ]
                        md_table = "\n".join([header_row, separator_row] + data_rows)

                        report_sections.append(f"### {title}\n\n```sql\n{sq}\n```\n\n{md_table}\n\n")
                    except Exception as e:
                        print(f"Error executing sub-query {idx + 1}: {e}")

    report_path = os.path.join(ANALYTICS_DIR, "ANALYSIS_RESULTS.md")
    with open(report_path, "w", encoding="utf-8") as f:
        f.write("# 🛒 DailyDrop E-Commerce & Quick-Commerce Data Analytics Report\n\n")
        f.write(f"{SYNTHETIC_DISCLAIMER}\n\n")
        f.write(f"Generated on {pd.Timestamp.now().strftime('%Y-%m-%d %H:%M:%S')} using **PostgreSQL**.\n\n")
        f.write("".join(report_sections))

    print("\n" + "=" * 80)
    print(f"✅ Full analytics suite completed on PostgreSQL! Results saved to: {report_path}")
    print("=" * 80)


if __name__ == "__main__":
    run_suite()
