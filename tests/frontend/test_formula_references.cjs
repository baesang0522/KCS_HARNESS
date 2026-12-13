const test=require('node:test'),assert=require('node:assert/strict');
const {createHost}=require('../helpers/excel_mock.cjs');
const {createDOM}=require('../helpers/taskpane_dom.cjs');
function setup(data){
 const h=createHost({rows:3,sourceColumns:1,data});h.load('formula/formula_sheet.js');
 const source=h.context.workbook.worksheets.getItem('sheet');
 function reference(id,name){
  const sheet={id,name,rows:102,headers:['그룹명','회사명','근거 페이지'],company:'ACME',load(){}};
  const address=(r,c,n,m)=>"'"+sheet.name+"'!"+String.fromCharCode(65+c)+(r+1)+':'+String.fromCharCode(64+c+m)+(r+n);
  function range(r,c,n,m){
   return {rowIndex:r,columnIndex:c,rowCount:n,columnCount:m,address:address(r,c,n,m),load(){
    this.text=Array.from({length:n},(_,i)=>Array.from({length:m},(_,j)=>r+i===0?'원문.pdf':r+i===1?sheet.headers[c+j]:c+j===1?sheet.company:'그룹'));
    this.values=this.text;
   },getCell:(dr,dc)=>range(r+dr,c+dc,1,1),getResizedRange:(dr,dc)=>range(r,c,n+dr,m+dc)};
  }
  sheet.getUsedRange=()=>range(0,0,sheet.rows,3);
  sheet.tables={load(){},items:[{id:'table-'+id,getRange:()=>range(1,0,sheet.rows-1,3),
   getHeaderRowRange:()=>range(1,0,1,3),getDataBodyRange:()=>range(2,0,sheet.rows-2,3)}]};
  return sheet;
 }
 const ref=reference('reference','거래처검토_ref');
 h.context.workbook.worksheets={items:[source,ref],load(){},getItem(id){const value=this.items.find(s=>s.id===id||s.name===id);if(!value)throw Error('삭제된 시트');return value;}};
 return {h,ref,reference,sheets:h.context.workbook.worksheets};
}
const plan={plan:{actions:[{target_range:'B2:B4',anchor_cell:'B2',formula:'=IF(COUNTIF(\'거래처검토_ref\'!$B$3:$B$102,A2)>0,"Y","N")',mode:'fill_down'}]}};

const previousResult = {worksheet_id:'sheet', row_start:1, column_start:4, row_count:3, column_count:1};
function comparisonFixture(question, clarificationInput, previous = previousResult) {
 const {h, ref, sheets, reference} = setup((row, col) => col === 4 ? '이전 결과' : ['해외공급자부호','SUP1','SUP2','SUP3'][row]), dom = createDOM();
 ref.headers[1] = '해외공급자부호';
 ref.company = 'SUP1';
 sheets.items.push(reference('second', '거래처검토_second'));
 dom.load('formula/formula_ui.js');
 dom.load('formula/formula.js');
 h.load('formula/workspace_formula.js');
 const workspace = h.window.createWorkspaceFormula({
  getWorkspace: () => null,
  getLastFormula: () => previous,
 });
 const jobs = [], calls = [];
 let timer;
 dom.window.setTimeout = fn => { timer = fn; };
 const controller = dom.window.createFormulaController({
  ui:dom.window.createFormulaUI(dom.messages), excel:h.window.formulaSheet,
  getTarget:workspace.formulaTarget, resolveOutput:workspace.resolveOutput,
  api:{newRequestId:() => 'job-' + jobs.length, requestJson:async (url, options) => {
   calls.push(url);
   if (url === '/formula-jobs') {
    jobs.push(JSON.parse(options.body));
    return {formula_job_id:'job-' + jobs.length};
   }
   assert.ok(url.endsWith('/analyze'), url);
   if (jobs.length === 1 && question) return {status:'NEEDS_INPUT', clarification:question, preview:{plan:{clarification_input:clarificationInput}}};
   const job = jobs.at(-1);
   const action = {...plan.plan.actions[0], target_range:'B2:B' + (job.row_start + job.row_count), output_label:'일치여부'};
   return {status:'PREVIEW_READY', preview:{plan:{actions:[action]}}};
  }},
  isReady:() => true, isBusy:() => false, getConversationId:() => 'conversation',
  beginRequest:() => ({controller:new AbortController()}), checkRequest(){}, endRequest(){}, setBusy(){},
  complete:text => dom.messages.say(text),
 });
 return {h, ref, dom, jobs, calls, controller, start:async (instruction, scope) => {
  controller.openAndSelect(instruction, scope);
  await timer();
 }};
}

