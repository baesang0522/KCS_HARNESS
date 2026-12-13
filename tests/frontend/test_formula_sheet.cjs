const test=require('node:test');
const assert=require('node:assert/strict');
const {createHost,translate}=require('../helpers/excel_mock.cjs');
function plan(rows, columns=['C']) {
    return {plan:{actions:columns.map((col,i)=>({target_range:`${col}2:${col}${rows+1}`,anchor_cell:`${col}2`,
        formula:i?'=C2+1':'=A2+$B$2+A$1+$B2',mode:'fill_down'}))}};
}
test('large selections only load 20 sample rows; 20-column guard remains',async()=>{
    const h=createHost({rows:400001}); h.load('formula/formula_sheet.js');
    const result=await h.window.formulaSheet.readFormulaContext(h.selection);
    assert.equal(result.row_count,400001); assert.equal(result.samples.length,20);
    assert(h.loads.filter(x=>x.properties==='text').every(x=>x.n<=20));
    const wide=createHost({sourceColumns:21}); wide.load('formula/formula_sheet.js');
    await assert.rejects(()=>wide.window.formulaSheet.readFormulaContext(wide.selection),/20열/);
});
test('blank-looking formulas at the last row are occupied; original cells untouched',async()=>{
    const h=createHost(); h.load('formula/formula_sheet.js');
    h.occupied.set('90000,2',{formula:'=""',value:''});
    const result=await h.window.formulaSheet.prepareFormulaPreview(plan(90000),h.selection);
    assert.equal(result.reason,'automatic'); assert.equal(result.target_range,'D2:D90001');
    assert.equal(h.writes.length,0);
    h.selected=h.range(0,2,1,1);
    const chosen=await h.window.formulaSheet.readFormulaTarget(plan(90000),h.selection);
    assert.equal(chosen.overwrite,'allow');assert.equal(chosen.has_formulas,true);assert.equal(h.writes.length,0);
});
test('90k and 400001 rows write in bounded batches with relative and absolute references',async()=>{
    for (const count of [90000,400001]) {
        const h=createHost({rows:count}); h.load('formula/formula_sheet.js');
        const updates=[];
        const result=await h.window.formulaSheet.applyFormulaPreview(plan(count,['C','D']),h.selection,
            (label,done,total)=>updates.push({done,total}));
        assert.equal(result.action_count,2); assert.equal(result.row_count,count);
        for(const r of [1,1000,1001,count])for(const c of [2,3])assert.equal(h.formulaAt(r,c),'');
        assert.equal(h.valueCopies.reduce((n,p)=>n+p.n,0),count*2);
        assert(h.writes.every(x=>x.n<=1000));
        assert(h.loads.filter(x=>x.properties==='valueTypes').every(x=>x.n<=1000));
        for (const r of [1,1000,1001,count]) {
            assert.equal(h.calculatedFormulaAt(r,2),translate('=A2+$B$2+A$1+$B2',r-1,0));
            assert.equal(h.calculatedFormulaAt(r,3),`=C${r+1}+1`);
        }
        const firstSecond=h.writes.findIndex(x=>x.c===3);
        assert.equal(h.writes[firstSecond-1].r+h.writes[firstSecond-1].n,count+1);
        assert.deepEqual(updates.at(-1),{done:count*2,total:count*2});
        assert.equal(h.formulaAt(0,2),''); assert.equal(h.formulaAt(count+1,2),'');
    }
});
test('actual Excel errors stop at the failing batch; # text is not an error',async()=>{
    const h=createHost({rows:3000}); h.load('formula/formula_sheet.js'); h.errorRow=1001;
    await assert.rejects(()=>h.window.formulaSheet.applyFormulaPreview(plan(3000),h.selection),
        /계산 확인 완료 1000셀.*C1002:C2001.*Excel 오류/);
    assert.equal(h.formulaAt(2001,2),'');
});
test('new content between batches is not overwritten',async()=>{
    const h=createHost({rows:3000}); h.load('formula/formula_sheet.js');
    h.beforeSync=()=>{if(h.writes.length)h.occupied.set('1001,2',{value:'user edit'});};
    await assert.rejects(()=>h.window.formulaSheet.applyFormulaPreview(plan(3000),h.selection),/1000셀.*기존 값/);
    assert.equal(h.formulaAt(1001,2),'');
});
test('single-cell action and overlapping source guard',async()=>{
    const h=createHost({rows:1}); h.load('formula/formula_sheet.js');
    const p={plan:{actions:[{target_range:'C2',anchor_cell:'C2',formula:'=A2',mode:'single'}]}};
    await h.window.formulaSheet.applyFormulaPreview(p,h.selection);
    assert.equal(h.calculatedFormulaAt(1,2),'=A2');
    const other=createHost({rows:1}); other.load('formula/formula_sheet.js');
    p.plan.actions[0].target_range='A2';
    await assert.rejects(()=>other.window.formulaSheet.prepareFormulaPreview(p,other.selection),/원본 선택 범위/);
    assert.equal(other.writes.length,0);
});

