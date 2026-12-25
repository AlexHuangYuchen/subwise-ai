
# Flask 後端主程式

import os
import re
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime
from zoneinfo import ZoneInfo
from flask import (
    Flask, render_template, request,
    redirect, url_for, session, flash
)
from flask_wtf.csrf import CSRFProtect
from werkzeug.security import (
    generate_password_hash,
    check_password_hash
)
from csv_import import MAX_BYTES, insert_rows, parse_csv
from billing_dates import (
    advance_payment_dates,
    ensure_billing_schema
)

app = Flask(__name__)

# 儲存資料庫與本機開發用密鑰
os.makedirs(app.instance_path, exist_ok=True)

secret_path = os.path.join(app.instance_path, "secret_key.txt")

if not os.path.exists(secret_path):
    with open(secret_path, "x", encoding="utf-8") as f:
        f.write(secrets.token_hex(32))

with open(secret_path, "r", encoding="utf-8") as f:
    app.secret_key = f.read().strip()

app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

CSRFProtect(app)

DB_PATH = os.path.join(app.instance_path, "subscriptions.db")
# 連接 SQLite
@contextmanager
def get_db():
    """成功則 commit、例外則 rollback，最後一定關閉連線。"""
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def init_db():
    with get_db() as conn:

        # ① 會員資料表
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL,
                email TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL
            )
        """)

        # ② 訂閱資料表
        conn.execute("""
            CREATE TABLE IF NOT EXISTS subscriptions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                service_name TEXT NOT NULL,
                plan_name TEXT NOT NULL,
                price INTEGER NOT NULL CHECK(price >= 0),
                billing_cycle TEXT NOT NULL,
                next_payment TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'active',
                FOREIGN KEY (user_id) REFERENCES users(id)
            )
        """)

        # ③ 確認訂閱資料表具有自動更新日期需要的欄位
        ensure_billing_schema(conn)

        # ④ Email 通知設定
        conn.execute("""
            CREATE TABLE IF NOT EXISTS reminder_preferences (
                user_id INTEGER PRIMARY KEY,
                enabled INTEGER NOT NULL DEFAULT 0
                    CHECK(enabled IN (0, 1)),
                FOREIGN KEY (user_id) REFERENCES users(id)
            )
        """)

        # ⑤ Email 寄送紀錄
        conn.execute("""
            CREATE TABLE IF NOT EXISTS reminder_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                subscription_id INTEGER NOT NULL,
                payment_date TEXT NOT NULL,
                days_before INTEGER NOT NULL,
                sent_at TEXT NOT NULL,
                UNIQUE(
                    subscription_id,
                    payment_date,
                    days_before
                )
            )
        """)




# 首頁：必須先登入


@app.route("/")
def home():

    if "user_id" not in session:
        return redirect(url_for("login"))
    # 首頁開啟時，自動更新過期的扣款日期
    advance_payment_dates()
    with get_db() as conn:

        # ① 啟用中的訂閱
        subscriptions = conn.execute("""
            SELECT *
            FROM subscriptions
            WHERE user_id = ?
              AND status = 'active'
            ORDER BY next_payment
        """, (
            session["user_id"],
        )).fetchall()

        # ② 已取消的訂閱
        cancelled_subscriptions = conn.execute("""
            SELECT *
            FROM subscriptions
            WHERE user_id = ?
              AND status = 'cancelled'
            ORDER BY id DESC
        """, (
            session["user_id"],
        )).fetchall()

    # ③ 計算啟用中的訂閱費用
    monthly_total = 0

    for item in subscriptions:

        if item["billing_cycle"] == "monthly":
            monthly_total += item["price"]
        else:
            monthly_total += item["price"] / 12

    yearly_total = monthly_total * 12
    
    # 計算每筆訂閱距離扣款日的天數
    # Containers run in UTC, so ask for Taipei's date explicitly.
    today = datetime.now(ZoneInfo('Asia/Taipei')).date()
    payment_days = {}

    for item in subscriptions:
        payment_date = date.fromisoformat(
            item["next_payment"]
        )

        days_left = (payment_date - today).days
        payment_days[item["id"]] = days_left
    
    with get_db() as conn:
        preference = conn.execute("""
            SELECT enabled
            FROM reminder_preferences
            WHERE user_id = ?
        """, (session["user_id"],)).fetchone()

    reminders_enabled = bool(
        preference and preference["enabled"]
    )


    # ④ 傳送到 HTML
    return render_template(
        "index.html",
        username=session["username"],
        subscriptions=subscriptions,
        cancelled_subscriptions=cancelled_subscriptions,
        monthly_total=round(monthly_total, 2),
        yearly_total=round(yearly_total, 2),
        payment_days=payment_days,
        reminders_enabled=reminders_enabled
    )



# 會員註冊
@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        if not username or not email or not password:
            flash("請填寫所有欄位", "error")
            return redirect(url_for("register"))

        if len(username) > 50:
            flash("使用者名稱不可超過 50 字", "error")
            return redirect(url_for("register"))

        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
            flash("Email 格式不正確", "error")
            return redirect(url_for("register"))

        if len(password) < 8:
            flash("密碼至少需要 8 個字元", "error")
            return redirect(url_for("register"))

        password_hash = generate_password_hash(password)

        try:
            with get_db() as conn:
                conn.execute(
                    """
                    INSERT INTO users
                    (username, email, password_hash)
                    VALUES (?, ?, ?)
                    """,
                    (username, email, password_hash)
                )
        except sqlite3.IntegrityError:
            flash("這個 Email 已經註冊過了", "error")
            return redirect(url_for("register"))

        flash("註冊成功！請登入", "success")
        return redirect(url_for("login"))

    return render_template("register.html")


# 會員登入
@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        with get_db() as conn:
            user = conn.execute(
                "SELECT * FROM users WHERE email = ?",
                (email,)
            ).fetchone()

        if user and check_password_hash(
            user["password_hash"], password
        ):
            session.clear()
            session["user_id"] = user["id"]
            session["username"] = user["username"]
            return redirect(url_for("home"))

        flash("Email 或密碼錯誤", "error")

    return render_template("login.html")


# 登出
@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    flash("已成功登出", "success")
    return redirect(url_for("login"))


@app.route("/add", methods=["GET", "POST"])
def add_subscription():

    # ① 檢查會員是否登入
    if "user_id" not in session:
        return redirect(url_for("login"))

    # ② 使用者提交新增訂閱表單
    if request.method == "POST":

        service = request.form.get("service_name", "").strip()
        plan = request.form.get("plan_name", "").strip()
        price_text = request.form.get("price", "")
        cycle = request.form.get("billing_cycle", "")
        payment = request.form.get("next_payment", "")

        # ③ 檢查輸入資料
        if not service or not plan:
            flash("請填寫平台名稱與方案", "error")
            return redirect(url_for("add_subscription"))

        if len(service) > 100 or len(plan) > 100:
            flash("平台或方案名稱過長", "error")
            return redirect(url_for("add_subscription"))

        try:
            price = int(price_text)

            if price < 0 or price > 10000000:
                raise ValueError()

            if cycle not in ("monthly", "yearly"):
                raise ValueError()

            payment_date = date.fromisoformat(payment)

        except (ValueError, TypeError):
            flash("金額、付款週期或日期有誤", "error")
            return redirect(url_for("add_subscription"))

        # ④ 將訂閱資料存入 SQLite
        
        with get_db() as conn:
            conn.execute("""
                INSERT INTO subscriptions (
                    user_id,
                    service_name,
                    plan_name,
                    price,
                    billing_cycle,
                    next_payment,
                    billing_anchor_day,
                    billing_anchor_month
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                session["user_id"],
                service,
                plan,
                price,
                cycle,
                payment,
                payment_date.day,
                payment_date.month
            ))


        # ⑤ 新增成功後回到首頁
        flash("訂閱新增成功！", "success")
        return redirect(url_for("home"))

    # ⑥ GET：顯示新增訂閱表單
    return render_template("add.html")


