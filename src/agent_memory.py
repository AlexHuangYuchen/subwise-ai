"""Persistent user-scoped preference memory for SubWise AI.

Only explicit user instructions mutate memory. All other turns are read-only.
Authentication is supplied by the Flask server, never by the LLM.
"""
from __future__ import annotations

import json
from contextlib import closing
import re
import sqlite3
from decimal import Decimal
from agent_tools import get_subscriptions, ToolError, money

class MemoryError(ValueError):
    pass


def _check_user(user_id):
    if type(user_id) is not int or user_id <= 0:
        raise MemoryError('使用者身分無效')


def _connect(db_path):
    conn = sqlite3.connect(db_path, timeout=5, isolation_level=None)
    conn.row_factory = sqlite3.Row
    return conn


def init_memory(db_path):
    """Idempotent schema initialization; uses the same SQLite file as the website."""
    with closing(_connect(db_path)) as c:
        c.execute('''CREATE TABLE IF NOT EXISTS agent_preferences (
            user_id INTEGER PRIMARY KEY,
            budget_ntd TEXT,
            protected_services_json TEXT DEFAULT NULL,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )''')


def get_preferences(db_path, user_id):
    _check_user(user_id)
    init_memory(db_path)
    with closing(_connect(db_path)) as c:
        row = c.execute('SELECT budget_ntd, protected_services_json FROM agent_preferences WHERE user_id=?', (user_id,)).fetchone()
    if not row:
        return {'budget_ntd':None, 'protected_services':[], 'protected_confirmed':False}
    if row['protected_services_json'] is None:
        return {'budget_ntd':float(Decimal(row['budget_ntd'])) if row['budget_ntd'] is not None else None,
                'protected_services':[], 'protected_confirmed':False}
    try:
        names = json.loads(row['protected_services_json'])
        if not isinstance(names, list) or any(not isinstance(v, str) for v in names):
            raise ValueError()
    except (ValueError, TypeError) as e:
        raise MemoryError('偏好資料格式異常') from e
    return {'budget_ntd':float(Decimal(row['budget_ntd'])) if row['budget_ntd'] is not None else None,
            'protected_services':names, 'protected_confirmed':True}


def _write(db_path, user_id, budget=None, protected=None, clear=False):
    _check_user(user_id)
    init_memory(db_path)
    with closing(_connect(db_path)) as c:
        if clear:
            c.execute('DELETE FROM agent_preferences WHERE user_id=?', (user_id,))
            return
        current = c.execute('SELECT budget_ntd,protected_services_json FROM agent_preferences WHERE user_id=?', (user_id,)).fetchone()
        old_budget = current['budget_ntd'] if current else None
        old_protected = current['protected_services_json'] if current else None
        next_budget = old_budget if budget is None else budget
        next_protected = old_protected if protected is None else json.dumps(protected,ensure_ascii=False)
        c.execute('''INSERT INTO agent_preferences(user_id,budget_ntd,protected_services_json)
                     VALUES (?,?,?) ON CONFLICT(user_id) DO UPDATE SET
                     budget_ntd=excluded.budget_ntd, protected_services_json=excluded.protected_services_json,
                     updated_at=CURRENT_TIMESTAMP''', (user_id,next_budget,next_protected))


def _known_services(db_path, user_id):
    try:
        rows = get_subscriptions(db_path,user_id)['subscriptions']
    except ToolError as e:
        raise MemoryError(str(e)) from e
    return {r['service_name'].strip().casefold():r['service_name'] for r in rows}


def _extract_services(fragment, db_path, user_id):
    """Resolve service names by exact names occurring in the explicit user fragment.
    No freeform service inference. Reject unmatched leftovers, reducing bad memory.
    """
    known = _known_services(db_path,user_id)
    # Handle longest names first to avoid substring overlap (e.g. Drive vs Google Drive).
    found = []
    remaining = fragment
    for _, name in sorted(known.items(), key=lambda kv:-len(kv[1])):
        pat = re.compile(re.escape(name),re.IGNORECASE)
        if pat.search(remaining):
            found.append(name)
            remaining = pat.sub(' ',remaining)
    residual = re.sub(r'[\s,，、和及與跟+與都也「」"\'。！!：:]+','',remaining)
    if residual:
        raise MemoryError('無法確認必要服務名稱：'+residual+'；請使用訂閱清單中的完整名稱')
    if not found:
        raise MemoryError('找不到可保存的訂閱名稱')
    return sorted(set(found),key=str.casefold)


