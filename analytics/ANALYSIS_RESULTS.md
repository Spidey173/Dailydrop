# 🛒 DailyDrop E-Commerce & Quick-Commerce Data Analytics Report

> **Note:** Results are computed on a deterministic synthetic dataset (`generate_demo_data.py`, seed=20261202) to demonstrate the pipeline; they are not production traffic.

Generated on 2026-12-02 03:16:43 using **PostgreSQL**.

### 📈 Executive Revenue & Monthly MoM Growth KPIs

```sql
WITH monthly_sales AS (
    SELECT 
        TO_CHAR(order_date, 'YYYY-MM') AS sales_month,
        COUNT(DISTINCT order_id) AS total_orders,
        COUNT(DISTINCT user_id) AS active_customers,
        SUM(total_amount) AS monthly_gmv,
        ROUND(AVG(total_amount), 2) AS average_order_value
    FROM orders
    WHERE status = 'Delivered'
    GROUP BY TO_CHAR(order_date, 'YYYY-MM')
),
mom_growth AS (
    SELECT 
        sales_month,
        total_orders,
        active_customers,
        monthly_gmv,
        average_order_value,
        LAG(monthly_gmv, 1) OVER (ORDER BY sales_month) AS prev_month_gmv,
        SUM(monthly_gmv) OVER (ORDER BY sales_month ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS cumulative_gmv
    FROM monthly_sales
)
SELECT 
    sales_month,
    total_orders,
    active_customers,
    monthly_gmv,
    average_order_value,
    COALESCE(
        ROUND(((monthly_gmv - prev_month_gmv) / prev_month_gmv) * 100.0, 2), 
        0.0
    ) AS mom_growth_pct,
    cumulative_gmv
FROM mom_growth
ORDER BY sales_month ASC
```

| sales_month | total_orders | active_customers | monthly_gmv | average_order_value | mom_growth_pct | cumulative_gmv |
| ----------- | ------------ | ---------------- | ----------- | ------------------- | -------------- | -------------- |
| 2026-06     | 411          | 180              | 178956.00   | 435.42              | 0.0            | 178956.00      |
| 2026-07     | 669          | 290              | 281775.00   | 421.19              | 57.45          | 460731.00      |
| 2026-08     | 901          | 387              | 387218.00   | 429.76              | 37.42          | 847949.00      |
| 2026-09     | 1105         | 484              | 461102.00   | 417.29              | 19.08          | 1309051.00     |
| 2026-10     | 1386         | 580              | 585586.00   | 422.50              | 27.00          | 1894637.00     |
| 2026-11     | 1242         | 507              | 531834.00   | 428.21              | -9.18          | 2426471.00     |

### 🎯 Customer RFM Segmentation & Lifecycle Clusters

```sql
WITH customer_aggregates AS (
    SELECT 
        o.user_id,
        o.full_name AS customer_name,
        COALESCE(o.city, 'Bangalore') AS city,
        COUNT(o.order_id) AS total_orders,
        SUM(o.total_amount) AS total_spend,
        ROUND(AVG(o.total_amount), 2) AS avg_basket_size,
        EXTRACT(DAY FROM ((SELECT MAX(order_date) FROM orders) - MAX(o.order_date)))::integer AS recency_days
    FROM orders o
    WHERE o.status = 'Delivered'
    GROUP BY o.user_id, o.full_name, o.city
),
rfm_scores AS (
    SELECT 
        user_id,
        customer_name,
        city,
        recency_days,
        total_orders,
        total_spend,
        avg_basket_size,
        NTILE(5) OVER (ORDER BY recency_days DESC) AS r_score,
        NTILE(5) OVER (ORDER BY total_orders ASC) AS f_score,
        NTILE(5) OVER (ORDER BY total_spend ASC) AS m_score
    FROM customer_aggregates
)
SELECT 
    user_id,
    customer_name,
    city,
    recency_days,
    total_orders,
    total_spend,
    avg_basket_size,
    r_score,
    f_score,
    m_score,
    (r_score::text || f_score::text || m_score::text) AS rfm_cell,
    ROUND((r_score + f_score + m_score) / 3.0, 2) AS avg_rfm_score,
    CASE 
        WHEN r_score >= 4 AND f_score >= 4 AND m_score >= 4 THEN 'Champions (VIP)'
        WHEN r_score >= 3 AND f_score >= 3 THEN 'Loyal Customers'
        WHEN r_score >= 4 AND f_score <= 2 THEN 'Recent / Promising'
        WHEN r_score <= 2 AND f_score >= 3 THEN 'At Risk (High Value Churn)'
        WHEN r_score <= 2 AND f_score <= 2 THEN 'Hibernating / Lost'
        ELSE 'Needs Attention'
    END AS customer_segment
FROM rfm_scores
ORDER BY total_spend DESC
```

