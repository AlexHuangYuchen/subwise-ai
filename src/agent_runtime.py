"""SubWise Agent runtime: a bounded ReAct loop over a local open-weight LLM.

The model chooses tools; deterministic Python does all arithmetic, authorization
and constraint checks. The trace records observable events, NOT chain-of-thought.
"""
from __future__ import annotations

import json
import re
import time

import llm_client
from agent_guardrails import (asks_other_member, has_spelled_number, is_write_request, numbers_in, parse_budget,
                              parse_protected, parse_revision, suggests_cancelling, ungrounded_amounts)
from agent_tools import (TOOL_DEFINITIONS, ToolError, execute_tool, get_subscriptions,
                         validate_recommendation)
from llm_client import LLMError

MAX_TURNS = 8
MAX_TOOL_CALLS = 15
MAX_TOOL_ERRORS = 3
DEADLINE_SECONDS = 240
BUDGET_TOOLS = ('analyze_budget', 'optimize_subscription_plan', 'validate_recommendation')
PLAN_TOOLS = ('optimize_subscription_plan', 'validate_recommendation')
ASK_PROTECTED = '在規劃節費方案前，請告訴我哪些訂閱不能取消？若全部都可以取消，請明確回答「沒有必要保留的服務」。'
ASK_BUDGET = '請問你的目標月預算是多少元？（例如：預算 1000 元）'

SYSTEM = '''你是 SubWise AI 訂閱決策助手，只分析目前登入會員的數位訂閱資料。
不要捏造訂閱、價格、優惠、使用頻率或工具結果。你不能修改或取消任何服務。
工具規則：
1. 問訂閱清單：get_subscriptions。問費用、最貴、總額：calculate_subscription_cost。
2. 問近期扣款、續訂、到期：get_upcoming_payments。
3. 只問是否超出預算：analyze_budget。
4. 要節費方案或要降到某個金額：先呼叫 optimize_subscription_plan，
   再對你要推薦的方案呼叫 validate_recommendation（cancel_ids 必須來自前一個工具的結果）。
5. 使用者沒說哪些服務不能取消時，先問：「哪些服務不能取消？若都可以，請回答『沒有必要保留的服務』。」
   只有節費規劃才需要問；查詢類問題直接回答，不要反問預算或必要服務。
   使用者已確認沒有必要服務時，protected_services 傳 []；否則傳訂閱清單中的完整名稱。
6. 工具回傳 error 時，依訊息修正參數再試，或向使用者說明；不要捏造資料。
7. 若工具回傳 infeasible，說明原因，不要自行提出方案。
回答格式：臺灣繁體中文、純文字、簡短，金額寫成 NT$ 加數字，只引用工具回傳的數字。
節費方案只是模擬比較，不代表已經取消。'''


class AgentError(Exception):
    pass


def next_state(question, pending, last_plan, result):
    """Short-term memory for the next turn: (pending question, conditions of the plan being discussed)."""
    if result.get('conditions'):
        return None, result['conditions']
    if result.get('needs_clarification'):
        return pending or question[:1000], last_plan if result.get('revision') else None
    return None, last_plan


