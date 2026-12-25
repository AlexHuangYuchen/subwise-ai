"""Follow-up discussion: adjusting a finished plan instead of starting over."""
import tests.context  # noqa: F401
from unittest.mock import patch

import agent_routes
from agent_guardrails import parse_revision
from agent_runtime import next_state, run_agent
from tests import test_guardrails, test_web      # modules, so their tests are not collected twice
from tests.test_guardrails import NAMES, call, say
import io
import unittest

BASE = {'budget_ntd': 1000, 'protected_services': ['ChatGPT', 'Google Drive']}
BOTH = ['ChatGPT', 'Google Drive']


class RevisionTests(unittest.TestCase):
    def read(self, text, **kw):
        r = parse_revision(text, NAMES, BASE, **kw)
        return r and (r['budget'], r['names'], r['complete'])

    def test_adjustments(self):
        disney = ['ChatGPT', 'Disney+', 'Google Drive']
        for text, want in [
                ('那 Disney+ 也要留，重新規劃', (1000, disney, True)),
                ('Disney+ 也不能取消', (1000, disney, True)),
                ('那 Spotify 可以取消，Disney+ 我想留，重新規劃', (1000, disney, True)),
                ('Disney+ 要留但 ChatGPT 可以取消', (1000, ['Disney+', 'Google Drive'], True)),
                ('ChatGPT 不用留了', (1000, ['Google Drive'], True)),
                ('ChatGPT 不需要保留', (1000, ['Google Drive'], True)),
                ('如果 ChatGPT 不留呢', (1000, ['Google Drive'], True)),
                ('Netflix 我還是想看，幫我留著', (1000, ['ChatGPT', 'Google Drive', 'Netflix'], True)),
                ('ChatGPT 我很少用，可以取消', (1000, ['Google Drive'], True)),
                ('只要留 Spotify', (1000, ['Spotify'], True)),
                ('除了 Netflix 其他都可以取消', (1000, ['Netflix'], True)),
                ('全部都可以取消', (1000, [], True)),
                ('ChatGPT 不能取消，其他都可以取消', (1000, BOTH, True)),
                ('預算改成 800 元', (800, BOTH, True)), ('改成 1,200', (1200, BOTH, True)),
                ('那 800 元的話呢？', (800, BOTH, True)), ('這次預算 1300 元，請重新規劃', (1300, BOTH, True)),
                ('預算改成 1200，Disney+ 也要留', (1200, disney, True)),
                ('預算降 200 元', (800, BOTH, True)), ('那如果我多花 100 元呢', (1100, BOTH, True)),
                ('預算加到 1500', (1500, BOTH, True)), ('1100 可以嗎', (1100, BOTH, True)),
                ('不要動 Disney+', (1000, disney, True)), ('換一個方案', (1000, BOTH, True)),
                ('Disney+ 留下，Google Drive 不用', (1000, ['ChatGPT', 'Disney+'], True)),
                ('那 HBO Max 也要留', (1000, BOTH, False)), ('重新規劃', (1000, BOTH, True))]:
            with self.subTest(text): self.assertEqual(self.read(text), want)

    def test_other_questions_are_not_adjustments(self):
        for text in ('我每個月花多少錢？', '未來 7 天有哪些訂閱要扣款？', '那未來 14 天呢？', '預算 2000 元夠用嗎？',
                     '哪些服務可以取消？', '請依照我的偏好重新規劃', '為什麼要取消 Disney+？',
                     '預算 1200 元，Spotify 不能取消，請規劃'):
            with self.subTest(text): self.assertIsNone(self.read(text))

    def test_bare_answers_only_after_a_question(self):
        self.assertIsNone(self.read('Disney+'))
        self.assertEqual(self.read('Disney+', answering=True)[1], ['ChatGPT', 'Disney+', 'Google Drive'])
        self.assertEqual(self.read('900', answering=True)[0], 900)

    def test_cancelled_service_is_dropped(self):
        r = parse_revision('預算改成 800 元', ['ChatGPT', 'Netflix'], BASE)
        self.assertEqual(r['names'], ['ChatGPT'])


