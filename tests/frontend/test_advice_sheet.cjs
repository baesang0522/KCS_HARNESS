const test=require('node:test');
const assert=require('node:assert/strict');
const {createHost}=require('../helpers/excel_mock.cjs');
const columns=[{column_id:'1',role:'declared_name'},{column_id:'2',role:'trade_name'},
    {column_id:'3',role:'model_spec'},{column_id:'4',role:'reference'},{column_id:'5',role:'reference'}];
const ids=['3','2','1'];
function setup(rows=400000) {
    const h=createHost({rows,tableColumns:['identity','신고품명','거래품명','모델규격명','설명','수량'],
        data:(r,c)=> {
            const key=r>rows-1000?501:(r-1)%502;
            return [r,r%2?'paint':'PAINT',r%2?'enamel':'ENAMEL',`ab${key}`,`note${r}`,String(r)][c];
        }});
    h.load('workspace/table_reader.js');h.load('operations/operations_sheet.js');h.load('recommendation/recommendation_sheet.js');
    const workspace={worksheet_id:'sheet',table_id:'table',source_row_column_id:'0',columns};
    h.workspace=workspace;
    h.target=async()=>{
        // layout is also used by the real workspace controller before reading.
        let info;
        const fakeContext={workbook:{worksheets:{getItem:()=>h.range(1,0,1,1).worksheet}},sync:async()=>{}};
        info=await h.window.workspaceTable.layout(fakeContext,workspace);
        return {row_start:1,row_count:rows,stamp:info.stamp};
    };
    return h;
}
test('400k rows aggregate across the whole table, sending only top100 selected combinations',async()=>{
    const h=setup(); const progress=[];
    const result=await h.window.recommendationSheet.readAdvice(h.workspace,await h.target(),ids,
        (label,done,total)=>progress.push({label,done,total}),()=>{});
    assert.equal(result.rows.length,100);
    assert.equal(result.selection.total_rows,400000);
    assert.equal(result.selection.total_combinations,502);
    const counts=new Map();
    for(let r=1;r<=400000;r++) {
        const key=r>399000?501:(r-1)%502;
        if(!counts.has(key))counts.set(key,{count:0,first:r});
        counts.get(key).count++;
    }
    const expected=[...counts].sort((a,b)=>b[1].count-a[1].count||a[1].first-b[1].first).slice(0,100);
    expected.forEach(([key,item],i)=>{
        assert.equal(result.rows[i].values[0],`AB${key}`);
        assert.equal(result.rows[i].count,item.count);
        assert.equal(result.rows[i].excel_row,item.first+1);
    });
    assert.equal(result.rows[0].values[0],'AB501');
    assert.equal(result.selection.represented_rows,expected.reduce((sum,x)=>sum+x[1].count,0));
    assert(h.loads.filter(x=>x.properties==='text'&&x.n>1).every(x=>[1,2,3].includes(x.c)&&x.n<=1000));
    assert.equal(h.writes.length,0);
    assert(progress.some(x=>x.label==='전체 조합 빈도 집계'&&x.done===400000));
});
test('cancellation stops scanning without producing a partial summary',async()=>{
    const h=setup();let checks=0;
    await assert.rejects(()=>h.window.recommendationSheet.readAdvice(h.workspace,{row_start:1,row_count:400000,
        stamp:JSON.stringify([1,0,400000,['identity','신고품명','거래품명','모델규격명','설명','수량'].map((header,i)=>({column_id:String(i),header,column_index:i}))])},ids,
        ()=>{},()=>{if(++checks===3)throw new Error('stopped');}),/stopped/);
    assert(h.loads.filter(x=>x.properties==='text').every(x=>x.r<3000));
});
test('missing requested column fails before scanning',async()=>{
    const h=setup(10);h.workspace.columns=columns.filter(c=>c.role!=='trade_name');
    await assert.rejects(async()=>h.window.recommendationSheet.readAdvice(h.workspace,await h.target(),ids,()=>{},()=>{}),/분석 대상 열/);
});

const {createInvestigationHost}=require('../helpers/investigation_host.cjs');
function small(rows, headers=['id','품명','원산지','비고']) {
    const h=createInvestigationHost();
    h.load('recommendation/recommendation_sheet.js');h.load('recommendation/recommendation.js');
    const f=h.workspace(headers,rows);
    return {h,f,ids:f.work.columns.map(c=>c.column_id),read:ids=>h.window.readRecommendation(f.work,ids,{...f.work,...f.target},()=>{},()=>{})};
}
test('one column and pairs ignore unselected values and work without business roles in all tasks',async()=>{
    for(const task of ['investigation','model_normalization','counterparty_cleanup']) {
        const {h,f,ids,read}=small([[1,'paint','kr','one'],[2,'PAINT','KR','two'],[3,'paint','us','three']]);
        f.work.task_type=task;
        const original=structuredClone(f.sheet.cells);
        let result=await read([ids[0]]);
        assert.deepEqual(Array.from(result.rows,r=>[Array.from(r.values),r.count]),[[['PAINT'],3]]);
        result=await read(ids.slice(0,2));
        assert.deepEqual(Array.from(result.rows,r=>[Array.from(r.values),r.count]),[[['PAINT','KR'],2],[['PAINT','US'],1]]);
        assert.equal(result.selection.total_combinations,2);
        result=await read(ids);
        assert.equal(result.selection.total_combinations,3);
        assert.deepEqual(f.sheet.cells,original);assert.equal(h.writes.length,0);
    }
});
test('99/100/101 unique pairs sort frequency then earliest physical row, including late mode',async()=>{
    for(const count of [99,100,101]) {
        const rows=Array.from({length:count},(_,i)=>[i+1,`item${i}`,'kr',`note${i}`]);
        rows.push([count+1,`ITEM${count-1}`,'KR','different'],[count+2,`item${count-1}`,'kr','different again']);
        const {ids,read}=small(rows);
        const result=await read(ids.slice(0,2));
        assert.equal(result.rows.length,Math.min(count,100));
        assert.equal(result.selection.total_combinations,count);
        assert.equal(result.rows[0].excel_row,count+1);
        assert.equal(result.rows[0].count,3);
        assert.deepEqual(Array.from(result.rows.slice(1),r=>r.excel_row),Array.from({length:Math.min(count,100)-1},(_,i)=>i+2));
    }
});
test('current row range and condition-only column are respected without sending that column',async()=>{
    const {f,ids,read}=small([[1,'outside','kr','Y'],[2,'p','kr','Y'],[3,'P','KR','Y'],[4,'outside','us','N'],[5,'outside','kr','Y']]);
    f.target={row_start:2,row_count:3};
    f.work.row_filter={column_id:ids[2],operator:'equals',value:'Y'};
    const result=await read(ids.slice(0,2));
    assert.equal(result.row_start,2);assert.equal(result.row_count,2);assert.equal(result.range_row_count,3);
    assert.deepEqual(Array.from(result.rows,r=>[r.excel_row,Array.from(r.values),r.count]),[[3,['P','KR'],2]]);
    assert.deepEqual(Array.from(result.selection.group_column_ids),ids.slice(0,2));
});
test('internal identity and unknown columns cannot become grouping keys',async()=>{
    const {f,ids,read}=small([[1,'P','KR','Y']]);
    await assert.rejects(()=>read([ids[0],'missing']),/분석 대상 열/);
    await assert.rejects(()=>read([f.work.source_row_column_id]),/분석 대상 열/);
});
