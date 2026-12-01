-- =============================================================================
-- DailyDrop SQL Analytics Suite: 03. Customer Cohort Retention Matrix
-- Right-censored monthly cohort pivot (M0..M5) with cohort size and revenue/user.
-- Months beyond the latest observed order month are NULL (rendered as '-', never 0%).
-- Target Engine: PostgreSQL
-- =============================================================================

WITH latest_month AS (
    SELECT MAX(TO_CHAR(order_date, 'YYYY-MM')) AS max_ym
    FROM orders
    WHERE status = 'Delivered'
),
customer_first_purchase AS (
    SELECT
        user_id,
        MIN(TO_CHAR(order_date, 'YYYY-MM')) AS cohort_month
    FROM orders
    WHERE status = 'Delivered'
    GROUP BY user_id
),
cohort_base AS (
    SELECT
        fp.cohort_month,
        COUNT(DISTINCT fp.user_id) AS cohort_size,
        ROUND(SUM(o.total_amount) / COUNT(DISTINCT fp.user_id), 2) AS revenue_per_user,
        (
            (CAST(SUBSTR(lm.max_ym, 1, 4) AS INTEGER) - CAST(SUBSTR(fp.cohort_month, 1, 4) AS INTEGER)) * 12 +
            (CAST(SUBSTR(lm.max_ym, 6, 2) AS INTEGER) - CAST(SUBSTR(fp.cohort_month, 6, 2) AS INTEGER))
        ) AS max_observable_offset
    FROM customer_first_purchase fp
    JOIN orders o ON o.user_id = fp.user_id AND o.status = 'Delivered'
    CROSS JOIN latest_month lm
    GROUP BY fp.cohort_month, lm.max_ym
),
customer_activity AS (
    SELECT DISTINCT
        o.user_id,
        fp.cohort_month,
        (
            (CAST(SUBSTR(TO_CHAR(o.order_date, 'YYYY-MM'), 1, 4) AS INTEGER) - CAST(SUBSTR(fp.cohort_month, 1, 4) AS INTEGER)) * 12 +
            (CAST(SUBSTR(TO_CHAR(o.order_date, 'YYYY-MM'), 6, 2) AS INTEGER) - CAST(SUBSTR(fp.cohort_month, 6, 2) AS INTEGER))
        ) AS month_offset
    FROM orders o
    JOIN customer_first_purchase fp ON o.user_id = fp.user_id
    WHERE o.status = 'Delivered'
),
cohort_counts AS (
    SELECT
        cohort_month,
        COUNT(DISTINCT CASE WHEN month_offset = 0 THEN user_id END) AS m0_users,
        COUNT(DISTINCT CASE WHEN month_offset = 1 THEN user_id END) AS m1_users,
        COUNT(DISTINCT CASE WHEN month_offset = 2 THEN user_id END) AS m2_users,
        COUNT(DISTINCT CASE WHEN month_offset = 3 THEN user_id END) AS m3_users,
        COUNT(DISTINCT CASE WHEN month_offset = 4 THEN user_id END) AS m4_users,
        COUNT(DISTINCT CASE WHEN month_offset = 5 THEN user_id END) AS m5_users
    FROM customer_activity
    GROUP BY cohort_month
)
SELECT
    cb.cohort_month,
    cb.cohort_size,
    ROUND((cc.m0_users * 100.0) / cb.cohort_size, 1) AS m0_pct,
    CASE WHEN cb.max_observable_offset >= 1 THEN ROUND((cc.m1_users * 100.0) / cb.cohort_size, 1) ELSE NULL END AS m1_pct,
    CASE WHEN cb.max_observable_offset >= 2 THEN ROUND((cc.m2_users * 100.0) / cb.cohort_size, 1) ELSE NULL END AS m2_pct,
    CASE WHEN cb.max_observable_offset >= 3 THEN ROUND((cc.m3_users * 100.0) / cb.cohort_size, 1) ELSE NULL END AS m3_pct,
    CASE WHEN cb.max_observable_offset >= 4 THEN ROUND((cc.m4_users * 100.0) / cb.cohort_size, 1) ELSE NULL END AS m4_pct,
    CASE WHEN cb.max_observable_offset >= 5 THEN ROUND((cc.m5_users * 100.0) / cb.cohort_size, 1) ELSE NULL END AS m5_pct,
    cb.revenue_per_user
FROM cohort_base cb
JOIN cohort_counts cc ON cb.cohort_month = cc.cohort_month
ORDER BY cb.cohort_month ASC;