test('single-result relocation preserves planned row count within a larger input selection',async()=>{
    const h=createHost({rows:90000});h.load('formula/formula_sheet.js');
    const p={plan:{actions:[{target_range:'C2',anchor_cell:'C2',formula:'=SUM(A2:A90001)',mode:'single'}]}};
    h.occupied.set('1,2',{value:'occupied'});
    const automatic=await h.window.formulaSheet.prepareFormulaPreview(p,h.selection);
    assert.equal(automatic.target_range,'D2');assert.equal(automatic.row_count,1);
    h.selected=h.range(0,4,1,1);
    const manual=await h.window.formulaSheet.readFormulaTarget(p,h.selection);
    assert.equal(manual.target_range,'E2');assert.equal(manual.row_count,1);
    p.plan.actions[0].target_range='E2';p.plan.actions[0].anchor_cell='E2';
    const result=await h.window.formulaSheet.applyFormulaPreview(p,h.selection);
    assert.equal(result.row_count,1);assert.equal(h.formulaAt(2,4),'');
});


test('partial standalone output does not extend the table or fill unapproved rows',async()=>{
    for (const count of [1,11]) {
        const h=createHost({rows:253,tableColumns:['A','B'],autoFillTable:true});
        h.load('formula/formula_sheet.js');
        h.selected=h.range(1,0,count,2);
        const api=h.window.formulaSheet, selection=await api.readFormulaContext();
        const preview=plan(count);
        const output=await api.prepareFormulaPreview(preview,selection);
        const action=preview.plan.actions[0];
        action.target_range=output.target_range || output.target_ranges[0];
        action.anchor_cell=output.anchor_cell || output.anchor_cells[0];
        const result=await api.applyFormulaPreview(preview,selection);
        assert.equal(h.formulaAt(count+1,2),'');
        assert.equal(h.context.workbook.worksheets.getItem('sheet').tables.items[0].getRange().columnCount,2);
        assert.equal(result.targets[0].column_start,3);
        assert.equal(h.valueCopies[0].n,count);
        assert.equal(h.formulaAt(1,3),'');
    }
});

test('planned and fallback outputs skip table edges, and approval checks the current layout',async()=>{
    const h=createHost({rows:253,tableColumns:['A','B','C'],autoFillTable:true});
    h.load('formula/formula_sheet.js');
    const api=h.window.formulaSheet;
    h.selected=h.range(1,0,11,2);
    const selection=await api.readFormulaContext();
    const preview=plan(11);
    assert.equal((await api.prepareFormulaPreview(preview,selection)).target_range,'E2:E12');
    h.occupied.set('1,2',{value:'사용자 값'});
    assert.equal((await api.prepareFormulaPreview(preview,selection)).target_range,'E2:E12');
    const changed=plan(11,['E']);
    const table=h.context.workbook.worksheets.getItem('sheet').tables.items[0];
    table.columns.items.push({id:'3'});
    await assert.rejects(api.applyFormulaPreview(changed,selection),/결과 범위가 바뀌/);
    assert.equal(h.writes.length,0);
    assert.equal(h.occupied.get('1,2').value,'사용자 값');
});

