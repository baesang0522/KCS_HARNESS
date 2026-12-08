import json
import unittest
from unittest.mock import patch

import httpx
from langchain_core.messages import HumanMessage
from openai import AsyncOpenAI

from agents.request_graph import run_request_graph
from runtime import create_runtime
from services.errors import ModelProcessingError, TOOL_SETTINGS_ERROR
from settings import Settings


class ChatToolChoiceTests(unittest.IsolatedAsyncioTestCase):
    async def run_chat(self, environment, provider, expected_choice, *, text_only=False):
        settings = Settings(environment=environment, llm=dict(
            provider=provider, model='test', base_url='http://model.test/v1'))
        with patch('runtime.load_settings', return_value=settings):
            runtime = create_runtime()

        def respond(request):
            body = json.loads(request.content)
            tools = {tool['function']['name'] for tool in body['tools']}
            self.assertTrue({'ask_user', 'preprocess', 'read_pdf_source'} <= tools)
            self.assertEqual(len(body['messages']), 3)
            self.assertIs(body['parallel_tool_calls'], False)
            if provider == 'ninfer' and body['tool_choice'] == 'required':
                return httpx.Response(400, json={'error': {'message': 'invalid prompt'}})
            self.assertEqual(body['tool_choice'], expected_choice)
            if text_only:
                message = {'role': 'assistant', 'content': '셀을 변경했어.'}
            else:
                function = {'name': 'ask_user', 'arguments': json.dumps({'question': '어느 열을 정제할까?'})}
                message = {'role': 'assistant', 'content': None, 'tool_calls': [
                    {'id': 'call-1', 'type': 'function', 'function': function},
                ]}
            return httpx.Response(200, json={
                'id': 'reply', 'object': 'chat.completion', 'created': 0, 'model': 'test',
                'choices': [{'index': 0, 'message': message, 'finish_reason': 'stop' if text_only else 'tool_calls'}],
            })

        context = {'workspace': {'columns': []}, 'investigation': {'documents': [
            {'document_id': 'doc', 'filename': 'test.pdf'}]}}
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            async with AsyncOpenAI(base_url=settings.llm.base_url, api_key='test', http_client=http) as client:
                runtime.model.async_client = client.chat.completions
                return await run_request_graph(runtime, [HumanMessage(content='열 정제')], context,
                                               pdf_documents={'doc': object()})

    async def test_multiple_tools_execute_with_the_profile_choice(self):
        for environment, provider, choice in (
            ('internal', 'ninfer', 'auto'),
            ('internal', 'openai_compatible', 'required'),
            ('external', 'openai_compatible', 'required'),
            ('external-sj', 'openai_compatible', 'required'),
        ):
            with self.subTest(environment=environment, provider=provider):
                decision = await self.run_chat(environment, provider, choice)
                self.assertEqual(decision['intent'], 'clarify')
                self.assertEqual(decision['answer'], '어느 열을 정제할까?')

    async def test_ninfer_text_only_reply_cannot_complete_a_change(self):
        with self.assertRaisesRegex(ModelProcessingError, TOOL_SETTINGS_ERROR):
            await self.run_chat('internal', 'ninfer', 'auto', text_only=True)