| user_id | customer_name   | city      | recency_days | total_orders | total_spend | avg_basket_size | r_score | f_score | m_score | rfm_cell | avg_rfm_score | customer_segment |
| ------- | --------------- | --------- | ------------ | ------------ | ----------- | --------------- | ------- | ------- | ------- | -------- | ------------- | ---------------- |
| 172     | Prisha Mehta    | Bangalore | 6            | 23           | 13536.00    | 588.52          | 5       | 5       | 5       | 555      | 5.00          | Champions (VIP)  |
| 326     | Meera Mehta     | Bangalore | 0            | 20           | 11770.00    | 588.50          | 5       | 5       | 5       | 555      | 5.00          | Champions (VIP)  |
| 110     | Shweta Menon    | Delhi NCR | 0            | 23           | 11703.00    | 508.83          | 5       | 5       | 5       | 555      | 5.00          | Champions (VIP)  |
| 182     | Kavita Sharma   | Bangalore | 9            | 27           | 11630.00    | 430.74          | 4       | 5       | 5       | 455      | 4.67          | Champions (VIP)  |
| 55      | Ishaan Agarwal  | Delhi NCR | 17           | 24           | 11290.00    | 470.42          | 4       | 5       | 5       | 455      | 4.67          | Champions (VIP)  |
| 18      | Sunita Banerjee | Mumbai    | 6            | 27           | 11065.00    | 409.81          | 5       | 5       | 5       | 555      | 5.00          | Champions (VIP)  |
| 175     | Meera Nair      | Hyderabad | 0            | 24           | 11020.00    | 459.17          | 5       | 5       | 5       | 555      | 5.00          | Champions (VIP)  |
| 347     | Neha Reddy      | Delhi NCR | 8            | 19           | 10132.00    | 533.26          | 4       | 5       | 5       | 455      | 4.67          | Champions (VIP)  |
| 321     | Diya Menon      | Delhi NCR | 9            | 22           | 10065.00    | 457.50          | 4       | 5       | 5       | 455      | 4.67          | Champions (VIP)  |
| 72      | Rahul Patel     | Delhi NCR | 1            | 23           | 9703.00     | 421.87          | 5       | 5       | 5       | 555      | 5.00          | Champions (VIP)  |
| 14      | Ritu Patel      | Mumbai    | 8            | 24           | 9685.00     | 403.54          | 5       | 5       | 5       | 555      | 5.00          | Champions (VIP)  |
| 144     | Rajesh Deshmukh | Mumbai    | 36           | 20           | 9678.00     | 483.90          | 3       | 5       | 5       | 355      | 4.33          | Loyal Customers  |
| 50      | Sunita Singh    | Bangalore | 9            | 22           | 9228.00     | 419.45          | 4       | 5       | 5       | 455      | 4.67          | Champions (VIP)  |
| 91      | Rohan Verma     | Delhi NCR | 15           | 20           | 8836.00     | 441.80          | 4       | 5       | 5       | 455      | 4.67          | Champions (VIP)  |
| 229     | Prisha Deshmukh | Bangalore | 0            | 20           | 8816.00     | 440.80          | 5       | 5       | 5       | 555      | 5.00          | Champions (VIP)  |
| 275     | Neha Kulkarni   | Mumbai    | 8            | 19           | 8517.00     | 448.26          | 5       | 5       | 5       | 555      | 5.00          | Champions (VIP)  |
| 295     | Arjun Sharma    | Bangalore | 22           | 19           | 8368.00     | 440.42          | 4       | 5       | 5       | 455      | 4.67          | Champions (VIP)  |
| 215     | Meera Pillai    | Hyderabad | 1            | 20           | 8312.00     | 415.60          | 5       | 5       | 5       | 555      | 5.00          | Champions (VIP)  |
| 31      | Sneha Sharma    | Delhi NCR | 63           | 13           | 8299.00     | 638.38          | 3       | 5       | 5       | 355      | 4.33          | Loyal Customers  |
| 109     | Vikram Patel    | Delhi NCR | 64           | 18           | 8268.00     | 459.33          | 3       | 5       | 5       | 355      | 4.33          | Loyal Customers  |
| 317     | Rajesh Pillai   | Hyderabad | 2            | 13           | 8127.00     | 625.15          | 5       | 5       | 5       | 555      | 5.00          | Champions (VIP)  |
| 540     | Vihaan Agarwal  | Delhi NCR | 6            | 16           | 7992.00     | 499.50          | 5       | 5       | 5       | 555      | 5.00          | Champions (VIP)  |
| 177     | Vihaan Verma    | Bangalore | 30           | 19           | 7990.00     | 420.53          | 4       | 5       | 5       | 455      | 4.67          | Champions (VIP)  |
| 141     | Meera Verma     | Delhi NCR | 0            | 17           | 7984.00     | 469.65          | 5       | 5       | 5       | 555      | 5.00          | Champions (VIP)  |
| 88      | Shweta Chopra   | Delhi NCR | 6            | 22           | 7984.00     | 362.91          | 5       | 5       | 5       | 555      | 5.00          | Champions (VIP)  |

