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

test('standalone comparison keeps the source request and new column through clarification and preview', async () => {
 const {h, ref, sheets, reference} = setup(row => ['해외공급자부호','SUP1','SUP2','SUP3'][row]), dom = createDOM();
 ref.headers[1] = '해외공급자부호';
 ref.company = 'SUP1';
 sheets.items.push(reference('second', '거래처검토_second'));
 dom.load('formula/formula_ui.js');
 dom.load('formula/formula.js');
 h.load('formula/workspace_formula.js');
 const workspace = h.window.createWorkspaceFormula({
  getWorkspace: () => null,
  getLastFormula: () => ({worksheet_id:'sheet', row_start:1, column_start:4, row_count:3, column_count:1}),
 });
 const jobs = [], calls = [];
 const comparison = {plan:{actions:[{...plan.plan.actions[0], target_range:'B2:B3', output_label:'일치여부'}]}};
 let timer;
 dom.window.setTimeout = fn => { timer = fn; };
 const question = 'Sheet1에서 비교할 해외공급자부호 데이터 범위를 선택해 줘.';
 const instruction = 'Sheet1과 거래처검토의 해외공급자부호를 비교해서 같으면 Y, 아니면 N을 새 열에 써줘';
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
   if (jobs.length === 1) return {status:'NEEDS_INPUT', clarification:question};
   return {status:'PREVIEW_READY', preview:comparison};
  }},
  isReady:() => true, isBusy:() => false, getConversationId:() => 'conversation',
  beginRequest:() => ({controller:new AbortController()}), checkRequest(){}, endRequest(){}, setBusy(){},
  complete:text => dom.messages.say(text),
 });
 controller.openAndSelect(instruction, {reference_sheet_names:['거래처검토'], output:{mode:'new', name:'일치여부'}});
 h.selected = h.range(1, 0, 3, 21);
 await timer();
 assert.match(dom.chatText(), /20열 범위를 선택/);
 assert.equal(jobs.length, 0);
 h.selected = h.range(1, 0, 3, 1);
 assert.equal(await dom.messages.command('선택했어'), true);
 assert.match(dom.chatText(), /거래처검토_ref.*거래처검토_second/);
 assert.equal(jobs.length, 0);
 h.selected.worksheet = ref;
 assert.equal(await dom.messages.command('거래처검토_ref'), true);
 assert.match(dom.chatText(), /원본 시트에서 입력 범위를 선택/);
 assert.equal(jobs.length, 0);
 h.selected = h.range(1, 0, 3, 1);
 assert.equal(await dom.messages.command('원본 범위를 선택했어'), true);
 assert.ok(dom.chatText().includes(question));
 assert.equal(dom.action('적용'), undefined);
 h.selected = h.range(1, 0, 2, 1);
 assert.equal(await dom.messages.command('A2:A3를 선택했어'), true);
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