def handle_explicit_memory_command(text, db_path, user_id):
    """Return a result dict for explicit memory operations, else None.

    Writing requires clear command patterns; for transient tasks it returns None.
    """
    q=(text or '').strip()
    if not q:
        return None
    if re.fullmatch(r'(?:請)?(?:清除|刪除|忘記)(?:我)?(?:全部|所有)(?:的)?(?:訂閱)?偏好(?:記憶|設定)?[。！!\s]*',q):
        _write(db_path,user_id,clear=True)
        return _result('已清除你保存的長期訂閱偏好。',db_path,user_id,'Memory Delete')
    if re.fullmatch(r'(?:請)?(?:顯示|查看|查詢|告訴我|列出)(?:我)?(?:目前|之前|已儲存|儲存的|記住的|的)*(?:長期|訂閱)?(?:偏好|記憶)(?:設定)?[？?。\s]*',q):
        return _result(_describe(get_preferences(db_path,user_id)),db_path,user_id,'Memory Read')

    # Only explicitly phrased long-term writes.
    budget = re.fullmatch(r'(?:請)?(?:記住|儲存|保存|設定|把|將|更新|修改|改成)(?:我)?(?:的)?(?:每月|月)(?:訂閱)?預算(?:是|為|設成|設定成|改成|到|為)?\s*(\d+(?:\.\d{1,2})?)\s*(?:元|NTD|NT\$)?[。！!\s]*',q)
    if budget:
        amount=money(budget.group(1))
        if amount<=0 or amount>1000000:
            raise MemoryError('長期預算必須介於 0 至 1,000,000 元之間（不含 0）')
        _write(db_path,user_id,budget=str(amount))
        return _result(f'已記住每月預算 NT${amount:g}。',db_path,user_id,'Memory Write')

    # '記住 ChatGPT 和 Google Drive 不能取消' / '設定必要服務為...' / '記住沒有必要保留的服務'
    empty = re.fullmatch(r'(?:請)?(?:記住|設定|儲存|保存)(?:我)?(?:目前)?(?:沒有|無)(?:任何)?(?:必要|必須)?(?:保留|不可取消|不能取消)的?服務[。！!\s]*',q)
    if empty:
        _write(db_path,user_id,protected=[])
        return _result('已記住目前沒有必須保留的訂閱。',db_path,user_id,'Memory Write')

    m = re.fullmatch(r'(?:請)?(?:記住|儲存|保存)(?:：|:|我)?\s*(.+?)\s*(?:都)?(?:不能取消|不可取消|必須保留)[。！!\s]*',q)
    if not m:
        m = re.fullmatch(r'(?:請)?(?:設定|更新|修改)(?:我的)?(?:必要服務|不可取消的服務|必須保留的服務)(?:為|成|是|：|:)\s*(.+?)[。！!\s]*',q)
    if m:
        names=_extract_services(m.group(1),db_path,user_id)
        _write(db_path,user_id,protected=names)
        return _result('已記住不可取消的服務：'+ '、'.join(names)+'。',db_path,user_id,'Memory Write')

    m=re.fullmatch(r'(?:請)?(?:忘記|移除|刪除)\s*(.+?)\s*(?:的)?(?:不能取消|不可取消|必須保留)(?:設定|偏好|記憶)?[。！!\s]*',q)
    if m:
        names=_extract_services(m.group(1),db_path,user_id)
        current=get_preferences(db_path,user_id)
        if not current['protected_confirmed']:
            raise MemoryError('你尚未保存必要服務偏好')
        remaining=[n for n in current['protected_services'] if n.casefold() not in {x.casefold() for x in names}]
        _write(db_path,user_id,protected=remaining)
        return _result('已移除指定的必要服務限制：'+ '、'.join(names)+'。',db_path,user_id,'Memory Delete')
    return None


def _describe(pref):
    budget='尚未保存' if pref['budget_ntd'] is None else f"NT${pref['budget_ntd']:g}／月"
    protected='尚未確認' if not pref['protected_confirmed'] else ('、'.join(pref['protected_services']) or '沒有必要保留的服務')
    return f'目前保存的月預算：{budget}；不可取消的服務：{protected}。'


def _result(answer,db_path,user_id,kind):
    return {'ok':True,'answer':answer,'trace':[{'step':1,'stage':'User Input','detail':'明確偏好指令'},
            {'step':2,'stage':kind,'detail':answer}, {'step':3,'stage':'Final Answer','detail':answer}],
            'needs_clarification':False,'preferences':get_preferences(db_path,user_id)}


def validated_memory(db_path, user_id):
    """Return memory with stale deleted subscriptions removed from effective constraints.
    Storage is unchanged; expose a warning and ask the user to update it.
    """
    pref=get_preferences(db_path,user_id)
    if not pref['protected_confirmed']:
        pref['stale_services']=[]
        return pref
    known=_known_services(db_path,user_id)
    stale=[name for name in pref['protected_services'] if name.strip().casefold() not in known]
    pref['stale_services']=stale
    pref['protected_services']=[known[name.strip().casefold()] for name in pref['protected_services'] if name.strip().casefold() in known]
    # Never silently treat a stale protected name as user approval to cancel it.
    # Ask for clarification before running optimization with a possibly incomplete list.
    if stale:
        pref['protected_confirmed']=False
    return pref
