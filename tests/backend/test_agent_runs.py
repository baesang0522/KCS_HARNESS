import asyncio
import copy
import json
import unittest
from types import SimpleNamespace
from uuid import uuid4
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage

from session_fixture import session_headers
from api.chat import router as chat_router
from api.agent_runs import router as agent_router
from api.operation_jobs import router as operation_router
from api.formula_jobs import router as formula_router
from api.errors import service_error_response
from repositories.conversation_repository import MemoryConversationRepository, ConversationNotFound
from services.errors import ServiceError
from services.agent_runs.service import MAX_STEPS


class AgentTests(unittest.TestCase):
    def setUp(self):
        self.calls, self.queue = [], []
        self.tool_sets, self.prompts = [], []
        outer = self
        class Model:
            def bind_tools(self, tools, **kwargs):
                self.names = {tool.name for tool in tools}
                return self
            async def ainvoke(self, messages):
                outer.calls.append(json.loads(messages[1].content)["task_context"])
                outer.tool_sets.append(self.names.copy())
                outer.prompts.append(messages[0].content)
                name, args = outer.queue.pop(0)
                assert name in self.names, name
                return AIMessage(content="", tool_calls=[{"id": str(uuid4()), "name": name, "args": args}])
        app = FastAPI()
        for router in (chat_router, agent_router, operation_router, formula_router): app.include_router(router)
        app.add_exception_handler(ServiceError, service_error_response)
        app.add_exception_handler(ConversationNotFound, service_error_response)
        app.state.conversations = MemoryConversationRepository()
        app.state.operation_jobs, app.state.formula_jobs = {}, {}
        app.state.runtime = SimpleNamespace(model=Model(), tools_prompt="router",
            settings=SimpleNamespace(llm=SimpleNamespace(timeout_seconds=120)))
        self.app, self.client = app, TestClient(app, headers=session_headers(app))
        self.cid = self.client.post('/conversations').json()['conversation_id']
        self.workspace = dict(workspace_id=str(uuid4()), worksheet_id='sheet', table_id='table', task_type='investigation',
            sheet_name='조사', row_start=1, row_count=3, target_column_ids=['name'],
            columns=[dict(column_id='name',header='상호',role='reference'),dict(column_id='flag',header='판정',role='reference')])
        self.rows = [dict(identity=i,excel_row=i+1,values=[value]) for i,value in enumerate(['AA','AB','AA'],1)]

    def chat(self, tool, args, message='목표를 수행해줘'):
        self.queue.append((tool,args))
        response=self.client.post('/chat',json=dict(conversation_id=self.cid,request_id=str(uuid4()),message=message,workspace=self.workspace))
        self.assertEqual(response.status_code,200,response.text)
        return response.json()

    def start(self, goal='실제 상호 값을 읽고 AA와 유사도를 비교해 보여줘', code_grouping_request=None):
        reply=self.chat('start_agent',dict(goal=goal,code_grouping_request=code_grouping_request),goal)
        self.rid=reply['ui_action']['run_id']
        self.base=f'/conversations/{self.cid}/agent-runs/{self.rid}'
        return reply

    def start_code_groups(self):
        request='100점인 행의 부호를 대표로 삼아 같은 부호는 같은 그룹으로 묶어줘'
        return self.start(request, request)

    @property
    def agent_run(self): return self.app.state.conversations._conversations[self.cid].agent_runs[self.rid]

    def advance(self, tool=None,args=None,receipt=None,request_id=None,workspace=None):
        if tool:self.queue.append((tool,args or {}))
        self.last_payload=dict(request_id=request_id or str(uuid4()),workspace=workspace or self.workspace,receipt=receipt)
        response=self.client.post(self.base+'/advance',json=self.last_payload)
        self.assertEqual(response.status_code,200,response.text)
        return response.json()

    def read(self):
        return self.advance('read_workspace',dict(column_ids=['name']))

    def receipt(self,state,status='SUCCEEDED',**extra):
        return dict(step_id=state['step']['step_id'],status=status,**extra)

    def create_job(self,state):
        source=dict(operation_job_id=str(uuid4()),conversation_id=self.cid,workspace_id=self.workspace['workspace_id'],
            worksheet_id='sheet',table_id='table',task_type='investigation',row_start=self.workspace['row_start'],row_count=self.workspace['row_count'],row_filter=self.workspace.get('row_filter'),
            operation=state['step']['action']['operation'])
        response=self.client.post('/operation-jobs',json=source)
        self.assertEqual(response.status_code,200,response.text)
        jid=source['operation_job_id']
        bound=self.client.post(self.base+'/bind',json=dict(step_id=state['step']['step_id'],kind='operation',job_id=jid))
        self.assertEqual(bound.status_code,200,bound.text)
        return jid

    def write_step(self, receipt=None):
        return self.advance('update_matching_rows',dict(condition_column_id='name',operator='equals',value='AA',destination_column_id='flag',assigned_value='Y'),receipt)

    def test_preview_failure_is_logged_once_across_status_and_receipt_replay(self):
        with patch('builtins.print') as output:
            self.start()
            state = self.write_step()
            jid = self.create_job(state)
            base = '/operation-jobs/' + jid
            params = dict(conversation_id=self.cid)
            response = self.client.post(base+'/preview', params=params,
                json=dict(rows=[dict(excel_row=99, values=['AA', ''])]))
            self.assertEqual(response.status_code, 422)
            result = self.client.post(base+'/status', params=params, json=dict(status='FAILED'))
            self.assertEqual(result.json()['status'], 'FAILED')
            failed = self.advance(receipt=self.receipt(state, status='FAILED'))
            self.assertEqual(failed['status'], 'FAILED')
            self.assertEqual(self.client.post(self.base+'/advance', json=self.last_payload).json(), failed)
        events = [json.loads(call.args[0]) for call in output.call_args_list]
        self.assertEqual([e['event'] for e in events if e['level'] == 'ERROR'], ['operation.preview.failed'])
        self.assertEqual([e.get('run_id') for e in events if e.get('event') == 'agent.advance.completed'
                          and e['status'] == 'FAILED'], [self.rid] * 2)
        self.assertTrue(any(e.get('job_id') == jid and e.get('status') == 'FAILED' for e in events))

    def test_supplier_repeat_after_completion(self):
        group = dict(mode='existing', column_id='group')
        pair = dict(group, score_column_id='score')
        self.workspace['columns'].extend([dict(column_id='group', header='상호 그룹', role='reference'),
                                          dict(column_id='score', header='상호 그룹 유사도 점수', role='reference')])
        refs = [dict(company_name='AA', group='A')]
        for status, output in [('APPLIED', pair), ('NO_CHANGE', pair), ('NO_CHANGE', group), ('NO_CHANGE', None)]:
            with self.subTest(status=status, output=output), patch('api.operation_jobs.references', return_value=refs), \
                    patch('services.operations.supplier_matching.references', return_value=refs):
                self.start('PDF 상호를 80점 이상으로 그룹핑해줘')
                args = dict(column_id='name', threshold=80)
                first = self.advance('match_suppliers', dict(args, output=pair))
                jid = self.create_job(first)
                job = self.app.state.operation_jobs[jid]
                job.status = status
                if status == 'APPLIED':
                    job.result_column_ids = ['group', 'score']
                state = self.advance('match_suppliers', dict(args, output=output), self.receipt(first))
                self.assertEqual(state['status'], 'WAITING_USER')
                self.assertEqual(state['step']['supplier_candidate'], jid)
                self.assertEqual(state['observation']['status'], status)
                before = set(self.app.state.operation_jobs)
                done = self.advance(receipt=self.receipt(state, unchanged_supplier_job_id=jid))
                self.assertEqual((done['status'], done['answer'], done['step']), ('COMPLETED', '', None))
                self.assertEqual(done['observation'], state['observation'])
                self.assertEqual(done['steps'], 1 if status == 'APPLIED' else 2)
                self.assertEqual(set(self.app.state.operation_jobs), before)
                self.assertEqual(self.client.post(self.base+'/advance', json=self.last_payload).json(), done)

    @patch('api.operation_jobs.references', return_value=[dict(company_name='AA', group='A')])
    def test_supplier_alternating_thresholds_stop_at_first_repeat(self, _references):
        self.start('거래처를 매칭해줘')
        receipt = None
        for threshold in [80, 90] * 5 + [80]:
            state = self.advance('match_suppliers', dict(column_id='name', threshold=threshold), receipt)
            if state['status'] != 'WAITING_USER':
                break
            jid = self.create_job(state)
            response = self.client.post(f'/operation-jobs/{jid}/status', params={'conversation_id': self.cid},
                                        json={'status': 'NO_CHANGE'})
            self.assertEqual(response.status_code, 200, response.text)
            receipt = self.receipt(state)
        self.assertEqual(len(self.app.state.operation_jobs), 2)
        self.assertEqual(state['status'], 'PAUSED')
        self.assertIn('같은 행동이 반복되어', state['answer'])

    def test_supplier_followups_use_latest_inputs(self):
        refs = [dict(company_name='AA', group='A')]
        args = dict(column_id='name', threshold=80)
        for change in ('threshold', 'method', 'input', 'range', 'filter', 'references', 'clean', 'request'):
            with self.subTest(change=change), patch('api.operation_jobs.references', return_value=refs):
                self.start('PDF 상호를 80점으로 그룹핑하고 상호의 공백을 지운 뒤 다시 매칭해줘')
                first = self.advance('match_suppliers', args)
                jid = self.create_job(first)
                self.app.state.operation_jobs[jid].status = 'NO_CHANGE'
                receipt = self.receipt(first)
                workspace = self.workspace.copy()
                updated = args.copy()
                if change == 'threshold':
                    updated['threshold'] = 90
                elif change == 'method':
                    updated['method'] = 'sequence'
                elif change == 'input':
                    updated['column_id'] = 'flag'
                elif change == 'range':
                    workspace['row_start'] = 2
                elif change == 'filter':
                    workspace['row_filter'] = dict(column_id='flag', operator='equals', value='Y')
                elif change == 'clean':
                    clean = self.advance('replace_text', dict(column_id='name', find=' ', replacement=''), receipt)
                    clean_job = self.app.state.operation_jobs[self.create_job(clean)]
                    clean_job.status, clean_job.result_column_ids = 'APPLIED', ['name']
                    receipt = self.receipt(clean)
                elif change == 'request':
                    self.chat('resume_agent', {}, '같은 조건으로 다시 매칭해줘')
                    receipt = None
                state = self.advance('match_suppliers', updated, receipt, workspace=workspace)
                if change == 'references':
                    with patch('services.operations.supplier_matching.references', return_value=list(refs)+[dict(company_name='AB', group='B')]):
                        state = self.advance(receipt=self.receipt(state, unchanged_supplier_job_id=jid))
                self.assertEqual(state['status'], 'WAITING_USER')
                self.assertNotIn('supplier_candidate', state['step'])
                self.assertEqual(state['step']['action']['operation']['kind'], 'match_suppliers')

    def test_no_change_stops_eleven_repeated_conditional_updates(self):
        for condition in ('AA', 'missing'):
            with self.subTest(condition=condition):
                self.start(f'상호가 {condition}인 행의 판정을 Y로 바꿔줘')
                args = dict(condition_column_id='name', operator='equals', value=condition,
                            destination_column_id='flag', assigned_value='Y')
                state = self.advance('update_matching_rows', args)
                previous_jobs = set(self.app.state.operation_jobs)
                completed_jobs = []
                for _ in range(11):
                    if state['status'] != 'WAITING_USER':
                        break
                    self.assertFalse(state['step']['action'].get('auto_apply'))
                    jid = self.create_job(state)
                    response = self.client.post(f'/operation-jobs/{jid}/status', params={'conversation_id': self.cid},
                                                json={'status': 'NO_CHANGE'})
                    self.assertEqual(response.status_code, 200, response.text)
                    self.assertIsNone(response.json()['output'])
                    self.assertEqual(response.json()['result_column_ids'], [])
                    completed_jobs.append(jid)
                    state = self.advance('update_matching_rows', args, self.receipt(state))

                self.assertEqual(len(completed_jobs), 1)
                self.assertEqual(set(self.app.state.operation_jobs) - previous_jobs, set(completed_jobs))
                self.assertEqual(state['status'], 'PAUSED')
                self.assertIsNone(state['step'])
                self.assertIn('같은 행동이 반복되어', state['answer'])
                self.assertEqual(state['observation']['status'], 'NO_CHANGE')
                self.assertEqual(state['steps'], 2)

                self.chat('resume_agent', {}, '값을 확인했어. 같은 조건으로 다시 확인해줘')
                self.assertEqual(self.advance('update_matching_rows', args)['status'], 'WAITING_USER')

    def test_no_change_allows_followup_with_different_conditions(self):
        for change in ('operation', 'scope', 'clear', 'shift', 'same'):
            with self.subTest(change=change):
                self.workspace.pop('row_filter', None)
                self.workspace.update(row_start=1, row_count=3 if change in ('operation', 'scope') else 1)
                if change == 'scope':
                    self.workspace['row_filter'] = dict(column_id='flag', operator='equals', value='Y')
                self.start('상호가 AA 또는 AB인 행의 판정을 Y로 바꿔줘')
                args = dict(condition_column_id='name', operator='equals',
                            value='AA' if change in ('operation', 'scope') else 'AB',
                            destination_column_id='flag', assigned_value='Y')
                first = self.advance('update_matching_rows', args)
                jid = self.create_job(first)
                query = {'conversation_id': self.cid}
                response = self.client.post(f'/operation-jobs/{jid}/status', params=query, json={'status': 'NO_CHANGE'})
                self.assertEqual(response.status_code, 200, response.text)

                receipt = self.receipt(first)
                if change == 'operation':
                    args['value'] = 'AB'
                elif change == 'scope':
                    row_filter = dict(column_id='flag', operator='equals', value='N')
                    scope = self.advance('change_scope', {'mode': 'replace', **row_filter}, receipt)
                    self.assertEqual(scope['status'], 'WAITING_EXCEL')
                    self.workspace['row_filter'] = row_filter
                    receipt = self.receipt(scope, message='작업 범위 변경')
                elif change in ('clear', 'same'):
                    scope = self.advance('change_scope', {'mode': 'clear'}, receipt)
                    self.assertEqual(scope['status'], 'WAITING_EXCEL')
                    if change == 'clear':
                        self.workspace['row_count'] = 3
                    receipt = self.receipt(scope, message='표 본문 범위 복원')
                else:
                    self.workspace['row_start'] = 2

                jobs = set(self.app.state.operation_jobs)
                next_step = self.advance('update_matching_rows', args, receipt)
                if change == 'same':
                    self.assertEqual(next_step['status'], 'PAUSED')
                    self.assertIsNone(next_step['step'])
                    self.assertEqual(set(self.app.state.operation_jobs), jobs)
                    continue

                self.assertEqual(next_step['status'], 'WAITING_USER')
                condition = args['value']
                self.assertEqual(next_step['step']['action']['operation']['condition']['value'], condition)
                next_id = self.create_job(next_step)
                url = f'/operation-jobs/{next_id}'
                response = self.client.post(url+'/preview', params=query,
                                            json={'rows': [{'excel_row': 3, 'values': [condition]}], 'selected_count': 1})
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json()['rows'], [{'excel_row': 3, 'values': ['Y']}])
                for suffix, payload in [('status', {'status': 'PREVIEW_READY'}),
                                        ('apply', {'mode': 'existing', 'column_id': 'flag'}),
                                        ('status', {'status': 'APPLIED', 'result_column_ids': ['flag']})]:
                    response = self.client.post(url+'/'+suffix, params=query, json=payload)
                    self.assertEqual(response.status_code, 200, response.text)
                done = self.advance('answer_question', {'answer': '판정 열에 적용했어.'}, self.receipt(next_step))
                self.assertEqual(done['status'], 'COMPLETED')
                self.assertEqual(done['observation']['status'], 'APPLIED')
                self.assertEqual(done['steps'], 1)

    def test_no_change_repeat_uses_condition_comparison_semantics(self):
        for scope, operator, first_value, next_value, expected in (
            ('current', 'blank', '', '빈칸', 'PAUSED'),
            ('current', 'not_blank', '', '-', 'PAUSED'),
            ('current', 'gt', '100', '100.0', 'PAUSED'),
            ('current', 'lt', '-0', '+0.00', 'PAUSED'),
            ('current', 'lte', '1e-400', '10e-401', 'PAUSED'),
            ('all', 'gte', '100', '+1.00e2', 'PAUSED'),
            ('current', 'gt', '100', '101', 'WAITING_USER'),
            ('current', 'gt', '0', '1e-400', 'WAITING_USER'),
            ('current', 'gt', '10000000000000000000000000001', '10000000000000000000000000002', 'WAITING_USER'),
            ('current', 'equals', '100', '100.0', 'WAITING_USER'),
            ('current', 'gt', '100', '1e999', 'FAILED'),
        ):
            with self.subTest(scope=scope, operator=operator, value=next_value, first_value=first_value):
                self.workspace.update(row_start=1, row_count=3)
                self.start('조건에 맞는 행의 판정을 Y로 바꿔줘')
                args = dict(condition_column_id='name', operator=operator, value=first_value,
                            destination_column_id='flag', assigned_value='Y', scope=scope)
                first = self.advance('update_matching_rows', args)
                self.assertEqual(first['step']['action']['operation']['condition']['value'], first_value)
                jid = self.create_job(first)
                response = self.client.post(f'/operation-jobs/{jid}/status', params={'conversation_id': self.cid},
                                            json={'status': 'NO_CHANGE'})
                self.assertEqual(response.status_code, 200, response.text)
                jobs = set(self.app.state.operation_jobs)

                if scope == 'all':
                    self.workspace.update(row_start=2, row_count=1)
                args['value'] = next_value
                followup = self.advance('update_matching_rows', args, self.receipt(first) if scope == 'current' else None)
                self.assertEqual(followup['status'], expected)
                if expected == 'WAITING_USER':
                    self.assertEqual(followup['step']['action']['operation']['condition']['value'], next_value)
                    second_id = self.create_job(followup)
                    self.assertEqual(set(self.app.state.operation_jobs) - jobs, {second_id})
                else:
                    self.assertIsNone(followup['step'])
                    self.assertEqual(set(self.app.state.operation_jobs), jobs)
                    self.assertEqual(followup['observation']['status'], 'NO_CHANGE')

    def test_no_change_repeat_uses_inherited_filter_comparison_semantics(self):
        for operator, first_value, next_value, expected in (
            ('blank', '', '빈칸', 'PAUSED'),
            ('not_blank', '', '-', 'PAUSED'),
            ('gt', '100', '100.0', 'PAUSED'),
            ('gt', '100', '100', 'PAUSED'),
            ('lt', '-0', '+0.00', 'PAUSED'),
            ('lte', '1e-400', '10e-401', 'PAUSED'),
            ('gt', '100', '101', 'WAITING_USER'),
            ('gt', '0', '1e-400', 'WAITING_USER'),
            ('equals', '100', '100.0', 'WAITING_USER'),
        ):
            for grouped in (False, True):
                with self.subTest(operator=operator, first=first_value, next=next_value, grouped=grouped):
                    before = dict(column_id='flag', operator=operator, value=first_value)
                    after = {**before, 'value': next_value}
                    if grouped:
                        other = dict(column_id='name', operator='equals', value='AA')
                        before = dict(operator='all', conditions=[dict(operator='any', conditions=[before, other])])
                        after = dict(operator='all', conditions=[dict(operator='any', conditions=[after, other])])
                    self.workspace.update(row_start=1, row_count=3, row_filter=before)
                    self.start('현재 범위에서 상호가 AA인 행의 판정을 Y로 바꿔줘')
                    first = self.write_step()
                    jid = self.create_job(first)
                    response = self.client.post(f'/operation-jobs/{jid}/status', params={'conversation_id': self.cid},
                                                json={'status': 'NO_CHANGE'})
                    self.assertEqual(response.status_code, 200, response.text)
                    jobs = set(self.app.state.operation_jobs)

                    scope_args = {'predicate': after} if grouped else after
                    scope = self.advance('change_scope', {'mode': 'replace', **scope_args}, self.receipt(first))
                    self.assertEqual(scope['status'], 'WAITING_EXCEL')
                    self.assertEqual(scope['step']['action']['request']['condition'], after)
                    self.workspace['row_filter'] = after
                    next_step = self.write_step(self.receipt(scope))
                    self.assertEqual(next_step['workspace']['row_filter'], after)
                    self.assertEqual(next_step['status'], expected)
                    if expected == 'PAUSED':
                        self.assertIsNone(next_step['step'])
                        self.assertIn('같은 행동이 반복되어', next_step['answer'])
                        self.assertEqual(set(self.app.state.operation_jobs), jobs)
                    else:
                        second_id = self.create_job(next_step)
                        self.assertEqual(set(self.app.state.operation_jobs) - jobs, {second_id})
                        self.assertEqual(self.app.state.operation_jobs[second_id].source.row_filter.model_dump(), after)

    def test_no_change_repeat_uses_comparison_semantics_in_combined_scope(self):
        before_base = dict(column_id='flag', operator='gt', value='100')
        before_step = dict(column_id='name', operator='not_blank', value='')
        after_base = {**before_base, 'value': '100.0'}
        after_step = {**before_step, 'value': '-'}
        for mode, expected in (('intersect', 'PAUSED'), ('exclude', 'WAITING_USER')):
            with self.subTest(mode=mode):
                self.workspace.update(row_start=1, row_count=3, row_filter=dict(
                    base=before_base, steps=[dict(mode='intersect', condition=before_step)]))
                self.start('현재 범위에서 상호가 AA인 행의 판정을 Y로 바꿔줘')
                first = self.write_step()
                jid = self.create_job(first)
                response = self.client.post(f'/operation-jobs/{jid}/status', params={'conversation_id': self.cid},
                                            json={'status': 'NO_CHANGE'})
                self.assertEqual(response.status_code, 200, response.text)
                jobs = set(self.app.state.operation_jobs)

                clear = self.advance('change_scope', {'mode': 'clear'}, self.receipt(first))
                self.assertEqual(clear['status'], 'WAITING_EXCEL')
                self.workspace['row_filter'] = None
                replace = self.advance('change_scope', {'mode': 'replace', **after_base}, self.receipt(clear))
                self.assertEqual(replace['status'], 'WAITING_EXCEL')
                self.workspace['row_filter'] = after_base
                combine = self.advance('change_scope', {'mode': mode, **after_step}, self.receipt(replace))
                self.assertEqual(combine['status'], 'WAITING_EXCEL')
                self.workspace['row_filter'] = dict(
                    base=after_base, steps=[dict(mode=mode, condition=after_step)], base_ids=None)

                next_step = self.write_step(self.receipt(combine))
                self.assertEqual(next_step['workspace']['row_filter'], self.workspace['row_filter'])
                self.assertEqual(next_step['status'], expected)
                if expected == 'PAUSED':
                    self.assertIsNone(next_step['step'])
                    self.assertEqual(set(self.app.state.operation_jobs), jobs)
                else:
                    second_id = self.create_job(next_step)
                    self.assertEqual(set(self.app.state.operation_jobs) - jobs, {second_id})

    def test_advance_rejects_invalid_numeric_inherited_filter_before_preparing_job(self):
        self.start()
        workspace = {**self.workspace, 'row_filter': dict(column_id='flag', operator='gt', value='1e999')}
        jobs = set(self.app.state.operation_jobs)
        calls = len(self.calls)
        response = self.client.post(self.base+'/advance', json=dict(request_id=str(uuid4()), workspace=workspace))
        self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(len(self.calls), calls)
        self.assertEqual(set(self.app.state.operation_jobs), jobs)

    def test_console_logs_link_tools_to_excel_receipts(self):
        with patch("builtins.print") as output:
            self.start()
            first = self.read()
            self.advance('answer_question', dict(answer='실제 결과 확인 완료'), self.receipt(first, rows=self.rows))
        events = [json.loads(call.args[0]) for call in output.call_args_list]
        received = [item for item in events if item['event'] == 'agent.advance.received'][-1]
        self.assertNotIn('payload', received)
        self.assertEqual(received['row_count'], len(self.rows))
        self.assertEqual(received['step_id'], first['step']['step_id'])
        tool = next(item for item in events if item['event'] == 'tool.started' and item['tool_name'] == 'answer_question')
        self.assertEqual(tool['conversation_id'], self.cid)
        self.assertEqual(tool['request_id'], received['request_id'])
        self.assertEqual(tool['run_id'], self.rid)
        completed = [item for item in events if item['event'] == 'agent.advance.completed'][-1]
        self.assertEqual(completed['status'], 'COMPLETED')
        self.assertNotIn('result', completed)
        self.assertEqual(completed['group_count'], 2)
        # Logging must not alter the evidence sent to the model or kept for later steps.
        self.assertEqual(self.calls[-1]['agent_run']['observation']['groups'][0]['values'], ['AA'])
        self.assertEqual(self.agent_run.read_results[-1]['result']['groups'][0]['count'], 2)

    def test_full_read_compare_result_loop_and_duplicate_receipt(self):
        self.start();first=self.read()
        second=self.advance('compare_values',dict(settings=dict(column_id='name',method='levenshtein',base_value='AA')),
            self.receipt(first,rows=self.rows))
        self.assertEqual(second['observation']['row_count'],3)
        self.assertEqual([g['count'] for g in second['observation']['groups']],[2,1])
        self.assertEqual(self.calls[-1]['agent_run']['observation']['groups'][0]['first_row_id'],1)
        completed=self.advance('answer_question',dict(answer='AA 2행, AB 1행이며 유사도는 50점입니다.'),self.receipt(second,rows=self.rows))
        self.assertEqual(completed['status'],'COMPLETED')
        self.assertEqual(completed['observation']['rows'][0]['score'],50)
        paused=self.client.post(self.base+'/pause',json={'message':'수동 화면 열기'}).json()
        self.assertEqual(paused,completed)
        count=len(self.calls)
        again=self.client.post(self.base+'/advance',json=self.last_payload)
        self.assertEqual(again.json()['status'],'COMPLETED');self.assertEqual(len(self.calls),count)
        wrong=copy.deepcopy(self.last_payload);wrong['receipt']['rows'][0]['values']=['ZZ']
        self.assertEqual(self.client.post(self.base+'/advance',json=wrong).status_code,409)
        self.assertEqual(self.app.state.operation_jobs,{})

    def test_write_waits_for_actual_job_and_requires_preview_approval(self):
        self.start();state=self.write_step()
        self.assertEqual(state['status'],'WAITING_USER');self.assertEqual(self.app.state.operation_jobs,{})
        jid=self.create_job(state);job=self.app.state.operation_jobs[jid]
        waiting=self.advance(receipt=self.receipt(state));self.assertEqual(waiting['status'],'WAITING_USER')
        self.assertEqual(job.status,'CREATED')
        job.status='APPLIED';job.result_column_ids=['flag']
        done=self.advance('answer_question',dict(answer='실제 적용 결과를 확인했습니다.'),self.receipt(state))
        self.assertEqual(done['status'],'COMPLETED')
        self.assertEqual(self.calls[-1]['agent_run']['observation']['status'],'APPLIED')
        self.assertEqual(self.calls[-1]['agent_run']['completed_jobs'][0]['job_id'],jid)

    def test_unknown_write_never_reissues_even_after_resume(self):
        self.start();state=self.write_step();jid=self.create_job(state)
        self.app.state.operation_jobs[jid].status='UNKNOWN'
        stopped=self.advance(receipt=self.receipt(state,status='UNKNOWN',message='일부 작성 가능'))
        self.assertEqual(stopped['status'],'UNKNOWN')
        self.chat('resume_agent',{},'확인했으니 이어가줘')
        count=len(self.calls);again=self.advance()
        self.assertEqual(again['status'],'UNKNOWN');self.assertEqual(len(self.calls),count)
        self.assertEqual(len(self.app.state.operation_jobs),1)

    def test_failed_and_completed_but_local_metadata_failed_do_not_continue(self):
        for status in ['FAILED','APPLIED']:
            with self.subTest(status=status):
                self.start();state=self.write_step();jid=self.create_job(state)
                self.app.state.operation_jobs[jid].status=status
                count=len(self.calls)
                done=self.advance(receipt=self.receipt(state,status='UNKNOWN' if status=='APPLIED' else 'FAILED',message='저장 실패'))
                self.assertIn(done['status'],['FAILED','UNKNOWN']);self.assertEqual(len(self.calls),count)

    def test_later_model_failure_preserves_completed_step_scope_and_allows_new_request(self):
        self.start(); state = self.write_step(); jid = self.create_job(state)
        job = self.app.state.operation_jobs[jid]
        job.status, job.result_column_ids = 'APPLIED', ['flag']
        before = copy.deepcopy(self.agent_run.workspace)
        with patch('agents.request_graph.run_request_graph', side_effect=RuntimeError('secret stack')):
            result = self.advance(receipt=self.receipt(state))
        self.assertEqual(result['status'], 'FAILED')
        self.assertIsNone(result['step'])
        self.assertIn('내부 오류', result['answer'])
        self.assertIn('완료한 1개 단계', result['answer'])
        self.assertNotIn('secret', result['answer'])
        self.assertEqual(job.status, 'APPLIED')
        self.assertEqual(job.result_column_ids, ['flag'])
        self.assertEqual(result['workspace'], before)
        self.assertEqual(len(self.agent_run.history), 1)
        self.chat('resume_agent', {}, '완료한 결과를 두고 계속해줘')
        self.assertEqual(self.read()['status'], 'WAITING_EXCEL')
        self.assertEqual(job.status, 'APPLIED')

    def test_failed_preview_receipt_retires_server_job_and_step(self):
        self.start(); state = self.write_step(); jid = self.create_job(state)
        job = self.app.state.operation_jobs[jid]
        job.status = 'PREVIEW_READY'
        with patch('builtins.print') as output:
            result = self.advance(receipt=self.receipt(state, status='FAILED', message='검증 실패'))
            self.assertEqual(self.client.post(self.base+'/advance', json=self.last_payload).json(), result)
        events = [json.loads(call.args[0]) for call in output.call_args_list]
        failure, = [e for e in events if e['level'] == 'ERROR']
        self.assertEqual((failure['job_id'], failure['error_type']), (jid, 'ClientFailure'))
        self.assertEqual(result['status'], 'FAILED')
        self.assertIsNone(result['step'])
        self.assertEqual(job.status, 'FAILED')
        self.chat('resume_agent', {}, '다시 확인해줘')
        self.assertEqual(self.read()['status'], 'WAITING_EXCEL')

    def test_forged_write_completion_without_job_fails(self):
        self.start();state=self.write_step()
        stopped=self.advance(receipt=self.receipt(state))
        self.assertEqual(stopped['status'],'FAILED')
        self.assertIn('실행 기록 없이',stopped['answer'])

    def test_manual_action_pauses_then_resume_rereads_and_receives_latest_context(self):
        self.start();state=self.read()
        self.advance('ask_user',dict(question='비교 방식을 알려주세요.'),self.receipt(state,rows=self.rows))
        self.chat('replace_text',dict(column_id='name',find='AA',replacement='CC'),'AA만 CC로 바꿔줘')
        self.assertEqual(self.agent_run.status,'PAUSED')
        self.workspace['row_filter']=dict(column_id='flag',operator='equals',value='N')
        self.chat('resume_agent',{},'직접 고쳤어. 계속해줘')
        self.assertIsNone(self.agent_run.observation)
        resumed=self.read()
        self.assertEqual(resumed['status'],'WAITING_EXCEL')
        self.assertEqual(self.calls[-1]['workspace']['row_filter']['value'],'N')
        self.assertIn('직접 고쳤어',self.calls[-1]['agent_run']['user_reply'])

    def test_wrong_workspace_step_conversation_and_late_response_rejected(self):
        self.start();state=self.read();payload=dict(request_id=str(uuid4()),workspace=self.workspace,receipt=self.receipt(state,rows=self.rows))
        wrong=copy.deepcopy(payload);wrong['workspace']['workspace_id']=str(uuid4())
        self.assertEqual(self.client.post(self.base+'/advance',json=wrong).status_code,409)
        wrong=copy.deepcopy(payload);wrong['receipt']['step_id']=str(uuid4())
        self.assertEqual(self.client.post(self.base+'/advance',json=wrong).status_code,409)
        other=self.client.post('/conversations').json()['conversation_id']
        self.assertEqual(self.client.get(f'/conversations/{other}/agent-runs').json(),{'run':None})
        self.assertEqual(self.client.post(self.base.replace(self.cid,other)+'/advance',json=payload).status_code,404)
        self.client.post(self.base+'/pause')
        self.assertEqual(self.client.post(self.base+'/advance',json=payload).status_code,409)

    def test_cancellation_during_excel_wait_ignores_late_receipt(self):
        self.start();state=self.read();rid=self.agent_run.request_id
        self.client.post(f'/conversations/{self.cid}/requests/{rid}/cancel')
        self.assertEqual(self.agent_run.status,'CANCELLED')
        payload=dict(request_id=str(uuid4()),workspace=self.workspace,receipt=self.receipt(state,rows=self.rows))
        self.assertEqual(self.client.post(self.base+'/advance',json=payload).status_code,409)

    def test_repeat_and_iteration_guards_pause_without_claiming_completion(self):
        self.start();state=self.read()
        self.queue.append(('read_workspace',dict(column_ids=['name'])))
        again=self.advance('read_workspace',dict(column_ids=['name']),self.receipt(state,rows=self.rows))
        self.assertEqual(again['status'],'PAUSED');self.assertIn('중복 조회',again['answer'])
        self.assertIsNone(again['step']);self.assertEqual(len(self.agent_run.read_results),1)
        self.start();self.agent_run.steps=MAX_STEPS
        limited=self.advance();self.assertEqual(limited['status'],'PAUSED')

    def test_deadline_and_empty_read(self):
        self.start();self.agent_run.deadline=0
        self.assertEqual(self.advance()['status'],'PAUSED')
        self.start();state=self.read()
        done=self.advance('answer_question',dict(answer='일치하는 행이 없습니다.'),self.receipt(state,rows=[]))
        self.assertEqual(done['status'],'COMPLETED');self.assertEqual(done['observation']['row_count'],0)

    def test_invalid_rows_fail_before_next_model_call_and_no_truncation(self):
        self.start();state=self.read();bad=self.rows+[self.rows[0]];count=len(self.calls)
        result=self.advance(receipt=self.receipt(state,rows=bad))
        self.assertEqual(result['status'],'FAILED');self.assertEqual(len(self.calls),count)
        self.start();state=self.advance('compare_values',dict(settings=dict(column_id='name',method='sequence')))
        longrows=[dict(identity=1,excel_row=2,values=['a'*201])]
        result=self.advance(receipt=self.receipt(state,rows=longrows))
        self.assertEqual(result['status'],'FAILED');self.assertIn('200',result['answer'])

    def test_model_cannot_finish_without_actual_evidence(self):
        self.start();result=self.advance('answer_question',dict(answer='다 했습니다.'))
        self.assertEqual(result['status'],'FAILED');self.assertIn('실제 실행 결과 없이',result['answer'])

    def test_binding_other_workspace_and_replacing_started_job_rejected(self):
        self.start();state=self.write_step();jid=self.create_job(state)
        self.app.state.operation_jobs[jid].source.workspace_id=uuid4()
        payload=dict(step_id=state['step']['step_id'],kind='operation',job_id=jid)
        self.assertEqual(self.client.post(self.base+'/bind',json=payload).status_code,409)

    def test_resume_discards_unapplied_preview_but_preserves_actual_write_record(self):
        self.start();state=self.write_step();jid=self.create_job(state)
        self.app.state.operation_jobs[jid].status='PREVIEW_READY'
        self.chat('resume_agent',{},'직접 고쳤어. 최신 값으로 이어가줘')
        self.assertEqual(self.app.state.operation_jobs[jid].status,'CANCELLED')
        self.assertIsNone(self.agent_run.step)
        self.assertEqual(self.read()['status'],'WAITING_EXCEL')

    def test_read_response_cannot_change_scope_and_completed_retry_does_not_restart(self):
        self.start();state=self.read()
        workspace=copy.deepcopy(self.workspace);workspace['row_count']=2
        payload=dict(request_id=str(uuid4()),workspace=workspace,receipt=self.receipt(state,rows=self.rows[:2]))
        self.assertEqual(self.client.post(self.base+'/advance',json=payload).status_code,409)
        self.advance('answer_question',dict(answer='확인했습니다.'),self.receipt(state,rows=self.rows))
        count=len(self.calls);self.assertEqual(self.advance()['status'],'COMPLETED')
        self.assertEqual(len(self.calls),count)

    def test_formula_handoff_contains_only_this_steps_instruction_and_no_auto_write(self):
        self.start()
        state=self.advance('calculate_formula',dict(instruction='상호의 글자 수를 계산',input_column_ids=['name']))
        self.assertEqual(state['status'],'WAITING_USER')
        self.assertEqual(state['step']['action']['instruction'],'상호의 글자 수를 계산')
        self.assertEqual(state['step']['action']['column_ids'],['name'])
        self.assertEqual(self.app.state.formula_jobs,{})

    def test_model_timeout_is_reported_and_cancelled_without_followup(self):
        self.start()
        async def slow(messages): await asyncio.sleep(1)
        self.app.state.runtime.model.ainvoke=slow
        self.app.state.runtime.settings.llm.timeout_seconds=0.01
        self.assertIn('시간이 초과',self.advance()['answer'])
        self.assertEqual(self.agent_run.status,'FAILED')

    def test_local_completion_failure_keeps_job_link_for_explicit_reconciliation(self):
        self.start();state=self.write_step();jid=self.create_job(state)
        self.app.state.operation_jobs[jid].status='APPLIED'
        self.app.state.operation_jobs[jid].result_column_ids=['flag']
        self.advance(receipt=self.receipt(state,status='UNKNOWN',message='작업 정보 저장 실패'))
        self.assertEqual(self.agent_run.step['job']['job_id'],jid)
        self.chat('resume_agent',{},'결과를 확인했어. 최신 상태로 계속해줘')
        result=self.advance('read_workspace',dict(column_ids=['flag']))
        self.assertEqual(result['status'],'WAITING_EXCEL')
        self.assertEqual(len(self.agent_run.history),1)

    def test_new_goal_cannot_automatically_repeat_an_uncertain_write(self):
        self.start();state=self.write_step();jid=self.create_job(state)
        self.app.state.operation_jobs[jid].status='UNKNOWN'
        self.start();again=self.write_step()
        self.assertEqual(again['status'],'UNKNOWN')
        self.assertEqual(len(self.app.state.operation_jobs),1)

    def test_receipt_rejects_physical_rows_outside_current_target(self):
        self.start();state=self.read()
        result=self.advance(receipt=self.receipt(state,rows=[dict(identity=1,excel_row=100,values=['AA'])]))
        self.assertEqual(result['status'],'FAILED');self.assertIn('범위 밖',result['answer'])

    def test_repeated_read_is_corrected_before_excel_and_keeps_previous_evidence(self):
        self.start();first=self.read()
        second=self.advance('read_workspace',dict(column_ids=['flag']),self.receipt(first,rows=self.rows))
        self.queue.append(('read_workspace',dict(column_ids=['name'])))
        flags=[dict(identity=i,excel_row=i+1,values=['Y']) for i in range(1,4)]
        state=self.advance('update_matching_rows',dict(condition_column_id='name',operator='equals',value='AA',
            destination_column_id='flag',assigned_value='confirmed'),self.receipt(second,rows=flags))
        self.assertEqual(state['status'],'WAITING_USER')
        self.assertEqual(state['step']['action']['operation']['condition']['value'],'AA')
        self.assertEqual(len(self.calls[-1]['agent_run']['read_results']),2)
        self.assertEqual(self.calls[-1]['agent_run']['read_results'][0]['result']['groups'][0]['count'],2)
        self.assertEqual(self.app.state.operation_jobs,{})

    def test_scope_change_invalidates_read_evidence_and_allows_same_columns_again(self):
        self.start();first=self.read()
        scope=self.advance('change_scope',dict(mode='replace',column_id='flag',operator='equals',value='Y'),self.receipt(first,rows=self.rows))
        self.workspace['row_filter']=dict(column_id='flag',operator='equals',value='Y')
        again=self.advance('read_workspace',dict(column_ids=['name']),self.receipt(scope,message='조건 변경'))
        self.assertEqual(again['status'],'WAITING_EXCEL')
        self.assertEqual(self.calls[-1]['agent_run']['read_results'],[])

    def test_resume_discards_reads_before_using_manually_changed_values(self):
        self.start();first=self.read()
        self.advance('ask_user',dict(question='값을 확인해 주세요.'),self.receipt(first,rows=self.rows))
        self.assertTrue(self.agent_run.read_results)
        self.chat('resume_agent',{},'값을 직접 수정했어. 이어가줘')
        state=self.read()
        self.assertEqual(state['status'],'WAITING_EXCEL')
        self.assertEqual(self.calls[-1]['agent_run']['read_results'],[])

    def test_representative_codes_continue_automatically_with_validated_evidence(self):
        pairs=[('CNJIANGY0321L','장인 싱청'),('CNJIANGS5000A','장수 사강 국제'),('CNHUNANV0013P','샹탄 스틸')]
        self.workspace.update(row_count=7,columns=[dict(column_id=key,header=header,role='reference') for key,header in
            [('code','해외공급자부호'),('group','해외공급자상호 그룹'),('score','해외공급자상호 그룹 유사도 점수')]],target_column_ids=['group'])
        data=[]
        for code,group in pairs:data.extend([[code,group,'100'],[code,'기존 다른 그룹','30']])
        data.append(['OTHER','보존할 그룹','20'])
        self.start_code_groups()
        read=dict(column_ids=['code','group','score'],condition=dict(column_id='score',operator='equals',value='100'))
        state=self.advance('read_workspace',read)
        for index,(code,group) in enumerate(pairs):
            rows=[dict(identity=i+1,excel_row=i+2,values=values) for i,values in enumerate(data) if values[2]=='100']
            if index==0:self.queue.append(('read_workspace',read))
            state=self.advance('apply_group_by_code',dict(code_column_id='code',group_column_id='group',score_column_id='score',
                code=code,group=group),self.receipt(state,rows=rows))
            self.assertTrue(state['step']['action']['auto_apply'])
            self.assertEqual(state['status'],'WAITING_USER',state)
            operation=state['step']['action']['operation']
            self.assertEqual(operation['condition'],dict(column_id='code',operator='equals',value=code))
            self.assertEqual(operation['condition_scope'],'current')
            # The UI resolves the existing output header before creating the job.
            operation['output']=dict(mode='existing',column_id='group',name='해외공급자상호 그룹')
            jid=self.create_job(state);url=f'/operation-jobs/{jid}'
            selected=[dict(excel_row=i+2,values=[values[0]]) for i,values in enumerate(data) if values[0]==code]
            preview=self.client.post(url+'/preview',params={'conversation_id':self.cid},json={'rows':selected,'selected_count':2})
            self.assertEqual(preview.status_code,200,preview.text)
            self.assertEqual([r['excel_row'] for r in preview.json()['rows']],[index*2+2,index*2+3])
            for suffix,payload in [('status',{'status':'PREVIEW_READY'}),('apply',{'mode':'existing','column_id':'group','name':'공급자 그룹'}),
                                   ('status',{'status':'APPLIED','result_column_ids':['group']})]:
                response=self.client.post(url+'/'+suffix,params={'conversation_id':self.cid},json=payload)
                self.assertEqual(response.status_code,200,response.text)
            data[index*2+1][1]=group
            if index<2:
                state=self.advance('read_workspace',read,self.receipt(state))
                self.assertEqual(state['status'],'WAITING_EXCEL')
                self.assertEqual(self.calls[-1]['agent_run']['read_results'],[])
                self.assertEqual(len(self.calls[-1]['agent_run']['completed_jobs']),index+1)
            else:
                state=self.advance('answer_question',{'answer':'세 부호의 그룹 변경 적용이 완료됐습니다.'},self.receipt(state))
        self.assertEqual(state['status'],'COMPLETED')
        self.assertEqual(data[-1],['OTHER','보존할 그룹','20'])
        self.assertEqual(len(self.app.state.operation_jobs),3)
        self.assertEqual(self.agent_run.steps,7)

    def test_numeric_column_ids_read_then_propagate_verified_representative_code(self):
        self.workspace.update(columns=[dict(column_id=key, header=header, role='reference') for key, header in
            [('2', '해외공급자부호'), ('3', '해외공급자상호'), ('5', '해외공급자상호 그룹'), ('6', '유사도 점수')]],
            target_column_ids=['5'])
        message = '유사도점수가 100점인 해외거래처부호가 있으면 해당 해외거래처부호를 가진 값들은 같은 그룹명으로 통일해줄래?'
        self.start(message, message)
        state = self.advance('read_workspace', dict(column_ids=[2, 3, 5, 6]))
        self.assertEqual(state['status'], 'WAITING_EXCEL')
        self.assertEqual(state['step']['action']['read']['column_ids'], ['2', '3', '5', '6'])
        rows = [dict(identity=1, excel_row=2, values=['00123', 'COMPANY A', '그룹 A', '100']),
                dict(identity=2, excel_row=3, values=['00123', 'COMPANY B', '', '60'])]
        state = self.advance('read_workspace', dict(column_ids=[2, 3, 5, 6],
            condition=dict(column_id=6, operator='equals', value='100')), self.receipt(state, rows=rows))
        self.assertEqual(state['step']['action']['read']['condition'],
                         dict(column_id='6', operator='equals', value='100'))
        state = self.advance('apply_group_by_code', dict(code_column_id=2, group_column_id=5,
            score_column_id=6, code='00123', group='그룹 A'), self.receipt(state, rows=rows[:1]))
        self.assertEqual(state['status'], 'WAITING_USER')
        self.assertTrue(state['step']['action']['auto_apply'])
        operation = state['step']['action']['operation']
        self.assertEqual(operation['destination_column_id'], '5')
        self.assertEqual(operation['condition'], dict(column_id='2', operator='equals', value='00123'))
        self.assertEqual(operation['assigned_value'], '그룹 A')
        self.assertEqual(self.queue, [])

    def test_unknown_numeric_column_id_is_not_interpreted_as_column_position(self):
        self.start()
        self.queue.append(('read_workspace', dict(column_ids=[1])))
        state = self.advance('read_workspace', dict(column_ids=[1]))
        self.assertEqual(state['status'], 'FAILED')
        self.assertIsNone(state['step'])
        self.assertIsNone(state['observation'])
        self.assertIn('열 식별자', state['answer'])
        self.assertNotIn('이해하지 못', state['answer'])
        self.assertFalse(self.app.state.operation_jobs)

    def test_automatic_group_requires_unambiguous_real_100_point_evidence(self):
        args=dict(code_column_id='code',group_column_id='group',score_column_id='score',code='A',group='그룹 A')
        for case in ['missing','conflict','blank','wrong_value','wrong_score','same_column']:
            with self.subTest(case=case):
                self.workspace.update(columns=[dict(column_id=key,header=key,role='reference') for key in ['code','group','score']],target_column_ids=['group'])
                self.start_code_groups()
                if case!='missing':
                    state=self.advance('read_workspace',dict(column_ids=['code','group','score'],condition=dict(column_id='score',operator='equals',value='100')))
                    rows=[dict(identity=1,excel_row=2,values=['A','그룹 A','100'])]
                    if case=='conflict': rows.append(dict(identity=2,excel_row=3,values=['A','다른 그룹','100']))
                    if case=='blank': rows[0]['values'][1]=''
                    if case=='wrong_score': rows[0]['values'][2]='90'
                    receipt=self.receipt(state,rows=rows)
                else: receipt=None
                supplied={**args,'group':'추측한 그룹'} if case=='wrong_value' else {**args,'score_column_id':'group'} if case=='same_column' else args
                self.queue.append(('apply_group_by_code',supplied))
                result=self.advance('ask_user',dict(question='대표값을 확인해줘'),receipt)
                self.assertEqual(result['status'],'WAITING_USER')
                self.assertIsNone(result['step'])
                self.assertEqual(self.app.state.operation_jobs,{})

    def test_automatic_group_cannot_bind_a_different_change(self):
        self.start()
        self.agent_run.status='WAITING_USER'
        self.agent_run.step=dict(step_id=str(uuid4()),job=None,action=dict(type='configure_operation',auto_apply=True,
            operation=dict(kind='set',column_ids=['name'],condition=dict(column_id='name',operator='equals',value='AA'),
                           destination_column_id='flag',assigned_value='Y',condition_scope='current')))
        state={'step':self.agent_run.step}
        operation={**state['step']['action']['operation'],'assigned_value':'UNEXPECTED'}
        jid=str(uuid4())
        response=self.client.post('/operation-jobs',json=dict(operation_job_id=jid,conversation_id=self.cid,
            workspace_id=self.workspace['workspace_id'],worksheet_id='sheet',table_id='table',task_type='investigation',
            row_start=1,row_count=3,operation=operation))
        self.assertEqual(response.status_code,200,response.text)
        response=self.client.post(self.base+'/bind',json=dict(step_id=state['step']['step_id'],job_id=jid,kind='operation'))
        self.assertEqual(response.status_code,409,response.text)
        self.assertIsNone(self.agent_run.step['job'])

    def test_name_matching_goal_never_exposes_code_propagation_or_its_instructions(self):
        message='해외공급자상호 정제와 회사명에서 유사도비교한 후에 그룹명으로 묶어줄래?'
        self.start(message)
        state=self.read()
        self.assertNotIn('apply_group_by_code', self.tool_sets[-1])
        self.assertNotIn('먼저 기준 점수·부호·그룹 열을 읽어', self.prompts[-1])
        self.assertEqual(self.calls[-1]['agent_run']['user_request'], message)
        self.assertIsNone(self.agent_run.code_grouping_request)
        result=self.advance('answer_question',dict(answer='요청한 비교를 마쳤어.'),self.receipt(state,rows=self.rows))
        self.assertEqual(result['status'],'COMPLETED')
        self.assertFalse(self.app.state.operation_jobs)

    def test_matching_goal_cannot_add_y_update_from_model_summary_or_observed_values(self):
        message = 'PDF 회사명과 유사도를 비교하고 그룹명으로 묶어줘'
        self.start(message)
        self.agent_run.goal = message + ' 이후 판정을 Y로 변경'
        state = self.read()
        self.queue.append(('update_matching_rows', dict(condition_column_id='name', operator='not_blank',
            value='', destination_column_id='flag', assigned_value='Y')))
        result = self.advance('answer_question', dict(answer='요청한 비교 결과를 확인했어.'),
                              self.receipt(state, rows=self.rows))
        self.assertEqual(result['status'], 'COMPLETED')
        self.assertIsNone(result['step'])
        self.assertFalse(self.app.state.operation_jobs)

    def test_explicit_y_matching_followup_remains_available(self):
        self.start('PDF 회사명과 유사도를 비교한 후 판정 열을 Y로 변경해줘')
        state = self.write_step()
        self.assertEqual(state['step']['action']['operation']['destination_column_id'], 'flag')
        self.assertEqual(state['step']['action']['operation']['assigned_value'], 'Y')

    def test_new_goal_does_not_inherit_prior_code_grouping_but_explicit_resume_keeps_it(self):
        self.start_code_groups();old=self.agent_run
        state=self.read()
        self.assertIn('apply_group_by_code',self.tool_sets[-1])
        self.advance('ask_user',dict(question='확인 후 이어가줘'),self.receipt(state,rows=self.rows))
        self.chat('resume_agent',{},'확인했어. 이어가줘')
        self.read()
        self.assertIn('apply_group_by_code',self.tool_sets[-1])
        self.start('상호와 회사명을 유사도 비교해서 그룹명으로 묶어줘')
        self.assertNotEqual(old.id,self.rid)
        self.assertEqual(old.status,'PAUSED')
        self.read()
        self.assertNotIn('apply_group_by_code',self.tool_sets[-1])
        self.assertIsNone(self.agent_run.code_grouping_request)

    def test_model_cannot_authorize_code_grouping_using_an_old_or_unrelated_quote(self):
        for quote in ['100점인 행의 부호를 대표로 삼아 같은 부호는 같은 그룹으로 묶어줘',
                      '회사명 유사도 비교 후 그룹으로 묶어줘']:
            self.queue.append(('start_agent',dict(goal='100점 대표 부호로 그룹 연결',code_grouping_request=quote)))
            reply=self.chat('ask_user',dict(question='현재 요청만 처리할게'), '회사명 유사도 비교 후 그룹으로 묶어줘')
            self.assertIsNone(reply['ui_action'])
            self.assertFalse(self.app.state.conversations._conversations[self.cid].agent_runs)

    def test_model_expanded_goal_does_not_grant_code_grouping(self):
        message='회사명 유사도 비교 후 그룹으로 묶어줘'
        reply=self.chat('start_agent',dict(goal='유사도 매칭 후 100점 대표 부호로 같은 부호의 그룹 연결'),message)
        self.rid=reply['ui_action']['run_id'];self.base=f'/conversations/{self.cid}/agent-runs/{self.rid}'
        self.read()
        self.assertEqual(self.calls[-1]['agent_run']['user_request'],message)
        self.assertNotIn('apply_group_by_code',self.tool_sets[-1])

    def test_unrequested_automatic_decision_is_rejected_even_if_it_bypasses_tool_selection(self):
        self.start()
        with patch('agents.request_graph.run_request_graph',return_value=dict(intent='apply_group',answer='범위 밖 변경')):
            result=self.advance()
        self.assertEqual(result['status'],'FAILED')
        self.assertIn('지시가 없습니다',result['answer'])
        self.assertIsNone(result['step'])
        self.assertFalse(self.app.state.operation_jobs)

    def test_public_steps_keep_the_chat_origin_across_advances_and_replace_it_for_new_goals(self):
        first = self.start()
        with patch('builtins.print') as output:
            state = self.read()
        model_event = next(json.loads(call.args[0]) for call in output.call_args_list if json.loads(call.args[0]).get('event') == 'model.started')
        self.assertEqual(model_event['origin_request_id'], first['request_id'])
        self.assertEqual(model_event['request_id'], self.last_payload['request_id'])
        self.assertEqual(state['origin_request_id'], first['request_id'])
        self.assertEqual(self.agent_run.request_id, self.last_payload['request_id'])
        self.advance('ask_user', dict(question='확인하고 이어가줘'), self.receipt(state, rows=self.rows))
        resumed = self.chat('resume_agent', {}, '확인했어. 이어가줘')
        self.assertEqual(self.read()['origin_request_id'], resumed['request_id'])
        second = self.start('현재 값을 다시 확인해줘')
        self.assertEqual(self.read()['origin_request_id'], second['request_id'])
        self.assertNotEqual(first['request_id'], second['request_id'])
