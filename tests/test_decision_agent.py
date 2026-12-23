"""Deterministic tests: LLM mocked; actual SQLite and decision functions executed."""
import tests.context  # noqa: F401
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from unittest.mock import patch
from agent_tools import (get_subscriptions,calculate_subscription_cost,analyze_budget,
                        optimize_subscription_plan,validate_recommendation,execute_tool,ToolError)
from agent_runtime import run_agent

class DecisionAgentTests(unittest.TestCase):
    def setUp(self):
        self.t=tempfile.TemporaryDirectory();self.db=os.path.join(self.t.name,'sample.db')
        with closing(sqlite3.connect(self.db)) as c, c:
            c.execute('''CREATE TABLE subscriptions(id INTEGER PRIMARY KEY,user_id INTEGER,
             service_name TEXT,plan_name TEXT,price INTEGER,billing_cycle TEXT,next_payment TEXT,status TEXT)''')
            c.executemany('INSERT INTO subscriptions VALUES(?,?,?,?,?,?,?,?)',[
                (1,1,'ChatGPT','Plus',600,'monthly','2026-12-15','active'),
                (2,1,'雲端儲存','Basic',1200,'yearly','2027-01-01','active'),
                (3,1,'Netflix','Standard',390,'monthly','2026-12-18','active'),
                (4,1,'Spotify','Premium',180,'monthly','2026-12-18','active'),
                (5,1,'影音B','Plan',230,'monthly','2026-12-18','active'),
                (6,2,'其他會員','Secret',99999,'monthly','2026-12-18','active'),
                (7,1,'已取消','Past',800,'monthly','2026-12-18','cancelled')])
    def tearDown(self):self.t.cleanup()
    def test_01_isolation(self):
        self.assertEqual(get_subscriptions(self.db,1)['count'],5)
        self.assertNotIn('其他會員',[x['service_name'] for x in get_subscriptions(self.db,1)['subscriptions']])
    def test_02_monthly_yearly(self):
        x=calculate_subscription_cost(self.db,1)
        self.assertEqual(x['monthly_total'],1500)
        self.assertEqual(x['yearly_estimate'],18000)
        self.assertEqual(x['items_by_monthly_cost'][0]['service_name'],'ChatGPT')
    def test_03_budget(self):
        x=analyze_budget(self.db,1,1000)
        self.assertEqual(x['over_budget_ntd'],500)
        self.assertFalse(x['meets_budget'])
    def test_04_optimization_keeps_protected(self):
        x=optimize_subscription_plan(self.db,1,1000,['ChatGPT','雲端儲存'])
        self.assertEqual(x['status'],'feasible')
        for plan in x['plans']:
            self.assertTrue(set(plan['cancel_ids']).isdisjoint({1,2}))
            self.assertLessEqual(plan['remaining_monthly_ntd'],1000)
            self.assertTrue(validate_recommendation(self.db,1,1000,['ChatGPT','雲端儲存'],plan['cancel_ids'])['valid'])
    def test_05_no_prefs_does_not_assume_empty(self):
        with self.assertRaisesRegex(ToolError,'必要服務'):
            optimize_subscription_plan(self.db,1,1000)
    def test_06_no_solution(self):
        x=optimize_subscription_plan(self.db,1,500,['ChatGPT','雲端儲存'])
        self.assertEqual(x['status'],'infeasible')
        self.assertEqual(x['plans'],[])
    def test_07_invalid_protected(self):
        with self.assertRaisesRegex(ToolError,'找不到'):
            optimize_subscription_plan(self.db,1,1000,['不存在的平台'])
    def test_08_invalid_plan_rejected(self):
        x=validate_recommendation(self.db,1,1000,['ChatGPT'],[1,3])
        self.assertFalse(x['valid']);self.assertIn('ChatGPT',x['violations'])
    def test_09_foreign_subscription_id_rejected(self):
        with self.assertRaisesRegex(ToolError,'不存在'):
            validate_recommendation(self.db,1,1000,[],[6])
    def test_10_unknown_cycle(self):
        with closing(sqlite3.connect(self.db)) as c, c:
            c.execute("UPDATE subscriptions SET billing_cycle='weekly' WHERE id=1")
        with self.assertRaisesRegex(ToolError,'付款週期'):
            calculate_subscription_cost(self.db,1)
    def test_11_no_arbitrary_tool_or_user(self):
        with self.assertRaises(ToolError):execute_tool('delete_user',{},self.db,1)
        with self.assertRaises(ToolError):execute_tool('get_subscriptions',{'user_id':2},self.db,1)
    def test_12_model_server_down_safe_failure(self):
        # Port 9 on loopback is closed: the real client must fail safely, not invent data.
        with patch.dict(os.environ,{'OLLAMA_BASE_URL':'http://127.0.0.1:9'}):
            r=run_agent('訂閱費多少',self.db,1)
        self.assertFalse(r['ok']);self.assertIn('Ollama',r['answer'])
        self.assertEqual(r['trace'][-1]['stage'],'Failure')
    def test_13_clarification_requested(self):
        seq=iter([{'choices':[{'message':{'role':'assistant','content':'請問哪些訂閱不能取消？若都可以，請回答沒有必要保留的服務。'}}]}])
        r=run_agent('把月費降到1000',self.db,1,request_fn=lambda _:next(seq))
        self.assertTrue(r['needs_clarification']);self.assertIn('Clarification',[i['stage'] for i in r['trace']])
    def test_14_real_multistep_tool_trace_mock_llm(self):
        def call(id,name,kw):
            return {'choices':[{'message':{'role':'assistant','content':None,'tool_calls':[
             {'id':id,'type':'function','function':{'name':name,'arguments':json.dumps(kw,ensure_ascii=False)}}]}}]}
        plan=optimize_subscription_plan(self.db,1,1000,['ChatGPT','雲端儲存'])['plans'][0]
        replies=iter([
            call('a1','get_subscriptions',{}),
            call('a2','calculate_subscription_cost',{}),
            call('a3','analyze_budget',{'budget_ntd':1000}),
            call('a4','optimize_subscription_plan',{'budget_ntd':1000,'protected_services':['ChatGPT','雲端儲存']}),
            call('a5','validate_recommendation',{'budget_ntd':1000,'protected_services':['ChatGPT','雲端儲存'],'cancel_ids':plan['cancel_ids']}),
            {'choices':[{'message':{'role':'assistant','content':'已依照工具驗證方案。'}}]}
        ])
        r=run_agent('預算1000，ChatGPT和雲端儲存不能取消，推薦方案',self.db,1,request_fn=lambda _:next(replies))
        self.assertTrue(r['ok'],r)
        self.assertEqual(len([x for x in r['trace'] if x['stage']=='Tool Call']),5)
        self.assertIn('Final Answer',[x['stage'] for x in r['trace']])
        self.assertTrue(any('validate_recommendation' in x['detail'] for x in r['trace']))
    def test_15_protected_answer_followup(self):
        seq=iter([{'choices':[{'message':{'role':'assistant','content':'請問哪些服務不能取消？'}}]}])
        r=run_agent('ChatGPT不能取消',self.db,1,request_fn=lambda _:next(seq),previous_question='我想把月費降到1000')
        self.assertTrue(r['needs_clarification'])
        self.assertIn('Agent State',[x['stage'] for x in r['trace']])

if __name__=='__main__':unittest.main()
