"""CSV import (FR-02): validate every row first, report line numbers, all-or-nothing."""
from __future__ import annotations

import csv
import io
from datetime import date

COLUMNS = ['service_name', 'plan_name', 'price', 'billing_cycle', 'next_payment']
MAX_BYTES = 256 * 1024
MAX_ROWS = 200


def parse_csv(raw):
    """Return (rows, errors). errors is a list of readable strings with line numbers."""
    if len(raw) > MAX_BYTES:
        return [], ['檔案超過 256 KB 上限']
    try:
        text = raw.decode('utf-8-sig')
    except UnicodeDecodeError:
        return [], ['檔案不是 UTF-8 編碼，請另存為「CSV UTF-8」']
    reader = csv.DictReader(io.StringIO(text))
    missing = [c for c in COLUMNS if c not in (reader.fieldnames or [])]
    if missing:
        return [], ['缺少欄位：' + '、'.join(missing)]
    rows, errors = [], []
    try:
        for r in reader:
            n = reader.line_num
            v = {c: (r.get(c) or '').strip() for c in COLUMNS}
            problems = []
            if not v['service_name'] or not v['plan_name']:
                problems.append('平台或方案為空白')
            if len(v['service_name']) > 100 or len(v['plan_name']) > 100:
                problems.append('平台或方案名稱過長')
            if not (v['price'].isascii() and v['price'].isdigit()) or int(v['price']) > 10_000_000:
                problems.append('金額必須是 0～10,000,000 的整數')
            if v['billing_cycle'] not in ('monthly', 'yearly'):
                problems.append('付款週期只接受 monthly 或 yearly')
            try:
                v['date'] = date.fromisoformat(v['next_payment'])
                v['next_payment'] = v['date'].isoformat()
            except ValueError:
                problems.append('日期格式應為 YYYY-MM-DD')
            if problems:
                errors.append(f'第 {n} 行：' + '；'.join(problems))
            else:
                v['price'] = int(v['price'])
                rows.append(v)
            if len(rows) + len(errors) > MAX_ROWS:
                return [], [f'一次最多匯入 {MAX_ROWS} 筆']
    except csv.Error:
        return [], ['CSV 格式錯誤，無法解析']
    if not rows and not errors:
        errors.append('檔案沒有任何資料列')
    return ([] if errors else rows), errors


def insert_rows(conn, user_id, rows):
    conn.executemany('''INSERT INTO subscriptions (user_id, service_name, plan_name, price,
        billing_cycle, next_payment, billing_anchor_day, billing_anchor_month)
        VALUES (?,?,?,?,?,?,?,?)''',
        [(user_id, r['service_name'], r['plan_name'], r['price'], r['billing_cycle'],
          r['next_payment'], r['date'].day, r['date'].month) for r in rows])
