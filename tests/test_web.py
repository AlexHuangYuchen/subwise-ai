"""Flask integration: login wall, CSRF, CSV import and member isolation."""
import tests.context  # noqa: F401
import io
import os
import re
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from werkzeug.security import generate_password_hash

import app as web
import billing_dates
import send_reminders
from csv_import import parse_csv

HEAD = 'service_name,plan_name,price,billing_cycle,next_payment\n'


class WebTests(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        db = os.path.join(self.t.name, 'subscriptions.db')
        self.patches = [patch.object(web, 'DB_PATH', db), patch.object(billing_dates, 'DB_PATH', Path(db)),
                        patch.object(web.app, 'instance_path', self.t.name),
                        # cheap hash: these tests check routing, not password strength
                        patch.object(web, 'generate_password_hash',
                                     lambda p: generate_password_hash(p, 'pbkdf2:sha256:1')),
                        patch.dict(os.environ, {'OLLAMA_BASE_URL': 'http://127.0.0.1:9'})]
        for p in self.patches: p.start()
        web.init_db()

    def tearDown(self):
        for p in self.patches: p.stop()
        self.t.cleanup()

    def post(self, c, url, page=None, **data):
        token = re.search(r'name="csrf_token"\s+value="([^"]+)"', c.get(page or url).text).group(1)
        return c.post(url, data={'csrf_token': token, **data}, follow_redirects=True)

    def member(self, email):
        c = web.app.test_client()
        self.post(c, '/register', username='測試', email=email, password='test-only-pass')
        self.post(c, '/login', email=email, password='test-only-pass')
        return c

    def test_login_required(self):
        c = web.app.test_client()
        for url in ('/', '/agent', '/import', '/add'):
            self.assertIn('/login', c.get(url).headers['Location'])

    def test_csrf_required(self):
        self.assertEqual(self.member('a@example.com').post('/agent', data={'question': 'x'}).status_code, 400)

    def test_countdown_uses_taipei_date(self):
        c = self.member('d@example.com')
        due = (datetime.now(ZoneInfo('Asia/Taipei')).date() + timedelta(days=3)).isoformat()
        self.post(c, '/import', file=(io.BytesIO((HEAD + f'Netflix,A,390,monthly,{due}\n').encode()), 'x.csv'))
        with patch.object(web, 'date', wraps=web.date) as fake:
            fake.today.side_effect = AssertionError('must not use the container timezone')
            self.assertIn('3 天後扣款', re.sub(r'\s+', ' ', c.get('/').text))

    def test_import_and_isolation(self):
        a, b = self.member('a@example.com'), self.member('b@example.com')
        csv = (HEAD + 'Netflix,標準,390,monthly,2099-01-05\n').encode()
        self.assertIn('已匯入 1 筆', self.post(a, '/import', file=(io.BytesIO(csv), 'x.csv')).text)
        self.assertIn('Netflix', a.get('/').text)
        self.assertNotIn('Netflix', b.get('/').text)

    def test_subscription_lifecycle_and_ownership(self):
        a, b = self.member('a@example.com'), self.member('b@example.com')
        form = dict(service_name='Netflix', plan_name='標準', price='390', billing_cycle='monthly', next_payment='2099-01-05')
        self.assertIn('訂閱新增成功', self.post(a, '/add', **form).text)
        self.assertIn('有誤', self.post(a, '/add', **{**form, 'price': '-1'}).text)
        self.assertIn('訂閱修改成功', self.post(a, '/edit/1', **{**form, 'price': '420'}).text)
        self.assertIn('420', a.get('/').text)
        # another member can neither open, cancel nor change it
        self.assertEqual(b.get('/edit/1').status_code, 302)
        self.assertIn('找不到', self.post(b, '/cancel/1', page='/add').text)
        self.assertIn('已標記為取消', self.post(a, '/cancel/1', page='/add').text)
        self.assertIn('已重新啟用', self.post(a, '/reactivate/1', page='/add').text)

    def test_reminder_is_sent_once_and_failure_is_retried(self):
        c = self.member('a@example.com')
        due = (datetime.now(ZoneInfo('Asia/Taipei')).date() + timedelta(days=3)).isoformat()
        self.post(c, '/add', service_name='Netflix', plan_name='A', price='390', billing_cycle='monthly', next_payment=due)
        self.post(c, '/reminder-settings', page='/add', enabled='1')
        with patch.object(send_reminders, 'DB_PATH', Path(web.DB_PATH)), patch.object(send_reminders, 'GMAIL_USER', 'x'), \
                patch.object(send_reminders, 'GMAIL_PASSWORD', 'x'), patch('builtins.print'), \
                patch.object(send_reminders, 'send_email', side_effect=[OSError(), None]) as send:
            for _ in range(3): send_reminders.main()
        self.assertEqual(send.call_count, 2)     # failed, sent, then skipped
        today = datetime.now(ZoneInfo('Asia/Taipei')).date()
        rows = ''.join(f'S{n},A,100,monthly,{today + timedelta(days=n)}\n' for n in range(10))
        self.post(c, '/import', file=(io.BytesIO((HEAD + rows).encode()), 'x.csv'))
        with patch.object(send_reminders, 'DB_PATH', Path(web.DB_PATH)), patch.object(send_reminders, 'GMAIL_USER', 'x'), \
                patch.object(send_reminders, 'GMAIL_PASSWORD', 'x'), patch('builtins.print'), \
                patch.object(send_reminders, 'send_email') as send:
            send_reminders.main()
        self.assertEqual(sorted(k.kwargs['days_left'] for k in send.call_args_list), [0, 1, 2, 3, 7])

    def test_import_is_all_or_nothing(self):
        a = self.member('a@example.com')
        csv = (HEAD + 'Good,P,1,monthly,2099-01-05\nBad,P,-5,weekly,2099-13-01\n').encode()
        self.assertIn('第 3 行', self.post(a, '/import', file=(io.BytesIO(csv), 'x.csv')).text)
        self.assertNotIn('Good', a.get('/').text)

    def test_csv_validation(self):
        self.assertIn('缺少欄位', parse_csv(b'a,b\n1,2\n')[1][0])
        self.assertIn('UTF-8', parse_csv('服務'.encode('big5'))[1][0])
        self.assertTrue(parse_csv(HEAD.encode())[1])

    def test_agent_page_reports_model_offline(self):
        a = self.member('a@example.com')
        self.assertIn('無法連線到 Ollama', a.get('/agent').text)
        self.assertIn('無法連線到本地模型伺服器', self.post(a, '/agent', question='我每月花多少？').text)


if __name__ == '__main__': unittest.main()