### 🔄 Monthly Cohort Retention Matrix (Right-Censored M0–M5)

```sql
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
ORDER BY cb.cohort_month ASC
```

| cohort_month | cohort_size | m0_pct | m1_pct | m2_pct | m3_pct | m4_pct | m5_pct | revenue_per_user |
| ------------ | ----------- | ------ | ------ | ------ | ------ | ------ | ------ | ---------------- |
| 2026-06      | 180         | 100.0  | 36.1   | 27.2   | 20.6   | 15.0   | 12.2   | 2459.49          |
| 2026-07      | 225         | 100.0  | 34.7   | 27.1   | 17.8   | 13.8   | -      | 1930.05          |
| 2026-08      | 260         | 100.0  | 35.0   | 26.9   | 20.4   | -      | -      | 1818.63          |
| 2026-09      | 295         | 100.0  | 34.9   | 25.8   | -      | -      | -      | 1472.86          |
| 2026-10      | 340         | 100.0  | 36.8   | -      | -      | -      | -      | 1356.15          |
| 2026-11      | 200         | 100.0  | -      | -      | -      | -      | -      | 905.36           |

### 🛒 Market Basket Analysis & Product Co-Purchases

```sql
WITH order_pairs AS (
    SELECT 
        oi1.order_id,
        oi1.product_id AS product_a_id,
        oi1.product_name AS product_a_name,
        p1.category AS category_a,
        oi2.product_id AS product_b_id,
        oi2.product_name AS product_b_name,
        p2.category AS category_b
    FROM order_items oi1
    JOIN products p1 ON oi1.product_id = p1.product_id
    JOIN order_items oi2 
        ON oi1.order_id = oi2.order_id 
        AND oi1.product_id < oi2.product_id
    JOIN products p2 ON oi2.product_id = p2.product_id
),
total_orders_count AS (
    SELECT COUNT(DISTINCT order_id) AS total_orders FROM orders WHERE status = 'Delivered'
),
pair_frequencies AS (
    SELECT 
        product_a_name,
        category_a,
        product_b_name,
        category_b,
        COUNT(DISTINCT order_id) AS times_bought_together
    FROM order_pairs
    GROUP BY product_a_name, category_a, product_b_name, category_b
)
SELECT 
    pf.product_a_name,
    pf.category_a,
    pf.product_b_name,
    pf.category_b,
    pf.times_bought_together,
    ROUND((pf.times_bought_together * 100.0) / toc.total_orders, 2) AS pair_support_pct,
    CASE 
        WHEN pf.category_a = pf.category_b THEN 'Within-Category Affinity'
        ELSE 'Cross-Category Bundle'
    END AS affinity_type
FROM pair_frequencies pf
CROSS JOIN total_orders_count toc
WHERE pf.times_bought_together >= 5
ORDER BY pf.times_bought_together DESC
LIMIT 50
```

