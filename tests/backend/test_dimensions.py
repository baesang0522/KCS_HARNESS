import unittest
from uuid import uuid4

from pydantic import ValidationError
from agents.request_tools import build_request_tools
from agents.execution_tools import execution_tools
from services.operations.dimensions import DimensionRules, DimensionParser
from services.operations.schemas import Operation, OperationRequest
from services.operations.service import execute
from services.operations.jobs import CreateOperationJob, JobPreview, OutputPlacement, JobUpdate, create_job, preview_job, begin_apply, update_job
from services.chat.service import build_task_context
from services.chat.state import WorkFlowState


class DimensionTests(unittest.TestCase):
    def parse(self, value, **settings):
        return DimensionParser(DimensionRules(product='철판', **settings)).parse(value)

    def test_connected_candidate_boundaries_preserve_units_and_reject_lost_prefixes(self):
        cases = [
            ('T 1 mm X W 1500 mm X L 6 m, GRADE:A36', ['1', '1500', '6000']),
            ('T 10 X W 1500 X L 6000, GRADE:A36', ['10', '1500', '6000']),
            ('T1mmXW1,500mmXL6m, GRADE:A36', ['1', '1500', '6000']),
            ('BOX 1 X 1500 X 6000, GRADE:A36', ['1', '1500', '6000']),
            ('T20MODEL-123-456 X T10 X W1500 X L6000', None),
            ('T20-30-40 X T10 X W1500 X L6000', None),
            ('T20-30-40XT10XW1500XL6000', None),
        ]
        for original, expected in cases:
            for sep in ['X', 'x', '×', '*', '|']:
                text = ('BOX ' + original[4:].replace('X', sep)) if original.startswith('BOX ') else original.replace('X', sep)
                for fields in (None, ['thickness']):
                    with self.subTest(text=text, fields=fields):
                        rules = DimensionRules(product='철판', fields=fields, delimiter='|' if sep=='|' else None)
                        request = OperationRequest(operation=Operation(kind='dimensions',column_ids=['model'],dimensions=rules),
                            rows=[dict(excel_row=2,values=[text])])
                        result = execute(request)
                        self.assertEqual(result.rows[0].values[:-1],
                            (expected[:1] if fields else expected) if expected else ['']*(1 if fields else 3))
                        self.assertEqual(result.changed_count, int(expected is not None))
                        if expected is None:
                            self.assertFalse(result.rows[0].values[-1].startswith('추출'))

    def test_connected_candidate_cannot_drop_unit_before_invalid_boundary(self):
        for sep in ['X', 'x', '×', '*', '|']:
            for space in ['', ' ']:
                for unit in ['mm', 'cm', 'm', 'in', 'inch', '미터', '㎜']:
                    for tail in ['.', '+', ',123', '/2']:
                        text = f'T1mm{sep}W1500mm{sep}L6{space}{unit}{tail}'
                        with self.subTest(text=text):
                            result = execute(OperationRequest(
                                operation=dict(kind='dimensions', column_ids=['model'],
                                               dimensions=dict(product='철판', delimiter='|' if sep == '|' else None)),
                                rows=[dict(excel_row=2, values=[text])]))
                            self.assertEqual(result.rows[0].values[:-1], ['', '', ''])
                            self.assertFalse(result.rows[0].values[-1].startswith('추출'))
                            self.assertEqual(result.changed_count, 0)

    def test_default_tuples_and_explicit_labels(self):
        for text in ['SA516-70 134X2500X12000', '134 × 2,500 × 12,000 MM', '134*2500*12000',
                     '134MM X 2500MM X 12000MM', 'SIZE=134X2500X12000', '１３４Ｘ２５００Ｘ１２０００',
                     'THK:134 WIDTH:2500 LENGTH:12000', 'LENGTH=12000 WIDTH=2500 THICKNESS=134']:
            with self.subTest(text=text):
                values, evidence=self.parse(text)
                self.assertEqual(values[:3], ['134','2500','12000'])
                self.assertTrue(evidence);self.assertTrue(values[-1].startswith('추출'))
        self.assertIn('mm 가정',self.parse('134x2500x12000')[0][-1])
        self.assertNotIn('mm 가정',self.parse('134x2500x12000 mm')[0][-1])

    def test_units_decimals_and_thickness_only(self):
        for text in ['13.4cm X 2.5m X 12m', '134x2500x12000mm']:
            self.assertEqual(self.parse(text)[0][:3],['134','2500','12000'])
        self.assertEqual(self.parse('THK: .5 IN',fields=['thickness'])[0],['12.7','추출'])
        self.assertEqual(self.parse('13.4X250X1200',unit='cm')[0][:3],['134','2500','12000'])
        self.assertEqual(self.parse('THK:134',fields=['thickness'],unit='mm')[0],['134','추출'])
        self.assertEqual(self.parse('THK:134MM',fields=['thickness'],unit='cm')[0],['134','추출'])

    def test_connected_labels_select_only_the_dimension_candidate(self):
        for candidate in ['T10XW1500XL6000', 'T10xW1500xL6000MM',
                          'T 10 × W 1,500 × L 6,000 mm', 'T10*W1500*L6000',
                          'L6000XW1500XT10', 'THK:10XWIDTH:1500XLENGTH:6000']:
            original = f'STEEL PLATE MODEL ZX100 SIZE:{candidate} GRADE:A36'
            with self.subTest(candidate=candidate):
                values, evidence = self.parse(original)
                self.assertEqual(values[:3], ['10', '1500', '6000'])
                self.assertTrue(values[-1].startswith('추출'))
                self.assertNotIn('기본 순서', values[-1])
                self.assertEqual(evidence, candidate)
                self.assertEqual(self.parse(original, fields=['thickness'])[0][0], '10')
        self.assertIn('mm 가정', self.parse('T10XW1500XL6000')[0][-1])
        self.assertEqual(self.parse('T.5inXW20inXL40in')[0], ['12.7', '508', '1016', '추출'])
        self.assertEqual(self.parse('L6000XW1500XT10', order=['width','length','thickness'])[0][:3],
                         ['1500', '6000', '10'])

    def test_candidate_discovery_is_independent_of_numeric_order(self):
        rules = DimensionRules(product='기타', labels={'thickness':'T', 'width':'W', 'length':'L'})
        parser = DimensionParser(rules)
        self.assertEqual(parser.parse('T10XW1500XL6000')[0][:3], ['10', '1500', '6000'])
        for original in ['10X1500X6000', '10mmX1500mmX6000mm']:
            values, evidence = parser.parse(original)
            self.assertEqual(evidence, original)
            self.assertEqual(values[:3], ['', '', ''])
            self.assertIn('확인 필요', values[-1])
        rules = DimensionRules(product='상자', order=['width', 'height'], fields=['width','height'])
        self.assertEqual(DimensionParser(rules).parse('H200XW100')[0], ['100', '200', '추출 · mm 가정'])

    def test_connected_candidates_keep_user_rules_and_units(self):
        self.assertEqual(self.parse('T1XW20XL30 SIZE:T10XW1500XL6000', after='SIZE:')[0][:3],
                         ['10', '1500', '6000'])
        self.assertEqual(self.parse('SIZE:GAUGE1.0|W150|L600', after='SIZE:', delimiter='|',
                                   labels={'thickness':'GAUGE'}, unit='cm')[0],
                         ['10', '1500', '6000', '추출'])
        self.assertEqual(self.parse('T1cmXW1.5mXL6m')[0], ['10', '1500', '6000', '추출'])
        self.assertEqual(self.parse('T1XW150XL600cm')[0], ['10', '1500', '6000', '추출'])
        self.assertEqual(self.parse('AXIS10XW1500XL6000', labels={'thickness':'AXIS'})[0][:3],
                         ['10', '1500', '6000'])

    def test_connected_labels_keep_the_user_unit_for_unitless_values(self):
        for original in ['T 10 X W 20 cm X L 30 cm', 'T10XW20cmXL30cm',
                         'T10XW20cmXL3m']:
            with self.subTest(original=original):
                result = execute(OperationRequest(
                    operation=dict(kind='dimensions', column_ids=['model'],
                                   dimensions=dict(product='철판', fields=['thickness'], unit='mm')),
                    rows=[dict(excel_row=2, values=[original])]))
                self.assertEqual(result.rows[0].values, ['10', '추출'])
                self.assertEqual(result.changed_count, 1)
        self.assertEqual(self.parse('T1cmXW20XL30', unit='mm')[0],
                         ['10', '20', '30', '추출'])

    def test_connected_model_suffix_is_ambiguous_even_for_thickness_only(self):
        for original in ['T10XW1500XL6000MODEL', 'T10XW1500MODELXL6000',
                         'T10XW1500XL6000XYZ', 'T10XW1500XL6000MODEL-123',
                         'T10 X W1500 X L6000MODEL123', 'T10XW1500XL6000MODEL123',
                         'T10XW1500MODEL123XL6000', 'T10XW1500XL6000MODEL123ABC']:
            with self.subTest(original=original):
                result = execute(OperationRequest(
                    operation=dict(kind='dimensions', column_ids=['model'],
                                   dimensions=dict(product='철판', fields=['thickness'])),
                    rows=[dict(excel_row=2, values=[original])]))
                self.assertEqual(result.rows[0].values[0], '')
                self.assertTrue(result.rows[0].values[-1].startswith('확인 필요'))
                self.assertEqual(result.changed_count, 0)

    def test_service_does_not_confirm_candidates_with_unread_connected_pieces(self):
        for original in ['T10 X W1500 X L6000 X T20, GRADE:A36',
                         'T10 X W1500 X L6000MODEL123, GRADE:A36',
                         'T10 X W1500 X L6000MODEL-123-456']:
            for separator in ['X', 'x', '×', '*', '|']:
                for fields in [None, ['thickness']]:
                    text = original.replace(' X ', f' {separator} ')
                    with self.subTest(text=text, fields=fields):
                        request = OperationRequest(
                            operation=dict(kind='dimensions', column_ids=['model'], dimensions=dict(
                                product='철판', fields=fields, delimiter='|' if separator == '|' else None)),
                            rows=[dict(excel_row=2, values=[text])])
                        result = execute(request)
                        self.assertEqual(result.rows[0].values[:-1], [''] * (len(fields) if fields else 3))
                        self.assertTrue(result.rows[0].values[-1].startswith('확인 필요'))
                        self.assertEqual(result.changed_count, 0)
                        self.assertEqual(request.rows[0].values, [text])

    def test_connected_thickness_ignores_other_fields_unit_conflict_and_sign(self):
        for original, expected in [
            ('T 10 mm X W 150 cm X L 6000', ['10', '추출']),
            ('T10mmXW150cmXL6000', ['10', '추출']),
            ('T10XW-5XL30', ['10', '추출 · mm 가정']),
            ('T10XW+5XL30', ['10', '추출 · mm 가정']),
        ]:
            with self.subTest(original=original):
                result = execute(OperationRequest(
                    operation=dict(kind='dimensions', column_ids=['model'],
                                   dimensions=dict(product='철판', fields=['thickness'])),
                    rows=[dict(excel_row=2, values=[original])]))
                self.assertEqual(result.rows[0].values, expected)
                self.assertEqual(result.changed_count, 1)
                self.assertEqual(self.parse(original)[0][:3], ['', '', ''])

    def test_connected_model_codes_and_ambiguous_candidates_are_not_confirmed(self):
        for original in ['MODEL AB12XCD34', 'MODEL AB12X1500X6000', 'MODEL AT10XW1500XL6000',
                         'T10XW1500XL6000MODEL', '외형 100X200 / 포장 300X400',
                         'T10XW1500XL6000 / T20XW2000XL7000', 'T10XT20XL6000',
                         'T10XW1500XL6000 ±2', 'T10XW1500XL6000 ft',
                         'T1inXW1500XL6000mm', 'T0XW1500XL6000',
                         'T0.1234567890123456XW1500XL6000']:
            with self.subTest(original=original):
                values, _ = self.parse(original)
                self.assertEqual(values[:3], ['', '', ''])
                self.assertFalse(values[-1].startswith('추출'))

    def test_connected_labels_preserve_thickness_only_validation_scope(self):
        for other in ['W 5 X W 6', 'W 5 kg', 'W 0', 'W -5', 'W 5~10', 'W 5 mm ±2', 'W 5 mm 이상',
                      'W 0.1234567890123456', 'W5~10', 'W5mm-10', 'W5mm±2', 'W5mm/10']:
            original = f'T 10 X {other} X L 30'
            with self.subTest(original=original):
                values, _ = self.parse(original, fields=['thickness'])
                self.assertEqual(values[0], '10')
                self.assertTrue(values[-1].startswith('추출'))
                self.assertEqual(self.parse(original)[0][:3], ['', '', ''])
        for thickness in ['T 10 X T 11', 'T 10 kg', 'T 0', 'T -10', 'T 10~12', 'T 10 mm ±2']:
            with self.subTest(thickness=thickness):
                values, _ = self.parse(f'{thickness} X W 1500 X L 6000', fields=['thickness'])
                self.assertEqual(values[0], '')
                self.assertTrue(values[-1].startswith('확인 필요'))
        values, _ = self.parse('T10XW1500X6000', fields=['thickness'], order=['thickness','length','width'])
        self.assertEqual(values[0], '')
        self.assertTrue(values[-1].startswith('확인 필요'))

    def test_service_connected_candidate_outputs_only_final_requested_fields(self):
        original = 'STEEL PLATE MODEL ZX100 SIZE:T10XW1500XL6000 GRADE:A36'
        for fields, headers, expected in [(None, ['두께(mm)','폭(mm)','길이(mm)'], ['10','1500','6000']),
                                          (['thickness'], ['두께(mm)'], ['10'])]:
            request = OperationRequest(operation=dict(kind='dimensions', column_ids=['model'],
                dimensions=dict(product='철판', fields=fields)), rows=[dict(excel_row=2, values=[original])])
            result = execute(request)
            self.assertEqual(result.headers, headers + ['규격 파싱 상태'])
            self.assertEqual(result.rows[0].values[:-1], expected)
            self.assertEqual(result.extracted_texts, ['T10XW1500XL6000'])
            self.assertEqual(request.rows[0].values, [original])

    def test_explicit_order_delimiter_prefix_and_label(self):
        self.assertEqual(self.parse('2000/6000/134',order=['width','length','thickness'],fields=['thickness'],delimiter='/')[0][0],'134')
        self.assertEqual(self.parse('OTHER 1X2X3 SIZE:134X2500X12000',after='SIZE:')[0][:3],['134','2500','12000'])
        self.assertEqual(self.parse('THK:134MM',fields=['thickness'],labels={'thickness':'THK:'})[0],['134','추출'])
        self.assertEqual(self.parse('GAUGE=134mm',fields=['thickness'],labels={'thickness':'GAUGE='})[0],['134','추출'])
        self.assertEqual(self.parse('DIM: 134|2500|12000',delimiter='|',after='DIM:')[0][:3],['134','2500','12000'])

    def test_thickness_only_ignores_errors_owned_by_other_labelled_dimensions(self):
        for other in ['WIDTH: 5 mm', 'WIDTH: 5 kg', 'WIDTH: 5 mm WIDTH: 6 mm',
                      'WIDTH: 0 mm', 'WIDTH: -5 mm', 'WIDTH: 5~10 mm',
                      'LENGTH: 5 mm ±2', 'LENGTH: 5 mm 이상',
                      'LENGTH: 0.1234567890123456 mm', 'OD: 0 mm', 'WIDTH: 5']:
            for text in [f'THK: 10 mm {other}', f'{other} THK: 10 mm']:
                with self.subTest(text=text):
                    values, evidence = self.parse(text, fields=['thickness'])
                    self.assertEqual(values, ['10', '추출'])
                    self.assertIn('THK: 10 mm', evidence)

    def test_thickness_only_keeps_its_own_validation(self):
        for text in ['THK: 10 mm THK: 10 mm', 'THK: 10 mm THK: 11 mm',
                     'THK: 10 kg', 'THK: 10~12 mm', 'THK: 10 mm ±2',
                     'THK: 10 mm 이상', 'THK: 0 mm', 'THK: -10 mm',
                     'THK: 0.1234567890123456 mm', 'THK: 11 mm;10x20x30mm',
                     'THK: 10 mm THK: -1 mm']:
            with self.subTest(text=text):
                values, _ = self.parse(text, fields=['thickness'])
                self.assertEqual(values[0], '')
                self.assertTrue(values[-1].startswith('확인 필요'), values)

    def test_thickness_only_preserves_tuple_order_and_shared_unit_checks(self):
        for text in ['10x1500', '1in x 20 x 40mm', '10x20x30 ft',
                     '10x20x30 (in)', '10x20x30 mm2', '10x20x30 ±2',
                     '10x20x30;11x20x30', 'THK: 10 mm;1in x 20 x 40mm']:
            with self.subTest(text=text):
                values, _ = self.parse(text, fields=['thickness'])
                self.assertEqual(values[0], '')
                self.assertTrue(values[-1].startswith('확인 필요'), values)
        for text in ['10x0x30mm', '10x0.1234567890123456x30mm',
                     '10x20x30mm WIDTH: 21 mm']:
            self.assertEqual(self.parse(text, fields=['thickness'])[0], ['10', '추출 · 기본 순서'])

    def test_relationship_checks_remain_for_multiple_fields(self):
        for product, text, expected in [('철판', 'THK: 10 mm WIDTH: 5 mm LENGTH: 30 mm', '10'),
                                        ('철판', '2000x6000x134mm', '2000'),
                                        ('강관', '100x60x6000mm', '60')]:
            with self.subTest(product=product, text=text):
                values, _ = DimensionParser(DimensionRules(product=product)).parse(text)
                self.assertEqual(values[:-1], ['', '', ''])
                self.assertIn('관계 확인', values[-1])
                values, _ = DimensionParser(DimensionRules(product=product, fields=['thickness'])).parse(text)
                self.assertEqual(values[0], expected)
                self.assertTrue(values[-1].startswith('추출'))
        values, _ = self.parse('THK: 10 mm WIDTH: 5 mm', fields=['thickness', 'width'])
        self.assertEqual(values[:-1], ['', ''])
        self.assertIn('관계 확인', values[-1])

    def test_ambiguities_blank_every_numeric_field(self):
        for text in ['2000x6000x134','134x2500x12000;50x2000x6000','0x2500x12000',
                     '134x2500x12000x2','THK:134 THK:135 WIDTH:2500 LENGTH:12000',
                     'THK:130;134x2500x12000', 'THK:134-150MM WIDTH:2500 LENGTH:12000',
                     'THK:134 MM 이상 WIDTH:2500 LENGTH:12000', '1in x 20 x 40mm',
                     '134~150x2500x12000', '>=134x2500x12000', '134x2500x12000 ±2',
                     '134x2500x12000 ft', '134x2500x12000 (in)', '134x2500x12000 mm2']:
            with self.subTest(text=text):
                values,_=self.parse(text)
                self.assertEqual(values[:3],['','','']);self.assertTrue(values[-1].startswith('확인 필요'), values)
        self.assertIn('확인 필요',self.parse('SIZE:1x2x3 SIZE:2x3x4',after='SIZE:')[0][-1])

    def test_model_numbers_fractions_ranges_and_unknown_units_are_not_definitive_values(self):
        for text in ['AB134CD2500EF12000','AB134X2500X12000','SA516-70','1/2X2500X12000',
                     '-134x2500x12000','1e3x2500x12000','134x2500x12000kg','12,34x2500x12000']:
            with self.subTest(text=text):self.assertEqual(self.parse(text)[0][:3],['','',''])
        self.assertEqual(self.parse('THK:134KG',fields=['thickness'])[0][0],'')

    def test_other_products_and_unknown_profile_require_a_rule(self):
        self.assertEqual(DimensionParser(DimensionRules(product='강관')).parse('100x5x6000mm')[0][:3],['100','5','6000'])
        self.assertEqual(DimensionParser(DimensionRules(product='환봉')).parse('20x6000mm')[0][:2],['20','6000'])
        self.assertTrue(DimensionParser(DimensionRules(product='강관')).parse('100x60x6000mm')[0][-1].startswith('확인 필요'))
        with self.assertRaises(ValidationError):DimensionRules(product='곡물')
        rules=DimensionRules(product='상자',order=['width','depth','height'])
        self.assertEqual(DimensionParser(rules).parse('10x20x30cm')[0][:3],['100','200','300'])

    def test_schema_rejects_conflicting_rules_and_unrelated_operations(self):
        for settings in [dict(order=['width','width']),dict(fields=['depth']),dict(delimiter='.'),dict(labels={'thickness':''})]:
            with self.assertRaises(ValidationError):DimensionRules(product='철판',**settings)
        with self.assertRaises(ValueError):DimensionParser(DimensionRules(product='철판',labels={'thickness':'WIDTH'}))
        with self.assertRaises(ValidationError):Operation(kind='dimensions',column_ids=['model'])
        with self.assertRaises(ValidationError):Operation(kind='replace',column_ids=['model'],find='a',dimensions={'product':'철판'})
        with self.assertRaises(ValidationError):Operation(kind='dimensions',column_ids=['model'],dimensions={'product':'철판'},output={'mode':'existing','column_id':'old'})

    def test_excel_precision_is_not_silently_lost(self):
        values,_=self.parse('THK:0.1234567890123456mm',fields=['thickness'])
        self.assertEqual(values[0],'');self.assertIn('정밀도',values[-1])

    def test_service_preserves_rows_evidence_and_blank_vs_review(self):
        data=OperationRequest(operation=dict(kind='dimensions',column_ids=['model'],dimensions=dict(product='철판',fields=['thickness'])),
                              rows=[dict(excel_row=i+2,values=[v]) for i,v in enumerate(['THK: 10 mm WIDTH: 5 mm','unknown','10x1500','THK: 10 mm WIDTH: 5 mm'])])
        result=execute(data)
        self.assertEqual(result.headers,['두께(mm)','규격 파싱 상태']);self.assertEqual(result.changed_count,2)
        self.assertEqual(result.extracted_texts,['THK: 10 mm\nWIDTH: 5 mm','','10x1500','THK: 10 mm\nWIDTH: 5 mm'])
        self.assertEqual(result.rows[0].values, ['10', '추출'])
        self.assertEqual(result.rows[3].values, ['10', '추출'])
        self.assertEqual(result.rows[1].values,['','미검출']);self.assertIn('확인 필요',result.rows[2].values[-1])
        self.assertEqual([r.excel_row for r in result.rows],[2,3,4,5])

    def context(self):
        workspace=dict(workspace_id=str(uuid4()),worksheet_id='sheet',table_id='table',task_type='investigation',sheet_name='작업',
                       columns=[dict(column_id='model',header='모델규격명',role='model_spec')],target_column_ids=['model'])
        return {'workspace':workspace}

    def tool(self, context):
        tools=build_request_tools(context)
        self.assertIn('parse_dimensions',{t.name for t in execution_tools(context,tools)})
        return next(t for t in tools if t.name=='parse_dimensions')

    def test_missing_product_asks_then_defaults_and_explicit_requests_recompute(self):
        context=self.context();tool=self.tool(context)
        self.assertEqual(tool.invoke({})['intent'],'clarify')
        first=tool.invoke({'product':'철판'})
        self.assertEqual(first['operation']['kind'],'dimensions');self.assertIn('기본 순서',first['answer'])
        self.assertEqual(tool.invoke({'product':'곡물'})['intent'],'clarify')
        context['workspace']['pending_operation']=first['operation']
        changed=self.tool(context).invoke({'order':['width','length','thickness'],'unit':'cm','fields':['thickness']})
        self.assertEqual(changed['operation']['dimensions']['product'],'철판')
        self.assertEqual(changed['operation']['dimensions']['order'],['width','length','thickness'])
        self.assertEqual(changed['operation']['dimensions']['fields'],['thickness'])
        self.assertEqual(self.tool(context).invoke({'product':'강관'})['operation']['dimensions']['order'],None)
        with self.assertRaises(ValueError):tool.invoke({'product':'철판','column_id':'other'})

    def test_job_lifecycle_history_reuses_applied_rules_only_in_same_workspace(self):
        context=self.context();w=context['workspace'];cid=str(uuid4());jobs={}
        operation=self.tool(context).invoke({'product':'철판','unit':'cm','fields':['thickness']})['operation']
        source=CreateOperationJob(operation_job_id=uuid4(),conversation_id=cid,workspace_id=w['workspace_id'],worksheet_id='sheet',table_id='table',
            task_type='investigation',row_start=1,row_count=2,model_spec_column_id='model',operation=operation)
        job=create_job(source,jobs);preview_job(job,JobPreview(rows=[dict(excel_row=2,values=['13.4x250x1200'])],selected_count=2))
        update_job(job,JobUpdate(status='PREVIEW_READY'))
        with self.assertRaises(Exception):begin_apply(job,OutputPlacement(mode='existing',column_id='old'))
        begin_apply(job,OutputPlacement(mode='new',anchor='model',name='규격'))
        update_job(job,JobUpdate(status='APPLIED',result_column_ids=['thickness','status']))
        built=build_task_context(WorkFlowState(),{},operation_jobs=jobs,conversation_id=cid,workspace=w)
        reused=self.tool(built).invoke({})['operation']['dimensions']
        self.assertEqual(reused['unit'],'cm');self.assertEqual(reused['fields'],['thickness'])
        record=built['execution_history']['records'][0]
        self.assertEqual([c['purpose'] for c in record['result_columns']],['data','change_status'])
        wrong=build_task_context(WorkFlowState(),{},operation_jobs=jobs,conversation_id=cid,workspace={**w,'workspace_id':str(uuid4())})
        self.assertEqual(self.tool(wrong).invoke({})['intent'],'clarify')