test('table boundaries are checked again after recording write evidence',async()=>{
    const h=createHost({rows:253,tableColumns:['A','B'],autoFillTable:true});
    h.load('formula/formula_sheet.js');
    const table=h.context.workbook.worksheets.getItem('sheet').tables.items[0];
    const partial={...h.selection,row_count:11,address:'Sheet1!A2:B12'};
    const api=h.window.formulaSheet;
    await assert.rejects(api.prepareFormulaPreview(plan(11,['C','D']),partial),/표/);
    await assert.rejects(api.applyFormulaPreview(plan(11,['D']),partial,null,async()=>{
        table.columns.items.push({id:'2'});
    }),/표/);
    assert.equal(h.writes.length,0);
});

test('partial table overwrite cannot propagate and linked whole-column extension still works',async()=>{
    const h=createHost({rows:253,tableColumns:['A','B','C'],autoFillTable:true});
    h.load('formula/formula_sheet.js');
    const api=h.window.formulaSheet;
    const partial={...h.selection,row_count:11,address:'Sheet1!A2:B12'};
    h.selected=h.range(1,2,11,1);
    await assert.rejects(api.readFormulaTarget(plan(11),partial),/표/);
    const workspace={...h.selection,workspace_id:'work',table_id:'table'};
    const result=await api.prepareFormulaPreview(plan(253,['D']),workspace);
    assert.equal(result.target_ranges[0],'D2:D254');
    assert.equal(h.writes.length,0);
});

test('table automatic calculated-column fill completes all 3092 rows without rewriting later batches',async()=>{
    const h=createHost({rows:3092,tableColumns:['상호','참고','분석대상여부'],autoFillTable:true});
    h.load('formula/formula_sheet.js');
    const p=plan(3092);p.plan.actions[0].formula='=IF(A2="JIANGSU SHAGANG INTL TRADE","Y","N")';
    const progress=[];
    const result=await h.window.formulaSheet.applyFormulaPreview(p,h.selection,(phase,done,total)=>progress.push({done,total}));
    assert.equal(result.row_count,3092);assert.deepEqual(progress.at(-1),{done:3092,total:3092});
    assert(h.writes.some(w=>w.autoFilled));
    assert.equal(h.writes.filter(w=>w.r>=1001).length,0,'already correct formulas must not be overwritten');
    assert.equal(h.calculatedFormulaAt(3092,2),'=IF(A3093="JIANGSU SHAGANG INTL TRADE","Y","N")');
    assert(h.loads.filter(x=>['formulasR1C1','valueTypes'].includes(x.properties)).every(x=>x.n<=1000));
});
test('autofilled formulas preserve mixed references and complete dependent columns in order',async()=>{
    const h=createHost({rows:3092,tableColumns:['A','B','C','D'],autoFillTable:true});h.load('formula/formula_sheet.js');
    const result=await h.window.formulaSheet.applyFormulaPreview(plan(3092,['C','D']),h.selection);
    assert.equal(result.action_count,2);
    assert.equal(h.calculatedFormulaAt(3092,2),translate('=A2+$B$2+A$1+$B2',3091,0));
    assert.equal(h.calculatedFormulaAt(3092,3),'=C3093+1');
});
test('constants and differing formulas after table autofill still stop without overwriting them',async()=>{
    for(const cell of [{value:'manual'},{formula:'=A1002+99'},{formula:'=""'}, {value:'Y'}]) {
        const h=createHost({rows:3092,tableColumns:['A','B','C'],autoFillTable:true});h.load('formula/formula_sheet.js');
        h.beforeSync=()=>{if(h.writes.length)h.occupied.set('1001,2',cell);};
        await assert.rejects(()=>h.window.formulaSheet.applyFormulaPreview(plan(3092),h.selection),/1000셀.*기존 값/);
        assert.equal(h.writes.filter(w=>w.r>=1001).length,0);
        assert.deepEqual(h.occupied.get('1001,2'),cell);
    }
});
test('an edited anchor cannot silently change subsequent batch formulas',async()=>{
    const h=createHost({rows:3092});h.load('formula/formula_sheet.js');
    h.beforeSync=()=>{if(h.writes.length)h.occupied.set('1,2',{formula:'=A2+99'});};
    await assert.rejects(()=>h.window.formulaSheet.applyFormulaPreview(plan(3092),h.selection),/기준 수식.*바뀌/);
    assert.equal(h.writes.filter(w=>w.r>=1001).length,0);
});
test('calculation errors in an automatically filled later batch are checked and reported',async()=>{
    const h=createHost({rows:3092,tableColumns:['A','B','C'],autoFillTable:true});h.load('formula/formula_sheet.js');h.errorRow=1001;
    await assert.rejects(()=>h.window.formulaSheet.applyFormulaPreview(plan(3092),h.selection),/1000셀.*C1002:C2001.*Excel 오류/);
});
test('preexisting identical formulas are never treated as autofill from this execution',async()=>{
    const h=createHost({rows:3092,tableColumns:['A','B','C'],autoFillTable:true});h.load('formula/formula_sheet.js');
    h.occupied.set('1001,2',{formula:translate('=A2+$B$2+A$1+$B2',1000,0)});
    await assert.rejects(()=>h.window.formulaSheet.applyFormulaPreview(plan(3092),h.selection),/결과 범위가 바뀌/);
    assert.equal(h.writes.length,0);
});

