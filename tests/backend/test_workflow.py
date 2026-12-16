import copy
import json
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from pydantic import ValidationError

from session_fixture import session_headers
from api.chat import router as chat_router
from api.formula_jobs import router as formula_router
from api.errors import service_error_response
from repositories.conversation_repository import MemoryConversationRepository, ConversationNotFound
from services.errors import ServiceError
from services.chat.service import build_task_context
from services.chat.state import WorkFlowState
from services.execution_history import execution_history_context
from services.formula.schemas import CreateFormulaJobRequest, FormulaPlan
from services.operations.jobs import CreateOperationJob, OperationJob
from agents.request_tools import build_request_tools
from models.codex_adapter import CodexModel


class WorkflowTests(unittest.TestCase):
    def test_paused_group_review_tool_cannot_open_card(self):
        self.decision = {'intent': 'group_review'}
        response = self.client.post('/chat', json={'conversation_id': self.cid, 'request_id': str(uuid4()),
            'message': '모델을 같은 대상끼리 묶으면서 검토하고 싶어', 'workspace': self.workspace})
        self.assertEqual(response.status_code, 502, response.text)
        self.assertNotIn('ui_action', response.json())
        self.assertEqual(self.app.state.operation_jobs, {})
        self.assertEqual(self.planning_inputs, [])

    def test_conditional_mark_request_cannot_become_whole_table_set(self):
        self.decision = {'intent': 'conditional_mark'}
        response = self.client.post('/chat', json={'conversation_id': self.cid, 'request_id': str(uuid4()),
            'message': '해외공급자 상호가 JIANGSU SHAGANG INTL TRADE이거나 이거랑 비슷한 것끼리만 분석대상이라는 새로운 열에 분석대상이라고 적어줄래?',
            'workspace': self.workspace})
        self.assertEqual(response.status_code, 502, response.text)
        self.assertNotIn('ui_action', response.json())
        self.assertEqual(self.app.state.operation_jobs, {})

    def test_scope_change_chat_carries_prior_scope_without_creating_a_write_job(self):
        self.workspace['row_filter'] = dict(column_id='model', operator='equals', value='Y')
        self.decision = {'intent':'scope'}
        response = self.client.post('/chat', json={'conversation_id':self.cid,'request_id':str(uuid4()),
            'message':'현재 대상에 모델규격명이 B인 행도 추가해줘','workspace':self.workspace})
        self.assertEqual(response.status_code,200,response.text)
        action = response.json()['ui_action']
        self.assertEqual(action['type'],'change_scope')
        self.assertEqual(action['expected_filter'],self.workspace['row_filter'])
        self.assertEqual(action['request']['mode'], 'include')
        self.assertEqual(action['request']['condition'], dict(column_id='model',operator='equals',value='B'))
        self.assertEqual(action['request']['condition_ids'], [])
        self.assertEqual(self.app.state.operation_jobs,{})

    def test_stale_review_decision_is_explained_without_ui_action(self):
        from unittest.mock import AsyncMock, patch
        from agents.request_router import RequestDecision
        decision = RequestDecision(intent='group_review', answer='검토 화면을 열었습니다.', analysis_column_ids=['model'])
        with patch('services.chat.service.route_request', new=AsyncMock(return_value=(decision, []))):
            response = self.client.post('/chat', json={'conversation_id': self.cid, 'request_id': str(uuid4()),
                'message': '묶음 검토', 'workspace': self.workspace})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIsNone(response.json()['ui_action'])
        self.assertIn('현재 사용하지 않습니다', response.json()['answer'])
        self.assertEqual(self.app.state.operation_jobs, {})

    def test_found_formula_input_does_not_ask_user_to_select_excel_cells(self):
        self.workspace.update(task_type='investigation', row_count=3092,
            columns=[dict(column_id='3',header='해외공급자상호',role='company_name'),
                     dict(column_id='memo',header='메모',role='reference')],
            target_column_ids=['memo'],last_result_column_ids=['memo'])
        self.decision = {'intent':'start_task','task_type':'formula','formula_column_ids':['3']}
        response = self.client.post('/chat',json={'conversation_id':self.cid,'request_id':str(uuid4()),
            'message':'분석대상 열을 만들고 해외공급자상호가 JIANGSU SHAGANG INTL TRADE인 경우 Y, 아닌 경우 N으로 채워줘',
            'workspace':self.workspace})
        self.assertEqual(response.status_code,200,response.text)
        data = response.json()
        self.assertEqual(data['ui_action']['column_ids'],['3'])
        self.assertEqual(data['ui_action']['workspace_id'],self.wid)
        self.assertIn('해외공급자상호',data['answer'])
        self.assertIn('따로 선택할 필요는 없습니다',data['answer'])
        self.assertNotIn('범위를 선택하고',data['answer'])

    def test_explicit_existing_column_update_produces_conditional_operation_not_group_review(self):
        self.workspace.update(task_type='investigation', row_count=3092,
            columns=[dict(column_id='source',header='해외거래처상호',role='company_name'),
                     dict(column_id='flag',header='분석대상여부',role='reference')],
            target_column_ids=['flag'], last_result_column_ids=['flag'])
        self.decision = {'intent':'conditional_update'}
        response = self.client.post('/chat',json={'conversation_id':self.cid,'request_id':str(uuid4()),
            'message':"해외거래처상호에 JIANGSU SHANGANG이 존재하면 분석대상여부열을 ‘Y’로 바꿔줘", 'workspace':self.workspace})
        self.assertEqual(response.status_code,200,response.text)
        action=response.json()['ui_action']
        self.assertEqual(action['type'],'configure_operation')
        self.assertEqual(action['operation']['condition'],dict(column_id='source',operator='contains',value='JIANGSU SHANGANG'))
        self.assertEqual(action['operation']['destination_column_id'],'flag')
        self.assertEqual(self.app.state.operation_jobs,{})
        self.assertEqual(self.planning_inputs,[])

    def test_conditional_scope_reaches_ui_action_without_changing_saved_filter(self):
        self.workspace.update(task_type='investigation',row_count=3092,
            columns=[dict(column_id='source',header='상호',role='reference'),dict(column_id='flag',header='판정',role='reference')],
            target_column_ids=['flag'],last_result_column_ids=['flag'],
            row_filter=dict(column_id='flag',operator='equals',value='N'))
        for scope,word in [('current','그중에서'),('all','전체에서')]:
            self.decision={'intent':'conditional_update','scope':scope}
            response=self.client.post('/chat',json={'conversation_id':self.cid,'request_id':str(uuid4()),
                'message':word+' 상호에 JIANGSU SHANGANG이 들어 있으면 판정을 Y로 바꿔줘','workspace':self.workspace})
            self.assertEqual(response.status_code,200,response.text)
            self.assertEqual(response.json()['ui_action']['operation']['condition_scope'],scope)
            self.assertEqual(self.context['workspace']['row_filter'],self.workspace['row_filter'])
            self.assertIn('작업표 전체에서' if scope=='all' else '현재 작업 범위 안에서',response.json()['answer'])

    def setUp(self):
        self.repo = MemoryConversationRepository()
        app = FastAPI()
        app.include_router(chat_router)
        app.include_router(formula_router)
        app.add_exception_handler(ServiceError, service_error_response)
        app.add_exception_handler(ConversationNotFound, service_error_response)
        self.planning_inputs = []
        self.decision = {'intent': 'start_task', 'task_type': 'formula',
                         'formula_column_ids': ['trade', 'cleaned'], 'answer': '입력 열을 확인하세요.'}
        async def respond(prompt, payload):
            self.planning_inputs.append(payload)
            return AIMessage(content=json.dumps(self.plan))

        async def execute(prompt, schema):
            payload = json.loads(prompt.split("\n", 1)[1])
            self.context = json.loads(payload['conversation'][1]['content'])['task_context']
            if payload['conversation'][-1]['role'] == 'tool':
                name, args = 'ask_user', {'question': '수식에 사용할 열을 알려주세요.'}
            elif self.decision['intent'] == 'scope':
                name, args = 'change_scope', dict(mode='include',column_id='model',value='B')
            elif self.decision['intent'] == 'group_review':
                name, args = 'open_group_review', {'column_id': 'model'}
            elif self.decision['intent'] == 'conditional_mark':
                name, args = 'set_value', dict(column_id='model', match_text='JIANGSU SHAGANG INTL TRADE', output_name='분석대상', value='분석대상')
            elif self.decision['intent'] == 'conditional_update':
                name, args = 'update_matching_rows', dict(condition_column_id='source',operator='contains',value='JIANGSU SHANGANG',destination_column_id='flag',assigned_value='Y',scope=self.decision.get('scope','current'))
            elif self.decision['intent'] == 'operation':
                op = self.decision['operation']
                name, args = 'replace_text', dict(column_id=op['column_ids'][0],
                                                find=op['find'], replacement=op['replacement'])
            else:
                name, args = 'start_task', dict(task_type=self.decision['task_type'],
                    input_column_ids=self.decision.get('formula_column_ids'))
            return dict(name=name, arguments=json.dumps(args))

        model = CodexModel('test')
        model._execute = execute
        app.state.runtime = SimpleNamespace(settings=SimpleNamespace(llm=SimpleNamespace(provider='codex_cli', timeout_seconds=1)),
            model=model, tools_prompt='router', respond=respond, formula_prompt='formula')
        app.state.conversations = self.repo
        app.state.formula_jobs = {}
        app.state.operation_jobs = {}
        self.app = app
        self.client = TestClient(app, headers=session_headers(app))
        self.cid = self.client.post('/conversations').json()['conversation_id']
        self.wid = str(uuid4())
        self.workspace = {'workspace_id': self.wid, 'worksheet_id': 'sheet', 'table_id': 'table',
            'task_type': 'model_normalization', 'sheet_name': 'Sheet1', 'row_count': 90000,
            'target_column_ids': ['replaced'], 'last_result_column_ids': ['replaced'],
            'columns': [{'column_id': key, 'header': header, 'role': role} for key, header, role in [
                ('declared','신고품명','declared_name'), ('trade','거래품명','trade_name'),
                ('model','모델규격명','model_spec'), ('grouped','통일 결과','result'),
                ('replaced','치환 결과','result'), ('cleaned','모델규격명 정제','result'),
                ('formula-result','조건 추출','result')]]}
        self.source = {'task_type': 'formula', 'conversation_id': self.cid, 'formula_job_id': str(uuid4()),
            'instruction': '거래품명의 마지막 단어가 모델규격명 정제에 있을 경우 추출해줘',
            'worksheet_id': 'sheet', 'sheet_name': 'Sheet1', 'address': 'Sheet1!C2:Z90001',
            'row_start': 1, 'row_count': 90000, 'column_start': 2, 'column_count': 24,
            'workspace_id': self.wid, 'table_id': 'table', 'workspace_task_type': 'model_normalization',
            'input_columns': [dict(column_id='trade',column_index=2,header='거래품명',role='trade_name'),
                              dict(column_id='cleaned',column_index=25,header='모델규격명 정제',role='result')],
            'samples': [{'cells': ['FOO AB1','AB1 VVV']}]}
        self.plan = {'version':1,'summary':'두 입력 열을 비교합니다.', 'actions':[
            {'target_range':'AA2:AA90001','anchor_cell':'AA2','formula':'=IF(ISNUMBER(SEARCH(C2,Z2)),C2,"")',
             'mode':'fill_down','output_label':'조건 추출'}]}
        self.result = {'targets':[{'row_start':1,'row_count':90000,'column_start':26,'column_count':1}],
                       'result_column_ids':['formula-result']}

    def chat(self):
        return self.client.post('/chat', json={'conversation_id':self.cid,'request_id':str(uuid4()),
            'message':'후속 작업', 'workspace':self.workspace})

    def preview(self):
        response = self.client.post('/formula-jobs', json=self.source)
        self.assertEqual(response.status_code,200,response.text)
        self.base = '/formula-jobs/'+self.source['formula_job_id']
        planned = self.client.post(self.base+'/analyze')
        self.assertEqual(planned.json()['status'],'PREVIEW_READY',planned.text)
        self.path = self.base+'/previews/'+planned.json()['preview']['preview_id']
        return planned.json()

    def approve(self):
        response = self.client.post(self.path+'/approve',json={'target_ranges':['AA2:AA90001']})
        self.assertEqual(response.status_code,200,response.text)

    def seed_operation(self, result, operation):
        job = OperationJob(source=CreateOperationJob(operation_job_id=uuid4(),conversation_id=self.cid,
            workspace_id=self.wid,worksheet_id='sheet',table_id='table',task_type='model_normalization',
            row_start=1,row_count=90000,operation=operation),status='APPLIED',result_column_ids=[result])
        self.app.state.operation_jobs[str(job.source.operation_job_id)] = job

    def test_group_replace_formula_then_edit_earlier_result(self):
        self.seed_operation('grouped', {'kind':'group','column_ids':['declared','trade'],
                                       'value_column_id':'cleaned','group_mode':'first_non_empty'})
        self.seed_operation('replaced', {'kind':'replace','column_ids':['model'],'find':'X','replacement':'Y'})
        response = self.chat()
        self.assertEqual(response.status_code,200,response.text)
        action = response.json()['ui_action']
        self.assertEqual(action['column_ids'],['trade','cleaned'])
        self.assertEqual(action['workspace_id'],self.wid)
        self.preview()
        self.assertEqual(self.planning_inputs[-1]['selection']['input_columns'][1]['column_index'],25)
        self.approve()
        self.assertEqual(self.client.get(self.base).json()['status'],'APPLYING')
        done = self.client.post(self.path+'/complete',json=self.result)
        self.assertEqual(done.status_code,200,done.text)
        self.decision = {'intent':'operation','operation':{'kind':'replace','column_ids':['grouped'],
            'find':'X','replacement':'Y'},'answer':'예전 통일 결과를 수정합니다.'}
        response = self.chat()
        self.assertEqual(response.json()['ui_action']['operation']['column_ids'],['grouped'])
        records = self.context['execution_history']['records']
        self.assertEqual({r['kind'] for r in records},{'group','replace','formula'})
        self.assertTrue(next(r for r in records if r['kind']=='formula')['result_columns'][0]['can_continue'])
        state = self.repo._conversations[self.cid].workflow
        self.assertEqual(state.task_type,'model_normalization')
        self.assertEqual(state.phase,'WORKSPACE_READY')
        self.assertIsNone(state.active_formula_job_id)
        self.decision['operation']['column_ids']=['formula-result']
        self.assertEqual(self.chat().json()['ui_action']['operation']['column_ids'],['formula-result'])

    def test_missing_formula_columns_asks_instead_of_using_last_selection(self):
        self.decision.pop('formula_column_ids')
        reply = self.chat()
        self.assertEqual(reply.status_code,200)
        self.assertIsNone(reply.json()['ui_action'])
        self.assertIn('사용할 열',reply.json()['answer'])

    def test_client_preview_failure_reaches_next_chat_and_requires_new_preparation(self):
        self.preview()
        error='수식의 새 결과 열은 작업표 오른쪽 빈 공간에 저장해.'
        for _ in range(2):
            reply=self.client.post(self.path+'/failed',json={'error_message':error})
            self.assertEqual(reply.status_code,200,reply.text)
            self.assertEqual(reply.json()['status'],'FAILED')
        self.chat()
        active=self.context['active_formula_job']
        self.assertEqual(active['status'],'FAILED');self.assertEqual(active['error'],error)
        self.assertEqual(active['analysis'],error)
        record=next(r for r in self.context['execution_history']['records'] if r['kind']=='formula')
        self.assertEqual(record['status'],'FAILED');self.assertEqual(record['error'],error)
        self.assertIsNone(record['executed_range'])
        tools={tool.name:tool for tool in build_request_tools(self.context)}
        with self.assertRaisesRegex(ValueError,'미리보기가 없습니다'):
            tools['change_output'].invoke({'output':{'mode':'new'}})
        self.assertEqual(self.client.post(self.path+'/approve').status_code,409)
        stale_path=self.path
        refreshed=self.client.post(self.base+'/analyze').json()
        self.assertEqual(refreshed['status'],'PREVIEW_READY')
        self.assertEqual(self.client.post(stale_path+'/failed',json={'error_message':error}).status_code,409)
        self.assertEqual(self.client.get(self.base).json()['status'],'PREVIEW_READY')

    def test_preview_failure_cannot_downgrade_started_unknown_or_completed_writes(self):
        self.preview();self.approve()
        for status in ['APPLYING','UNKNOWN','APPLIED']:
            job=self.app.state.formula_jobs[self.source['formula_job_id']]
            job.status=status
            reply=self.client.post(self.path+'/failed',json={'error_message':'late failure'})
            self.assertEqual(reply.status_code,409,reply.text);self.assertEqual(job.status,status)

    def test_confirmed_stop_before_write_allows_next_job_without_reusing_approval(self):
        from services.write_recovery import ensure_resolved
        self.preview(); self.approve()
        job = self.app.state.formula_jobs[self.source['formula_job_id']]
        result = self.client.post(self.path+'/not-applied', json={'error_message':'입력이 변경됨'})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(job.status, 'NOT_APPLIED')
        ensure_resolved(self.app.state, job.source)
        self.assertEqual(self.client.post(self.path+'/approve').status_code, 409)
        self.assertEqual(self.client.post(self.path+'/complete', json=self.result).status_code, 409)
        self.assertEqual(self.chat().status_code, 200)
        self.source['formula_job_id'] = str(uuid4())
        self.preview(); self.approve()
        self.assertEqual(self.client.post(self.path+'/complete', json=self.result).status_code, 200)

    def test_no_write_report_cannot_unlock_uncertain_completed_or_evidenced_writes(self):
        self.preview(); self.approve()
        job = self.app.state.formula_jobs[self.source['formula_job_id']]
        for status, evidence in [('UNKNOWN',None),('APPLIED',None),('APPLYING',{'blocks': []})]:
            job.status, job.write_evidence = status, evidence
            result = self.client.post(self.path+'/not-applied', json={'error_message':'늦은 응답'})
            self.assertEqual(result.status_code, 409, result.text)
            self.assertEqual(job.status, status)
            self.assertEqual(job.write_evidence, evidence)

    def test_failed_or_uncertain_apply_cannot_complete_reapprove_or_replan(self):
        self.preview(); self.approve()
        self.assertEqual(self.client.post(self.path+'/unknown').json()['status'],'UNKNOWN')
        for endpoint,body in [(self.path+'/complete',self.result),
                              (self.path+'/approve',{'target_ranges':['AA2:AA90001']}),
                              (self.base+'/analyze',None)]:
            response=self.client.post(endpoint,json=body)
            self.assertEqual(response.status_code,409,response.text)
        self.assertEqual(len(self.planning_inputs),1)
        self.chat()
        record=next(r for r in self.context['execution_history']['records'] if r['kind']=='formula')
        self.assertEqual(record['status'],'UNKNOWN')
        self.assertEqual(record['result_columns'],[])
        self.assertIsNone(record['executed_range'])

    def test_formula_history_uses_completed_targets_instead_of_input_rows(self):
        self.plan['actions'] = [
            {**self.plan['actions'][0], 'target_range': 'AA5', 'anchor_cell': 'AA5', 'mode': 'single'},
            {**self.plan['actions'][0], 'target_range': 'AB5', 'anchor_cell': 'AB5', 'mode': 'single'},
        ]
        self.preview()
        self.chat()
        self.assertIsNone(self.context['execution_history']['records'][0]['executed_range'])
        approved = self.client.post(self.path+'/approve', json={'target_ranges': ['AA5', 'AB5']})
        self.assertEqual(approved.status_code, 200, approved.text)
        completed = self.client.post(self.path+'/complete', json={
            'targets': [
                {'row_start': 4, 'row_count': 1, 'column_start': 26, 'column_count': 1},
                {'row_start': 4, 'row_count': 1, 'column_start': 27, 'column_count': 1},
            ], 'result_column_ids': ['formula-result', 'second-result'],
        })
        self.assertEqual(completed.status_code, 200, completed.text)
        self.chat()
        self.assertEqual(self.context['execution_history']['records'][0]['executed_range'], {'targets': [
            {'first_excel_row': 5, 'row_count': 1, 'first_excel_column': 27, 'column_count': 1},
            {'first_excel_row': 5, 'row_count': 1, 'first_excel_column': 28, 'column_count': 1},
        ]})

    def test_history_keeps_ten_newest_operations_and_formulas_combined(self):
        operation_ids = []
        for index in range(12):
            self.seed_operation('replaced', {'kind': 'replace', 'column_ids': ['model'],
                                            'find': 'X', 'replacement': 'Y'})
            job_id = next(reversed(self.app.state.operation_jobs))
            operation_ids.append(job_id)
            self.app.state.operation_jobs[job_id].created_at = datetime(2020, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=index)

        def history():
            return execution_history_context(self.app.state.operation_jobs, self.app.state.formula_jobs,
                                             conversation_id=self.cid, workspace=self.workspace)

        self.assertEqual([r['job_id'] for r in history()['records']], list(reversed(operation_ids))[:10])
        self.assertEqual(history()['omitted_count'], 2)
        self.preview(); self.approve()
        completed = self.client.post(self.path+'/complete', json=self.result)
        self.assertEqual(completed.status_code, 200, completed.text)
        records = history()['records']
        self.assertEqual([r['job_id'] for r in records],
                         [self.source['formula_job_id']] + list(reversed(operation_ids))[:9])
        self.assertEqual(history()['omitted_count'], 3)
        self.assertEqual(records[0]['executed_range']['targets'][0]['row_count'], 90000)

    def test_completion_validates_actual_ranges_ids_and_is_idempotent(self):
        self.preview();self.approve()
        for mutation in [dict(result_column_ids=[]),dict(result_column_ids=['trade']),
                         dict(targets=[{'row_start':1,'row_count':89999,'column_start':26,'column_count':1}])]:
            self.assertEqual(self.client.post(self.path+'/complete',json={**self.result,**mutation}).status_code,409)
            self.assertEqual(self.client.get(self.base).json()['status'],'APPLYING')
        for _ in range(2):
            self.assertEqual(self.client.post(self.path+'/complete',json=self.result).status_code,200)
        self.assertEqual(self.client.post(self.path+'/unknown').status_code,409)
        self.assertEqual(self.client.post(self.path+'/complete',json={**self.result,'result_column_ids':['different']}).status_code,409)

    def test_bad_approval_never_mutates_preview(self):
        preview=self.preview()['preview']
        response=self.client.post(self.path+'/approve',json={'target_ranges':['C2:C90001']})
        self.assertEqual(response.status_code,422,response.text)
        job=self.client.get(self.base).json()
        self.assertEqual(job['status'],'PREVIEW_READY')
        self.assertEqual(job['preview'],preview)
        with self.assertRaises(ValidationError):
            FormulaPlan.model_validate({**self.plan,'actions':[self.plan['actions'][0],
                {**self.plan['actions'][0],'target_range':'$AA$2:$AA$90001','anchor_cell':'$AA$2'}]})

    def test_scope_and_deleted_result_do_not_leak_into_next_workspace(self):
        self.preview();self.approve();self.client.post(self.path+'/complete',json=self.result)
        original=copy.deepcopy(self.workspace)
        self.workspace['columns']=[c for c in self.workspace['columns'] if c['column_id']!='formula-result']
        self.chat()
        record=next(r for r in self.context['execution_history']['records'] if r['kind']=='formula')
        self.assertFalse(record['result_columns'][0]['can_continue'])
        self.workspace['workspace_id']=str(uuid4())
        self.chat()
        self.assertEqual(self.context['execution_history']['records'],[])
        self.assertIsNone(self.context['active_formula_job'])
        self.assertEqual(self.context['phase'],'WORKSPACE_READY')
        other=copy.deepcopy(self.source);other.update(formula_job_id=str(uuid4()),workspace_id=self.workspace['workspace_id'])
        self.client.post('/formula-jobs',json=other)
        job=self.app.state.formula_jobs[other['formula_job_id']]
        self.assertEqual(job.planning_context.previous_plans,())
        self.assertIsNone(job.planning_context.previous_plan)

    def test_input_column_mapping_rejects_partial_duplicate_or_outside_scope(self):
        self.assertEqual(len(CreateFormulaJobRequest.model_validate(self.source).samples[0].cells),2)
        for mutate in [lambda p:p.update(table_id=None),
                       lambda p:p['input_columns'][1].update(column_index=26),
                       lambda p:p['input_columns'][1].update(column_id='trade'),
                       lambda p:p.update(samples=[{'cells':['one']}])]:
            payload=copy.deepcopy(self.source);mutate(payload)
            with self.assertRaises(ValidationError):CreateFormulaJobRequest.model_validate(payload)

    def test_exactly_400000_rows_can_continue_as_regular_operation(self):
        source=CreateOperationJob(operation_job_id=uuid4(),conversation_id=self.cid,workspace_id=self.wid,
            worksheet_id='sheet',table_id='table',task_type='model_normalization',row_start=1,row_count=400000,
            operation={'kind':'replace','column_ids':['grouped'],'find':'X','replacement':'Y'})
        self.assertEqual(source.row_count,400000)


class FormulaToolTests(unittest.IsolatedAsyncioTestCase):
    async def test_tool_requires_actual_formula_inputs_and_preserves_order(self):
        workspace={'columns':[{'column_id':'trade'},{'column_id':'cleaned'}], 'target_column_ids':['cleaned']}
        tool=next(t for t in build_request_tools({'workspace':workspace}) if t.name=='start_task')
        result=await tool.ainvoke({'task_type':'formula','input_column_ids':['trade','cleaned']})
        self.assertEqual(result['formula_column_ids'],['trade','cleaned'])
        for args in [{'task_type':'formula'}, {'task_type':'formula','input_column_ids':['missing']},
                     {'task_type':'model_normalization','input_column_ids':['trade']}]:
            with self.assertRaises(ValueError):await tool.ainvoke(args)
