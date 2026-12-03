import json
import unittest
from types import SimpleNamespace
from uuid import uuid4

from langchain_core.messages import AIMessage

from agents.request_tools import build_request_tools
from services.recommendation.analysis import generate_advice
from services.recommendation.schemas import AdviceRequest
from services.recommendation.service import resolve_advice_columns


class AdviceColumnTests(unittest.IsolatedAsyncioTestCase):
    def workspace(self, task_type='investigation'):
        return dict(task_type=task_type, source_row_column_id='identity', target_column_ids=['country'],
                    columns=[dict(column_id=key, header=name, role='reference', description='사용자 열')
                             for key, name in [('name', '품명'), ('country', '원산지'), ('note', '비고')]])

    def test_selection_does_not_add_roles_or_reuse_previous_targets(self):
        for task_type in ['model_normalization', 'counterparty_cleanup', 'investigation']:
            workspace = self.workspace(task_type)
            self.assertEqual(resolve_advice_columns(workspace, ['name']), ['name'])
            self.assertEqual(resolve_advice_columns(workspace, None), ['name', 'country', 'note'])
            workspace['columns'].append(dict(column_id='identity', header='행 식별자'))
            self.assertEqual(resolve_advice_columns(workspace, None), ['name', 'country', 'note'])
            with self.assertRaises(ValueError):
                resolve_advice_columns(workspace, ['name', 'missing'])

    def test_invalid_column_tool_clarifies_without_partial_analysis(self):
        tool = next(t for t in build_request_tools({'workspace': self.workspace()})
                    if t.name == 'recommend_preprocessing')
        result = tool.invoke({'column_ids': ['name', 'missing']})
        self.assertEqual(result['intent'], 'clarify')
        self.assertIn('missing', result['answer'])
        self.assertNotIn('analysis_column_ids', result)

    async def test_all_tasks_group_only_requested_pair_and_exclude_101st(self):
        expected = None
        for task_type in ['model_normalization', 'counterparty_cleanup', 'investigation']:
            requests = []
            async def invoke(messages):
                requests.append(json.loads(messages[-1].content))
                return AIMessage(content='{"findings":[]}')
            data = AdviceRequest(conversation_id=uuid4(), request_id=uuid4(), worksheet_id='sheet',
                table_id='table', row_start=1, row_count=104, column_ids=['name', 'country'],
                rows=[dict(excel_row=i+2, values=[f'item{i}', 'kr']) for i in range(101)] +
                     [dict(excel_row=i+103, values=['ITEM100', 'KR']) for i in range(3)])
            result = await generate_advice(SimpleNamespace(advice_model=SimpleNamespace(ainvoke=invoke),
                recommendation_prompt='test'), '품명과 원산지 기준으로 정제 의견 줘', self.workspace(task_type), data)
            received = requests[0]['rows']
            self.assertEqual(len(received), 100)
            self.assertEqual(received[0], dict(excel_row=102, values=['ITEM100', 'KR'], count=4))
            self.assertNotIn(['ITEM99', 'KR'], [r['values'] for r in received])
            self.assertEqual([c['column_id'] for c in requests[0]['columns']], ['name', 'country'])
            self.assertNotIn('비고', json.dumps(requests, ensure_ascii=False))
            self.assertIn('104행', result)
            self.assertIn('101개', result)
            self.assertIn('103행', result)
            if expected is not None:
                self.assertEqual(received, expected)
            expected = received

    async def test_wide_selection_scans_every_cell_and_verifies_in_budget(self):
        from models.structured import INPUT_BYTES
        from prompts.loader import load_agent_prompt
        from pathlib import Path
        prompt = load_agent_prompt(Path('src/prompts/recommendation.yml')).render()
        columns = [dict(column_id=f'c{i}', header=f'열{i}', role='reference', description='설명' * 500)
                   for i in range(24)]
        values = [[f'{r}:{c}:' + '가' * 700 for c in range(24)] for r in range(101)]
        data = AdviceRequest(conversation_id=uuid4(), request_id=uuid4(), worksheet_id='sheet',
            table_id='table', row_start=1, row_count=101, column_ids=[c['column_id'] for c in columns],
            rows=[dict(excel_row=i+2, values=row) for i, row in enumerate(values)])
        calls = []
        async def invoke(messages):
            self.assertLessEqual(sum(len(message.content.encode()) for message in messages), INPUT_BYTES)
            payload = json.loads(messages[-1].content)
            calls.append(payload)
            if payload['stage'] == 'scan':
                reply = dict(findings=[dict(excel_rows=[payload['rows'][0]['excel_row']],
                                           advice=payload['columns'][0]['header'] + ' 표기 확인')])
            elif payload['stage'] == 'merge':
                reply = dict(findings=[f for review in payload['reviews'] for f in review['findings']][:8])
            else:
                reply = dict(findings=payload['proposals'])
            return AIMessage(content=json.dumps(reply))
        answer = await generate_advice(SimpleNamespace(advice_model=SimpleNamespace(ainvoke=invoke),
            recommendation_prompt=prompt), 'AI 정제 의견 줘', dict(columns=columns, task_type='investigation'), data)
        scanned = {}
        for payload in calls:
            if payload['stage'] != 'scan':
                continue
            for row in payload['rows']:
                for column, value in zip(payload['columns'], row['values']):
                    key = (row['excel_row'], column['column_id'])
                    self.assertNotIn(key, scanned)
                    scanned[key] = value
        self.assertEqual(scanned, {(r+2, f'c{c}'): values[r][c] for r in range(100) for c in range(24)})
        self.assertTrue(any(p['stage'] == 'merge' for p in calls))
        verification = [p for p in calls if p['stage'] == 'verify']
        self.assertGreater(len(verification), 1)
        self.assertEqual({c['column_id'] for p in verification for c in p['columns']}, set(data.column_ids))
        self.assertIn('나눠 검토', answer)

    async def test_long_evidence_rows_are_all_verified_without_restoring_rejected_evidence(self):
        from models.structured import INPUT_BYTES
        from prompts.loader import load_agent_prompt
        from pathlib import Path
        prompt = load_agent_prompt(Path('src/prompts/recommendation.yml')).render()
        columns = [dict(column_id='note', header='비고', role='reference', description='설명')]
        data = AdviceRequest(conversation_id=uuid4(), request_id=uuid4(), worksheet_id='sheet',
            table_id='table', row_start=1, row_count=3, column_ids=['note'],
            rows=[dict(excel_row=i+2, values=[str(i) + '가' * 7000]) for i in range(3)])
        calls = []
        async def invoke(messages):
            self.assertLessEqual(sum(len(message.content.encode()) for message in messages), INPUT_BYTES)
            payload = json.loads(messages[-1].content)
            calls.append(payload)
            if payload['stage'] == 'scan':
                findings = [dict(excel_rows=[row['excel_row'] for row in payload['rows']],
                                 advice='비고 표기 비교 후보')]
            elif payload['stage'] == 'merge':
                findings = [finding for report in payload['reviews'] for finding in report['findings']]
                if not any(call['stage'] == 'verify' for call in calls):
                    findings = [dict(excel_rows=sorted({number for finding in findings
                        for number in finding['excel_rows']}), advice='비고 표기 비교 후보')]
            else:
                self.assertTrue(payload['partial_rows'])
                self.assertEqual(payload['proposals'][0]['excel_rows'], [2, 3, 4])
                # 한 행만으로 확정 가능한 제안만 남기고 3행의 후보는 기각한다.
                findings = [dict(excel_rows=[row['excel_row']], advice='이 행의 비고 표기 확인 필요')
                            for row in payload['rows'] if row['excel_row'] != 3]
            return AIMessage(content=json.dumps(dict(findings=findings)))
        answer = await generate_advice(SimpleNamespace(advice_model=SimpleNamespace(ainvoke=invoke),
            recommendation_prompt=prompt), 'AI 정제 의견 줘', dict(columns=columns), data)
        verified = [row for call in calls if call['stage'] == 'verify' for row in call['rows']]
        self.assertEqual(verified, [dict(excel_row=row.excel_row, values=row.values, count=1)
                                    for row in data.rows])
        self.assertIn('현재 작업 시트의 2행', answer)
        self.assertIn('현재 작업 시트의 4행', answer)
        self.assertNotIn('현재 작업 시트의 3행', answer)
        self.assertNotIn('비고 표기 비교 후보', answer)

    async def test_specific_request_then_unspecified_resets_to_all_columns(self):
        from unittest.mock import AsyncMock
        from repositories.conversation_repository import MemoryConversationRepository
        from services.chat.service import process_chat
        from prompts.loader import load_agent_prompt
        from pathlib import Path
        workspace = self.workspace()
        workspace.update(workspace_id=str(uuid4()), worksheet_id='sheet', table_id='table')
        replies = [AIMessage(content='', tool_calls=[dict(name='recommend_preprocessing',
            args=dict(column_ids=ids), id=str(uuid4()))]) for ids in [['name'], ['name', 'country']]]
        model = SimpleNamespace(ainvoke=AsyncMock(side_effect=replies))
        runtime = SimpleNamespace(model=SimpleNamespace(bind_tools=lambda *a, **k: model),
            tools_prompt=load_agent_prompt(Path('src/prompts/request_tools.yml')).render())
        repository = MemoryConversationRepository()
        args = dict(runtime=runtime, repository=repository, formula_jobs={}, operation_jobs={},
                    conversation_id=await repository.create(), workspace=workspace)
        for question, expected in [('품명만 보고 정제 의견 줘', ['name']),
                                   ('품명과 원산지 기준으로 정제 의견 줘', ['name', 'country']),
                                   ('AI 정제 의견 줘', ['name', 'country', 'note'])]:
            reply = await process_chat(**args, request_id=str(uuid4()), message=question)
            self.assertEqual(reply['ui_action']['column_ids'], expected)
        self.assertEqual(model.ainvoke.await_count, 2)

    def test_sparse_input_order_uses_earliest_excel_row(self):
        from services.recommendation.selection import top_combinations
        data = AdviceRequest(conversation_id=uuid4(), request_id=uuid4(), worksheet_id='sheet',
            table_id='table', row_start=1, row_count=4, range_row_count=100, sparse=True,
            column_ids=['name'], rows=[dict(excel_row=r, values=[value])
                for r, value in [(80, 'a'), (20, 'b'), (30, 'B'), (10, 'A')]])
        rows, scope = top_combinations(data, self.workspace()['columns'][:1])
        self.assertEqual([(row['excel_row'], row['count']) for row in rows], [(10, 2), (20, 2)])
        self.assertEqual(scope['total_combinations'], 2)

    async def test_missing_and_ambiguous_requests_return_only_column_question(self):
        from unittest.mock import AsyncMock
        from agents.request_router import route_request
        from langchain_core.messages import HumanMessage
        workspace = self.workspace()
        workspace['columns'].append(dict(column_id='another_name', header='품명', role='reference'))
        for tool, arguments, question in [
            ('recommend_preprocessing', {'column_ids': ['country', '없는열']}, '없는열과 원산지 의견 줘'),
            ('ask_user', {'question': '품명 열이 두 개입니다. 어느 품명 열을 분석할까요?'}, '품명과 원산지 의견 줘'),
        ]:
            model = SimpleNamespace(ainvoke=AsyncMock(return_value=AIMessage(content='', tool_calls=[
                dict(name=tool, args=arguments, id=str(uuid4()))])))
            runtime = SimpleNamespace(model=SimpleNamespace(bind_tools=lambda *a, **k: model), tools_prompt='test')
            decision, _ = await route_request(runtime, [HumanMessage(content=question)],
                                              task_context={'workspace': workspace})
            self.assertEqual(decision.intent, 'clarify')
            self.assertIsNone(decision.analysis_column_ids)
            self.assertIn('없는열' if tool == 'recommend_preprocessing' else '품명', decision.answer)
            self.assertNotIn('주제', decision.answer)
            self.assertEqual(model.ainvoke.await_count, 1)

    def test_long_column_identifiers_and_descriptions_split_without_dropping_columns(self):
        from services.recommendation.analysis import review_parts
        columns = [dict(column_id=f'{i}:' + 'x' * 250, header=f'C{i}', description='설명' * 500)
                   for i in range(200)]
        rows = [dict(excel_row=2, values=['A'] * len(columns), count=1)]
        base = dict(question='의견', selection=dict(group_column_ids=[c['column_id'] for c in columns]))
        parts = list(review_parts('test', base, columns, rows))
        self.assertGreater(len(parts), 1)
        self.assertEqual([c for part in parts for c in part['columns']], columns)
        self.assertEqual([v for part in parts for v in part['rows'][0]['values']], rows[0]['values'])