test('3092 calculated table results become editable typed values, including formula-looking text',async()=>{
    const values=['Y','N','',42.5,true,'=literal','+literal','-literal','0012'];
    const h=createHost({rows:3092,tableColumns:['상호','참고','판단'],autoFillTable:true,
        calculateValue:r=>values[(r-1)%values.length]});h.load('formula/formula_sheet.js');
    const updates=[];await h.window.formulaSheet.applyFormulaPreview(plan(3092),h.selection,
        (phase,done,total)=>updates.push({phase,done,total}));
    for(let r=1;r<=3092;r++) {
        assert.equal(h.formulaAt(r,2),'');assert.equal(h.valueAt(r,2),values[(r-1)%values.length]);
    }
    assert.deepEqual(updates.at(-1),{phase:'결과값 저장',done:3092,total:3092});
    assert.equal(h.formulaAt(0,2),'');assert.equal(h.valueCopies.reduce((n,p)=>n+p.n,0),3092);
    assert(h.valueCopies.every(p=>p.n<=1000));
});
test('dependent outputs calculate before value conversion and keep their values after inputs change',async()=>{
    let input=7;
    const h=createHost({rows:1001,calculateValue:(r,c,formula,valueAt)=>c===2?input:valueAt(r,2)+1});
    h.load('formula/formula_sheet.js');
    let firstFreezeWrites;
    h.beforeSync=()=>{if(h.valueCopies.length && firstFreezeWrites===undefined)firstFreezeWrites=h.writes.length;};
    await h.window.formulaSheet.applyFormulaPreview(plan(1001,['C','D']),h.selection);
    assert.equal(firstFreezeWrites,h.writes.length,'all formula writes must precede freezing');
    input=99;
    for(const r of [1,1001]) {
        assert.equal(h.valueAt(r,2),7);assert.equal(h.valueAt(r,3),8);
        assert.equal(h.formulaAt(r,2),'');assert.equal(h.formulaAt(r,3),'');
    }
});
test('calculation failure does not start value conversion',async()=>{
    const h=createHost({rows:3092});h.load('formula/formula_sheet.js');h.errorRow=2001;
    await assert.rejects(()=>h.window.formulaSheet.applyFormulaPreview(plan(3092),h.selection),/Excel 오류/);
    assert.equal(h.valueCopies.length,0);
});
test('manual edits between calculation and freezing are not overwritten',async()=>{
    for(const cell of [{value:'manual'}, {formula:'=A2+99'}]) {
        const h=createHost({rows:1001});h.load('formula/formula_sheet.js');
        await assert.rejects(()=>h.window.formulaSheet.applyFormulaPreview(plan(1001),h.selection,(phase,done,total)=>{
            if(phase==='수식 계산 확인' && done===total)h.occupied.set('1,2',cell);
        }),/셀 값이 바뀌/);
        assert.equal(h.valueCopies.length,0);assert.deepEqual(h.occupied.get('1,2'),cell);
    }
});
test('failed value paste reports saved count and does not return successful completion',async()=>{
    const h=createHost({rows:3092});h.load('formula/formula_sheet.js');h.failValueCopy=2;
    await assert.rejects(()=>h.window.formulaSheet.applyFormulaPreview(plan(3092),h.selection),/값 저장 완료 1000셀.*C1002:C2001.*value paste failed/);
    assert.equal(h.formulaAt(1,2),'');assert.notEqual(h.formulaAt(1001,2),'');
});
test('formula chat explains planned calculation before approval and revokes the applied offer',async()=>{
 const {createDOM}=require('../helpers/taskpane_dom.cjs'),h=createDOM();h.load('formula/formula_ui.js');
 const ui=h.window.createFormulaUI(h.messages);let applied=0;ui.bind({apply:()=>{applied++;}});
 ui.showPreview('계산',{workspace_id:'work',address:'A2:A4'}, {plan:{actions:[{output_label:'값',target_range:'B2:B4',formula:'=A2'}]}},{address:'B2:B4',row_count:3});
 assert.match(h.chatText(),/아직 셀은 변경하지/);assert.match(h.chatText(),/계산한 뒤 결과값으로 저장/);
 assert.match(h.chatText(),/제외되거나 숨겨진 행/);assert.match(h.chatText(),/기존 필터 조건은 유지/);
 assert.equal(applied,0);await h.messages.command('적용');assert.equal(applied,1);
 ui.setApplied();assert.equal(h.action('적용'),undefined);
});

