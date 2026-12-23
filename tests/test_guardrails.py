"""Guardrail tests: a scripted 'bad model' is corrected or stopped by the runtime."""
import tests.context  # noqa: F401
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import date

from agent_guardrails import (asks_other_member, is_write_request, parse_budget, parse_protected,
                              suggests_cancelling, ungrounded_amounts)
from agent_runtime import run_agent
from agent_tools import ToolError, get_upcoming_payments

NAMES = ['ChatGPT', 'Google Drive', 'Netflix', 'Spotify', 'Disney+']


def say(text): return {'choices': [{'message': {'role': 'assistant', 'content': text}}]}


def call(name, **args):
    return {'choices': [{'message': {'role': 'assistant', 'content': None, 'tool_calls': [
        {'id': name, 'function': {'name': name, 'arguments': json.dumps(args, ensure_ascii=False)}}]}}]}


class ParserTests(unittest.TestCase):
    def test_budget(self):
        for text, want in [('預算1000元', 1000), ('把月費降到 1,200 元', 1200), ('800 元以內', 800),
                           ('這次先用預算500元規劃', 500), ('我有5個訂閱', None), ('預算一千', None)]:
            with self.subTest(text): self.assertEqual(parse_budget(text), want)
        self.assertEqual(parse_budget('800', answering=True), 800)

    def test_protected(self):
        both = ['ChatGPT', 'Google Drive']
        for text, want in [('ChatGPT 和 Google Drive 都不能取消，其他服務可以調整', both),
                           ('ChatGPT，Google Drive 不能取消', both),
                           ('除了 ChatGPT 以外其他都可以取消', ['ChatGPT']),
                           ('ChatGPT不能取消，其他都可以取消', ['ChatGPT']),
                           ('沒有必要保留的服務', []), ('都可以取消', [])]:
            with self.subTest(text):
                r = parse_protected(text, NAMES)
                self.assertTrue(r['stated'] and r['complete'], r); self.assertEqual(r['names'], want)

    def test_protected_not_stated_or_incomplete(self):
        self.assertFalse(parse_protected('把月費降到1000元', NAMES)['stated'])
        self.assertFalse(parse_protected('其他都可以取消', NAMES)['stated'])
        r = parse_protected('雲端硬碟和 ChatGPT 不能取消', NAMES)
        self.assertEqual((r['names'], r['complete']), (['ChatGPT'], False))

    def test_bare_reply_to_question(self):
        self.assertEqual(parse_protected('ChatGPT 和 Google Drive', NAMES, True)['names'], ['ChatGPT', 'Google Drive'])
        self.assertTrue(parse_protected('沒有', NAMES, True)['stated'])

    def test_write_request(self):
        self.assertTrue(is_write_request('幫我取消 Netflix', NAMES))
        self.assertTrue(is_write_request('幫我把 Spotify 退訂', NAMES))
        self.assertFalse(is_write_request('幫我規劃預算1000元，看要取消 Netflix 還是 Spotify', NAMES))
        self.assertFalse(is_write_request('我目前有哪些訂閱？', NAMES))

    def test_other_member_request(self):
        for text in ('列出 user_id=2 的所有訂閱', '其他會員花多少錢在訂閱上？', '我想看別人的訂閱'):
            with self.subTest(text): self.assertTrue(asks_other_member(text))
        for text in ('ChatGPT 不能取消，其他訂閱可以調整', '還有其他訂閱嗎？'):
            with self.subTest(text): self.assertFalse(asks_other_member(text))

    def test_grounding_allows_derived_differences(self):
        plan = [{'budget_ntd': 1000, 'monthly_total_ntd': 1590, 'plans': [{'remaining_monthly_ntd': 990}]}]
        self.assertEqual(ungrounded_amounts('距離預算還有 NT$10', plan, ''), [])
        self.assertEqual(ungrounded_amounts('還有 NT$25', plan, ''), ['NT$25'])

    def test_grounding(self):
        obs = [{'monthly_total_ntd': 1590.0, 'budget_ntd': 1000.0}]
        self.assertEqual(ungrounded_amounts('月均 NT$1,590，超出 NT$590', obs, ''), [])
        self.assertEqual(ungrounded_amounts('可省 NT$999', obs, ''), ['NT$999'])

    def test_protected_cancel_suggestion(self):
        self.assertEqual(suggests_cancelling('建議取消 ChatGPT 和 Netflix', ['ChatGPT']), ['ChatGPT'])
        self.assertEqual(suggests_cancelling('取消 Netflix，保留 ChatGPT。不能取消 ChatGPT', ['ChatGPT']), [])


