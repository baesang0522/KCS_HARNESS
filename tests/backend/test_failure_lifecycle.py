import asyncio
import copy
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from langchain_core.messages import AIMessage

from agents.request_graph import run_request_graph
from agents.request_router import RequestDecision
from repositories.conversation_repository import MemoryConversationRepository
from services.chat.service import process_chat
from services.errors import ServiceError


class FailureLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_chat_failures_release_request_and_preserve_state_for_next_request(self):
        for error, message in [(ConnectionError('secret'), '연결'),
                               (TimeoutError('secret'), '시간'),
                               (RuntimeError('secret'), '내부 오류'),
                               (ValueError('secret'), '내부 오류')]:
            with self.subTest(error=type(error).__name__):
                repo = MemoryConversationRepository()
                cid = await repo.create()
                conversation = repo._conversations[cid]
                conversation.workflow.pending_intent = '이전 작업'
                conversation.investigation.goal = '사용자가 수정한 조사'
                before = copy.deepcopy(conversation.investigation)
                rid = str(uuid4())
                args = dict(runtime=None, repository=repo, formula_jobs={}, operation_jobs={},
                            conversation_id=cid, request_id=rid, message='새 요청')
                with patch('services.chat.service.route_request', AsyncMock(side_effect=error)):
                    with self.assertRaises(ServiceError) as caught:
                        async with repo.request(cid, rid):
                            await process_chat(**args)
                self.assertIn(message, str(caught.exception))
                self.assertNotIn('secret', str(caught.exception))
                self.assertEqual(conversation.active_requests, {})
                self.assertFalse(conversation.lock.locked())
                self.assertEqual(conversation.turns, [])
                self.assertEqual(conversation.investigation, before)
                self.assertEqual(conversation.workflow.pending_intent, '이전 작업')
                with patch('services.chat.service.route_request', AsyncMock(return_value=(
                        RequestDecision(intent='clarify', answer='어느 열을 비교할까?'), []))):
                    async with repo.request(cid, rid):
                        result = await process_chat(**args)
                self.assertEqual(result['answer'], '어느 열을 비교할까?')
                self.assertEqual(len(conversation.turns), 1)

    async def test_missing_tool_is_a_failure_not_a_successful_clarification(self):
        model = SimpleNamespace(ainvoke=AsyncMock(return_value=AIMessage(content='no tool')))
        runtime = SimpleNamespace(model=SimpleNamespace(bind_tools=lambda *a, **k: model), tools_prompt='test')
        with self.assertRaises(ServiceError):
            await run_request_graph(runtime, [], {})

    async def test_cancellation_is_not_an_internal_error(self):
        repo = MemoryConversationRepository()
        cid = await repo.create()
        with patch('services.chat.service.route_request', AsyncMock(side_effect=asyncio.CancelledError)):
            with self.assertRaises(asyncio.CancelledError):
                async with repo.request(cid, 'cancel'):
                    await process_chat(runtime=None, repository=repo, formula_jobs={}, operation_jobs={},
                                       conversation_id=cid, request_id='cancel', message='요청')
        self.assertEqual(repo._conversations[cid].active_requests, {})
        self.assertEqual(repo._conversations[cid].turns, [])

    async def test_chat_api_records_failed_model_call_and_accepts_next_clarification(self):
        import httpx
        from fastapi import FastAPI
        from api.chat import router
        from api.errors import service_error_response
        from openai import APIConnectionError, APITimeoutError, APIStatusError

        request = httpx.Request('POST', 'http://model.test')
        cases = [APIConnectionError(request=request), APITimeoutError(request=request),
                 APIStatusError('private credentials', response=httpx.Response(401, request=request), body=None),
                 RuntimeError('private stack'), AIMessage(content='no tool'),
                 AIMessage(content='', invalid_tool_calls=[dict(name='ask_user', args='{', id='bad', error='bad json')]),
                 AIMessage(content='', tool_calls=[dict(name='ask_user', args={'question':'열?'}, id=str(i)) for i in range(2)])]
        for failure in cases:
            app = FastAPI()
            app.include_router(router)
            app.add_exception_handler(ServiceError, service_error_response)
            repo = app.state.conversations = MemoryConversationRepository()
            cid = await repo.create()
            app.state.operation_jobs, app.state.formula_jobs = {}, {}
            model = SimpleNamespace(ainvoke=AsyncMock(side_effect=[failure, AIMessage(content='', tool_calls=[
                dict(name='ask_user', args={'question':'어느 열을 비교할까?'}, id='next')])]))
            app.state.runtime = SimpleNamespace(model=SimpleNamespace(bind_tools=lambda *a, **k:model), tools_prompt='test')
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
                rid = str(uuid4())
                with patch('api.chat.log_chat') as log:
                    response = await client.post('/chat', json=dict(conversation_id=cid, request_id=rid, message='비교'))
                self.assertEqual(response.status_code, 500 if isinstance(failure, RuntimeError) else 502)
                self.assertTrue(response.json()['failed'])
                self.assertNotIn('private', response.text)
                self.assertEqual([call.args[0] for call in log.call_args_list], ['chat.received', 'chat.failed'])
                self.assertEqual(log.call_args.kwargs['request_id'], rid)
                self.assertEqual(repo._conversations[cid].turns, [])
                self.assertEqual(repo._conversations[cid].active_requests, {})
                response = await client.post('/chat', json=dict(conversation_id=cid, request_id=str(uuid4()), message='비교'))
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json()['answer'], '어느 열을 비교할까?')
                self.assertIsNone(response.json()['ui_action'])

    async def test_model_failure_logs_keep_safe_codes_and_location_per_request(self):
        import httpx
        from openai import RateLimitError

        for code in ('insufficient_quota', 'rate_limit_exceeded', 'private-secret-code', None):
            with self.subTest(code=code):
                repo = MemoryConversationRepository()
                cid = await repo.create()
                rid = str(uuid4())
                failure = (RateLimitError('private-error-body', response=httpx.Response(
                    429, request=httpx.Request('POST', 'http://private-host.test')), body={'code': code})
                    if code else RuntimeError('private-internal-value'))
                model = SimpleNamespace(ainvoke=AsyncMock(side_effect=failure))
                runtime = SimpleNamespace(model=SimpleNamespace(bind_tools=lambda *a, **k: model), tools_prompt='test')
                with patch('builtins.print') as output:
                    with self.assertRaises(ServiceError) as caught:
                        async with repo.request(cid, rid):
                            await process_chat(runtime=runtime, repository=repo, formula_jobs={}, operation_jobs={},
                                               conversation_id=cid, request_id=rid, message='작업')
                events = [json.loads(call.args[0]) for call in output.call_args_list]
                failures = [item for item in events if item['event'] in ('model.failed', 'chat.processing_failed')]
                self.assertEqual(len(failures), 2)
                for event in failures:
                    self.assertEqual(event['request_id'], rid)
                    self.assertEqual(event['conversation_id'], cid)
                    self.assertIn('request_graph.py', event['error_location']['file'])
                    self.assertGreater(event['error_location']['line'], 0)
                    if code:
                        self.assertEqual(event['upstream_status'], 429)
                        self.assertEqual(event['upstream_code'], code if code in (
                            'insufficient_quota', 'rate_limit_exceeded') else 'unknown')
                self.assertNotIn('private-', json.dumps(events) + str(caught.exception))
                self.assertEqual(repo._conversations[cid].active_requests, {})
