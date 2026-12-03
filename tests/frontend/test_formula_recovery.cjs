const test=require('node:test'),assert=require('node:assert/strict');
const {createHost}=require('../helpers/excel_mock.cjs');
const {createDOM}=require('../helpers/taskpane_dom.cjs');

function setup(existing=true) {
    const host=createHost({rows:1001,calculateValue:()=>42}),dom=createDOM();
    host.load('formula/formula_sheet.js');
    dom.load('operations/write_recovery.js');dom.load('formula/formula.js');
    let timer,handlers,preview,shown=0;
    const requests=[],messages=[],states=[];
    dom.window.setTimeout=fn=>{timer=fn;};
    const api={newRequestId:()=> 'job',requestJson:async(url,options)=>{
        requests.push({url,body:options.body && JSON.parse(options.body)});
        if(url.endsWith('/approve')){states.push('APPLYING');return preview;}
        if(url.endsWith('/unknown'))states.push('UNKNOWN');
        if(url.endsWith('/failed'))states.push('FAILED');
        if(url.endsWith('/complete'))states.push('SUCCEEDED');
        return {formula_job_id:'job',status:'PREVIEW_READY',preview:{preview_id:'preview',plan:{actions:[{
            target_range:'C2:C1002',anchor_cell:'C2',formula:'=A2+1',mode:'fill_down',overwrite:'reject_nonblank'
        }]}}};
    }};
    const recovery=dom.window.createWriteRecovery({api,getConversationId:()=> 'conversation'});
    const controller=dom.window.createFormulaController({
        api,excel:host.window.formulaSheet,recovery,
        ui:{bind:value=>{handlers=value;},open(){},reset(){},setStatus(){},setApplied(){},
            showPreview:(instruction,selection,value)=>{preview=value;shown++;}},
        resolveOutput:async()=>existing?{worksheet_id:'sheet',column_index:2}:null,
        isBusy:()=>false,isReady:()=>true,getConversationId:()=> 'conversation',
        beginRequest:()=>({controller:new AbortController()}),checkRequest(){},endRequest(){},setBusy(){},
        complete:message=>messages.push(message)
    });
    return {host,requests,messages,states,get shown(){return shown;},
        start:async()=>{controller.openAndSelect('계산',{output:{mode:existing?'existing':'new'}});await timer();},
        apply:()=>handlers.apply()};
}

test('existing formulas, including blank results, stop before approval with recovery connected',async()=>{
    for(const cell of [{formula:'=1+1',value:2},{formula:'=""',value:''}]) {
        const h=setup();h.host.occupied.set('1001,2',cell);
        await h.start();await h.apply();
        assert.equal(h.shown,0);
        assert.match(h.messages.at(-1),/결과 열에 수식.*값으로 변환/);
        assert.deepEqual(h.states,['FAILED']);
        assert(!h.requests.some(r=>/\/approve$|\/unknown$|\/evidence\?/.test(r.url)));
        assert.equal(h.host.writes.length,0);assert.equal(h.host.valueCopies.length,0);
        assert.deepEqual(h.host.occupied.get('1001,2'),cell);
    }
});

test('a formula added after preview blocks approval and a later valid request succeeds',async()=>{
    const h=setup();h.host.occupied.set('1001,2',{value:'old'});
    await h.start();assert.equal(h.shown,1);
    const cell={formula:'=""',value:''};h.host.occupied.set('1001,2',cell);
    await h.apply();await h.apply();
    assert.match(h.messages.at(-1),/결과 열에 수식.*값으로 변환/);
    assert.deepEqual(h.states,['FAILED']);assert.equal(h.host.writes.length,0);
    assert.equal(h.host.valueCopies.length,0);assert.deepEqual(h.host.occupied.get('1001,2'),cell);
    assert(!h.requests.some(r=>/\/approve$|\/unknown$|\/evidence\?/.test(r.url)));
    h.host.occupied.set('1001,2',{value:'converted by user'});
    await h.start();await h.apply();
    assert.deepEqual(h.states,['FAILED','APPLYING','SUCCEEDED']);
    assert.equal(h.requests.filter(r=>r.url.includes('/evidence?')).length,2);
    assert.equal(h.host.valueAt(1001,2),42);assert.equal(h.host.formulaAt(1001,2),'');
});

test('new and existing constant destinations retain recovery evidence and freeze calculated values',async()=>{
    for(const existing of [false,true]) {
        const h=setup(existing);if(existing)h.host.occupied.set('1001,2',{value:false});
        await h.start();await h.apply();
        assert.deepEqual(h.states,['APPLYING','SUCCEEDED']);
        const evidence=h.requests.filter(r=>r.url.includes('/evidence?'));
        assert.equal(evidence.length,2);assert.equal(evidence[0].body.blocks.length,2);
        assert(evidence[1].body.blocks.every(block=>block.expected));
        for(const row of [1,1001]){assert.equal(h.host.valueAt(row,2),42);assert.equal(h.host.formulaAt(row,2),'');}
    }
});

test('a real value-write failure still records uncertainty and prevents retry with recovery connected',async()=>{
    const h=setup();h.host.failValueCopy=2;
    await h.start();await h.apply();const writes=h.host.writes.length;await h.apply();
    assert.deepEqual(h.states,['APPLYING','UNKNOWN']);
    assert.equal(h.requests.filter(r=>r.url.includes('/evidence?')).length,2);
    assert.equal(h.host.valueCopies.length,1);assert.equal(h.host.writes.length,writes);
    assert.match(h.messages.at(-1),/value paste failed/);
});
