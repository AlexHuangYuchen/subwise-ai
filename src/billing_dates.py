
import calendar
import sqlite3
from contextlib import closing

from pathlib import Path
from datetime import date, datetime
from zoneinfo import ZoneInfo


DB_PATH = (
    Path(__file__).resolve().parent
    / "instance"
    / "subscriptions.db"
)

TAIPEI = ZoneInfo("Asia/Taipei")


def ensure_billing_schema(conn):
    """
    確認訂閱資料表有保存原始扣款日期的欄位。
    已存在的欄位不會重複建立。
    """

    columns = {
        row[1]
        for row in conn.execute(
            "PRAGMA table_info(subscriptions)"
        ).fetchall()
    }

    if "billing_anchor_day" not in columns:
        conn.execute("""
            ALTER TABLE subscriptions
            ADD COLUMN billing_anchor_day INTEGER
        """)

    if "billing_anchor_month" not in columns:
        conn.execute("""
            ALTER TABLE subscriptions
            ADD COLUMN billing_anchor_month INTEGER
        """)


def calculate_billing_date(year, month, day):
    """
    指定年月和原始扣款日，產生實際日期。

    例如 2 月沒有 31 日，
    就改成當月最後一天。
    """

    last_day = calendar.monthrange(year, month)[1]

    return date(
        year,
        month,
        min(day, last_day)
    )


def next_billing_date(today, cycle, anchor_day,
                      anchor_month):
    """
    計算今天或未來最近一次扣款日期。
    """

    if cycle == "monthly":

        year = today.year
        month = today.month

        candidate = calculate_billing_date(
            year, month, anchor_day
        )

        if candidate < today:
            month += 1

            if month > 12:
                month = 1
                year += 1

            candidate = calculate_billing_date(
                year, month, anchor_day
            )

        return candidate

    if cycle == "yearly":

        candidate = calculate_billing_date(
            today.year,
            anchor_month,
            anchor_day
        )

        if candidate < today:
            candidate = calculate_billing_date(
                today.year + 1,
                anchor_month,
                anchor_day
            )

        return candidate

    return None


def advance_payment_dates():
    """
    找出過期的啟用中訂閱，
    更新 next_payment 為下一期扣款日期。
    """

    if not DB_PATH.exists():
        raise FileNotFoundError(
            f"找不到資料庫：{DB_PATH}"
        )

    today = datetime.now(TAIPEI).date()
    updated_count = 0

    with closing(sqlite3.connect(
        DB_PATH,
        timeout=10
    )) as conn, conn:

        conn.row_factory = sqlite3.Row

        # 相容舊版本資料庫
        ensure_billing_schema(conn)

        subscriptions = conn.execute("""
            SELECT *
            FROM subscriptions
            WHERE status = 'active'
        """).fetchall()

        for item in subscriptions:

            try:
                payment_date = date.fromisoformat(
                    item["next_payment"]
                )
            except (ValueError, TypeError):
                print(
                    f"略過無效日期：ID {item['id']}"
                )
                continue

            # 取得原始扣款日
            anchor_day = (
                item["billing_anchor_day"]
                if item["billing_anchor_day"] is not None
                else payment_date.day
            )

            anchor_month = (
                item["billing_anchor_month"]
                if item["billing_anchor_month"] is not None
                else payment_date.month
            )

            # 尚未過期，不修改扣款日期
            new_date = payment_date

            if payment_date < today:

                new_date = next_billing_date(
                    today,
                    item["billing_cycle"],
                    anchor_day,
                    anchor_month
                )

                if new_date is None:
                    print(
                        f"略過不支援的週期：ID {item['id']}"
                    )
                    continue

            # 保存更新後的日期和原始扣款日
            conn.execute("""
                UPDATE subscriptions
                SET next_payment = ?,
                    billing_anchor_day = ?,
                    billing_anchor_month = ?
                WHERE id = ?
                  AND status = 'active'
            """, (
                new_date.isoformat(),
                anchor_day,
                anchor_month,
                item["id"]
            ))

            if new_date != payment_date:
                updated_count += 1

                print(
                    f"{item['service_name']}："
                    f"{payment_date} → {new_date}"
                )

    return updated_count


if __name__ == "__main__":
    count = advance_payment_dates()
    print(f"完成，共更新 {count} 筆訂閱")