| product_a_name                                     | category_a          | product_b_name                                      | category_b          | times_bought_together | pair_support_pct | affinity_type            |
| -------------------------------------------------- | ------------------- | --------------------------------------------------- | ------------------- | --------------------- | ---------------- | ------------------------ |
| Aashirvaad Iodised Salt (1 kg)                     | Grocery             | Organic Blueberry Cinnamon Flax Cereal (300 g)      | Dairy & Breakfast   | 232                   | 4.06             | Cross-Category Bundle    |
| Royal Gala Fresh Apples (1 kg)                     | Fruits & Vegetables | Fresh Robusta Bananas (1 kg)                        | Fruits & Vegetables | 230                   | 4.03             | Within-Category Affinity |
| Johnson & Johnson Band-Aid Washproof (Pack of 20)  | Personal Care       | Rey Naturals Pure Cold-Pressed Castor Oil (200 ml)  | Personal Care       | 216                   | 3.78             | Within-Category Affinity |
| Colgate Strong Teeth Anticavity Toothpaste (150 g) | Personal Care       | Colgate Total 12-Hour Protection Toothpaste (120 g) | Personal Care       | 214                   | 3.75             | Within-Category Affinity |
| Organic Blueberry Cinnamon Flax Cereal (300 g)     | Dairy & Breakfast   | Cadbury Bournvita Health Drink (500 g)              | Dairy & Breakfast   | 210                   | 3.68             | Within-Category Affinity |
| Aashirvaad Iodised Salt (1 kg)                     | Grocery             | Aashirvaad Shudh Chakki Atta (5 kg)                 | Grocery             | 208                   | 3.64             | Within-Category Affinity |
| India Gate Basmati Rice (1 kg)                     | Grocery             | Tata Sampann Fine Besan (500 g)                     | Grocery             | 208                   | 3.64             | Within-Category Affinity |
| Johnson & Johnson Band-Aid Washproof (Pack of 20)  | Personal Care       | Cadbury Bournvita Health Drink (500 g)              | Dairy & Breakfast   | 207                   | 3.62             | Cross-Category Bundle    |
| Fresh Seedless Black Grapes (500 g)                | Fruits & Vegetables | Fresh Purple Round Brinjal (500 g)                  | Fruits & Vegetables | 204                   | 3.57             | Within-Category Affinity |
| Godrej aer Pocket Bathroom Fragrance (10 g)        | Household           | Odonil Room Air Freshener Spray (240 ml)            | Household           | 199                   | 3.48             | Within-Category Affinity |
| Britannia White Sandwich Bread (400 g)             | Dairy & Breakfast   | Britannia 100% Whole Wheat Brown Bread (400 g)      | Dairy & Breakfast   | 198                   | 3.47             | Within-Category Affinity |
| Air Mist Instant Room Deodorizer (250 ml)          | Household           | Air Wick Automatic Spray Refill (250 ml)            | Household           | 194                   | 3.40             | Within-Category Affinity |
| Aashirvaad Iodised Salt (1 kg)                     | Grocery             | Fresh Robusta Bananas (1 kg)                        | Fruits & Vegetables | 19                    | 0.33             | Cross-Category Bundle    |
| Aashirvaad Iodised Salt (1 kg)                     | Grocery             | Royal Gala Fresh Apples (1 kg)                      | Fruits & Vegetables | 17                    | 0.30             | Cross-Category Bundle    |
| Fresh Robusta Bananas (1 kg)                       | Fruits & Vegetables | Organic Blueberry Cinnamon Flax Cereal (300 g)      | Dairy & Breakfast   | 14                    | 0.25             | Cross-Category Bundle    |
| Fresh Robusta Bananas (1 kg)                       | Fruits & Vegetables | Rey Naturals Pure Cold-Pressed Castor Oil (200 ml)  | Personal Care       | 13                    | 0.23             | Cross-Category Bundle    |
| Odonil Room Air Freshener Spray (240 ml)           | Household           | Air Wick Automatic Spray Refill (250 ml)            | Household           | 13                    | 0.23             | Within-Category Affinity |
| Ariel Matic Front Load Detergent Powder (1 kg)     | Household           | Organic Blueberry Cinnamon Flax Cereal (300 g)      | Dairy & Breakfast   | 13                    | 0.23             | Cross-Category Bundle    |
| Aashirvaad Iodised Salt (1 kg)                     | Grocery             | Ariel Matic Front Load Detergent Powder (1 kg)      | Household           | 12                    | 0.21             | Cross-Category Bundle    |
| Cadbury Bournvita Health Drink (500 g)             | Dairy & Breakfast   | Whole Cardamom Pods (50 g)                          | Grocery             | 11                    | 0.19             | Cross-Category Bundle    |

### ⚡ Quick-Commerce 10-Minute SLA & Hourly Rush Analysis

