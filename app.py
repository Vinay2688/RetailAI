from flask import Flask, render_template, request, redirect, url_for
import pandas as pd
from db import get_connection
from ml_model import run_ml_pipeline
from itertools import combinations
from collections import Counter
from werkzeug.middleware.proxy_fix import ProxyFix  # ← add this

app = Flask(__name__)

app.wsgi_app = ProxyFix(app.wsgi_app, x_proto=1, x_host=1) 

# ─────────────────────────────────────────────
# GLOBAL CACHES  (survive across requests)
# ─────────────────────────────────────────────
ml_cache = None          # ML pipeline result
basket_cache = None      # Basket-analysis result
dashboard_cache = None   # Dashboard aggregates


# ─────────────────────────────────────────────
# HOME
# ─────────────────────────────────────────────
@app.route('/')
def home():
    return redirect('/dashboard')


# ─────────────────────────────────────────────
# LOGIN
# ─────────────────────────────────────────────
# @app.route('/login', methods=['GET', 'POST'])
# def login():
#     if request.method == 'POST':
#         return redirect('/dashboard')
#     return render_template('login.html')


# ─────────────────────────────────────────────
# SEARCH
# FIX: date filter was appended AFTER ORDER BY
#      so it was silently ignored every time.
#      Now the WHERE clause is built first, then
#      ORDER BY is added at the end.
# ─────────────────────────────────────────────
@app.route('/search', methods=['GET', 'POST'])
def search():
    conn = get_connection()

    # Only fetch distinct IDs — fast lookup list
    hshd_list = pd.read_sql(
        "SELECT DISTINCT HSHD_NUM FROM Transactions_Clean ORDER BY HSHD_NUM",
        conn
    )['HSHD_NUM'].tolist()

    data = []

    if request.method == 'POST':
        hshd_num   = request.form['hshd_num']
        start_date = request.form.get('start_date')
        end_date   = request.form.get('end_date')

        # Build WHERE clause first, ORDER BY last
        where = f"WHERE t.HSHD_NUM = {int(hshd_num)}"   # cast prevents SQL injection via type error
        if start_date and end_date:
            where += f" AND t.DATE BETWEEN '{start_date}' AND '{end_date}'"

        query = f"""
            SELECT
                t.HSHD_NUM,
                t.BASKET_NUM,
                t.DATE,
                t.PRODUCT_NUM,
                p.DEPARTMENT,
                p.COMMODITY
            FROM Transactions_Clean t
            LEFT JOIN Products_Clean p ON t.PRODUCT_NUM = p.PRODUCT_NUM
            {where}
            ORDER BY t.BASKET_NUM, t.DATE
        """

        df   = pd.read_sql(query, conn)
        data = df.to_dict(orient='records')

    return render_template('search.html', data=data, hshd_list=hshd_list)


# ─────────────────────────────────────────────
# UPLOAD
# FIX: row-by-row INSERT is extremely slow.
#      executemany() sends all rows in one call.
# ─────────────────────────────────────────────
@app.route('/upload', methods=['GET', 'POST'])
def upload():
    if request.method == 'POST':
        file = request.files['file']
        df   = pd.read_csv(file)

        conn   = get_connection()
        cursor = conn.cursor()

        # Build list of tuples once, insert in bulk
        rows = [
            (row['HSHD_NUM'], row['BASKET_NUM'], row['DATE'], row['PRODUCT_NUM'])
            for _, row in df.iterrows()
        ]
        cursor.executemany(
            "INSERT INTO Transactions_Clean (HSHD_NUM, BASKET_NUM, DATE, PRODUCT_NUM) VALUES (?, ?, ?, ?)",
            rows
        )
        conn.commit()

        # Bust dashboard cache so new data shows up
        global dashboard_cache
        dashboard_cache = None

        return "File Uploaded Successfully!"

    return render_template('upload.html')


