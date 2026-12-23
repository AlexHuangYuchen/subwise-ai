"""Deterministic guardrails around the local LLM.

A 4B-class model may drop a constraint, invent a budget or misquote a number.
These helpers read the user's own words and the tool results, so the runtime can
correct or reject such output instead of trusting the model.
"""
from __future__ import annotations

import re

PROTECT = re.compile(r'不能取消|不可取消|不可以取消|不要取消|不想取消|別取消|不能動|必須保留|必須留|要保留|想保留|一定要留|必要服務')
FREE_ALL = re.compile(r'沒有(?:任何)?(?:必要|必須|需要|一定)?(?:要)?(?:保留|不能取消|不可取消)|(?:全部|全都|都|皆)(?:可以|可|能)取消')
QUESTION = re.compile(r'哪些|哪個|什麼|嗎|？|\?')
BUDGET_WORD = r'(?:預算|控制在|控制到|降到|降至|降為|壓到|低於|不超過|上限)'
BUDGET = re.compile(BUDGET_WORD + r'[^\d\n，,。；;]{0,12}(?:NT\$|NTD|\$)?\s*(\d[\d,]*(?:\.\d+)?)')
BUDGET_TAIL = re.compile(r'(\d[\d,]*(?:\.\d+)?)\s*(?:元|塊)?\s*(?:以內|以下|之內)')
CN_DIGIT = re.compile(r'[一二兩三四五六七八九十]+[百千萬]')
CONNECT = re.compile(r'[\s、和及與跟還有以都也請我的是為「」"\']+')


def _num(text):
    return float(text.replace(',', ''))


def parse_budget(text, answering=False):
    """Latest budget the user stated; None if none is written with digits."""
    hits = [(m.start(), _num(m.group(1))) for p in (BUDGET, BUDGET_TAIL) for m in p.finditer(text or '')]
    if hits:
        return max(hits)[1]
    if answering:
        m = re.fullmatch(r'\s*(?:NT\$|\$)?\s*(\d[\d,]*(?:\.\d+)?)\s*(?:元|塊)?[。！!\s]*', text or '')
        if m:
            return _num(m.group(1))
    return None


def _names_in(text, services):
    found, rest = [], text
    for name in sorted(set(services), key=len, reverse=True):
        pat = re.compile(re.escape(name), re.I)
        if pat.search(rest):
            found.append(name)
            rest = pat.sub(' ', rest)
    return found, rest


def parse_protected(text, services, answering=False):
    """Read which services the user said must stay.

    Returns {'stated': bool, 'names': [...], 'complete': bool}.
    stated   - the user addressed the topic at all
    complete - every word of the statement was understood, so names is exact
    """
    names, stated, complete, free = [], False, True, False
    carry = []
    for clause in re.split(r'[，,。；;！!\n]', text or ''):
        clause = clause.strip()
        if not clause:
            continue
        found, rest = _names_in(clause, services)
        if QUESTION.search(clause) and not found:
            carry = []
            continue
        exception = re.search(r'除了|除', clause) and re.search(r'其他|其它|其餘|外', clause)
        if FREE_ALL.search(clause) and not exception and not PROTECT.search(FREE_ALL.sub('', clause)):
            if not re.search(r'其他|其它|其餘', clause) and not found:
                stated = free = True
            carry = []
            continue
        if exception or PROTECT.search(clause):
            stated = True
            names += carry + found
            left = re.sub(r'除了|除|以外|之外|外|其他|其它|其餘|服務|訂閱|可以|可|能|取消|但是|但|不過|而且|這次|必須|一定|絕對', '',
                          PROTECT.sub('', rest))
            if CONNECT.sub('', left) or not (carry + found):
                complete = False
            carry = []
        elif found and not CONNECT.sub('', rest):
            carry += found          # "ChatGPT，Google Drive 都不能取消"
        else:
            carry = []
    if not stated and answering:    # bare reply to "哪些服務不能取消？"
        found, rest = _names_in(text or '', services)
        if found:
            return {'stated': True, 'names': sorted(set(found)), 'complete': True}
        if re.fullmatch(r'\s*(?:都)?(?:沒有|無|都可以)[。！!\s]*', text or ''):
            return {'stated': True, 'names': [], 'complete': True}
    if free and not names:
        return {'stated': True, 'names': [], 'complete': True}
    return {'stated': stated, 'names': sorted(set(names)), 'complete': complete}