test('frozen Y/N results can be passed to existing-column conditional edits',async()=>{
    const {createInvestigationHost}=require('../helpers/investigation_host.cjs');
    const h=createHost({rows:3,calculateValue:r=>r===1?'Y':'N'});h.load('formula/formula_sheet.js');
    await h.window.formulaSheet.applyFormulaPreview(plan(3),h.selection);
    const excel=createInvestigationHost(),f=excel.workspace(['id','회사','분석대상여부'],
        ['JIANGSU SHAGANG INTL','OTHER','JIANGSU SHAGANG CO'].map((name,i)=>[i+1,name,h.valueAt(i+1,2)]));
    assert([1,2,3].every(r=>h.formulaAt(r,2)===''));
    f.work.row_filter={column_id:f.work.columns[0].column_id,operator:'contains',value:'JIANGSU SHAGANG'};
    const destination=f.work.columns[1].column_id;
    const snapshot=await excel.window.operationsSheet.read(f.work,f.target,[f.work.columns[0].column_id],()=>{},()=>{},destination);
    await excel.window.operationsSheet.write(snapshot,snapshot.rows.map(()=>['Y']),['분석대상여부'],{mode:'existing',column_id:destination},()=>{});
    assert.deepEqual(f.sheet.cells.slice(1).map(row=>row[2]),['Y','N','Y']);
});

test('formula evidence is recorded before writes and again before values are frozen',async()=>{
 const h=createHost({rows:2});h.load('formula/formula_sheet.js');const phases=[];
 await h.window.formulaSheet.applyFormulaPreview(plan(2),h.selection,()=>{},async(context,sheet,targets,calculated)=>{
  phases.push(calculated);if(calculated){assert(h.writes.length>0);assert.equal(h.valueCopies.length,0);}
  else assert.equal(h.writes.length,0);
 });
 assert.deepEqual(phases,[false,true]);assert(h.valueCopies.length>0);
 const stopped=createHost({rows:2});stopped.load('formula/formula_sheet.js');
 await assert.rejects(stopped.window.formulaSheet.applyFormulaPreview(plan(2),stopped.selection,()=>{},async()=>{throw Error('증거 저장 실패');}),/증거 저장 실패/);
 assert.equal(stopped.writes.length,0);
});

test('chat resolves an existing formula destination by ID without relying on current selection',async()=>{
 const h=createHost({rows:3});h.load('formula/formula_sheet.js');h.selected=h.range(0,0,1,1);
 const destination={worksheet_id:h.selection.worksheet_id,column_index:3};
 const target=await h.window.formulaSheet.readFormulaTarget(plan(3),h.selection,destination);
 assert.equal(target.target_range,'D2:D4');assert.equal(h.writes.length,0);
 h.occupied.set('1,3',{value:'keep',formula:''});
 const occupied=await h.window.formulaSheet.readFormulaTarget(plan(3),h.selection,destination);
 assert.equal(occupied.overwrite,'allow');assert.match(occupied.previous_cells[0],/keep/);assert.equal(h.writes.length,0);
 await assert.rejects(()=>h.window.formulaSheet.readFormulaTarget(plan(3),h.selection,{...destination,column_index:0}),/겹칠 수/);
});

