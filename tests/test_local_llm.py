"""Local LLM client contract tests: no network, no model required."""
import tests.context  # noqa: F401
import io
import json
import os
import unittest
import urllib.error
from unittest.mock import patch

import llm_client
from agent_tools import TOOL_DEFINITIONS


class FakeOpener:
    def __init__(self, reply): self.reply, self.requests = reply, []
    def open(self, req, timeout=None):
        self.requests.append(req)
        if isinstance(self.reply, Exception): raise self.reply
        return io.BytesIO(json.dumps(self.reply).encode())


def chat_with(reply, messages=None):
    fake = FakeOpener(reply)
    with patch.object(llm_client, '_local_opener', lambda: fake):
        out = llm_client.chat({'messages': messages or [{'role': 'user', 'content': '訂閱清單'}],
                               'tools': TOOL_DEFINITIONS})
    return out, json.loads(fake.requests[0].data), fake.requests[0]


class LocalLLMTests(unittest.TestCase):
    def test_tool_call_is_translated(self):
        out, body, req = chat_with({'message': {'role': 'assistant', 'content': '', 'tool_calls': [
            {'function': {'name': 'get_upcoming_payments', 'arguments': {'days': 7}}}]}})
        call = out['choices'][0]['message']['tool_calls'][0]['function']
        self.assertEqual((call['name'], json.loads(call['arguments'])), ('get_upcoming_payments', {'days': 7}))
        self.assertEqual(len(body['tools']), 6)
        self.assertFalse(body['stream'])
        self.assertTrue(req.full_url.startswith('http://127.0.0.1:11434/api/chat'))

    def test_tool_result_round_trip(self):
        msgs = [{'role': 'user', 'content': 'x'},
                {'role': 'assistant', 'content': None, 'tool_calls': [
                    {'id': 'a', 'function': {'name': 'get_subscriptions', 'arguments': '{}'}}]},
                {'role': 'tool', 'tool_call_id': 'a', 'content': '{"count":0}'}]
        _, body, _ = chat_with({'message': {'content': '完成'}}, msgs)
        self.assertEqual(body['messages'][1]['tool_calls'][0]['function']['arguments'], {})
        self.assertEqual(body['messages'][2]['tool_name'], 'get_subscriptions')

    def test_thinking_text_removed(self):
        out, _, _ = chat_with({'message': {'content': '<think>secret</think>答案'}})
        self.assertEqual(out['choices'][0]['message']['content'], '答案')

    def test_public_hosts_rejected(self):
        for url in ('https://generativelanguage.googleapis.com', 'http://api.openai.com',
                    'http://8.8.8.8:11434', 'https://ollama.com'):
            with self.subTest(url), patch.dict(os.environ, {'OLLAMA_BASE_URL': url}):
                with self.assertRaisesRegex(llm_client.LLMError, '不使用雲端'):
                    llm_client.get_config()

    def test_cloud_model_tags_rejected(self):
        for model in ('gpt-oss:120b-cloud', 'some-model:cloud'):
            with self.subTest(model), patch.dict(os.environ, {'OLLAMA_MODEL': model}):
                with self.assertRaisesRegex(llm_client.LLMError, 'cloud'):
                    llm_client.get_config()

    def test_missing_model_message(self):
        err = urllib.error.HTTPError('u', 404, 'x', {}, io.BytesIO(b'private-debug-data'))
        with self.assertRaisesRegex(llm_client.LLMError, 'ollama pull') as cm:
            chat_with(err)
        self.assertNotIn('private-debug-data', str(cm.exception))

    def test_timeout_message(self):
        with self.assertRaisesRegex(llm_client.LLMError, '逾時'):
            chat_with(TimeoutError())


if __name__ == '__main__': unittest.main()
