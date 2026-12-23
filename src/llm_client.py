"""Local open-weight LLM client (Ollama REST API, standard library only).

The course requires a downloadable open-source model, so this client refuses to
talk to anything but a model server on this machine / private network, and it
refuses Ollama's "cloud" model tags, which would run on a remote service.
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
import urllib.error
import urllib.request
from urllib.parse import urlsplit

DEFAULT_URL = 'http://127.0.0.1:11434'
DEFAULT_MODEL = 'qwen3.5:4b'
LOCAL_NAMES = {'localhost', 'host.containers.internal', 'host.docker.internal', 'ollama'}


class LLMError(Exception):
    """Safe message for users; never contains raw server responses."""


def _local_opener():
    # Ignore HTTP(S)_PROXY so prompts are never relayed through a proxy.
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def is_local_host(host):
    if not host:
        return False
    if host.lower() in LOCAL_NAMES:
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_loopback or (ip.is_private and not ip.is_unspecified)


def get_config():
    """Read and validate configuration on every call so tests can patch the env."""
    url = os.environ.get('OLLAMA_BASE_URL', '').strip().rstrip('/') or DEFAULT_URL
    model = os.environ.get('OLLAMA_MODEL', '').strip() or DEFAULT_MODEL
    parts = urlsplit(url)
    if parts.scheme != 'http' or not is_local_host(parts.hostname):
        raise LLMError('OLLAMA_BASE_URL 必須是本機或私有網路的模型伺服器，本系統不使用雲端 LLM')
    if not re.fullmatch(r'[A-Za-z0-9_./:-]+', model):
        raise LLMError('OLLAMA_MODEL 名稱格式不正確')
    if re.search(r'[:-]cloud$', model):
        raise LLMError('不可使用 Ollama 的 cloud 模型，請改用可下載的開源模型')
    try:
        timeout = float(os.environ.get('OLLAMA_TIMEOUT', '180'))
        num_ctx = int(os.environ.get('OLLAMA_NUM_CTX', '8192'))
    except ValueError as e:
        raise LLMError('OLLAMA_TIMEOUT 或 OLLAMA_NUM_CTX 不是有效數字') from e
    return {'url': url, 'model': model, 'timeout': timeout, 'num_ctx': num_ctx}


def to_ollama_messages(messages):
    """Convert the runtime's dialogue into Ollama /api/chat messages."""
    out, names = [], {}
    for m in messages:
        role = m['role']
        if role in ('system', 'user'):
            out.append({'role': role, 'content': m['content']})
        elif role == 'assistant':
            item = {'role': 'assistant', 'content': m.get('content') or ''}
            calls = []
            for c in m.get('tool_calls') or []:
                names[c['id']] = c['function']['name']
                try:
                    args = json.loads(c['function'].get('arguments') or '{}')
                except ValueError:
                    args = {}
                calls.append({'function': {'name': c['function']['name'],
                                           'arguments': args if isinstance(args, dict) else {}}})
            if calls:
                item['tool_calls'] = calls
            out.append(item)
        elif role == 'tool':
            name = names.get(m['tool_call_id'])
            if not name:
                raise LLMError('工具回覆缺少可匹配的函式名稱')
            out.append({'role': 'tool', 'tool_name': name, 'content': m['content']})
        else:
            raise LLMError('不支援的 LLM 對話角色')
    return out


def chat(payload):
    """Send one turn to the local model; return an OpenAI-like response dict."""
    cfg = get_config()
    timeout = min(cfg['timeout'], payload.get('timeout') or cfg['timeout'])
    body = {'model': cfg['model'], 'messages': to_ollama_messages(payload['messages']),
            'tools': payload.get('tools') or [], 'stream': False, 'think': False,
            'keep_alive': '10m',
            'options': {'temperature': 0, 'seed': 42, 'num_ctx': cfg['num_ctx'], 'num_predict': 1024}}
    req = urllib.request.Request(cfg['url'] + '/api/chat', method='POST',
                                 data=json.dumps(body, ensure_ascii=False).encode('utf-8'),
                                 headers={'Content-Type': 'application/json'})
    try:
        with _local_opener().open(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode('utf-8'))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise LLMError(f"本地模型 {cfg['model']} 尚未下載，請執行：ollama pull {cfg['model']}") from e
        raise LLMError(f'本地模型伺服器錯誤（HTTP {e.code}），可能是記憶體不足或模型不支援工具呼叫') from e
    except TimeoutError as e:
        raise LLMError('本地模型回應逾時，請確認電腦負載或改用較小的模型') from e
    except (urllib.error.URLError, OSError) as e:
        if isinstance(getattr(e, 'reason', None), TimeoutError):
            raise LLMError('本地模型回應逾時，請確認電腦負載或改用較小的模型') from e
        raise LLMError('無法連線到本地模型伺服器（Ollama），請確認 Ollama 已啟動') from e
    except ValueError as e:
        raise LLMError('本地模型伺服器回傳無效 JSON') from e
    try:
        msg = data['message']
        text = re.sub(r'<think>.*?</think>', '', msg.get('content') or '', flags=re.S).strip()
        calls = []
        for i, c in enumerate(msg.get('tool_calls') or []):
            args = c['function'].get('arguments') or {}
            if not isinstance(args, dict):
                raise ValueError('arguments')
            calls.append({'id': f'call_{len(payload["messages"])}_{i}', 'type': 'function',
                          'function': {'name': c['function']['name'],
                                       'arguments': json.dumps(args, ensure_ascii=False)}})
        return {'choices': [{'message': {'role': 'assistant', 'content': text or None,
                                         'tool_calls': calls}}],
                'usage': {'prompt_tokens': data.get('prompt_eval_count', 0),
                          'completion_tokens': data.get('eval_count', 0)}}
    except (KeyError, TypeError, ValueError) as e:
        raise LLMError('本地模型回傳內容不符合預期') from e


def status():
    """Readiness for the UI: is the server up and the model downloaded?"""
    try:
        cfg = get_config()
    except LLMError as e:
        return {'ok': False, 'model': None, 'message': str(e)}
    try:
        with _local_opener().open(cfg['url'] + '/api/tags', timeout=2) as resp:
            names = {m.get('name') for m in json.loads(resp.read().decode('utf-8')).get('models', [])}
    except (OSError, ValueError, AttributeError):
        return {'ok': False, 'model': cfg['model'], 'message': '無法連線到 Ollama，請先啟動模型伺服器'}
    wanted = cfg['model'] if ':' in cfg['model'] else cfg['model'] + ':latest'
    if wanted not in names:
        return {'ok': False, 'model': cfg['model'], 'message': f"模型尚未下載：ollama pull {cfg['model']}"}
    return {'ok': True, 'model': cfg['model'], 'message': '本地模型已就緒'}
