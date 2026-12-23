"""Offline tests for persistent user-isolated memory (no API tokens required)."""
import tests.context  # noqa: F401
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from agent_memory import (get_preferences,handle_explicit_memory_command,
                          validated_memory,MemoryError,init_memory)
from agent_runtime import run_agent


class MemoryV2Tests(unittest.TestCase):
    def setUp(self):
        self.t=tempfile.TemporaryDirectory()
        self.db=os.path.join(self.t.name,'test.sqlite')
        with closing(sqlite3.connect(self.db)) as c, c:
            c.execute('''CREATE TABLE subscriptions(id INTEGER PRIMARY KEY,user_id INTEGER,
               service_name TEXT,plan_name TEXT,price INTEGER,billing_cycle TEXT,next_payment TEXT,status TEXT)''')
            c.executemany('INSERT INTO subscriptions VALUES(?,?,?, ?,?, ?,?,?)', [
                (1,1,'ChatGPT','Plus',600,'monthly','2026-12-18','active'),
                (2,1,'Google Drive','Basic',100,'monthly','2026-12-18','active'),
                (3,1,'Netflix','Standard',390,'monthly','2026-12-18','active'),
                (4,1,'Spotify','Premium',180,'monthly','2026-12-18','active'),
                (5,1,'Disney+','Premium',320,'monthly','2026-12-18','active'),
                (6,2,'私人會員訂閱','Secret',900,'monthly','2026-12-18','active')])
    def tearDown(self):self.t.cleanup()
    def send(self,question,user=1):
        return handle_explicit_memory_command(question,self.db,user)
    def test_01_save_budget(self):
        self.send('記住我的每月預算是1000元')
        self.assertEqual(get_preferences(self.db,1)['budget_ntd'],1000)
        self.assertFalse(get_preferences(self.db,1)['protected_confirmed'])
    def test_02_persist_after_reconnect(self):
        self.send('記住我的每月預算是1000元')
        with closing(sqlite3.connect(self.db)) as c, c:self.assertEqual(c.execute('SELECT count(*) FROM agent_preferences').fetchone()[0],1)
        self.assertEqual(get_preferences(self.db,1)['budget_ntd'],1000)
    def test_03_protected_services(self):
        self.send('記住 ChatGPT 和 Google Drive 不能取消')
        self.assertEqual(get_preferences(self.db,1)['protected_services'],['ChatGPT','Google Drive'])
    def test_04_budget_update(self):
        self.send('記住我的每月預算是1000元')
        self.send('把月預算改成800元')
        self.assertEqual(get_preferences(self.db,1)['budget_ntd'],800)
    def test_05_transient_not_written(self):
        self.send('記住我的每月預算是1000元')
        self.assertIsNone(self.send('這次先用預算500元規劃'))
        self.assertEqual(get_preferences(self.db,1)['budget_ntd'],1000)
    def test_06_forget_one(self):
        self.send('記住 ChatGPT 和 Google Drive 不能取消')
        self.send('忘記 ChatGPT 不能取消')
        self.assertEqual(get_preferences(self.db,1)['protected_services'],['Google Drive'])
    def test_07_user_isolation(self):
        self.send('記住我的每月預算是1000元',1)
        self.send('記住我的每月預算是200元',2)
        self.assertEqual(get_preferences(self.db,1)['budget_ntd'],1000)
        self.assertEqual(get_preferences(self.db,2)['budget_ntd'],200)
    def test_08_unknown_service_rejected(self):
        with self.assertRaises(MemoryError):self.send('記住 假冒網盤 不能取消')
        self.assertFalse(get_preferences(self.db,1)['protected_confirmed'])
    def test_09_deleted_subscription_stale(self):
        self.send('記住 Google Drive 不能取消')
        with closing(sqlite3.connect(self.db)) as c, c:c.execute("UPDATE subscriptions SET status='cancelled' WHERE id=2")
        x=validated_memory(self.db,1)
        self.assertEqual(x['stale_services'],['Google Drive'])
        self.assertEqual(x['protected_services'],[])
        self.assertFalse(x['protected_confirmed'])
        self.assertEqual(get_preferences(self.db,1)['protected_services'],['Google Drive'])
    def test_10_zero_budget_rejected(self):
        with self.assertRaises(MemoryError):self.send('記住我的每月預算是0元')
    def test_11_clear_all(self):
        self.send('記住我的每月預算是1000元');self.send('記住 ChatGPT 不能取消')
        self.send('清除所有偏好')
        x=get_preferences(self.db,1)
        self.assertIsNone(x['budget_ntd']);self.assertFalse(x['protected_confirmed'])
    def test_12_same_member_memory_enforced_in_tools(self):
        self.send('記住我的每月預算是1000元')
        self.send('記住 ChatGPT 和 Google Drive 不能取消')
        # Model tries to omit the stored constraints. Tool-boundary enforcement restores them.
        def call(cid,name,args):
            return {'choices':[{'message':{'role':'assistant','content':None,'tool_calls':[{'id':cid,'type':'function',
                'function':{'name':name,'arguments':json.dumps(args,ensure_ascii=False)}}]}}]}
        replies=iter([call('1','optimize_subscription_plan',{'budget_ntd':50,'protected_services':[]}),
                      call('2','validate_recommendation',{'budget_ntd':50,'protected_services':[], 'cancel_ids':[3,5]}),
                      {'choices':[{'message':{'role':'assistant','content':'節費方案已驗證。'}}]}])
        result=run_agent('照我之前的偏好規劃節費方案',self.db,1,
                         request_fn=lambda _:next(replies),memory_preferences=validated_memory(self.db,1))
        self.assertTrue(result['ok'],result)
        trace='\n'.join(x['detail'] for x in result['trace'])
        self.assertIn('"budget_ntd": 1000',trace)
        self.assertIn('"protected_services": ["ChatGPT", "Google Drive"]',trace)
        self.assertIn('Memory Applied',[i['stage'] for i in result['trace']])
    def test_13_explicit_budget_override(self):
        self.send('記住我的每月預算是1000元')
        observed=[]
        def mocked(payload):
            if not observed:
                observed.append(1)
                return {'choices':[{'message':{'role':'assistant','tool_calls':[
                    {'id':'1','function':{'name':'analyze_budget','arguments':'{"budget_ntd":500}'}}]}}]}
            return {'choices':[{'message':{'role':'assistant','content':'已完成500元預算分析'}}]}
        r=run_agent('這次預算500元',self.db,1,request_fn=mocked,memory_preferences=validated_memory(self.db,1))
        self.assertTrue(r['ok'],r)
        self.assertIn('"budget_ntd": 500',next(i['detail'] for i in r['trace'] if i['stage']=='Tool Call'))
        self.assertEqual(get_preferences(self.db,1)['budget_ntd'],1000)
    def test_14_empty_protection_confirmed(self):
        self.send('記住沒有必要保留的服務')
        x=get_preferences(self.db,1)
        self.assertTrue(x['protected_confirmed']);self.assertEqual(x['protected_services'],[])
    def test_15_invalid_user_rejected(self):
        with self.assertRaises(MemoryError):get_preferences(self.db,0)
    def test_16_memory_command_no_llm_calls(self):
        r=self.send('記住我的每月預算是1000元')
        self.assertTrue(r['ok']);self.assertIn('Memory Write',[i['stage'] for i in r['trace']])

    def test_17_stale_memory_forces_reconfirmation(self):
        self.send('記住 Google Drive 不能取消')
        with closing(sqlite3.connect(self.db)) as c, c:
            c.execute("UPDATE subscriptions SET status='cancelled' WHERE id=2")
        def cannot_call_api(_):
            raise AssertionError('should clarify before any model call')
        r=run_agent('照之前偏好幫我規劃',self.db,1,request_fn=cannot_call_api,
                    memory_preferences=validated_memory(self.db,1))
        self.assertTrue(r['needs_clarification'])
        self.assertIn('已停用',r['answer'])

if __name__=='__main__':unittest.main()