const instruction = 'Sheet1과 거래처검토의 해외공급자부호를 비교해서 같으면 Y, 아니면 N을 새 열에 써줘';
const question = 'Sheet1에서 비교할 해외공급자부호 데이터 범위를 선택해 줘.';

test('a sheet clarification lets chat interpret the answer and pins the original selection', async () => {
 const {h, dom, jobs, start, controller} = comparisonFixture();
 h.selected = h.range(1, 0, 3, 1);
 await start(instruction, {reference_sheet_names:['거래처검토'], output:{mode:'new',name:'일치여부'}});
 const reply = '거래처검토_ref 시트로 해줘';
 assert.equal(await dom.messages.command(reply), false);
 assert.equal(jobs.length, 0);
 assert.equal(controller.pendingQuestion().address, 'Sheet1!A2:A4');
 h.selected = h.range(5, 2, 1, 1);
 await controller.reply({action:'continue', reference_sheet:'거래처검토_ref'}, reply, 'reply-1');
 assert.equal(jobs[0].address, 'Sheet1!A2:A4');
 assert.equal(jobs[0].origin_request_id, 'reply-1');
 assert.deepEqual(jobs[0].reference_sheets.map(s => s.sheet_name), ['거래처검토_ref']);
 assert.equal(controller.pendingQuestion(), null);
 assert.equal(h.writes.length, 0);
});

test('cancelling or switching tasks discards the pending question without planning', async () => {
 for (const cancel of [true, false]) {
  const {h, dom, jobs, start, controller} = comparisonFixture();
  h.selected = h.range(1, 0, 3, 1);
  await start(instruction, {reference_sheet_names:['거래처검토']});
  assert.equal(await dom.messages.command(cancel ? '취소해줘' : '새 조사', true), false);
  if (cancel) controller.reply({action:'cancel'}, '취소해줘');
  else controller.dismiss();
  assert.equal(controller.pendingQuestion(), null);
  assert.throws(() => controller.reply({action:'continue'}, '늦은 답변'), /이어갈 수식/);
  assert.equal(jobs.length, 0);
  assert.equal(h.writes.length, 0);
 }
});

test('standalone comparison keeps the source request and new column through clarification and preview', async () => {
 const {h, ref, dom, jobs, calls, start, controller} = comparisonFixture(question);
 h.selected = h.range(1, 0, 3, 21);
 await start(instruction, {reference_sheet_names:['거래처검토'], output:{mode:'new', name:'일치여부'}});
 assert.match(dom.chatText(), /20열 범위를 선택/);
 assert.equal(jobs.length, 0);
 h.selected = h.range(1, 0, 3, 1);
 await controller.reply({action:'reselect'}, '선택했어');
 assert.match(dom.chatText(), /거래처검토_ref.*거래처검토_second/);
 assert.equal(jobs.length, 0);
 h.selected.worksheet = ref;
 await controller.reply({action:'reselect', reference_sheet:'거래처검토_ref'}, '원본을 다시 선택했고 거래처검토_ref랑 비교해줘');
 assert.match(dom.chatText(), /원본 시트에서 입력 범위를 선택/);
 assert.equal(jobs.length, 0);
 h.selected = h.range(1, 0, 3, 1);
 await controller.reply({action:'reselect'}, '원본 범위를 선택했어');
 assert.ok(dom.chatText().includes(question));
 assert.equal(dom.action('적용'), undefined);
 h.selected = h.range(1, 0, 2, 1);
 await controller.reply({action:'reselect'}, 'A2:A3를 선택했어');
 assert.deepEqual(jobs.map(job => job.address), ['Sheet1!A2:A4','Sheet1!A2:A3']);
 for (const job of jobs) {
  assert.ok(job.instruction.includes(instruction));
  assert.equal(job.instruction.split('결과 열 이름: 일치여부').length, 2);
  assert.deepEqual(job.reference_sheets.map(sheet => sheet.sheet_name), ['거래처검토_ref']);
  assert.equal(job.reference_sheets[0].tables[0].headers[1], '해외공급자부호');
 }
 assert.ok(jobs[1].instruction.includes('A2:A3를 선택했어'));
 assert.ok(dom.action('적용'));
 assert.ok(dom.chatText().includes(plan.plan.actions[0].formula));
 assert.ok(!calls.some(url => url.endsWith('/approve')));
 assert.equal(h.writes.length, 0);
});

