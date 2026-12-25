
import os
import smtplib
import sqlite3
from pathlib import Path
from datetime import date, datetime
from zoneinfo import ZoneInfo
from email.message import EmailMessage

from dotenv import load_dotenv
from billing_dates import advance_payment_dates

# ===== 基本設定 =====

BASE_DIR = Path(__file__).resolve().parent

DB_PATH = BASE_DIR / "instance" / "subscriptions.db"

load_dotenv(BASE_DIR / ".env")

GMAIL_USER = os.getenv("GMAIL_USER")
GMAIL_PASSWORD = os.getenv("GMAIL_APP_PASSWORD")

TAIPEI = ZoneInfo("Asia/Taipei")

REMINDER_DAYS = {7, 3, 2, 1, 0}


# ===== 寄送 Email =====

def send_email(recipient, service, plan,
               price, payment_date, days_left):

    if days_left == 0:
        when = "今天"
    elif days_left == 1:
        when = "明天"
    else:
        when = f"{days_left} 天後"

    message = EmailMessage()

    message["From"] = GMAIL_USER
    message["To"] = recipient
    message["Subject"] = (
        f"[SubTrack] {service} 將於{when}扣款"
    )

    message.set_content(
        f"""您好！

這是 SubTrack 的自動扣款提醒。

訂閱服務：{service}
訂閱方案：{plan}
下次扣款：{payment_date}
預計金額：NT$ {price}

距離扣款時間：{when}

如果不需要繼續訂閱，
請前往原服務網站辦理取消。

注意：
在 SubTrack 取消追蹤，
不代表已取消原服務的付費訂閱。

本信由 SubTrack 系統自動發送。
"""
    )

    with smtplib.SMTP_SSL(
        "smtp.gmail.com",
        465,
        timeout=20
    ) as smtp:

        smtp.login(
            GMAIL_USER,
            GMAIL_PASSWORD
        )

        smtp.send_message(message)


# ===== 檢查訂閱 =====

def main():

    if not GMAIL_USER or not GMAIL_PASSWORD:
        print("Gmail 設定不完整")
        return

    if not DB_PATH.exists():
        print("找不到 subscriptions.db")
        return
        # 寄信前先更新過期訂閱
    updated_count = advance_payment_dates()
    print(f"扣款日期更新完成：{updated_count} 筆")
    today = datetime.now(TAIPEI).date()

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 5000")

    try:
        rows = conn.execute("""
            SELECT
                s.id,
                s.service_name,
                s.plan_name,
                s.price,
                s.next_payment,
                u.email

            FROM subscriptions AS s

            JOIN users AS u
                ON s.user_id = u.id

            JOIN reminder_preferences AS r
                ON r.user_id = u.id

            WHERE s.status = 'active'
              AND r.enabled = 1
        """).fetchall()

        for item in rows:

            try:
                payment_date = date.fromisoformat(
                    item["next_payment"]
                )
            except ValueError:
                print("略過無效扣款日期")
                continue

            days_left = (payment_date - today).days
            if days_left not in REMINDER_DAYS:
                continue

            # 確認同一階段是否已寄送
            sent = conn.execute("""
                SELECT 1
                FROM reminder_logs
                WHERE subscription_id = ?
                  AND payment_date = ?
                  AND days_before = ?
            """, (
                item["id"],
                item["next_payment"],
                days_left
            )).fetchone()

            if sent:
                print("這筆提醒已寄送，略過")
                continue

            try:
                send_email(
                    recipient=item["email"],
                    service=item["service_name"],
                    plan=item["plan_name"],
                    price=item["price"],
                    payment_date=item["next_payment"],
                    days_left=days_left
                )
            except (smtplib.SMTPException, OSError) as e:
                print(
                    f"寄信失敗：{item['service_name']} "
                    f"({type(e).__name__})"
                )
                continue

            # SMTP 接受郵件後，才寫入紀錄
            try:
                with conn:
                    conn.execute("""
                        INSERT INTO reminder_logs (
                            subscription_id,
                            payment_date,
                            days_before,
                            sent_at
                        )
                        VALUES (?, ?, ?, ?)
                    """, (
                        item["id"],
                        item["next_payment"],
                        days_left,
                        datetime.now(TAIPEI).isoformat()
                    ))
            except sqlite3.IntegrityError:
                print("提醒紀錄已存在")
                continue

            print(
                "已提交提醒郵件："
                + item["service_name"]
            )

    finally:
        conn.close()


if __name__ == "__main__":
    main()
