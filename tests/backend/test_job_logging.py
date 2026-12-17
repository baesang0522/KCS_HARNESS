import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4
from fastapi import FastAPI
from fastapi.testclient import TestClient
from session_fixture import session_headers
from api.chat import router as chat
from langchain_core.messages import AIMessage
from api.operation_jobs import router as operations
from api.formula_jobs import router as formulas
from api.write_recovery import router as recovery
from api.errors import service_error_response
from repositories.conversation_repository import MemoryConversationRepository
from services.errors import ServiceError
from services.formula.schemas import FormulaPlan
from services.debug_log import job_event
from services.operations.jobs import CreateOperationJob


class JobLoggingTests(unittest.TestCase):
    def setUp(self):
        self.app = FastAPI()
        for router in (operations, formulas, recovery): self.app.include_router(router)
        self.app.add_exception_handler(ServiceError, service_error_response)
        self.app.state.conversations = MemoryConversationRepository()
        self.cid = asyncio.run(self.app.state.conversations.create())
        self.origin, self.jid = str(uuid4()), str(uuid4())
        self.app.state.operation_jobs, self.app.state.formula_jobs = {}, {}
        self.app.state.runtime = SimpleNamespace()
        self.client = TestClient(self.app, headers=session_headers(self.app))
        self.source = dict(operation_job_id=self.jid, conversation_id=self.cid, origin_request_id=self.origin,
            workspace_id=str(uuid4()), worksheet_id='sheet', table_id='table', task_type='investigation',
            row_start=1, row_count=2, operation=dict(kind='preprocess',column_ids=['in'],rules=[dict(operation='trim')]))
        self.base = '/operation-jobs/' + self.jid
        capture = patch('builtins.print');self.output = capture.start();self.addCleanup(capture.stop)

    def events(self):
        events = [json.loads(call.args[0]) for call in self.output.call_args_list]
        return [event for event in events if event.get("job_id")]

    def post(self, path, body=None, status=200):
        reply = self.client.post(path, params={'conversation_id':self.cid}, json=body)
        self.assertEqual(reply.status_code, status, reply.text)
        return reply.json()

    def prepare(self):
        self.post('/operation-jobs', self.source)
        for row in (2, 3):
            result = self.post(self.base+'/preview',dict(selected_count=2,rows=[dict(excel_row=row,values=['  PRIVATE CELL  '])]))
            self.assertEqual(result['rows'][0]['values'],['PRIVATE CELL'])
        self.post(self.base+'/status',dict(status='PREVIEW_READY'))

    def apply(self): self.post(self.base+'/apply',dict(mode='new',anchor='in',name='결과'))

    def test_formula_usage_includes_responses_rejected_by_runtime(self):
        from runtime import CustomsHarness

        good = json.dumps(dict(version=1, summary='질문', actions=[], clarification='조건은?'))
        for content, status in [(good, 'NEEDS_INPUT'), ('', 'FAILED')]:
            with self.subTest(status=status):
                jid = str(uuid4())
                self.post('/formula-jobs', dict(task_type='formula', conversation_id=self.cid, formula_job_id=jid,
                    instruction='계산', worksheet_id='sheet', sheet_name='Sheet1', address='Sheet1!A2:A3',
                    row_start=1, column_start=0, row_count=2, column_count=1, samples=[dict(cells=['1'])]))
                replies = [AIMessage(content=text, response_metadata=dict(token_usage=dict(total_tokens=count)))
                           for text, count in [('', 11), (content, 17)]]
                model = SimpleNamespace(ainvoke=AsyncMock(side_effect=replies))
                self.app.state.runtime = CustomsHarness(settings=SimpleNamespace(llm=SimpleNamespace(timeout_seconds=1)),
                    model=model, formula_prompt='test', tools_prompt='test', recommendation_prompt='test')
                self.assertEqual(self.post('/formula-jobs/'+jid+'/analyze')['status'], status)
                self.assertEqual(model.ainvoke.await_count, 2)
                self.assertEqual(self.events()[-1].get('token_usage'), {'total_tokens': 28})

    def test_chat_tool_preview_and_applied_share_origin(self):
        self.app.include_router(chat)
        reply = AIMessage(content='', tool_calls=[dict(name='preprocess', id='call-1',
            args=dict(column_id='in', rules=[dict(operation='trim')]))])
        self.app.state.runtime = SimpleNamespace(tools_prompt='test', model=SimpleNamespace(
            bind_tools=lambda *a, **k: SimpleNamespace(ainvoke=AsyncMock(return_value=reply))))
        workspace = {k:v for k,v in self.source.items() if k in (
            'worksheet_id','table_id','task_type','workspace_id','row_start','row_count')}
        workspace.update(sheet_name='Sheet', columns=[dict(column_id='in',header='이름',role='reference')],
                         target_column_ids=['in'])
        result = self.post('/chat', dict(conversation_id=self.cid, request_id=self.origin,
                           message='PRIVATE REQUEST', workspace=workspace))
        self.source['operation'] = result['ui_action']['operation']
        self.prepare()
        self.apply()
        self.post(self.base+'/status', dict(status='APPLIED', result_column_ids=['out']))
        events = [json.loads(c.args[0]) for c in self.output.call_args_list]
        self.assertEqual(events[0]['event'], 'chat.received')
        self.assertEqual(events[-1]['status'], 'APPLIED')
        self.assertEqual([e['tool_name'] for e in events if e['event']=='tool.completed'], ['preprocess'])
        self.assertTrue(all(e.get('request_id', e.get('origin_request_id')) == self.origin
                            and e['conversation_id'] == self.cid for e in events))
        self.assertNotIn('PRIVATE', str(events))

    def test_batches_and_actual_completion_share_origin_without_logging_cells(self):
        self.prepare();self.apply()
        self.assertFalse(any(e.get('status') == 'APPLIED' for e in self.events()))
        self.post(self.base+'/status',dict(status='APPLIED',result_column_ids=['out']))
        self.post(self.base+'/status',dict(status='APPLIED',result_column_ids=['out']))
        events = self.events()
        self.assertTrue(all(e['origin_request_id'] == self.origin and e['job_id'] == self.jid and e['conversation_id'] == self.cid for e in events))
        previews = [e for e in events if e['event'] == 'operation.preview.completed']
        preview, = previews
        self.assertEqual((preview['batch_count'], preview['result_row_count'], preview['changed_count']), (2,2,2))
        self.assertEqual(events[-1]['status'],'APPLIED');self.assertTrue(events[-1]['replayed'])
        self.assertNotIn('PRIVATE CELL',str(self.output.call_args_list))
        self.assertTrue(all(e['elapsed_ms'] >= 0 for e in events if 'elapsed_ms' in e))

    def test_preview_volume_is_bounded_across_excel_batch_boundary(self):
        volumes = []
        for count in (1, 10000, 10001):
            self.output.reset_mock()
            jid = str(uuid4())
            base = '/operation-jobs/' + jid
            self.post('/operation-jobs', dict(self.source, operation_job_id=jid, row_count=count))
            for start in range(0, count, 10000):
                rows = [dict(excel_row=n+2, values=['  PRIVATE CELL  ']) for n in range(start, min(count, start+10000))]
                self.post(base+'/preview', dict(selected_count=count, rows=rows))
            self.post(base+'/status', dict(status='PREVIEW_READY'))
            self.post(base+'/apply', dict(mode='new', anchor='in', name='결과'))
            self.post(base+'/status', dict(status='APPLIED', result_column_ids=['out']))
            summary, = [e for e in self.events() if e['event'] == 'operation.preview.completed']
            self.assertEqual((summary['result_row_count'], summary['changed_count']), (count, count))
            raw = ''.join(call.args[0] for call in self.output.call_args_list)
            self.assertNotIn('PRIVATE CELL', raw)
            volumes.append((self.output.call_count, len(raw.encode())))
        self.assertEqual(len(set(n for n, size in volumes)), 1)
        self.assertLess(max(size for n, size in volumes) - min(size for n, size in volumes), 100)

    def test_rejected_preview_and_apply_are_logged_without_success_or_state_change(self):
        self.post('/operation-jobs',self.source)
        self.post(self.base+'/preview',dict(rows=[dict(excel_row=99,values=['PRIVATE CELL'])]),422)
        self.post(self.base+'/apply',dict(mode='new',anchor='in'),409)
        self.assertEqual(self.app.state.operation_jobs[self.jid].status,'CREATED')
        failed = [e for e in self.events() if e['event'].endswith('.failed')]
        self.assertEqual([e['event'] for e in failed],['operation.preview.failed','operation.apply_start.failed'])
        self.assertTrue(all(e['origin_request_id'] == self.origin for e in failed))
        self.assertNotIn('PRIVATE CELL',str(self.output.call_args_list))

    def test_unknown_write_and_readonly_recovery_keep_origin_and_distinguish_completion(self):
        self.prepare();self.apply();path = '/write-recovery/operation/'+self.jid
        evidence=dict(worksheet_id='sheet',table_id='table',identity_column_id='id',blocks=[
            dict(row_start=1,row_count=2,column_start=2,column_id='out',before='a'*64,expected='b'*64,identities='c'*64)])
        reply=self.client.put(path+'/evidence',params={'conversation_id':self.cid},json=evidence)
        self.assertEqual(reply.status_code,200,reply.text)
        self.post(self.base+'/status',dict(status='UNKNOWN',error_message='completion response lost'))
        self.assertEqual(self.events()[-1]['status'],'UNKNOWN')
        self.assertEqual(self.events()[-1]['level'],'WARNING')
        self.assertNotIn('completion response lost', str(self.output.call_args_list))
        self.assertFalse(any(e.get('status') == 'APPLIED' for e in self.events()))
        result=self.post(path+'/check',dict(values=['b'*64],identities=['c'*64],formulas=[False]))
        self.assertEqual(result['status'],'APPLIED');event=self.events()[-1]
        self.assertEqual((event['event'],event['status'],event['method']),('write_recovery.check.completed','APPLIED','comparison'))
        self.assertEqual(event['origin_request_id'],self.origin)
        for forbidden in ('a'*64, 'b'*64, 'c'*64, 'write_checks', 'write_evidence'):
            self.assertNotIn(forbidden, str(self.output.call_args_list))
        with patch('services.debug_log.dumps', side_effect=RuntimeError('serialization')):
            replay=self.post(path+'/check',dict(values=['b'*64],identities=['c'*64],formulas=[False]))
        self.assertEqual(replay['status'], result['status'])

    def test_old_clients_and_broken_stdout_do_not_change_execution(self):
        self.source.pop('origin_request_id')
        with patch('builtins.print',side_effect=BrokenPipeError):
            self.prepare();self.apply()
            result=self.post(self.base+'/status',dict(status='APPLIED',result_column_ids=['out']))
        self.assertEqual(result['status'],'APPLIED');self.assertIsNone(result['source']['origin_request_id'])

    def test_formula_plan_apply_and_completion_or_unknown_are_correlated(self):
        for lost in (False, True):
            jid=str(uuid4());base='/formula-jobs/'+jid
            source=dict(task_type='formula',conversation_id=self.cid,origin_request_id=self.origin,formula_job_id=jid,
                instruction='두 배 계산',worksheet_id='sheet',sheet_name='Sheet1',address='Sheet1!A2:A3',
                row_start=1,column_start=0,row_count=2,column_count=1,samples=[dict(cells=['1'])])
            self.post('/formula-jobs',source)
            plan=FormulaPlan(version=1,summary='계산',actions=[dict(target_range='B2:B3',anchor_cell='B2',formula='=A2*2',mode='fill_down')])
            with patch('services.formula.service.generate_formula_plan',return_value=plan): result=self.post(base+'/analyze')
            pid=result['preview']['preview_id'];phase=base+'/previews/'+pid
            self.post(phase+'/approve')
            if lost:
                result=self.post(phase+'/unknown',dict(error_message='Excel disconnected'))
                self.assertEqual(result['status'],'UNKNOWN')
                self.assertEqual(self.events()[-1]['level'],'WARNING')
                self.assertNotIn('Excel disconnected', str(self.output.call_args_list))
                self.assertFalse(any(e.get('status')=='APPLIED' and e['job_id']==jid for e in self.events()))
                self.post(phase+'/unknown')
            else:
                result=self.post(phase+'/complete',dict(targets=[dict(row_start=1,row_count=2,column_start=1)]))
                self.assertEqual(result['status'],'APPLIED')
            events=[e for e in self.events() if e['job_id']==jid]
            self.assertTrue(all(e['origin_request_id']==self.origin for e in events))
            self.assertTrue(any(e['event']=='formula.preview.completed' and e['status']=='PREVIEW_READY' for e in events))

    def test_client_preview_failure_logs_the_same_job_and_origin(self):
        jid=str(uuid4());base='/formula-jobs/'+jid
        self.post('/formula-jobs',dict(task_type='formula',conversation_id=self.cid,origin_request_id=self.origin,
            formula_job_id=jid,instruction='계산',worksheet_id='sheet',sheet_name='Sheet1',address='Sheet1!A2:A3',
            row_start=1,column_start=0,row_count=2,column_count=1,samples=[dict(cells=['1'])]))
        plan=FormulaPlan(version=1,summary='계산',actions=[dict(target_range='B2:B3',anchor_cell='B2',formula='=A2',mode='fill_down')])
        with patch('services.formula.service.generate_formula_plan',return_value=plan): result=self.post(base+'/analyze')
        pid=result['preview']['preview_id']
        self.post(base+'/previews/'+pid+'/failed',dict(error_message='출력 범위에 기존 값이 있습니다'))
        event=self.events()[-1]
        self.assertEqual(event['event'],'formula.status.failed')
        self.assertEqual(event['job_id'],jid);self.assertEqual(event['origin_request_id'],self.origin)
        self.assertEqual(event['preview_id'],pid);self.assertEqual(event['status'],'FAILED')
        self.assertEqual(event['level'],'ERROR')
        self.post(base+'/previews/'+pid+'/failed',dict(error_message='출력 범위에 기존 값이 있습니다'))
        self.assertTrue(self.events()[-1]['replayed'])
        self.assertEqual([e for e in self.events() if e['level'] == 'ERROR'], [event])
        self.assertNotIn('출력 범위에 기존 값이 있습니다', str(self.output.call_args_list))

    def test_cancellation_is_logged_and_still_propagates(self):
        with self.assertRaises(asyncio.CancelledError):
            with job_event('operation.preview',CreateOperationJob(**self.source),'operation'): raise asyncio.CancelledError()
        self.assertEqual(self.events()[-1]['error_type'],'CancelledError')
        self.assertFalse(any(e['event'].endswith('.completed') for e in self.events()))

    def test_formula_invalid_json_retry_reaches_approvable_preview_with_same_job(self):
        jid=str(uuid4());base='/formula-jobs/'+jid
        self.post('/formula-jobs',dict(task_type='formula',conversation_id=self.cid,origin_request_id=self.origin,
            formula_job_id=jid,instruction='회사명이 일치하면 Y 아니면 N',worksheet_id='sheet',sheet_name='Sheet1',
            address='Sheet1!A2:A3',row_start=1,column_start=0,row_count=2,column_count=1,samples=[dict(cells=['ACME'])],
            reference_sheets=[dict(worksheet_id='ref',sheet_name='거래처검토',address='거래처검토!A1:B10',
                row_start=0,column_start=0,row_count=10,column_count=2,samples=[dict(cells=['그룹','회사명'])])]))
        plan=FormulaPlan(version=1,summary='회사명 비교',actions=[dict(target_range='B2:B3',anchor_cell='B2',
            formula="=IF(COUNTIF('거래처검토'!$B$2:$B$10,A2)>0,\"Y\",\"N\")",mode='fill_down',output_label='분석대상여부')])
        respond=AsyncMock(side_effect=[SimpleNamespace(content=plan.model_dump_json()+'\n\n설명'),
                                       SimpleNamespace(content=plan.model_dump_json())])
        self.app.state.runtime=SimpleNamespace(respond=respond,formula_prompt='test',
            settings=SimpleNamespace(llm=SimpleNamespace(timeout_seconds=1)))
        result=self.post(base+'/analyze')
        self.assertEqual(result['status'],'PREVIEW_READY');self.assertEqual(respond.await_count,2)
        pid=result['preview']['preview_id'];self.assertIsNone(result['approved_preview_id'])
        self.assertEqual(self.post(base+'/analyze')['preview']['preview_id'],pid)
        self.assertEqual(respond.await_count,2)
        self.assertEqual(len(self.app.state.formula_jobs),1)
        event=next(e for e in self.events() if e['event']=='formula.plan.validation_failed')
        self.assertEqual(event['job_id'],jid);self.assertEqual(event['origin_request_id'],self.origin)
        self.assertTrue(event['will_retry']);self.assertEqual(event['attempt'],1)
        self.assertNotIn(plan.actions[0].formula,json.dumps(event,ensure_ascii=False))
        self.assertFalse(any(e['event'].startswith('formula.apply_start') for e in self.events()))
        phase=base+'/previews/'+pid
        approved=self.post(phase+'/approve')
        self.assertEqual(approved['preview_id'],pid)
        result=self.post(phase+'/complete',dict(targets=[dict(row_start=1,row_count=2,column_start=1)]))
        self.assertEqual(result['status'],'APPLIED')