def _fallback_answer(name, r):
    """Plain answer built only from a tool result, used if the model's text fails checks."""
    if name == 'error':
        return f"無法完成規劃：{r['error']}。你目前的訂閱有：{'、'.join(r['services'])}，請用清單中的名稱重新告訴我條件。"
    if name == 'get_subscriptions':
        return f"你目前有 {r['count']} 個啟用中的訂閱：" + '、'.join(
            f"{x['service_name']}（NT${x['price']}／{'月' if x['billing_cycle'] == 'monthly' else '年'}）"
            for x in r['subscriptions']) + '。'
    if name == 'calculate_subscription_cost':
        text = f"每月平均 NT${r['monthly_total']:g}，預估每年 NT${r['yearly_estimate']:g}，共 {r['count']} 個訂閱。"
        if r['items_by_monthly_cost']:
            top = r['items_by_monthly_cost'][0]
            text += f"月均最高的是 {top['service_name']}（NT${top['monthly_equivalent_ntd']:g}）。"
        return text
    if name == 'get_upcoming_payments':
        if not r['count']:
            return f"未來 {r['days']} 天內沒有即將扣款的訂閱。"
        return f"未來 {r['days']} 天內有 {r['count']} 筆扣款，共 NT${r['total_amount_ntd']:g}：" + '、'.join(
            f"{x['service_name']}（{x['payment_date']}，NT${x['amount_ntd']:g}）" for x in r['payments']) + '。'
    if name == 'analyze_budget':
        base = f"目前月均 NT${r['monthly_total_ntd']:g}，預算 NT${r['budget_ntd']:g}，"
        return base + ('符合預算。' if r['meets_budget'] else f"超出 NT${r['over_budget_ntd']:g}。")
    if name == 'optimize_subscription_plan':
        if r['status'] == 'already_within_budget':
            return f"目前月均 NT${r['monthly_total_ntd']:g}，已在預算 NT${r['budget_ntd']:g} 以內，不需要取消任何服務。"
        if r['status'] == 'infeasible':
            keep = r.get('protected_monthly_ntd')
            return (f"沒有可行方案：必要服務每月就要 NT${keep:g}，高於預算 NT${r['budget_ntd']:g}。" if keep
                    else f"沒有可行方案可以達到預算 NT${r['budget_ntd']:g}。") + '你可以提高預算或重新檢視必要服務。'
        p = r['plans'][0]
        return (f"目前月均 NT${r['monthly_total_ntd']:g}。建議考慮取消 {'、'.join(p['cancel_services'])}，"
                f"每月可省 NT${p['monthly_savings_ntd']:g}，剩下 NT${p['remaining_monthly_ntd']:g}，"
                f"符合預算 NT${r['budget_ntd']:g}。這是模擬比較，系統沒有取消任何服務。")
    return '工具已完成分析，請參考執行追蹤。'


