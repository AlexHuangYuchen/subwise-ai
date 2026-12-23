"""Send payment reminders automatically while the site is running.

From REMINDER_HOUR (Asia/Taipei) the check runs once an hour. send_reminders records
every sent mail, so nothing is sent twice; the hourly check only catches up after the
computer was off at 09:00 or a mail failed.
"""
import os
import threading
import time
from datetime import datetime

import send_reminders


def reminder_hour():
    try:
        hour = int(os.getenv('REMINDER_HOUR', '9'))
    except ValueError:
        hour = -1
    if not 0 <= hour <= 23:
        print('REMINDER_HOUR 必須是 0～23，改用 9')
        return 9
    return hour


def is_due(now, last_slot, hour):
    return now.hour >= hour and (now.date(), now.hour) != last_slot


def tick(last_slot, hour, now=None):
    """Run one check if it is due; return the slot that has been handled."""
    now = now or datetime.now(send_reminders.TAIPEI)
    if not is_due(now, last_slot, hour):
        return last_slot
    try:
        send_reminders.main()
    except Exception as e:      # a failed check must never stop later ones
        print(f'提醒檢查失敗：{type(e).__name__}')
    return now.date(), now.hour


def _loop(hour):
    slot = None
    while True:
        slot = tick(slot, hour)
        time.sleep(60)


def start():
    """Start the background check; returns False when Gmail is not configured."""
    if not send_reminders.GMAIL_USER or not send_reminders.GMAIL_PASSWORD:
        print('Email 提醒未啟用：尚未設定 GMAIL_USER 與 GMAIL_APP_PASSWORD')
        return False
    hour = reminder_hour()
    threading.Thread(target=_loop, args=(hour,), daemon=True, name='reminders').start()
    print(f'Email 提醒已啟用：每天 {hour:02d}:00 起自動檢查（臺北時間）')
    return True