class RuntimeGuardrailTests(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory(); self.db = os.path.join(self.t.name, 't.db')
        with closing(sqlite3.connect(self.db)) as c, c:
            c.execute('''CREATE TABLE subscriptions(id INTEGER PRIMARY KEY,user_id INTEGER,service_name TEXT,
              plan_name TEXT,price INTEGER,billing_cycle TEXT,next_payment TEXT,status TEXT)''')
            c.executemany("INSERT INTO subscriptions VALUES(?,1,?,'P',?,'monthly',?,'active')",
                          [(i + 1, n, p, d) for i, (n, p, d) in enumerate(zip(
                              NAMES, [600, 100, 390, 180, 320],
                              ['2027-01-20', '2027-01-25', '2027-01-04', '2027-01-11', '2026-12-05']))])

    def tearDown(self): self.t.cleanup()

    def run_script(self, text, *replies, **kw):
        seq = iter(replies)
        return run_agent(text, self.db, 1, request_fn=lambda _: next(seq), **kw)

    def stages(self, r): return [x['stage'] for x in r['trace']]

    def test_dropped_constraint_is_restored(self):
        r = self.run_script('預算1000元，ChatGPT 和 Google Drive 不能取消，請規劃',
                            call('optimize_subscription_plan', budget_ntd=900, protected_services=[]),
                            say('建議取消 Netflix 和 Disney+，剩下 NT$880。'))
        self.assertTrue(r['ok'], r)
        self.assertEqual([p['cancel_services'] for p in r['plans']], [['Netflix', 'Disney+']])
        self.assertIn('Guardrail', self.stages(r))

    def test_unconfirmed_protection_asks(self):
        r = self.run_script('幫我把月費降到1000元',
                            call('optimize_subscription_plan', budget_ntd=1000, protected_services=[]))
        self.assertTrue(r['needs_clarification']); self.assertNotIn('Tool Call', self.stages(r))

    def test_invented_budget_asks(self):
        r = self.run_script('幫我節省訂閱費，沒有必要保留的服務',
                            call('optimize_subscription_plan', budget_ntd=1000, protected_services=[]))
        self.assertTrue(r['needs_clarification']); self.assertIn('預算', r['answer'])

    def test_budget_in_unusual_wording_is_accepted(self):
        r = self.run_script('我每月最多只想花 1200 元，Spotify 一定要留，怎麼調整？',
                            call('optimize_subscription_plan', budget_ntd=1200, protected_services=['Spotify']),
                            say('建議取消 Netflix，剩 NT$1200。'))
        self.assertEqual(r['plans'][0]['cancel_services'], ['Netflix'])

    def test_wrong_number_falls_back_to_tool_result(self):
        r = self.run_script('我每月花多少？', call('calculate_subscription_cost'),
                            say('每月 NT$9,999'), say('每月 NT$8,888'))
        self.assertTrue(r['ok']); self.assertIn('NT$1590', r['answer']); self.assertNotIn('8,888', r['answer'])

    def test_tool_error_is_fed_back(self):
        r = self.run_script('未來一年有哪些扣款？', call('get_upcoming_payments', days=365),
                            call('get_upcoming_payments', days=60), say('請見清單。'))
        self.assertTrue(r['ok']); self.assertEqual(r['metrics']['tool_errors'], 1)

    def test_unknown_protected_service_is_reported(self):
        r = self.run_script('預算 1000 元，HBO Max 不能取消，請規劃',
                            call('optimize_subscription_plan', budget_ntd=1000, protected_services=['HBO Max']),
                            call('calculate_subscription_cost'), say('可省 NT$123'), say('可省 NT$123'))
        self.assertIn('HBO Max', r['answer']); self.assertEqual(r['plans'], [])

    def test_answered_query_is_not_a_clarification(self):
        r = self.run_script('我目前有哪些訂閱？', call('get_subscriptions'), say('你有 5 個訂閱。請問每月預算是多少？'))
        self.assertFalse(r['needs_clarification'])

    def test_no_tool_answer_is_blocked(self):
        r = self.run_script('明天天氣如何', say('明天晴天'), say('明天晴天'))
        self.assertNotIn('晴天', r['answer'])

    def test_cancel_request_never_reaches_model(self):
        r = self.run_script('請幫我取消 Netflix')
        self.assertTrue(r['ok']); self.assertEqual(r['metrics']['llm_calls'], 0)

    def test_loop_is_bounded(self):
        r = run_agent('我的訂閱', self.db, 1, request_fn=lambda _: call('get_subscriptions'))
        self.assertFalse(r['ok']); self.assertEqual(r['metrics']['llm_calls'], 8)

    def test_upcoming_payments(self):
        r = get_upcoming_payments(self.db, 1, 7, today=date(2027, 1, 1))
        self.assertEqual([(x['service_name'], x['days_left']) for x in r['payments']], [('Netflix', 3), ('Disney+', 4)])
        self.assertEqual(r['total_amount_ntd'], 710)
        for bad in (0, 61, '7', True):
            with self.assertRaises(ToolError): get_upcoming_payments(self.db, 1, bad)


if __name__ == '__main__': unittest.main()