class ConditionalDimensionTests(unittest.TestCase):
    parse = DimensionTests.parse
    tool = DimensionTests.tool
    def test_reported_label_layouts_extract_numbers_not_words(self):
        for raw, expected in [
            ("'MODEL: API 2W-50LS,PS: HOT ROLLED, MT: STEEL,SHAPE: PLATE, TS:448MPA,SIZE: T 38.1 W X 3228 X L 11816 MM 35 PC", '38.1'),
            ("'MODEL: API 2Y-50ZLS,PS: HOT ROLLED, MT: STEEL,SHAPE: PLATE, TS:448MPA,SIZE: T 120.00 X W 4040 X L 6507 MM 1 PC", '120'),
        ]:
            with self.subTest(raw=raw):
                values, evidence = self.parse(raw, fields=['thickness'], after='SIZE:')
                self.assertEqual(values[0], expected)
                self.assertTrue(values[-1].startswith('추출'))
                self.assertNotIn('448', evidence)
        self.assertEqual(self.parse('T 12XYZ W 200 L 300', fields=['thickness'])[0][0], '')
        self.assertEqual(self.parse('SIZE: T W X 3228 X L 11816 MM', fields=['thickness'], after='SIZE:')[0][0], '')

    def context(self):
        context = DimensionTests.context(self)
        context['workspace']['columns'] += [dict(column_id='flag',header='분석대상여부',role='reference'),
                                             dict(column_id='result',header='두께',role='result')]
        return context

    def test_conditional_extraction_checks_product_and_explicit_source_without_role(self):
        context=self.context()
        context['workspace']['columns'][0]['role']='reference'
        args=dict(column_id='model',fields=['thickness'],condition=dict(column_id='flag',operator='equals',value='분석대상'),
                  output=dict(mode='existing',column_id='result'))
        self.assertEqual(self.tool(context).invoke(args)['intent'],'clarify')
        op=self.tool(context).invoke({**args,'product':'철판'})['operation']
        self.assertEqual(op['condition_scope'],'all')
        self.assertEqual(Operation.model_validate(op).input_column_ids,['model','flag'])
        self.assertEqual(context['workspace']['columns'][0]['role'],'reference')
        result=execute(OperationRequest(operation=op,rows=[dict(excel_row=40,values=['T 38.1 W X 3228 X L 11816 MM','분석대상'])]))
        self.assertEqual(result.rows[0].values[0],'38.1')
        with self.assertRaisesRegex(ValidationError,'조건에 맞지'):
            OperationRequest(operation=op,rows=[dict(excel_row=41,values=['T 38.1','N'])])
        with self.assertRaisesRegex(ValueError,'원본·조건'):
            self.tool(context).invoke({**args,'product':'철판','output':dict(mode='existing',column_id='model')})

    def test_missing_workspace_does_not_crash_product_clarification(self):
        from agents.tools.operations import build_operations_tools
        tool=build_operations_tools({})['parse_dimensions']
        self.assertEqual(tool.invoke({})['intent'],'clarify')

    def test_conditional_job_overwrites_only_planned_existing_column(self):
        context=self.context();w=context['workspace'];jobs={}
        op=self.tool(context).invoke(dict(product='철판',fields=['thickness'],
            condition=dict(column_id='flag',operator='equals',value='Y'),output=dict(mode='existing',column_id='result')))['operation']
        source=CreateOperationJob(operation_job_id=uuid4(),conversation_id=uuid4(),workspace_id=w['workspace_id'],
            worksheet_id='sheet',table_id='table',task_type='investigation',row_start=1,row_count=50,operation=op)
        job=create_job(source,jobs)
        preview_job(job,JobPreview(rows=[dict(excel_row=40,values=['T 120.00 X W 4040 X L 6507 MM','Y'])],selected_count=1))
        update_job(job,JobUpdate(status='PREVIEW_READY'))
        with self.assertRaises(Exception):begin_apply(job,OutputPlacement(mode='existing',column_id='model'))
        begin_apply(job,OutputPlacement(mode='existing',column_id='result'))
        update_job(job,JobUpdate(status='APPLIED',result_column_ids=['result']))
        with self.assertRaisesRegex(ValidationError,'기존 행 필터'):
            CreateOperationJob.model_validate({**source.model_dump(), 'row_filter':dict(column_id='flag',operator='equals',value='N')})

    def test_formula_tool_cannot_bypass_dimension_checks_but_numeric_comparison_is_allowed(self):
        context=self.context()
        for request in ['분석대상인 행에서 두께만 뽑아줘','두께 규격을 추출해줘','규격 파싱해줘']:
            context['user_request']=request
            start=next(t for t in build_request_tools(context) if t.name=='start_task')
            with self.assertRaisesRegex(ValueError,'parse_dimensions'):
                start.invoke(dict(task_type='formula',input_column_ids=['model','flag']))
        for request in ['두께가 90 미만이면 분석대상여부에 N을 써줘', '문자열 길이를 뽑아줘']:
            context['user_request']=request
            start=next(t for t in build_request_tools(context) if t.name=='start_task')
            self.assertEqual(start.invoke(dict(task_type='formula',input_column_ids=['result']))['task_type'],'formula')

class DimensionRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def test_wrong_formula_route_recovers_through_product_check_before_any_excel_action(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, patch
        from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
        from agents.request_router import route_request
        context=ConditionalDimensionTests.context(self)
        context['workspace']['columns'][0]['role']='reference'
        request='분석대상인 행에서 두께만 뽑아줘'
        context['user_request']=request
        for product in [None,'철판']:
            args=dict(column_id='model',fields=['thickness'],condition=dict(column_id='flag',operator='equals',value='분석대상'))
            if product: args['product']=product
            replies=[AIMessage(content='',tool_calls=[dict(name='start_task',args=dict(task_type='formula',input_column_ids=['model','flag']),id='wrong')]),
                     AIMessage(content='',tool_calls=[dict(name='parse_dimensions',args=args,id='correct')])]
            model=SimpleNamespace(ainvoke=AsyncMock(side_effect=replies))
            runtime=SimpleNamespace(model=SimpleNamespace(bind_tools=lambda *a,**kw:model),tools_prompt='test')
            with patch('builtins.print'):
                decision,_=await route_request(runtime,[HumanMessage(content=request)],task_context=context)
            self.assertIsNone(decision.task_type)
            self.assertEqual(decision.intent,'operation' if product else 'clarify')
            feedback=[m.content for m in model.ainvoke.call_args.args[0] if isinstance(m,ToolMessage)]
            self.assertIn('parse_dimensions',feedback[-1])
            if product:
                self.assertEqual(decision.operation.condition.column_id,'flag')
            else:
                self.assertIn('어떤 물품',decision.answer)

if __name__=='__main__':unittest.main()