@app.route("/cancel/<int:subscription_id>", methods=["POST"])
def cancel_subscription(subscription_id):

    # ① 確認使用者已登入
    if "user_id" not in session:
        return redirect(url_for("login"))

    # ② 只允許取消自己的訂閱
    with get_db() as conn:
        result = conn.execute("""
            UPDATE subscriptions
            SET status = 'cancelled'
            WHERE id = ?
              AND user_id = ?
              AND status = 'active'
        """, (
            subscription_id,
            session["user_id"]
        ))

        updated = result.rowcount

    # ③ 顯示操作結果
    if updated > 0:
        flash("訂閱已標記為取消", "success")
    else:
        flash("找不到這筆有效訂閱", "error")

    return redirect(url_for("home"))

# 修改訂閱
@app.route("/edit/<int:subscription_id>", methods=["GET", "POST"])
def edit_subscription(subscription_id):

    # ① 確認已登入
    if "user_id" not in session:
        return redirect(url_for("login"))

    # ② 查詢目前會員的指定訂閱
    with get_db() as conn:
        subscription = conn.execute("""
            SELECT *
            FROM subscriptions
            WHERE id = ?
              AND user_id = ?
              AND status = 'active'
        """, (
            subscription_id,
            session["user_id"]
        )).fetchone()

    # 找不到或不屬於自己的訂閱
    if subscription is None:
        flash("找不到這筆有效訂閱", "error")
        return redirect(url_for("home"))

    # ③ POST：使用者送出修改資料
    if request.method == "POST":

        service = request.form.get(
            "service_name", ""
        ).strip()

        plan = request.form.get(
            "plan_name", ""
        ).strip()

        price_text = request.form.get("price", "")
        cycle = request.form.get("billing_cycle", "")
        payment = request.form.get("next_payment", "")

        # 檢查輸入資料
        if not service or not plan:
            flash("平台與方案不可為空", "error")
            return redirect(request.url)

        if len(service) > 100 or len(plan) > 100:
            flash("平台或方案名稱過長", "error")
            return redirect(request.url)

        try:
            price = int(price_text)

            if price < 0 or price > 10000000:
                raise ValueError()

            if cycle not in ("monthly", "yearly"):
                raise ValueError()

            payment_date = date.fromisoformat(payment)

        except (ValueError, TypeError):
            flash("金額、週期或日期不正確", "error")
            return redirect(request.url)

        # ④ 更新 SQLite
        
        with get_db() as conn:
            conn.execute("""
                UPDATE subscriptions
                SET service_name = ?,
                    plan_name = ?,
                    price = ?,
                    billing_cycle = ?,
                    next_payment = ?,
                    billing_anchor_day = ?,
                    billing_anchor_month = ?
                WHERE id = ?
                  AND user_id = ?
                  AND status = 'active'
            """, (
                service,
                plan,
                price,
                cycle,
                payment,
                payment_date.day,
                payment_date.month,
                subscription_id,
                session["user_id"]
            ))


        flash("訂閱修改成功！", "success")
        return redirect(url_for("home"))

    # ⑤ GET：顯示修改頁面
    return render_template(
        "edit.html",
        subscription=subscription
    )