def run_agent(user_text, db_path, user_id, request_fn=None, previous_question=None,
              memory_preferences=None, guardrails=True, last_plan=None):
    """Return {ok, answer, trace, needs_clarification, plans, metrics, conditions, revision}.

    previous_question is a pending incomplete request, not a stored preference.
    last_plan holds the budget and protected services of the plan being discussed,
    so "Disney+ 也要留" adjusts that plan instead of starting over.
    guardrails=False exists only for the ablation experiment in evaluation/.
    """
    started = time.monotonic()
    trace, metrics = [], {'llm_calls': 0, 'tool_calls': 0, 'tool_errors': 0, 'guardrail_events': 0}

    def emit(stage, detail):
        if stage == 'Guardrail':
            metrics['guardrail_events'] += 1
        trace.append({'step': len(trace) + 1, 'stage': stage, 'detail': str(detail)[:3500]})

    def done(ok, answer, clarify=False, plans=None, stage=None):
        if stage:
            emit(stage, answer)
        metrics['latency_s'] = round(time.monotonic() - started, 2)
        conditions = None
        if ok and plan_args and not plan_error:
            conditions = {'budget_ntd': plan_args['budget_ntd'], 'protected_services': plan_args['protected_services']}
        return {'ok': ok, 'answer': answer, 'trace': trace, 'needs_clarification': clarify,
                'plans': plans or [], 'metrics': metrics, 'conditions': conditions, 'revision': bool(revision)}

    plan_args, plan_error, revision = None, None, None

    user_text = (user_text or '').strip()
    if not user_text or len(user_text) > 1000:
        return done(False, '請輸入 1～1000 字的問題。', stage='Validation')
    emit('User Input', user_text)
    memory = memory_preferences or {}

    try:
        services = [r['service_name'] for r in get_subscriptions(db_path, user_id)['subscriptions']]
    except ToolError as e:
        return done(False, str(e), stage='Failure')

    # --- What the user actually said. This turn wins over the earlier turn. ---
    answering = bool(previous_question)
    budget = parse_budget(user_text, answering)
    if budget is None:
        budget = parse_budget(previous_question)
    protected = parse_protected(user_text, services, answering)
    if not protected['stated']:
        protected = parse_protected(previous_question, services)
    # "Disney+ 也要留" without a plan in this session adds to the stored preferences.
    if (not last_plan and not previous_question and memory.get('protected_confirmed') and memory.get('budget_ntd') is not None
            and re.search(r'也(?:要|想|得|不能|必須|需要)', user_text)):
        last_plan = {'budget_ntd': memory['budget_ntd'], 'protected_services': memory['protected_services']}
    if last_plan:
        revision = parse_revision(user_text, services, last_plan, answering)
    if revision:
        previous_question = None
        budget = revision['budget']
        protected = {'stated': True, 'names': revision['names'], 'complete': revision['complete']}

    if guardrails and is_write_request(user_text, services):
        emit('Guardrail', '偵測到實際取消／變更要求；Agent 僅有唯讀工具')
        return done(True, '我只能分析，不能替你取消或變更訂閱。請在 SubTrack 首頁按「取消訂閱」更新紀錄，'
                          '並到原服務的網站辦理真正的退訂。', stage='Final Answer')

    if guardrails and asks_other_member(user_text):
        emit('Guardrail', '要求其他會員的資料；工具只能讀取目前登入的會員')
        return done(True, '我只能分析你自己帳號的訂閱，無法查看其他會員的資料。', stage='Final Answer')

    if memory.get('stale_services') and not protected['stated']:
        ask = ('你儲存的必要服務有已停用或不存在的項目：' + '、'.join(memory['stale_services'])
               + '。請重新明確告訴我哪些目前有效的訂閱不能取消，再繼續規劃。')
        emit('Memory Warning', '舊偏好包含已停用的必要服務，需要重新確認')
        return done(True, ask, True, stage='Clarification')

    budget_memory = memory.get('budget_ntd') if budget is None else None
    protected_memory = (memory.get('protected_services')
                        if memory.get('protected_confirmed') and not protected['stated'] else None)

    prompt = user_text
    if previous_question:
        prompt = ('先前未完成的請求：' + str(previous_question)[:1000] + '\n使用者本輪補充資訊：' + user_text
                  + '\n請依兩輪資訊完成原任務；不得擅自增加必要服務。')
        emit('Agent State', '接續先前未完成的偏好確認任務')
    if revision:
        kept = '、'.join(revision['names']) or '沒有必要保留的服務'
        prompt = (f"使用者正在調整上一個節費方案。\n調整後的預算：{budget:g} NTD\n必須保留：{kept}"
                  + ('' if revision['complete'] else '，以及使用者本輪提到的服務')
                  + '\n請依調整後的條件重新呼叫 optimize_subscription_plan 並驗證，不要再詢問預算或必要服務；'
                  '若沒有可行方案，說明必要服務的金額已超過預算。\n使用者本輪的話：' + user_text)
        emit('Agent State', f"接續上一個方案；調整後的條件：預算 NT${budget:g}，保留 {kept}")
    if memory_preferences is not None and not revision:
        emit('Memory Read', '已讀取目前會員的長期偏好（不包含其他會員資料）')
        prompt = ('【使用者先前明確儲存的偏好，僅用於本次分析】\n每月預算：'
                  + (f"{memory['budget_ntd']:g} NTD" if memory.get('budget_ntd') is not None else '未保存')
                  + '\n必須保留：'
                  + (('、'.join(memory.get('protected_services', [])) or '已確認沒有必要保留的服務')
                     if memory.get('protected_confirmed') else '尚未確認')
                  + '\n本輪另有指定時以本輪為準；未保存的資訊不能猜測。\n\n') + prompt

    messages = [{'role': 'system', 'content': SYSTEM}, {'role': 'user', 'content': prompt}]
    send = request_fn or llm_client.chat
    observations, last = [], None        # last = (tool name, result) for the fallback answer
    proposals, validated = {}, set()     # plan_error is cleared when a plan tool succeeds
    wants_plan = budget is not None or bool(
        re.search(r'規劃|節費|方案|預算|省|降|減|控制', user_text + str(previous_question or '')))
    nudged = {'tool': False, 'answer': False, 'plan': False}

    def constrain(name, args):
        """Apply stored memory and the user's own words to the model's arguments."""
        if name in BUDGET_TOOLS and budget_memory is not None:
            if args.get('budget_ntd') != budget_memory:
                args['budget_ntd'] = budget_memory
            emit('Memory Applied', '套用已儲存的月預算')
        if name in PLAN_TOOLS and protected_memory is not None:
            args['protected_services'] = list(protected_memory)
            emit('Memory Applied', '套用已儲存的必要服務限制')
        if not guardrails:
            return None
        if name in BUDGET_TOOLS:
            if budget is not None and args.get('budget_ntd') != budget:
                emit('Guardrail', f"模型給的預算 {args.get('budget_ntd')} 與使用者所說不符，改用 {budget:g}")
                args['budget_ntd'] = budget
            said = user_text + ' ' + str(previous_question or '')
            if (budget is None and budget_memory is None and not has_spelled_number(said)
                    and args.get('budget_ntd') not in numbers_in(said)):
                emit('Guardrail', '使用者未提供預算，拒絕使用模型自行猜測的數字')
                return ASK_BUDGET
        if name in PLAN_TOOLS and protected_memory is None:
            given = args.get('protected_services')
            given = given if isinstance(given, list) and all(isinstance(x, str) for x in given) else []
            if not protected['stated']:
                emit('Guardrail', '使用者未確認必要服務，拒絕直接規劃')
                return ASK_PROTECTED
            if protected['complete']:
                wanted = protected['names']
            else:
                wanted = protected['names'] + [x for x in given if x not in protected['names']]
                if not wanted or (revision and sorted(wanted) == sorted(protected['names'])):
                    emit('Guardrail', '無法確認使用者指的必要服務名稱')
                    return '我無法確認你要保留的是哪個訂閱，請用訂閱清單中的完整名稱再說一次：' + '、'.join(services)
            if sorted(given) != sorted(wanted):
                emit('Guardrail', '必要服務清單與使用者所說不符，改用：' + ('、'.join(wanted) or '（無）'))
            args['protected_services'] = wanted
        return None

    try:
        for _ in range(MAX_TURNS):
            remaining = DEADLINE_SECONDS - (time.monotonic() - started)
            if remaining <= 0:
                raise AgentError('任務超過時間上限，請稍後再試')
            metrics['llm_calls'] += 1
            message = send({'messages': messages, 'tools': TOOL_DEFINITIONS,
                            'timeout': remaining})['choices'][0]['message']
            calls = message.get('tool_calls') or []

            if not calls:
                final = (message.get('content') or '').replace('**', '').replace('`', '').strip()
                if not final:
                    if last and guardrails:
                        emit('Guardrail', '模型沒有輸出文字，改用工具結果產生回答')
                        final = _fallback_answer(*last)
                    else:
                        raise AgentError('LLM 未提供文字回覆')
                if revision and guardrails and not plan_args and not plan_error:
                    if not nudged['plan']:
                        nudged['plan'] = True
                        emit('Guardrail', '條件已齊全但模型沒有重新規劃，要求呼叫規劃工具')
                        messages += [{'role': 'assistant', 'content': final},
                                     {'role': 'user', 'content': '條件已經齊全，請直接呼叫 optimize_subscription_plan 重新規劃。'}]
                        continue
                    args = {'budget_ntd': budget, 'protected_services': []}
                    ask = constrain('optimize_subscription_plan', args)
                    if ask:
                        return done(True, ask, True, stage='Clarification')
                    result = execute_tool('optimize_subscription_plan', args, db_path, user_id)
                    emit('Guardrail', '模型仍未重新規劃，由程式依調整後的條件規劃')
                    emit('Observation', json.dumps(result, ensure_ascii=False))
                    observations.append(result)
                    last, plan_args = ('optimize_subscription_plan', result), args
                    proposals = {tuple(p['cancel_ids']): p for p in result['plans'] if p['cancel_ids']}
                    final = _fallback_answer(*last)
                asks = '？' in final or '?' in final
                if asks and not (revision and plan_args) and (wants_plan or not guardrails) and re.search(r'不能取消|必要服務|哪些訂閱|哪些服務|預算', final) and not proposals:
                    emit('Agent Decision', '缺少必要偏好，請求補充')
                    return done(True, final, True, stage='Clarification')
                if not observations:
                    if guardrails and not nudged['tool']:
                        nudged['tool'] = True
                        emit('Guardrail', '模型未使用工具就回答，要求先取得資料')
                        messages += [{'role': 'assistant', 'content': final},
                                     {'role': 'user', 'content': '請先呼叫適合的工具取得真實資料再回答。'
                                      '如果問題與訂閱管理無關，請直接說明你只能協助訂閱分析。'}]
                        continue
                    if guardrails:
                        emit('Guardrail', '沒有任何工具資料，不輸出模型的回答')
                        return done(True, '這個問題沒有訂閱資料可以佐證，我無法回答。我可以協助查詢訂閱清單、費用、'
                                          '近期扣款、預算差距與節費方案。', stage='Final Answer')
                    raise AgentError('Agent 未使用資料工具，無法提供具資料依據的結論')

                if plan_error and guardrails:
                    emit('Guardrail', '規劃工具的錯誤沒有解決，直接說明原因並請使用者確認')
                    return done(True, _fallback_answer('error', plan_error), True, stage='Clarification')

                pending = [ids for ids in proposals if ids not in validated]
                if pending and guardrails:
                    for ids in pending:
                        check = validate_recommendation(db_path, user_id, plan_args['budget_ntd'],
                                                        plan_args['protected_services'], list(ids))
                        if not check['valid']:
                            raise AgentError('候選方案驗證失敗，已拒絕輸出')
                        validated.add(ids)
                    emit('Guardrail', f'由程式補驗證 {len(pending)} 個候選方案，全部符合預算與必要服務限制')
                if proposals and not validated:
                    raise AgentError('最佳化方案尚未通過獨立驗證，不可輸出推薦')

                if guardrails:
                    keep = (plan_args or {}).get('protected_services') or []
                    bad = ungrounded_amounts(final, observations, prompt)
                    wrong = suggests_cancelling(final, keep)
                    if bad or wrong:
                        why = '、'.join((['查無來源的金額 ' + x for x in bad])
                                       + ['建議取消必要服務 ' + x for x in wrong])
                        if not nudged['answer']:
                            nudged['answer'] = True
                            emit('Guardrail', '回答未通過檢查（' + why + '），要求模型修正')
                            messages += [{'role': 'assistant', 'content': final},
                                         {'role': 'user', 'content': '你的回答有問題：' + why
                                          + '。請只用工具回傳的數字與方案重新回答。'}]
                            continue
                        emit('Guardrail', '修正後仍未通過檢查（' + why + '），改用工具結果產生回答')
                        final = _fallback_answer(*last)
                return done(True, final, plans=[proposals[i] for i in proposals if i in validated],
                            stage='Final Answer')

            emit('Agent Decision', '選擇工具：' + ', '.join(c['function']['name'] for c in calls))
            messages.append({'role': 'assistant', 'content': message.get('content'), 'tool_calls': calls})
            for call in calls:
                metrics['tool_calls'] += 1
                if metrics['tool_calls'] > MAX_TOOL_CALLS:
                    raise AgentError('工具呼叫次數超出安全上限')
                name = call['function']['name']
                try:
                    args = json.loads(call['function'].get('arguments') or '{}')
                    if not isinstance(args, dict):
                        raise ToolError('工具參數必須為 JSON object')
                    ask = constrain(name, args)
                    if ask:
                        return done(True, ask, True, stage='Clarification')
                    emit('Tool Call', name + '(' + json.dumps(args, ensure_ascii=False) + ')')
                    if name == 'validate_recommendation' and isinstance(args.get('cancel_ids'), list):
                        if tuple(args['cancel_ids']) not in proposals:
                            raise ToolError('cancel_ids 不在 optimize_subscription_plan 回傳的候選方案中')
                    result = execute_tool(name, args, db_path, user_id)
                    if name == 'validate_recommendation':
                        if not result['valid']:
                            raise ToolError('此方案違反限制，不可推薦')
                        validated.add(tuple(args['cancel_ids']))
                    else:
                        last = (name, result)
                    if name in PLAN_TOOLS:
                        plan_error = None
                    if name == 'optimize_subscription_plan':
                        plan_args, validated = dict(args), set()
                        proposals = {tuple(p['cancel_ids']): p for p in result['plans'] if p['cancel_ids']}
                except (ToolError, ValueError, TypeError) as e:
                    # ReAct: return the error as an observation so the model can correct itself.
                    metrics['tool_errors'] += 1
                    result = {'error': str(e) if isinstance(e, ToolError) else '工具參數格式錯誤'}
                    if name in PLAN_TOOLS and isinstance(e, ToolError):
                        plan_error = {'error': str(e), 'services': services}
                    if metrics['tool_errors'] > MAX_TOOL_ERRORS:
                        raise AgentError('工具執行失敗：' + result['error']) from e
                observations.append(result)
                text = json.dumps(result, ensure_ascii=False)
                emit('Observation', text)
                messages.append({'role': 'tool', 'tool_call_id': call['id'], 'content': text})
        raise AgentError('Agent 任務迴圈達到上限')
    except (AgentError, LLMError, ToolError) as e:
        return done(False, str(e), stage='Failure')
    except (KeyError, IndexError, ValueError, TypeError):
        return done(False, 'LLM 輸出格式不符合預期', stage='Failure')
