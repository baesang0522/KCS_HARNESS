import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from langchain_core.messages import AIMessage, HumanMessage

from agents.request_graph import run_request_graph
from services.debug_log import log_event, redact
from services.errors import ModelProcessingError, TOOL_SETTINGS_ERROR


class DebugLogTests(unittest.IsolatedAsyncioTestCase):
    def events(self, output):
        return [json.loads(call.args[0]) for call in output.call_args_list]

    def runtime(self, *replies):
        model = SimpleNamespace(ainvoke=AsyncMock(side_effect=list(replies)))
        return SimpleNamespace(model=SimpleNamespace(bind_tools=lambda *a, **k: model), tools_prompt='test')

    def reply(self, name='ask_user', args=None, call_id='call-1'):
        return AIMessage(content='', tool_calls=[dict(name=name, args=args or {'question': '어느 열?'}, id=call_id)])

    async def test_diagnostic_preparation_preserves_tool_result_and_retry(self):
        for target, failure in [('tool_input', ValueError()), ('model_input', RuntimeError()),
                                ('model_output', RuntimeError())]:
            with self.subTest(target=target), patch('builtins.print'):
                expected = await run_request_graph(self.runtime(self.reply()), [], {})
                with patch('agents.request_graph.' + target, side_effect=failure):
                    runtime = self.runtime(self.reply())
                    self.assertEqual(await run_request_graph(runtime, [], {}), expected)
                    self.assertEqual(runtime.model.bind_tools().ainvoke.await_count, 1)
                    original = TimeoutError('original')
                    runtime = self.runtime(self.reply(args={'question': []}), original)
                    with self.assertRaises(TimeoutError) as caught:
                        await run_request_graph(runtime, [], {})
                    self.assertIs(caught.exception, original)
                    self.assertEqual(runtime.model.bind_tools().ainvoke.await_count, 2)

    def test_json_redaction_preserves_input_and_flushes(self):
        payload = {'API-Key': 'secret-value', 'nested': [{'password': 'private', 'values': ['한글\n두 줄']}]}
        with patch('builtins.print') as output:
            log_event('test', payload=payload)
        event = self.events(output)[0]
        self.assertNotIn('payload', event)
        for value in ('private', 'secret-value', '한글'):
            self.assertNotIn(value, str(output.call_args_list))
        self.assertEqual(payload['API-Key'], 'secret-value')
        self.assertTrue(output.call_args.kwargs['flush'])
        self.assertEqual(len(output.call_args.args[0].splitlines()), 1)

    def test_bulk_excel_data_is_counted_without_copying_values_to_logs(self):
        rows = [{'values': ['PRIVATE CELL'], 'excel_row': 2}] * 100000
        groups = [{'values': ['PRIVATE CODE', 'PRIVATE GROUP', '100'], 'count': 100000}]
        observation = {'kind': 'read', 'column_ids': ['2', '5', '6'],
                       'row_count': 100000, 'groups': groups}
        payload = {'receipt': {'rows': rows}, 'workspace': {'sample_rows': rows[:2]},
                   'observation': observation, 'read_results': [{'result': observation}],
                   'row_ids': list(range(100000))}
        with patch('builtins.print') as output:
            log_event('model.started', task_context=payload)
        printed = output.call_args.args[0]
        self.assertNotIn('task_context', self.events(output)[0])
        logged = redact(payload)
        self.assertLess(len(printed), 1500)
        self.assertNotIn('PRIVATE', printed)
        self.assertEqual(logged['receipt']['rows'], {'count': 100000, 'omitted': True})
        self.assertEqual(logged['observation']['groups'], {'count': 1, 'omitted': True})
        self.assertEqual(logged['workspace']['sample_rows'], {'count': 2, 'omitted': True})
        self.assertEqual(logged['row_ids'], {'count': 100000, 'omitted': True})
        self.assertEqual(logged['observation']['column_ids'], {'count': 3, 'omitted': True, 'item_types': ['str'] * 3})
        self.assertEqual(logged['observation']['row_count'], 100000)
        self.assertIs(payload['receipt']['rows'], rows)
        self.assertEqual(rows[-1]['values'], ['PRIVATE CELL'])
        self.assertIs(payload['read_results'][0]['result']['groups'], groups)

    async def test_private_data_is_omitted_on_every_level_and_final_failure_keeps_shape(self):
        secrets = {key: 'SENSITIVE_' + key for key in (
            'values', 'before', 'expected', 'after', 'write_evidence', 'write_checks', 'identities',
            'row_ids', 'pdf', 'authorization', 'token', 'password')}
        text = json.dumps(secrets)
        args = dict(question=[text], settings=secrets, column_ids=[2, 3])
        reply = self.reply(args=args)
        reply.content = text
        reply.response_metadata = dict(finish_reason='tool_calls')
        with patch('builtins.print') as output, self.assertRaises(ModelProcessingError):
            await run_request_graph(self.runtime(reply, reply.model_copy(deep=True)), [AIMessage(content=text), HumanMessage(content=text)],
                                    dict(user_request=text, receipt=secrets))
        events = self.events(output)
        self.assertEqual([e['level'] for e in events if e['level'] != 'INFO'], ['WARNING', 'ERROR'])
        failure = events[-1]
        self.assertEqual(failure['error_type'], 'ValidationError')
        self.assertIn({'type': 'string_type', 'loc': ['question']}, failure['validation_errors'])
        self.assertEqual(failure['arguments']['column_ids']['item_types'], ['int', 'int'])
        self.assertEqual(failure['finish_reason'], 'tool_calls')
        self.assertIn('ask_user', failure['tools'])
        self.assertEqual(failure['tool_calls'][0]['name'], 'ask_user')
        self.assertEqual(failure['invalid_tool_calls'], [])
        self.assertEqual(failure['response']['chars'], len(text))
        self.assertEqual([m['role'] for m in failure['messages']], ['ai', 'human', 'ai', 'tool'])
        self.assertEqual([t['name'] for t in failure['executed_tools']], ['ask_user'] * 2)
        self.assertEqual(failure['task_context']['user_request']['chars'], len(text))
        self.assertTrue(failure['error_location']['function'])
        self.assertFalse(failure['will_retry'])
        self.assertNotIn('SENSITIVE_', str(events))
        for level in ('INFO', 'WARNING', 'ERROR'):
            with patch('builtins.print') as output:
                log_event('test', level=level, error=ValueError(text), payload=secrets, message=text, **secrets)
            self.assertNotIn('SENSITIVE_', str(self.events(output)))

    async def test_interleaved_model_calls_keep_usage_and_failures_separate(self):
        reply = self.reply()
        reply.response_metadata = {'token_usage': {'total_tokens': 42, 'secret': 'hidden'}}
        with patch('builtins.print') as output:
            results = await asyncio.gather(*(
                run_request_graph(self.runtime(item), [], {}, log_context={'request_id': rid})
                for rid, item in [('a', reply), ('b', TimeoutError('hidden'))]), return_exceptions=True)
        self.assertEqual(results[0]['intent'], 'clarify')
        self.assertIsInstance(results[1], TimeoutError)
        events = self.events(output)
        self.assertNotIn('hidden', str(events))
        self.assertEqual([(e['request_id'], e['token_usage']) for e in events if 'token_usage' in e],
                         [('a', {'total_tokens': 42})])
        failure, = [e for e in events if e['level'] == 'ERROR']
        self.assertEqual(failure['request_id'], 'b')
        self.assertNotIn('response', failure)
        self.assertIn('tools', failure)

    async def test_invalid_missing_and_multiple_calls_are_final(self):
        for reply, name in [
            (AIMessage(content='hidden'), 'model.missing_tool_call'),
            (AIMessage(content='', invalid_tool_calls=[dict(name='ask_user', args='hidden', id='bad', error='hidden')]),
             'model.invalid_tool_calls'),
            (AIMessage(content='', tool_calls=self.reply().tool_calls * 2), 'tool.rejected'),
        ]:
            with patch('builtins.print') as output, self.assertRaises(ModelProcessingError):
                await run_request_graph(self.runtime(reply), [], {})
            events = self.events(output)
            final, = [e for e in events if e['level'] != 'INFO']
            self.assertEqual((final['event'], final['level']), (name, 'ERROR'))
            self.assertNotIn('hidden', str(events))

    async def test_logging_errors_preserve_retry_and_original_exception(self):
        for target in ('services.debug_log._usage', 'services.debug_log.error_details', 'services.debug_log.dumps', 'builtins.print'):
            model = AsyncMock(side_effect=[self.reply(args={'question': []}), TimeoutError('original')])
            runtime = SimpleNamespace(model=SimpleNamespace(bind_tools=lambda *a, **k: SimpleNamespace(ainvoke=model)), tools_prompt='test')
            with patch(target, side_effect=RuntimeError('logging')), self.assertRaisesRegex(TimeoutError, 'original'):
                await run_request_graph(runtime, [], {})
            self.assertEqual(model.await_count, 2)

    async def test_success_records_input_result_timing_and_ids(self):
        context = {'api_key': 'private-value'}
        with patch('builtins.print') as output:
            result = await run_request_graph(self.runtime(self.reply()), [HumanMessage(content='사용자 요청')], context,
                                            log_context={'conversation_id': 'conv', 'request_id': 'req'})
        events = self.events(output)
        self.assertGreater(events[0]['context_chars'], 0)
        self.assertNotIn('token_usage', events[1])
        self.assertEqual([item['event'] for item in events], ['model.started', 'model.completed', 'tool.started', 'tool.completed'])
        self.assertEqual(result['answer'], '어느 열?')
        for text in ('사용자 요청', '어느 열?', 'arguments', 'result', 'task_context', 'tool_calls'):
            self.assertNotIn(text, str(events))
        self.assertEqual(events[2]['tool_call_id'], 'call-1')
        self.assertEqual(events[3]['tool_name'], 'ask_user')
        self.assertGreaterEqual(events[3]['elapsed_ms'], 0)
        self.assertTrue(all(item['request_id'] == 'req' and item['conversation_id'] == 'conv' for item in events))
        self.assertEqual(len({item['graph_id'] for item in events}), 1)
        self.assertNotIn('private-value', str(output.call_args_list))

    async def test_validation_retry_keeps_attempts_and_both_call_ids(self):
        with patch('builtins.print') as output:
            result = await run_request_graph(self.runtime(self.reply(args={'question': []}), self.reply(call_id='call-2')), [], {})
        events = self.events(output)
        failed = next(item for item in events if item['event'] == 'tool.failed')
        self.assertTrue(failed['will_retry'])
        self.assertFalse(any(e['level'] == 'ERROR' for e in events))
        self.assertEqual(failed['error_type'], 'ValidationError')
        self.assertEqual(failed['tool_call_id'], 'call-1')
        self.assertEqual(events[-1]['tool_call_id'], 'call-2')
        self.assertEqual(events[-1]['attempt'], 2)
        self.assertEqual(result['intent'], 'clarify')

    async def test_unknown_tool_stops_retry_after_second_failure(self):
        with patch('builtins.print') as output, self.assertRaisesRegex(ModelProcessingError, TOOL_SETTINGS_ERROR):
            await run_request_graph(self.runtime(self.reply('unknown'), self.reply('unknown', call_id='call-2')), [], {})
        failures = [item for item in self.events(output) if item['event'] == 'tool.failed']
        self.assertEqual([item['level'] for item in failures], ['WARNING', 'ERROR'])
        self.assertEqual([item['will_retry'] for item in failures], [True, False])

    async def test_unexpected_tool_error_is_logged_and_propagated(self):
        tool = SimpleNamespace(name='broken', ainvoke=AsyncMock(side_effect=RuntimeError('boom')))
        with patch('agents.request_graph.build_request_tools', return_value=[tool]), patch('builtins.print') as output:
            with self.assertRaisesRegex(RuntimeError, 'boom'):
                await run_request_graph(self.runtime(self.reply('broken')), [], {})
        event = self.events(output)[-1]
        self.assertEqual(event['event'], 'tool.failed')
        self.assertEqual(event['error_type'], 'RuntimeError')
        self.assertFalse(event['will_retry'])

    async def test_model_error_is_logged_and_propagated(self):
        with patch('builtins.print') as output:
            with self.assertRaisesRegex(TimeoutError, 'timeout'):
                await run_request_graph(self.runtime(TimeoutError('timeout')), [], {})
        self.assertEqual(self.events(output)[-1]['event'], 'model.failed')

    async def test_broken_stdout_does_not_break_the_tool(self):
        with patch('builtins.print', side_effect=BrokenPipeError):
            result = await run_request_graph(self.runtime(self.reply()), [], {})
        self.assertEqual(result['answer'], '어느 열?')