# 重新啟用訂閱
@app.route("/reactivate/<int:subscription_id>", methods=["POST"])
def reactivate_subscription(subscription_id):

    if "user_id" not in session:
        return redirect(url_for("login"))

    with get_db() as conn:
        result = conn.execute("""
            UPDATE subscriptions
            SET status = 'active'
            WHERE id = ?
              AND user_id = ?
              AND status = 'cancelled'
        """, (
            subscription_id,
            session["user_id"]
        ))

        updated = result.rowcount

    if updated > 0:
        flash("訂閱已重新啟用！請確認下次扣款日期", "success")
    else:
        flash("找不到可重新啟用的訂閱", "error")

    return redirect(url_for("home"))


@app.route("/reminder-settings", methods=["POST"])
def reminder_settings():

    if "user_id" not in session:
        return redirect(url_for("login"))

    enabled = (
        1 if request.form.get("enabled") == "1"
        else 0
    )

    with get_db() as conn:
        conn.execute("""
            INSERT INTO reminder_preferences (
                user_id, enabled
            )
            VALUES (?, ?)
            ON CONFLICT(user_id)
            DO UPDATE SET enabled = excluded.enabled
        """, (
            session["user_id"],
            enabled
        ))

    flash("Email 提醒設定已更新", "success")
    return redirect(url_for("home"))

# CSV 匯入：全部驗證通過才寫入，任何一行有錯就整批不寫入
@app.route("/import", methods=["GET", "POST"])
def import_subscriptions():
    if "user_id" not in session:
        return redirect(url_for("login"))
    errors = []
    if request.method == "POST":
        upload = request.files.get("file")
        raw = upload.read(MAX_BYTES + 1) if upload else b""
        rows, errors = parse_csv(raw)
        if rows:
            with get_db() as conn:
                insert_rows(conn, session["user_id"], rows)
            flash(f"已匯入 {len(rows)} 筆訂閱", "success")
            return redirect(url_for("home"))
    return render_template("import.html", errors=errors)


# SubWise AI Agent Blueprint：共用網站的 Flask Session 與 CSRFProtect
from agent_routes import agent_bp
app.register_blueprint(agent_bp)

if __name__ == "__main__":
    init_db()
    app.run(host="127.0.0.1", port=5000, debug=False)