for (const output of [{mode:'new'}, undefined]) {
 test('selected comparison source survives range clarification with output ' + JSON.stringify(output), async () => {
  const {h, dom, jobs, start, controller} = comparisonFixture(question);
  h.selected = h.range(1, 0, 3, 1);
  await start(instruction, {output, reference_sheet_names:['거래처검토_ref']});
  assert.equal(jobs[0].address, 'Sheet1!A2:A4');
  assert.deepEqual(jobs[0].samples.map(row => row.cells[0]), ['SUP1','SUP2','SUP3']);
  h.selected = h.range(1, 0, 2, 1);
  await controller.reply({action:'reselect'}, '범위를 정정했어');
  assert.equal(jobs[1].address, 'Sheet1!A2:A3');
  for (const job of jobs) assert.deepEqual(job.reference_sheets.map(s => s.sheet_name), ['거래처검토_ref']);
  assert.ok(dom.action('적용'));
  assert.ok(dom.chatText().includes(plan.plan.actions[0].formula));
  assert.equal(h.writes.length, 0);
 });
}

test('explicit previous result remains the source even with a new output', async () => {
 const {h, jobs, start} = comparisonFixture();
 h.selected = h.range(1, 0, 3, 1);
 await start('직전 결과를 기준으로 비교해서 새 열에 써줘', {use_previous_result:true, output:{mode:'new'}});
 assert.equal(jobs[0].address, 'Sheet1!E2:E4');
 assert.deepEqual(jobs[0].samples.map(row => row.cells[0]), Array(3).fill('이전 결과'));
});

test('a missing previous result asks for a source before planning', async () => {
 const {h, dom, jobs, start, controller} = comparisonFixture(null, null, null);
 await start('직전 결과로 다시 비교해 줘', {use_previous_result:true});
 assert.equal(jobs.length, 0);
 assert.match(dom.chatText(), /직전 수식의 단일 결과 범위/);
 h.selected = h.range(1, 0, 3, 1);
 await controller.reply({action:'reselect'}, '원본 범위를 선택했어');
 assert.equal(jobs[0].address, 'Sheet1!A2:A4');
 assert.equal(h.writes.length, 0);
});

for (const input of ['reference_sheet', undefined]) {
 test('first reference sheet answer supplies its actual Excel table and keeps the original range (' + input + ')', async () => {
  const {h, dom, jobs, start, controller} = comparisonFixture(input ? '기준 목록은 어디에 있어?' : '참조할 시트 이름은 무엇인가요?', input);
  h.selected = h.range(1, 0, 3, 1);
  await start(instruction, {output:{mode:'new',name:'일치여부'}, reference_sheet_names:[]});
  assert.deepEqual(jobs[0].reference_sheets, []);
  h.selected = h.range(5, 2, 1, 1);
  await controller.reply({action:'continue', reference_sheet:'거래처검토_ref'}, '거래처검토_ref');
  const job = jobs[1];
  assert.deepEqual(job.reference_sheets.map(s => s.sheet_name), ['거래처검토_ref']);
  assert.equal(job.reference_sheets[0].tables[0].data_address, "'거래처검토_ref'!A3:C102");
  assert.equal(job.reference_sheets[0].tables[0].headers[1], '해외공급자부호');
  assert.equal(job.address, 'Sheet1!A2:A4');
  assert.ok(job.instruction.includes(instruction));
  assert.ok(job.instruction.includes('결과 열 이름: 일치여부'));
  assert.ok(dom.action('적용'));
  assert.ok(dom.chatText().includes(plan.plan.actions[0].formula));
  assert.equal(h.writes.length, 0);
 });
}

test('a non-sheet answer matching a sheet name changes only the instruction', async () => {
 const {h, dom, jobs, start, controller} = comparisonFixture('새 결과 열 이름은?', 'other');
 h.selected = h.range(1, 0, 3, 1);
 await start(instruction, {});
 await controller.reply({action:'continue'}, '거래처검토_ref');
 assert.deepEqual(jobs[1].reference_sheets, []);
 assert.ok(jobs[1].instruction.includes('거래처검토_ref'));
});

test('an ambiguous additional reference can be corrected without losing the first reference or source', async () => {
 const {h, dom, jobs, start, controller} = comparisonFixture('추가 기준 목록은?', 'reference_sheet');
 h.selected = h.range(1, 0, 3, 1);
 await start(instruction, {reference_sheet_names:['거래처검토_second']});
 h.selected = h.range(5, 2, 1, 1);
 await controller.reply({action:'continue', reference_sheet:'거래처검토'}, '거래처검토');
 assert.equal(jobs.length, 1);
 await controller.reply({action:'continue', reference_sheet:'거래처검토_ref'}, '거래처검토_ref');
 assert.equal(jobs[1].address, 'Sheet1!A2:A4');
 assert.deepEqual(jobs[1].reference_sheets.map(s => s.sheet_name), ['거래처검토_second','거래처검토_ref']);
 assert.equal(h.writes.length, 0);
});

