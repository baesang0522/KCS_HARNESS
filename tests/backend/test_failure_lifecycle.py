import asyncio
import copy
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from langchain_core.messages import AIMessage

from session_fixture import session_headers
from agents.request_graph import run_request_graph
from agents.request_router import RequestDecision
from repositories.conversation_repository import MemoryConversationRepository
from services.chat.service import process_chat
from services.errors import ServiceError


class FailureLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_user_cancel_during_model_wait_is_not_a_model_failure(self):
        import httpx
        from main import TaskpaneApp
        from api.chat import router
        from api.errors import service_error_response

        waiting = asyncio.Event()

        async def wait_for_cancel(messages):
            waiting.set()
            await asyncio.Future()

        app = TaskpaneApp()
        app.include_router(router)
        app.add_exception_handler(ServiceError, service_error_response)
        app.state.conversations = MemoryConversationRepository()
        model = SimpleNamespace(ainvoke=wait_for_cancel)
        app.state.runtime = SimpleNamespace(model=SimpleNamespace(bind_tools=lambda *a, **k: model), tools_prompt='test')
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test',
                                     headers=session_headers(app)) as client:
            cid = await app.state.conversations.create()
            rid = str(uuid4())
            with patch('builtins.print') as output:
                task = asyncio.create_task(client.post('/chat', json=dict(conversation_id=cid, request_id=rid, message='요청')))
                await asyncio.wait_for(waiting.wait(), 5)
                cancel = await client.post(f'/conversations/{cid}/requests/{rid}/cancel')
                self.assertEqual(cancel.json()['status'], 'cancelled')
                self.assertEqual((await task).status_code, 409)
            events = [json.loads(call.args[0]) for call in output.call_args_list]
            self.assertFalse(any(e['level'] == 'ERROR' for e in events))
            self.assertEqual(events[-1]['event'], 'chat.cancelled')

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
            async with httpx.AsyncClient(headers=session_headers(app), transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
                rid = str(uuid4())
                with patch('builtins.print') as log:
                    response = await client.post('/chat', json=dict(conversation_id=cid, request_id=rid, message='비교'))
                self.assertEqual(response.status_code, 500 if isinstance(failure, RuntimeError) else 502)
                self.assertTrue(response.json()['failed'])
                self.assertNotIn('private', response.text)
                events = [json.loads(call.args[0]) for call in log.call_args_list]
                self.assertEqual(events[0]['event'], 'chat.received')
                self.assertEqual([e for e in events if e['level'] == 'ERROR'], [events[-1]])
                self.assertEqual(events[-1]['request_id'], rid)
                self.assertNotIn('private', str(events))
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
                self.assertEqual(len(failures), 1)
                self.assertEqual([e for e in events if e['level'] == 'ERROR'], failures)
                self.assertEqual(failures[0]['error_location']['function'], 'call_model')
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

    async def test_formula_real_runtime_retries_invalid_response_without_internal_error(self):
        from runtime import CustomsHarness
        from services.formula.schemas import CreateFormulaJobRequest, FormulaJob
        from services.formula.service import plan_formula_job

        source = CreateFormulaJobRequest(task_type='formula', conversation_id=uuid4(), formula_job_id=uuid4(),
            instruction='수식 요청', worksheet_id='sheet', sheet_name='Sheet1', address='Sheet1!A2:A3',
            row_start=1, row_count=2, column_start=0, column_count=1, samples=[{'cells': ['1']}])
        good = AIMessage(content=json.dumps({'version': 1, 'summary': '질문', 'actions': [], 'clarification': '조건은?'}))
        for invalid in (AIMessage(content=''), AIMessage(content='', tool_calls=[dict(name='unexpected', args={}, id='x')])):
            for replies, expected in (([invalid, invalid], 'FAILED'), ([invalid, good], 'NEEDS_INPUT')):
                model = SimpleNamespace(ainvoke=AsyncMock(side_effect=replies))
                runtime = CustomsHarness(settings=SimpleNamespace(llm=SimpleNamespace(timeout_seconds=1)),
                    model=model, formula_prompt='test', tools_prompt='test', recommendation_prompt='test')
                job = FormulaJob(source=source)
                result = await plan_formula_job(source.formula_job_id, {str(source.formula_job_id): job}, runtime)
                self.assertEqual(result['status'], expected)
                self.assertEqual(model.ainvoke.await_count, 2)
                if expected == 'FAILED':
                    self.assertIn('응답', result['error'])
                    self.assertNotIn('내부 오류', result['error'])
                    self.assertIsNone(job.preview)

        for failure in (ValueError('private-model-error'), RuntimeError('private-model-error')):
            model = SimpleNamespace(ainvoke=AsyncMock(side_effect=failure))
            runtime = CustomsHarness(settings=SimpleNamespace(llm=SimpleNamespace(timeout_seconds=1)),
                model=model, formula_prompt='test', tools_prompt='test', recommendation_prompt='test')
            job = FormulaJob(source=source)
            result = await plan_formula_job(source.formula_job_id, {str(source.formula_job_id): job}, runtime)
            self.assertEqual(model.ainvoke.await_count, 1)
            self.assertEqual(result['status'], 'FAILED')
            self.assertIn('내부 오류', result['error'])
            self.assertNotIn('private-', result['error'])

    async def test_advice_failure_preserves_safe_upstream_diagnostics(self):
        import httpx
        from openai import RateLimitError
        from repositories.conversation_repository import StoredTurn
        from services.recommendation.service import process_recommendation
        from test_model_advice import MODEL_COLUMNS, model_data
        from uuid import UUID

        for code in ('insufficient_quota', 'rate_limit_exceeded'):
            repo = MemoryConversationRepository()
            cid = await repo.create()
            payload = model_data([['synthetic', 'AB1', 'paint', 'enamel']]).model_copy(update={'conversation_id': UUID(cid)})
            rid = str(payload.request_id)
            workspace = dict(worksheet_id='sheet', table_id='table', task_type='model_normalization', columns=MODEL_COLUMNS)
            repo._conversations[cid].turns.append(StoredTurn(request_id=rid, question='의견', answer='진행 중',
                reasoning=[], request_context=workspace, ui_action=dict(type='analyze_data', column_ids=payload.column_ids)))
            error = RateLimitError('private-body', response=httpx.Response(429,
                request=httpx.Request('POST', 'http://private-host.test')), body={'code': code})
            runtime = SimpleNamespace(advice_model=SimpleNamespace(ainvoke=AsyncMock(side_effect=error)), recommendation_prompt='test')
            with patch('builtins.print') as output:
                with self.assertRaises(ServiceError) as caught:
                    await process_recommendation(runtime=runtime, repository=repo, payload=payload)
            events = [json.loads(call.args[0]) for call in output.call_args_list]
            event = next(item for item in events if item['event'] == 'recommendation.processing_failed')
            self.assertEqual((event['request_id'], event['conversation_id']), (rid, cid))
            self.assertEqual((event['upstream_status'], event['upstream_code']), (429, code))
            self.assertIn('error_location', event)
            self.assertNotIn('private-', json.dumps(events) + str(caught.exception))
