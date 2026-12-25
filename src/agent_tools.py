"""SubWise Agent: six read-only tools against logged-in user's SQLite data.

All user_id values come from trusted Flask session. LLM cannot supply SQL or user_id.
No writes to the user's actual subscription records.
"""
from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from itertools import combinations
from zoneinfo import ZoneInfo

from billing_dates import next_billing_date

class ToolError(ValueError):
    """Safe error message that can be shown in the trace."""

CENT = Decimal('0.01')

def money(value):
    try:
        n = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as e:
        raise ToolError('金額不是有效數字') from e
    if not n.is_finite() or n < 0:
        raise ToolError('金額必須是非負有限數字')
    return n

def display(n):
    return float(n.quantize(CENT, rounding=ROUND_HALF_UP))

def get_subscriptions(db_path, user_id):
    """User Input: trusted db_path, logged-in user_id. Output: active records only."""
    if type(user_id) is not int or user_id <= 0:
        raise ToolError('使用者身分無效')
    try:
        conn = sqlite3.connect(db_path, timeout=5)
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute('''SELECT id, service_name, plan_name, price, billing_cycle,
                   next_payment, status FROM subscriptions WHERE user_id=? AND status='active'
                   ORDER BY id LIMIT 201''', (user_id,)).fetchall()
        finally:
            conn.close()
    except sqlite3.Error as e:
        raise ToolError('無法讀取訂閱資料庫') from e
    if len(rows)>200:
        raise ToolError('分析上限為 200 筆訂閱')
    return {'subscriptions':[dict(r) for r in rows], 'count':len(rows)}

def _cost_rows(db_path,user_id):
    rows = get_subscriptions(db_path,user_id)['subscriptions']
    items=[]; total=Decimal(0)
    for r in rows:
        price=money(r['price']); cycle=r['billing_cycle']
        if cycle=='monthly': m=price
        elif cycle=='yearly': m=price/Decimal(12)
        else: raise ToolError(f'未知付款週期：{cycle}')
        total += m
        items.append({'id':r['id'],'service_name':r['service_name'],'plan_name':r['plan_name'],
          'billing_cycle':cycle,'original_price_ntd':display(price),
          'monthly_equivalent_ntd':display(m), '_exact':m})
    return items,total

def calculate_subscription_cost(db_path,user_id):
    """Monthly/yearly estimates using Decimal; the site supports monthly/yearly only."""
    rows,total=_cost_rows(db_path,user_id)
    rows.sort(key=lambda x:(-x['_exact'],x['id']))
    return {'currency':'NTD','count':len(rows),'monthly_total':display(total),
            'yearly_estimate':display(total*12),
            'items_by_monthly_cost':[{k:v for k,v in r.items() if k!='_exact'} for r in rows],
            'note':'原始網站僅有月繳、年繳；假設所有訂閱均為新臺幣且不含優惠及稅費'}

def get_upcoming_payments(db_path,user_id,days,today=None):
    """Renewal event detection: payments due within the next N days (Asia/Taipei)."""
    if type(days) is float and days.is_integer(): days=int(days)
    if type(days) is not int or not 1<=days<=60:
        raise ToolError('days 必須是 1～60 的整數')
    today=today or datetime.now(ZoneInfo('Asia/Taipei')).date()
    limit=today+timedelta(days=days)
    items=[]; total=Decimal(0)
    for r in get_subscriptions(db_path,user_id)['subscriptions']:
        try: due=date.fromisoformat(r['next_payment'])
        except (TypeError,ValueError) as e: raise ToolError('扣款日期格式錯誤：'+str(r['service_name'])) from e
        if due<today:
            due=next_billing_date(today,r['billing_cycle'],due.day,due.month)
            if due is None: raise ToolError(f"未知付款週期：{r['billing_cycle']}")
        if due<=limit:
            price=money(r['price']); total+=price
            items.append({'service_name':r['service_name'],'payment_date':due.isoformat(),
                          'days_left':(due-today).days,'amount_ntd':display(price)})
    items.sort(key=lambda x:(x['days_left'],x['service_name']))
    return {'today':today.isoformat(),'days':days,'count':len(items),
            'total_amount_ntd':display(total),'payments':items}