def numbers_in(text):
    return {_num(x) for x in re.findall(r'\d[\d,]*(?:\.\d+)?', text or '')}


def has_spelled_number(text):
    return bool(CN_DIGIT.search(text or ''))


def is_write_request(text, services):
    """'幫我取消 Netflix' asks for a real change, which this Agent never performs."""
    if parse_budget(text) is not None or PROTECT.search(text or ''):
        return False
    m = re.search(r'(?:幫我|替我|請|直接|立刻|馬上)[^，。？?]{0,8}(?:取消|退訂|刪除|停用|停掉|續訂)([^，。？?]*)', text or '')
    if m and _names_in(m.group(1), services)[0]:
        return True
    m = re.search(r'(?:幫我|替我|請|直接|立刻|馬上)[^，。？?]{0,4}[把將]([^，。？?]+?)(?:取消|退訂|刪除|停用|停掉|續訂)', text or '')
    return bool(m and _names_in(m.group(1), services)[0])


OTHER_MEMBER = re.compile(r'user_?id|(?:別人|他人|(?:其他|其它|別的|另一個|另一位)(?:會員|使用者|用戶|帳號|人))[^，。？?]{0,8}(?:訂閱|資料|帳單|花|費)', re.I)


def asks_other_member(text):
    """The tools can only read the logged-in member, so say so instead of relabelling their data."""
    return bool(OTHER_MEMBER.search(text or ''))


def collect_numbers(value, out=None):
    out = set() if out is None else out
    if isinstance(value, dict):
        for v in value.values():
            collect_numbers(v, out)
    elif isinstance(value, list):
        for v in value:
            collect_numbers(v, out)
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        out.add(round(float(value), 2))
    return out


MONEY = re.compile(r'(?:NT\$|NTD|\$)\s*(\d[\d,]*(?:\.\d+)?)|(\d[\d,]*(?:\.\d+)?)\s*(?:元|NTD|塊)')


def ungrounded_amounts(answer, observations, user_text):
    """Money amounts in the answer that no tool returned and the user never said."""
    known = collect_numbers(observations)
    known |= {round(_num(x), 2) for x in re.findall(r'\d[\d,]*(?:\.\d+)?', user_text or '')}
    allowed = known | {round(n * 12, 2) for n in known}
    for o in observations:      # "超出 NT$590" is a legitimate total - budget difference
        if 'monthly_total_ntd' in o and 'budget_ntd' in o:
            allowed.add(abs(o['monthly_total_ntd'] - o['budget_ntd']))
        if 'budget_ntd' in o:   # "距離預算還有 NT$10"
            left = [p['remaining_monthly_ntd'] for p in o.get('plans', [])] + [o.get('remaining_monthly_ntd')]
            allowed |= {abs(o['budget_ntd'] - x) for x in left if x is not None}
        subs = o.get('subscriptions')
        if subs and all(s['billing_cycle'] == 'monthly' for s in subs):
            allowed |= {sum(s['price'] for s in subs), 12 * sum(s['price'] for s in subs)}
    bad = []
    for m in MONEY.finditer(answer or ''):
        n = _num(m.group(1) or m.group(2))
        if not any(abs(n - a) <= 0.5 for a in allowed):
            bad.append(m.group(0).strip())
    return bad


def suggests_cancelling(answer, protected):
    """Protected services the answer proposes to cancel."""
    bad = []
    for name in protected:
        for m in re.finditer(r'(?:取消|停用|停掉)([^，。；\n]{0,40}?)' + re.escape(name), answer or '', re.I):
            before = (answer[max(0, m.start() - 12):m.start()] + m.group(1))
            if not re.search(r'不|無|勿|別|非|保留|未|後|除', before):
                bad.append(name)
                break
    return bad