```sql
WITH hourly_orders AS (
    SELECT 
        EXTRACT(HOUR FROM order_date)::integer AS hour_of_day,
        order_id,
        total_amount,
        COALESCE(delivery_duration_minutes, 7.2) AS delivery_duration_minutes
    FROM orders
    WHERE status = 'Delivered'
)
SELECT 
    hour_of_day,
    CASE 
        WHEN hour_of_day BETWEEN 7 AND 10 THEN 'Morning Rush (Breakfast)'
        WHEN hour_of_day BETWEEN 12 AND 15 THEN 'Afternoon Lull'
        WHEN hour_of_day BETWEEN 17 AND 21 THEN 'Evening Rush (Dinner/Snacks)'
        ELSE 'Late Night / Early Morning'
    END AS operational_window,
    COUNT(order_id) AS total_orders,
    ROUND(SUM(total_amount), 2) AS total_revenue,
    ROUND(AVG(delivery_duration_minutes), 2) AS avg_delivery_minutes,
    SUM(CASE WHEN delivery_duration_minutes > 10.0 THEN 1 ELSE 0 END) AS sla_breaches,
    ROUND(
        (SUM(CASE WHEN delivery_duration_minutes > 10.0 THEN 1.0 ELSE 0.0 END) / COUNT(order_id)) * 100.0, 
        2
    ) AS sla_breach_rate_pct
FROM hourly_orders
GROUP BY hour_of_day
ORDER BY hour_of_day ASC
```

| hour_of_day | operational_window           | total_orders | total_revenue | avg_delivery_minutes | sla_breaches | sla_breach_rate_pct |
| ----------- | ---------------------------- | ------------ | ------------- | -------------------- | ------------ | ------------------- |
| 7           | Morning Rush (Breakfast)     | 299          | 129235.00     | 7.42                 | 2            | 0.67                |
| 8           | Morning Rush (Breakfast)     | 464          | 201714.00     | 7.39                 | 3            | 0.65                |
| 9           | Morning Rush (Breakfast)     | 510          | 216201.00     | 7.35                 | 5            | 0.98                |
| 10          | Morning Rush (Breakfast)     | 436          | 192912.00     | 7.51                 | 6            | 1.38                |
| 11          | Late Night / Early Morning   | 231          | 102884.00     | 7.32                 | 0            | 0.00                |
| 12          | Afternoon Lull               | 237          | 101345.00     | 7.35                 | 3            | 1.27                |
| 13          | Afternoon Lull               | 257          | 110199.00     | 7.37                 | 2            | 0.78                |
| 14          | Afternoon Lull               | 224          | 94104.00      | 7.31                 | 3            | 1.34                |
| 15          | Afternoon Lull               | 229          | 92112.00      | 7.39                 | 3            | 1.31                |
| 16          | Late Night / Early Morning   | 295          | 124842.00     | 7.35                 | 2            | 0.68                |
| 17          | Evening Rush (Dinner/Snacks) | 389          | 169066.00     | 7.34                 | 7            | 1.80                |
| 18          | Evening Rush (Dinner/Snacks) | 484          | 198462.00     | 7.77                 | 19           | 3.93                |
| 19          | Evening Rush (Dinner/Snacks) | 564          | 232358.00     | 7.80                 | 14           | 2.48                |
| 20          | Evening Rush (Dinner/Snacks) | 545          | 227650.00     | 7.74                 | 13           | 2.39                |
| 21          | Evening Rush (Dinner/Snacks) | 384          | 164447.00     | 7.89                 | 15           | 3.91                |
| 22          | Late Night / Early Morning   | 166          | 68940.00      | 7.40                 | 1            | 0.60                |

### ⚡ Quick-Commerce 10-Minute SLA & Hourly Rush Analysis

```sql
SELECT 
    COALESCE(city, 'Bangalore') AS city,
    COUNT(order_id) AS total_deliveries,
    ROUND(AVG(total_amount), 2) AS aov,
    ROUND(AVG(COALESCE(delivery_duration_minutes, 7.2)), 2) AS avg_delivery_time_mins,
    ROUND(MIN(COALESCE(delivery_duration_minutes, 7.2)), 2) AS fastest_delivery_mins,
    ROUND(MAX(COALESCE(delivery_duration_minutes, 7.2)), 2) AS slowest_delivery_mins,
    ROUND(
        (SUM(CASE WHEN COALESCE(delivery_duration_minutes, 7.2) <= 10.0 THEN 1.0 ELSE 0.0 END) / COUNT(order_id)) * 100.0, 
        1
    ) AS on_time_sla_adherence_pct
FROM orders
WHERE status = 'Delivered'
GROUP BY COALESCE(city, 'Bangalore')
ORDER BY total_deliveries DESC
```