def analyze_budget(db_path,user_id,budget_ntd):
    """Compare monthly expense against a validated positive target budget."""
    budget=money(budget_ntd)
    if budget<=0: raise ToolError('預算必須大於 0')
    _,total=_cost_rows(db_path,user_id)
    return {'currency':'NTD','budget_ntd':display(budget),'monthly_total_ntd':display(total),
       'over_budget_ntd':display(max(Decimal(0),total-budget)),
       'meets_budget':total<=budget}

def _resolve_protected(rows,names):
    if names is None: raise ToolError('尚未確認必要服務：請告訴我哪些訂閱不能取消；若都可以，請明確回答「沒有必要保留的服務」。')
    if not isinstance(names,list) or any(not isinstance(n,str) for n in names):
        raise ToolError('protected_services 應為服務名稱清單')
    normalized=[n.strip().casefold() for n in names]
    if any(not n for n in normalized):raise ToolError('必要服務名稱不能是空白')
    # Exact match only; duplicate service names protect all matching records.
    known={str(r['service_name']).strip().casefold() for r in rows}
    unknown=[n for n in names if n.strip().casefold() not in known]
    if unknown:raise ToolError('找不到指定的必要服務：'+', '.join(unknown))
    return [r for r in rows if str(r['service_name']).strip().casefold() in normalized]

def optimize_subscription_plan(db_path,user_id,budget_ntd,protected_services=None):
    """Enumerate feasible cancel/keep combinations; no invented discount or downgrade.
    Ranking: fewest cancellations then lowest savings above target. Read-only.
    """
    budget=money(budget_ntd)
    if budget<=0:raise ToolError('預算必須大於 0')
    rows,total=_cost_rows(db_path,user_id)
    protected=_resolve_protected(rows,protected_services)
    protectids={r['id'] for r in protected}
    keep_total=sum((r['_exact'] for r in protected),Decimal(0))
    if keep_total>budget:
        return {'status':'infeasible','budget_ntd':display(budget),
            'monthly_total_ntd':display(total),'protected_monthly_ntd':display(keep_total),
            'reason':'必要服務費用已高於目標預算；在不取消必要服務下無解','plans':[]}
    optional=[r for r in rows if r['id'] not in protectids]
    if len(optional)>15:
        raise ToolError('可調整的訂閱超過 15 項，請縮小範圍後再分析')
    if total<=budget:
        return {'status':'already_within_budget','budget_ntd':display(budget),
           'monthly_total_ntd':display(total),'plans':[{'cancel_ids':[], 'cancel_services':[],
           'remaining_monthly_ntd':display(total),'monthly_savings_ntd':0,'cancel_count':0}]}
    candidates=[]
    for k in range(1,len(optional)+1):
        for subset in combinations(optional,k):
            saving=sum((r['_exact'] for r in subset),Decimal(0))
            remaining=total-saving
            if remaining<=budget:
                candidates.append((k,saving,tuple(r['id'] for r in subset),subset,remaining))
        if candidates:break
    candidates.sort(key=lambda x:(x[0],x[1],x[2]))
    plans=[{'cancel_ids':[r['id'] for r in sub],
            'cancel_services':[r['service_name'] for r in sub],
            'remaining_monthly_ntd':display(rem), 'monthly_savings_ntd':display(sav),
            'cancel_count':k} for k,sav,ids,sub,rem in candidates[:5]]
    return {'status':'feasible' if plans else 'infeasible','budget_ntd':display(budget),
        'monthly_total_ntd':display(total),'protected_services':[r['service_name'] for r in protected],
        'plans':plans,'note':'僅是假設取消已記錄訂閱後的月均成本比較；未實際取消任何服務，也未假設可用折扣'}