test('any resolved reference colliding with the selected source requires reselection', async () => {
 const {h, ref, dom, jobs, start, controller} = comparisonFixture();
 h.selected = h.range(1, 0, 3, 1);
 h.selected.worksheet = ref;
 await start(instruction, {reference_sheet_names:['거래처검토_second','거래처검토_r'], output:{mode:'new',name:'일치여부'}});
 assert.equal(jobs.length, 0);
 assert.equal(h.writes.length, 0);
 assert.match(dom.chatText(), /원본 시트에서 입력 범위를 선택/);
 h.selected = h.range(1, 0, 3, 1);
 await controller.reply({action:'reselect'}, '원본 범위를 선택했어');
 assert.equal(jobs.length, 1);
 assert.equal(jobs[0].address, 'Sheet1!A2:A4');
 assert.deepEqual(jobs[0].reference_sheets.map(s => s.sheet_name), ['거래처검토_second','거래처검토_ref']);
 assert.ok(jobs[0].instruction.includes('결과 열 이름: 일치여부'));
 assert.ok(dom.action('적용'));
 assert.equal(h.writes.length, 0);
});

test('standalone new output cannot resolve existing columns or a disconnected workspace preview', async () => {
 const {h} = setup();
 h.load('formula/workspace_formula.js');
 const resolver = h.window.createWorkspaceFormula({getWorkspace:() => null});
 assert.equal(await resolver.resolveOutput({mode:'new'}, {}), null);
 await assert.rejects(resolver.resolveOutput({mode:'existing', column_id:'result'}, {}), /작업표/);
 await assert.rejects(resolver.resolveOutput({mode:'new'}, {workspace_id:'old-workspace'}), /작업표/);
 await assert.rejects(resolver.resolveOutput({mode:'new', side:'before'}, {}), /삽입/);
});

test('named reference resolves actual suffixed sheet and full table headers without writes',async()=>{
 const {h}=setup(),selection=await h.window.formulaSheet.readFormulaContext(null,['거래처검토']);
 const ref=selection.reference_sheets[0];
 assert.equal(ref.sheet_name,'거래처검토_ref');assert.equal(ref.tables[0].headers[1],'회사명');
 assert.equal(ref.tables[0].data_address,"'거래처검토_ref'!A3:C102");assert.equal(ref.samples.length,20);
 assert.equal(h.writes.length,0);
 await h.window.formulaSheet.applyFormulaPreview(plan,selection);
 assert.equal(h.calculatedFormulaAt(3,1),'=IF(COUNTIF(\'거래처검토_ref\'!$B$3:$B$102,A4)>0,"Y","N")');
});
test('ambiguous reference names ask for sheet names; exact names win and unrequested sheets stay unread',async()=>{
 const {h,sheets,reference}=setup();sheets.items.push(reference('second','거래처검토_second'));
 await assert.rejects(()=>h.window.formulaSheet.readFormulaContext(null,['거래처검토']),/거래처검토_ref.*거래처검토_second/);
 sheets.items[2].getUsedRange=()=>{throw Error('unrequested read')};
 const selection=await h.window.formulaSheet.readFormulaContext(null,['거래처검토_ref']);assert.equal(selection.reference_sheets.length,1);
 await assert.rejects(()=>h.window.formulaSheet.readFormulaContext(null,['없는시트']),/시트 이름/);
 assert.equal(h.writes.length,0);
});
test('reference rename, row growth, moved headers and deletion block approval before writes',async()=>{
 for(const change of [f=>f.ref.name='다른이름',f=>f.ref.rows++,f=>f.ref.headers.reverse(),f=>f.sheets.items.pop()]){
  const f=setup(),selection=await f.h.window.formulaSheet.readFormulaContext(null,['거래처검토']);change(f);
  await assert.rejects(()=>f.h.window.formulaSheet.applyFormulaPreview(plan,selection),/참조 시트|삭제된 시트/);
  assert.equal(f.h.writes.length,0);
 }
});
test('formula uses current reference values while requiring the reviewed table layout',async()=>{
 const {h,ref}=setup(),selection=await h.window.formulaSheet.readFormulaContext(null,['거래처검토']);
 ref.company='NEW VALUE';await h.window.formulaSheet.validateFormulaPreview(plan,selection);
 assert.equal(h.writes.length,0);
});