class FollowUpRuntimeTests(unittest.TestCase):
    setUp, tearDown, run_script = (
        getattr(test_guardrails.RuntimeGuardrailTests, n) for n in ('setUp', 'tearDown', 'run_script'))

    def test_added_service_is_enforced(self):
        # The model repeats the old constraints; the program must apply the new one.
        r = self.run_script('Disney+ 也要留', call('optimize_subscription_plan', budget_ntd=1300, protected_services=BOTH),
                            say('建議取消 Netflix，剩 NT$1200。'), last_plan={**BASE, 'budget_ntd': 1300})
        self.assertEqual([p['cancel_services'] for p in r['plans']][0], ['Netflix'])
        self.assertTrue(all('Disney+' not in p['cancel_services'] for p in r['plans']))
        self.assertIn('Disney+', r['conditions']['protected_services'])

    def test_program_plans_when_model_keeps_asking(self):
        r = self.run_script('預算改成 1300 元', say('請問哪些服務不能取消？'), say('請問哪些服務不能取消？'), last_plan=BASE)
        self.assertFalse(r['needs_clarification']); self.assertEqual(r['plans'][0]['cancel_services'], ['Disney+'])
        self.assertIn('1270', r['answer'])

    def test_infeasible_adjustment_has_no_plan(self):
        r = self.run_script('Disney+ 也要留', call('optimize_subscription_plan', budget_ntd=1000, protected_services=BOTH),
                            say('必要服務共 NT$1020，超過預算，要提高預算嗎？'), last_plan=BASE)
        self.assertEqual(r['plans'], []); self.assertFalse(r['needs_clarification'])
        self.assertEqual(r['conditions']['budget_ntd'], 1000)

    def test_unknown_service_asks(self):
        r = self.run_script('HBO Max 也要留', call('optimize_subscription_plan', budget_ntd=1000, protected_services=BOTH),
                            last_plan=BASE)
        self.assertTrue(r['needs_clarification']); self.assertEqual(r['plans'], [])

    def test_also_keep_extends_stored_preferences(self):
        memory = {'budget_ntd': 1300.0, 'protected_services': BOTH, 'protected_confirmed': True, 'stale_services': []}
        r = self.run_script('Disney+ 也要留，請規劃', call('optimize_subscription_plan', budget_ntd=1300, protected_services=BOTH),
                            say('建議取消 Netflix，剩 NT$1200。'), memory_preferences=memory)
        self.assertEqual(r['conditions']['protected_services'], ['ChatGPT', 'Disney+', 'Google Drive'])

    def test_next_state(self):
        plan = {'conditions': BASE, 'needs_clarification': False}
        ask = {'conditions': None, 'needs_clarification': True}
        self.assertEqual(next_state('q', 'old', None, plan), (None, BASE))
        self.assertEqual(next_state('q', None, BASE, {**ask, 'revision': True}), ('q', BASE))
        self.assertEqual(next_state('q', None, BASE, {**ask, 'revision': False}), ('q', None))
        self.assertEqual(next_state('q', None, BASE, {'conditions': None, 'needs_clarification': False}), (None, BASE))


class FollowUpWebTests(unittest.TestCase):
    setUp, tearDown, post, member = (
        getattr(test_web.WebTests, n) for n in ('setUp', 'tearDown', 'post', 'member'))

    def test_plan_is_remembered_per_login_and_cleared_by_memory_commands(self):
        seen = []

        def fake(question, db, user, **kw):
            seen.append(kw['last_plan'])
            return run_agent(question, db, user, request_fn=lambda _: say('請問哪些服務不能取消？'), **kw)

        c = self.member('f@example.com')
        rows = ''.join(f'{n},P,{p},monthly,2099-01-01\n' for n, p in zip(NAMES, [600, 100, 390, 180, 320]))
        self.post(c, '/import', file=(io.BytesIO((test_web.HEAD + rows).encode()), 'a.csv'))
        with c.session_transaction() as s: s['subwise_last_plan'] = BASE
        with patch.object(agent_routes, 'run_agent', fake):
            page = self.post(c, '/agent', question='預算改成 1300 元').text
            self.assertIn('NT$1270', page); self.assertIn('可以接著調整', page)
            self.post(c, '/agent', question='Disney+ 也要留')
            self.post(c, '/agent', question='記住我的每月預算是900元')
            self.post(c, '/agent', question='我每月花多少？')
            self.post(self.member('g@example.com'), '/agent', question='我每月花多少？')
        self.assertEqual([x and x['budget_ntd'] for x in seen], [1000, 1300, None, None])


if __name__ == '__main__':
    unittest.main()