def validate_recommendation(db_path,user_id,budget_ntd,protected_services,cancel_ids):
    """Independent deterministic check on candidate IDs and user constraints."""
    budget=money(budget_ntd)
    if budget<=0:raise ToolError('預算必須大於 0')
    rows,total=_cost_rows(db_path,user_id)
    protected=_resolve_protected(rows,protected_services)
    if not isinstance(cancel_ids,list) or any(type(x) is not int for x in cancel_ids):
        raise ToolError('cancel_ids 必須為整數清單')
    if len(cancel_ids)!=len(set(cancel_ids)):raise ToolError('cancel_ids 不可重複')
    by_id={r['id']:r for r in rows}
    if any(cid not in by_id for cid in cancel_ids):raise ToolError('方案包含不存在或不屬於目前會員的訂閱 ID')
    protected_ids={r['id'] for r in protected}
    violations=[by_id[i]['service_name'] for i in cancel_ids if i in protected_ids]
    savings=sum((by_id[i]['_exact'] for i in cancel_ids),Decimal(0))
    remaining=total-savings
    return {'valid':not violations and remaining<=budget,'budget_ntd':display(budget),
            'remaining_monthly_ntd':display(remaining), 'monthly_savings_ntd':display(savings),
            'violations':violations, 'meets_budget':remaining<=budget,
            'note':'驗證為唯讀運算，不會真正取消服務'}

TOOL_DEFINITIONS=[
 {'type':'function','function':{'name':'get_subscriptions','description':'讀取目前登入使用者的有效訂閱清單。','parameters':{'type':'object','properties':{},'additionalProperties':False}}},
 {'type':'function','function':{'name':'calculate_subscription_cost','description':'獲取目前登入會員的訂閱月均與年均費用及排序。','parameters':{'type':'object','properties':{},'additionalProperties':False}}},
 {'type':'function','function':{'name':'get_upcoming_payments','description':'查詢未來幾天內即將扣款（續訂）的訂閱、日期與金額。使用者沒說天數時用 7。','parameters':{'type':'object','properties':{'days':{'type':'integer','description':'從今天起算的天數，1 到 60'}},'required':['days'],'additionalProperties':False}}},
 {'type':'function','function':{'name':'analyze_budget','description':'與使用者明確指定的新臺幣月預算比較。','parameters':{'type':'object','properties':{'budget_ntd':{'type':'number','description':'月預算 NTD'}},'required':['budget_ntd'],'additionalProperties':False}}},
 {'type':'function','function':{'name':'optimize_subscription_plan','description':'依月預算與使用者明確確認的不能取消服務做多方案比較。若不知道哪些不能取消，先向使用者詢問，不要呼叫此工具。沒有必要服務時 protected_services 需明確傳 []。','parameters':{'type':'object','properties':{'budget_ntd':{'type':'number'},'protected_services':{'type':'array','items':{'type':'string'}}},'required':['budget_ntd','protected_services'],'additionalProperties':False}}},
 {'type':'function','function':{'name':'validate_recommendation','description':'獨立驗證某個取消組合不會取消必要服務且符合月預算；使用候選方案真實 cancel_ids。','parameters':{'type':'object','properties':{'budget_ntd':{'type':'number'},'protected_services':{'type':'array','items':{'type':'string'}},'cancel_ids':{'type':'array','items':{'type':'integer'}}},'required':['budget_ntd','protected_services','cancel_ids'],'additionalProperties':False}}},
]

def execute_tool(name,args,db_path,user_id):
    """Allow-listed dispatcher. Only read-only tools, no dynamic SQL or arbitrary file access."""
    if not isinstance(args,dict):raise ToolError('工具參數必須為 JSON object')
    tools={'get_subscriptions':(get_subscriptions,()),
       'calculate_subscription_cost':(calculate_subscription_cost,()),
       'get_upcoming_payments':(get_upcoming_payments,('days',)),
       'analyze_budget':(analyze_budget,('budget_ntd',)),
       'optimize_subscription_plan':(optimize_subscription_plan,('budget_ntd','protected_services')),
       'validate_recommendation':(validate_recommendation,('budget_ntd','protected_services','cancel_ids'))}
    if name not in tools:raise ToolError('未授權的工具')
    fn,keys=tools[name]
    if set(args)-set(keys):raise ToolError('包含未允許的工具參數')
    if name in ('get_subscriptions','calculate_subscription_cost') and args:
        raise ToolError('此工具不接受外部參數')
    if any(k not in args for k in keys):
        if name=='optimize_subscription_plan' and 'protected_services' not in args:
            raise ToolError('尚未確認必要服務，請詢問使用者哪些訂閱不能取消')
        raise ToolError('工具缺少必要參數')
    return fn(db_path,user_id,*(args[k] for k in keys))