| city      | total_deliveries | aov    | avg_delivery_time_mins | fastest_delivery_mins | slowest_delivery_mins | on_time_sla_adherence_pct |
| --------- | ---------------- | ------ | ---------------------- | --------------------- | --------------------- | ------------------------- |
| Bangalore | 2022             | 422.23 | 7.29                   | 3.50                  | 11.70                 | 99.0                      |
| Delhi NCR | 1417             | 431.26 | 7.57                   | 3.50                  | 11.10                 | 98.3                      |
| Mumbai    | 1020             | 428.27 | 7.84                   | 4.30                  | 11.40                 | 97.7                      |
| Hyderabad | 768              | 431.86 | 7.67                   | 3.60                  | 11.70                 | 97.4                      |
| Pune      | 487              | 396.54 | 7.46                   | 4.00                  | 10.80                 | 97.7                      |

### 📦 ABC Inventory Classification (Pareto 80/20 Rule)

```sql
WITH product_sales AS (
    SELECT 
        oi.product_id,
        oi.product_name,
        p.category,
        SUM(oi.quantity) AS units_sold,
        SUM(oi.subtotal) AS total_revenue,
        ROUND(AVG(oi.price), 2) AS selling_price
    FROM order_items oi
    JOIN orders o ON oi.order_id = o.order_id
    JOIN products p ON oi.product_id = p.product_id
    WHERE o.status = 'Delivered'
    GROUP BY oi.product_id, oi.product_name, p.category
),
ranked_products AS (
    SELECT 
        product_id,
        product_name,
        category,
        units_sold,
        total_revenue,
        selling_price,
        SUM(total_revenue) OVER () AS overall_catalog_revenue,
        SUM(total_revenue) OVER (ORDER BY total_revenue DESC ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS cumulative_revenue,
        ROW_NUMBER() OVER (ORDER BY total_revenue DESC) AS sales_rank,
        COUNT(*) OVER () AS total_skus
    FROM product_sales
),
abc_classification AS (
    SELECT 
        product_id,
        product_name,
        category,
        sales_rank,
        units_sold,
        total_revenue,
        ROUND((total_revenue * 100.0) / overall_catalog_revenue, 2) AS revenue_share_pct,
        ROUND((cumulative_revenue * 100.0) / overall_catalog_revenue, 2) AS cumulative_revenue_pct,
        ROUND((sales_rank * 100.0) / total_skus, 2) AS cumulative_sku_pct,
        CASE 
            WHEN (cumulative_revenue * 100.0) / overall_catalog_revenue <= 80.0 THEN 'Class A (Critical Core: 80% Revenue)'
            WHEN (cumulative_revenue * 100.0) / overall_catalog_revenue <= 95.0 THEN 'Class B (Moderate Movers: 15% Revenue)'
            ELSE 'Class C (Slow Moving Tail: 5% Revenue)'
        END AS abc_class
    FROM ranked_products
)
SELECT 
    sales_rank,
    product_name,
    category,
    units_sold,
    total_revenue,
    revenue_share_pct,
    cumulative_revenue_pct,
    abc_class
FROM abc_classification
ORDER BY sales_rank ASC
```

