"""Create two demo members with sample subscriptions (safe to run repeatedly)."""
from datetime import timedelta, datetime
from zoneinfo import ZoneInfo

from werkzeug.security import generate_password_hash

from app import get_db, init_db

PASSWORD = 'subwise-demo'
DATA = {'student@example.com': ('示範學生', [
            ('ChatGPT', 'Plus', 600, 20), ('Google Drive', 'Basic', 100, 25), ('Netflix', '標準', 390, 3),
            ('Spotify', 'Premium', 180, 10), ('Disney+', '標準', 320, 5)]),
        'worker@example.com': ('示範上班族', [('Adobe CC', '攝影', 330, 2), ('Notion', 'Plus', 320, 12)])}


def main():
    init_db()
    today = datetime.now(ZoneInfo('Asia/Taipei')).date()
    with get_db() as c:
        for email, (name, subs) in DATA.items():
            if c.execute('SELECT 1 FROM users WHERE email=?', (email,)).fetchone():
                print('已存在，略過', email)
                continue
            uid = c.execute('INSERT INTO users(username,email,password_hash) VALUES(?,?,?)',
                            (name, email, generate_password_hash(PASSWORD))).lastrowid
            for service, plan, price, days in subs:
                due = today + timedelta(days=days)
                c.execute('''INSERT INTO subscriptions(user_id,service_name,plan_name,price,billing_cycle,
                    next_payment,billing_anchor_day,billing_anchor_month) VALUES(?,?,?,?,'monthly',?,?,?)''',
                    (uid, service, plan, price, due.isoformat(), due.day, due.month))
            print('已建立', email, '密碼', PASSWORD)


if __name__ == '__main__':
    main()