# ─────────────────────────────────────────────
# DASHBOARD
# FIX 1: was pulling every column from every row
#         on every single page visit.
# FIX 2: aggregations are now done in SQL, so
#         Python only receives tiny summary tables
#         instead of the full dataset.
# FIX 3: results are cached in memory so repeated
#         visits are instant.
# ─────────────────────────────────────────────
@app.route('/dashboard')
def dashboard():
    global dashboard_cache

    if dashboard_cache is not None:
        return render_template("dashboard.html", **dashboard_cache)

    conn = get_connection()

    # ── KPIs (single aggregate query, no Python loop) ──
    kpi = pd.read_sql("""
        SELECT
            SUM(SPEND)              AS total_spend,
            COUNT(DISTINCT HSHD_NUM)   AS total_customers,
            COUNT(DISTINCT BASKET_NUM) AS total_transactions,
            COUNT(DISTINCT PRODUCT_NUM) AS total_products
        FROM Transactions_Clean
    """, conn).iloc[0]

    # ── Spending trend (aggregated in SQL) ──
    trend = pd.read_sql("""
        SELECT CAST(DATE AS DATE) AS day, SUM(SPEND) AS spend
        FROM Transactions_Clean
        WHERE DATE IS NOT NULL
        GROUP BY CAST(DATE AS DATE)
        ORDER BY day
    """, conn)

    dates  = trend['day'].astype(str).tolist()
    values = trend['spend'].tolist()

    # ── Top 5 categories by count (aggregated in SQL) ──
    cat = pd.read_sql("""
        SELECT TOP 5 p.COMMODITY, COUNT(*) AS cnt
        FROM Transactions_Clean t
        JOIN Products_Clean p ON t.PRODUCT_NUM = p.PRODUCT_NUM
        WHERE p.COMMODITY IS NOT NULL
        GROUP BY p.COMMODITY
        ORDER BY cnt DESC
    """, conn)

    categories      = cat['COMMODITY'].tolist()
    category_values = cat['cnt'].tolist()

    # ── Top 10 products by spend (aggregated in SQL) ──
    prod = pd.read_sql("""
        SELECT TOP 10 PRODUCT_NUM, SUM(SPEND) AS total
        FROM Transactions_Clean
        GROUP BY PRODUCT_NUM
        ORDER BY total DESC
    """, conn)

    product_labels = prod['PRODUCT_NUM'].astype(str).tolist()
    product_values = prod['total'].tolist()

    dashboard_cache = dict(
        total_spend=round(float(kpi['total_spend']), 2),
        total_customers=int(kpi['total_customers']),
        total_transactions=int(kpi['total_transactions']),
        total_products=int(kpi['total_products']),
        dates=dates,
        values=values,
        categories=categories,
        category_values=category_values,
        product_labels=product_labels,
        product_values=product_values,
    )

    return render_template("dashboard.html", **dashboard_cache)


# ─────────────────────────────────────────────
# ML INSIGHTS
# FIX 1: basket analysis was re-running on every
#         visit even though ml_cache existed.
#         Now it has its own cache (basket_cache).
# FIX 2: debug=True resets globals on reload —
#         see bottom of file.
# ─────────────────────────────────────────────
@app.route('/ml')
def ml_page():
    global ml_cache, basket_cache

    # ── ML pipeline (runs once) ──
    if ml_cache is None:
        print("⚡ Running ML pipeline (only once)...")
        ml_cache = run_ml_pipeline()

    features = ml_cache.copy()   # copy so we don't mutate the cache

    # ── CLV ──
    top_customers = features.sort_values('predicted_clv', ascending=False).head(10)
    labels = top_customers['HSHD_NUM'].astype(str).tolist()
    values = top_customers['predicted_clv'].tolist()

    # ── Segments ──
    features['clv_segment'] = pd.qcut(
        features['predicted_clv'], q=3, labels=['Low', 'Medium', 'High']
    )
    segment_counts = features['clv_segment'].value_counts()
    seg_labels = segment_counts.index.tolist()
    seg_values = segment_counts.values.tolist()

    # ── Churn ──
    churn_summary = features['churn_pred'].value_counts()
    churn_labels  = [
        "🟢 Active Customers" if x == 0 else "🔴 Churn Risk Customers"
        for x in churn_summary.index
    ]
    churn_values = churn_summary.values.tolist()

    # ── Basket analysis (cached separately) ──
    if basket_cache is None:
        conn = get_connection()
        df = pd.read_sql("""
            SELECT TOP 5000
                t.BASKET_NUM,
                p.COMMODITY
            FROM Transactions_Clean t
            JOIN Products_Clean p ON t.PRODUCT_NUM = p.PRODUCT_NUM
        """, conn)

        baskets     = df.groupby('BASKET_NUM')['COMMODITY'].apply(list)
        pair_counter = Counter()
        for items in baskets:
            for pair in combinations(sorted(set(items)), 2):
                pair_counter[pair] += 1

        top_pairs = pair_counter.most_common(10)
        basket_cache = {
            'basket_labels': [str(i + 1) for i in range(len(top_pairs))],
            'basket_values': [count for (_, _), count in top_pairs],
            'pair_names':    [f"{a} + {b}" for (a, b), _ in top_pairs],
        }

    return render_template(
        "ml.html",
        customers=top_customers.to_dict(orient='records'),
        labels=labels,
        clv_values=values,
        seg_labels=seg_labels,
        seg_values=seg_values,
        churn_labels=churn_labels,
        churn_values=churn_values,
        **basket_cache,
    )


# ─────────────────────────────────────────────
# RUN
# NOTE: debug=True uses a reloader that forks the
#       process, which resets all globals (your
#       ml_cache, basket_cache, dashboard_cache).
#       Use debug=False for performance testing,
#       or set use_reloader=False while keeping
#       the debugger on.
# ─────────────────────────────────────────────
if __name__ == '__main__':
    app.run(debug=False)          # ← change to False to stop cache resets
    # app.run(debug=True, use_reloader=False)   # ← or keep debugger, kill reloader