| sales_rank | product_name                                        | category            | units_sold | total_revenue | revenue_share_pct | cumulative_revenue_pct | abc_class                            |
| ---------- | --------------------------------------------------- | ------------------- | ---------- | ------------- | ----------------- | ---------------------- | ------------------------------------ |
| 1          | Cadbury Bournvita Health Drink (500 g)              | Dairy & Breakfast   | 651        | 152985.00     | 6.64              | 6.64                   | Class A (Critical Core: 80% Revenue) |
| 2          | Organic Blueberry Cinnamon Flax Cereal (300 g)      | Dairy & Breakfast   | 690        | 151800.00     | 6.59              | 13.23                  | Class A (Critical Core: 80% Revenue) |
| 3          | Air Wick Automatic Spray Refill (250 ml)            | Household           | 394        | 98500.00      | 4.27              | 17.50                  | Class A (Critical Core: 80% Revenue) |
| 4          | Aashirvaad Shudh Chakki Atta (5 kg)                 | Grocery             | 392        | 96040.00      | 4.17              | 21.67                  | Class A (Critical Core: 80% Revenue) |
| 5          | Rey Naturals Pure Cold-Pressed Castor Oil (200 ml)  | Personal Care       | 441        | 78939.00      | 3.43              | 25.10                  | Class A (Critical Core: 80% Revenue) |
| 6          | Royal Gala Fresh Apples (1 kg)                      | Fruits & Vegetables | 425        | 68000.00      | 2.95              | 28.05                  | Class A (Critical Core: 80% Revenue) |
| 7          | Odonil Room Air Freshener Spray (240 ml)            | Household           | 377        | 52780.00      | 2.29              | 30.34                  | Class A (Critical Core: 80% Revenue) |
| 8          | India Gate Basmati Rice (1 kg)                      | Grocery             | 382        | 51570.00      | 2.24              | 32.58                  | Class A (Critical Core: 80% Revenue) |
| 9          | Air Mist Instant Room Deodorizer (250 ml)           | Household           | 375        | 50625.00      | 2.20              | 34.77                  | Class A (Critical Core: 80% Revenue) |
| 10         | Fortune Chakki Fresh Atta (5 kg)                    | Grocery             | 185        | 43475.00      | 1.89              | 36.66                  | Class A (Critical Core: 80% Revenue) |
| 11         | Ceramic Serving & Mixing Bowls (Set of 4)           | Home & Kitchen      | 129        | 38571.00      | 1.67              | 38.34                  | Class A (Critical Core: 80% Revenue) |
| 12         | Ariel Matic Front Load Detergent Powder (1 kg)      | Household           | 159        | 37365.00      | 1.62              | 39.96                  | Class A (Critical Core: 80% Revenue) |
| 13         | Colgate Total 12-Hour Protection Toothpaste (120 g) | Personal Care       | 311        | 34210.00      | 1.48              | 41.44                  | Class A (Critical Core: 80% Revenue) |
| 14         | Attack Concentrated Liquid Laundry Detergent (1 L)  | Household           | 157        | 32970.00      | 1.43              | 42.87                  | Class A (Critical Core: 80% Revenue) |
| 15         | Pigeon Handy Quick Vegetable Chopper (450 ml)       | Home & Kitchen      | 150        | 29850.00      | 1.30              | 44.17                  | Class A (Critical Core: 80% Revenue) |
| 16         | Fresh Seedless Black Grapes (500 g)                 | Fruits & Vegetables | 389        | 29175.00      | 1.27              | 45.43                  | Class A (Critical Core: 80% Revenue) |
| 17         | Johnson & Johnson Band-Aid Washproof (Pack of 20)   | Personal Care       | 627        | 28215.00      | 1.22              | 46.66                  | Class A (Critical Core: 80% Revenue) |
| 18         | Colgate Strong Teeth Anticavity Toothpaste (150 g)  | Personal Care       | 323        | 27455.00      | 1.19              | 47.85                  | Class A (Critical Core: 80% Revenue) |
| 19         | Baby Dove Rich Moisture Bath & Skin Care Kit        | Baby Care           | 56         | 26600.00      | 1.15              | 49.01                  | Class A (Critical Core: 80% Revenue) |
| 20         | Kellogg's Choco Krispies Cereal (350 g)             | Dairy & Breakfast   | 149        | 26075.00      | 1.13              | 50.14                  | Class A (Critical Core: 80% Revenue) |
| 21         | Godrej aer Pocket Bathroom Fragrance (10 g)         | Household           | 392        | 25480.00      | 1.11              | 51.24                  | Class A (Critical Core: 80% Revenue) |
| 22         | Waterproof Cotton Kitchen Cooking Apron             | Home & Kitchen      | 167        | 24883.00      | 1.08              | 52.32                  | Class A (Critical Core: 80% Revenue) |
| 23         | Whole Cardamom Pods (50 g)                          | Grocery             | 171        | 23940.00      | 1.04              | 53.36                  | Class A (Critical Core: 80% Revenue) |
| 24         | Green Cardamom / Choti Elaichi (50 g)               | Grocery             | 157        | 22765.00      | 0.99              | 54.35                  | Class A (Critical Core: 80% Revenue) |
| 25         | Amul Cheese Slices (Pack of 10, 200 g)              | Dairy & Breakfast   | 161        | 22540.00      | 0.98              | 55.33                  | Class A (Critical Core: 80% Revenue) |