async function overwritePreview(h, rows) {
    h.load('formula/formula_sheet.js');
    const preview=plan(rows), snapshot=await h.window.formulaSheet.readFormulaTarget(preview,h.selection,{worksheet_id:'sheet',column_index:2});
    preview.plan.actions[0].overwrite='allow';
    return {preview,snapshot};
}
test('explicit existing output overwrites constants across all batches and freezes values',async()=>{
    for(const automatic of [false,true]) {
        const h=createHost({rows:3036,tableColumns:['input','other','result'],autoFillTable:automatic,calculateValue:r=>r%2?'N':'Y'});
        h.occupied.set('1,2',{value:'old'});h.occupied.set('1001,2',{value:'old'});h.occupied.set('3036,2',{value:false});
        const {preview,snapshot}=await overwritePreview(h,3036);
        assert.equal(snapshot.has_formulas,false);assert.equal(h.writes.length,0);
        assert.equal(snapshot.previous_cells.length,4);
        const result=await h.window.formulaSheet.applyFormulaPreview(preview,h.selection,null,null,snapshot);
        assert.equal(result.row_count,3036);
        for(const row of [1,1001,3036]){assert.equal(h.valueAt(row,2),row%2?'N':'Y');assert.equal(h.formulaAt(row,2),'');}
        assert(h.loads.filter(x=>x.properties==='formulas').every(x=>x.n<=1000));
    }
});
test('overwrite requires the captured destination and rejects edits since preview without any writes',async()=>{
    for(const cell of [{value:'new'}, {value:0}, {formula:'=""',value:''}]) {
        const h=createHost({rows:3});h.occupied.set('3,2',{value:'old'});
        const {preview,snapshot}=await overwritePreview(h,3);
        await assert.rejects(()=>h.window.formulaSheet.applyFormulaPreview(preview,h.selection),/미리보기를 다시/);
        h.occupied.set('3,2',cell);
        await assert.rejects(()=>h.window.formulaSheet.applyFormulaPreview(preview,h.selection,null,null,snapshot),
            cell.formula ? /결과 열에 수식.*값으로 변환/ : /미리보기 이후/);
        assert.equal(h.writes.length,0);assert.deepEqual(h.occupied.get('3,2'),cell);
    }
});
test('overwrite still stops on a user edit in a later batch and does not freeze partial results',async()=>{
    const h=createHost({rows:3036});h.occupied.set('1001,2',{value:'old'});
    const {preview,snapshot}=await overwritePreview(h,3036);
    await assert.rejects(()=>h.window.formulaSheet.applyFormulaPreview(preview,h.selection,(phase,done)=>{
        if(phase==='수식 계산 확인' && done===1000)h.occupied.set('1001,2',{value:'user edit'});
    },null,snapshot),/1000셀.*미리보기 이후/);
    assert.deepEqual(h.occupied.get('1001,2'),{value:'user edit'});assert.equal(h.valueCopies.length,0);
});
test('overwrite preview explains that existing formulas must be converted before applying',()=>{
    const {createDOM}=require('../helpers/taskpane_dom.cjs'),h=createDOM();h.load('formula/formula_ui.js');
    const ui=h.window.createFormulaUI(h.messages);ui.bind({});
    ui.showPreview('갱신',{workspace_id:'work',address:'A2:A4'},plan(3),{address:'C2:C4',row_count:3,overwrite:'allow',has_formulas:false});
    assert.match(h.chatText(),/기존 열의 값을 계산 결과값으로 덮어/);assert.match(h.chatText(),/수식이 있으면 적용할 수 없어.*값으로 변환/);
    assert.doesNotMatch(h.chatText(),/기존 수식도 결과값으로 교체/);
});
