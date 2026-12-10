const test=require('node:test');
const assert=require('node:assert/strict');
const vm=require('node:vm');
const fs=require('node:fs');
const path=require('node:path');
async function run(failedReport) {
    let handlers, currentValue='직접 수정한 X'; const events=[];
    const operation={kind:'replace',column_ids:['old-grouped'],find:'X',replacement:'Y'};
    const workspace={columns:[{column_id:'old-grouped',header:'예전 통일 결과',description:''}]};
    const ui=new Proxy({bind:x=>{handlers=x;},targets:()=>['old-grouped'],operation:()=>operation,
        output:()=>({name:'다시 치환',anchor:'old-grouped',side:'after'})},{get:(o,k)=>o[k]||(()=>{})});
    const window={createOperationsUI:()=>ui,operationsSheet:{
        read:async(w,t,ids)=>{assert.equal(ids[0],'old-grouped');events.push('read');return {workspace,
            columns:workspace.columns,rows:[{excel_row:2,values:[currentValue]}]};},
        write:async(snapshot,values)=>{events.push('write');assert.equal(values[0][0],'직접 수정한 Y');
            return {row_count:1,columns:[{column_id:'new-result'}]};}
    }};
    vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../../src/static/excel/operations/operations.js'),'utf8'),{window,console,AbortController});
    const controller=window.createOperations({api:{},isBusy:()=>false,setBusy(){},refresh:async()=>false,
        status(){},complete(){},changed(){},result:async()=>events.push('register'),
        jobs:{create:async()=>({source:{operation_job_id:"job"}}),preview:async(job,rows)=>({headers:['결과'],changed_count:1,
            rows:rows.map(row=>({...row,values:[row.values[0].replace('X','Y')]}))}),
            beginApply:async()=>events.push('APPLYING'),status:async(job,status)=>{
                events.push(status);if(status==='APPLIED'&&failedReport)throw new Error('lost report');
            }}});
    controller.show(workspace,{row_start:1,row_count:1},['old-grouped'],true);
    controller.configure(operation);
    await handlers.preview();await handlers.apply();
    return events;
}
test('editing an earlier result reads current values and registers only after completion',async()=>{
    const events=await run(false);
    assert(events.indexOf('read')<events.indexOf('write'));
    assert(events.indexOf('write')<events.indexOf('APPLIED'));
    assert(events.indexOf('APPLIED')<events.indexOf('register'));
});
test('unconfirmed regular operation does not replace last successful result',async()=>{
    const events=await run(true);
    assert(events.includes('UNKNOWN'));assert(!events.includes('register'));
});

test('conditional no-change completes once without an approval or cell write', async t => {
    const empty = {rows: [], message: /행이 없어/, events: ['create', 'NO_CHANGE']};
    const unchanged = {rows: [{excel_row: 2, values: ['AA'], destination: 'Y'}],
        message: /적용 조건에 따른 변경이 없어/, events: ['create', 'calculate', 'NO_CHANGE']};
    for (const [name, scenario] of Object.entries({empty, unchanged})) {
        await t.test(name, async () => {
            const events = [], completions = [];
            let handlers;
            const operation = {kind: 'set', column_ids: ['name'], destination_column_id: 'flag', assigned_value: 'Y',
                condition: {column_id: 'name', operator: 'equals', value: 'AA'}, condition_scope: 'current'};
            const ui = new Proxy({bind: value => { handlers = value; }, operation: () => operation,
                destination: () => 'flag', preview: () => events.push('show approval')},
                {get: (object, key) => object[key] || (() => {})});
            const window = {createOperationsUI: () => ui, operationsSheet: {
                read: async () => ({rows: scenario.rows}), write: async () => events.push('write')
            }};
            vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../../src/static/excel/operations/operations.js'), 'utf8'),
                {window, console, AbortController});
            const controller = window.createOperations({api: {}, isBusy: () => false, setBusy() {}, status() {},
                refresh: async () => false, complete: (message, outcome) => completions.push({message, outcome}),
                jobs: {
                    create: async () => { events.push('create'); return {source: {operation_job_id: 'job'}}; },
                    preview: async () => {
                        events.push('calculate');
                        return {headers: ['지정값'], changed_count: 1, rows: [{excel_row: 2, values: ['Y']}]};
                    },
                    beginApply: async () => events.push('apply'),
                    status: async (job, status) => events.push(status)
                }});
            controller.show({columns: []}, {row_start: 1, row_count: 1}, ['name'], true);
            controller.configure(operation);
            await handlers.preview();
            await handlers.apply();

            assert.deepEqual(events, scenario.events);
            assert.equal(completions.length, 1);
            assert.match(completions[0].message, scenario.message);
            assert.equal(completions[0].outcome.status, 'SUCCEEDED');
            assert.equal(completions[0].outcome.job_id, 'job');
        });
    }
});

test('server settings error is displayed once and prevents Excel reads or writes', async () => {
    const events = []; let handlers;
    const serverMessage = '찾을 문자열을 입력하세요.';
    const ui = new Proxy({bind: value => { handlers = value; },
        operation: () => ({kind: 'replace', column_ids: ['model'], find: '', replacement: 'X'})},
        {get: (object, key) => object[key] || (() => {})});
    const window = {createOperationsUI: () => ui, operationsSheet: {
        read: async () => { events.push('read'); }, write: async () => { events.push('write'); }
    }};
    vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../../src/static/excel/operations/operations.js'), 'utf8'),
        {window, console: {error() {}}, AbortController});
    const controller = window.createOperations({api: {}, isBusy: () => false, setBusy() {},
        refresh: async () => false, status() {}, changed() {}, complete: message => events.push(message),
        jobs: {create: async () => { throw Object.assign(new Error(serverMessage), {status: 422}); },
            status: async () => events.push('status')}});
    controller.show({columns: []}, {row_start: 1, row_count: 90000}, [], true);
    await handlers.preview();
    assert.deepEqual(events, [serverMessage]);
});


test('operation requests retain per-job origins, clear stale origins, and carry write failures',async()=>{
    const bodies=[];let handlers, serial=0;
    const operation={kind:'preprocess',column_ids:['in'],rules:[{operation:'trim'}]};
    const workspace={workspace_id:'work',worksheet_id:'sheet',table_id:'table',task_type:'investigation',columns:[{column_id:'in'}]};
    const ui=new Proxy({bind:x=>{handlers=x;},operation:()=>operation,output:()=>({mode:'new',anchor:'in',name:'out'})},
        {get:(o,k)=>o[k]||(()=>{})});
    const window={createOperationsUI:()=>ui,operationsSheet:{
        read:async()=>({workspace,columns:workspace.columns,rows:[{excel_row:2,values:[' A ']}]}),
        write:async()=>{throw new Error('Excel write disconnected');}
    }};
    const sandbox={window,console,AbortController};
    for (const file of ['operation_jobs.js','operations.js']) vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../../src/static/excel/operations',file),'utf8'),sandbox);
    const api={newRequestId:()=> 'job-'+ ++serial,requestJson:async(url,options)=>{
        const body=JSON.parse(options.body);bodies.push({url,body});
        if(url==='/operation-jobs')return {source:body};
        if(url.includes('/preview'))return {headers:['결과'],changed_count:1,rows:body.rows.map(r=>({...r,values:['A']}))};
        return {};
    }};
    const controller=window.createOperations({api,isBusy:()=>false,setBusy(){},refresh:async()=>false,status(){},complete(){},changed(){},
        jobs:window.createOperationJobs(api,()=> 'conversation')});
    controller.show(workspace,{row_start:1,row_count:1},['in'],true);
    controller.configure(operation,'first-chat');await handlers.preview();await handlers.apply();
    controller.reset();controller.show(workspace,{row_start:1,row_count:1},['in'],true);
    controller.configure(operation);await handlers.preview();
    const creations=bodies.filter(x=>x.url==='/operation-jobs');
    assert.deepEqual(creations.map(x=>x.body.origin_request_id),['first-chat',null]);
    const unknown=bodies.find(x=>x.body.status==='UNKNOWN');
    assert(unknown.url.includes('/job-1/'));
    assert.equal(unknown.body.error_message,'Excel write disconnected');
    assert(!bodies.some(x=>x.body.status==='APPLIED'));
});

test('failure before approval discards the preview on both sides and a new request uses user edits',async()=>{
    let handlers, busy=false, fail=true, value='사용자 X', writes=0;
    const events=[], messages=[];
    const operation={kind:'replace',column_ids:['input'],find:'X',replacement:'Y'};
    const workspace={columns:[{column_id:'input',header:'원본'}]};
    const ui=new Proxy({bind:x=>{handlers=x;},operation:()=>operation,output:()=>({mode:'new',name:'결과'})},
        {get:(o,k)=>o[k]||(()=>{})});
    const window={createOperationsUI:()=>ui,operationsSheet:{
        read:async()=>({workspace,columns:workspace.columns,rows:[{excel_row:2,values:[value]}]}),
        write:async(snapshot,values)=>{writes++;assert.equal(values[0][0],'새 편집 Y');return {row_count:1,columns:[{column_id:'result'}]};}
    }};
    vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../../src/static/excel/operations/operations.js'),'utf8'),{window,console,AbortController});
    const controller=window.createOperations({api:{},isBusy:()=>busy,setBusy:x=>{busy=x;},refresh:async()=>false,
        status(){},complete:x=>messages.push(x),changed(){},result:async()=>{},
        prepareResult:async()=>{if(fail)throw Error('검증 실패');},jobs:{
            create:async()=>({source:{operation_job_id:'job'}}),
            preview:async(job,rows)=>({headers:['결과'],changed_count:1,rows:rows.map(row=>({...row,values:[row.values[0].replace('X','Y')]}))}),
            beginApply:async()=>events.push('APPLYING'),status:async(job,status)=>events.push(status)
        }});
    controller.show(workspace,{row_start:1,row_count:1},['input'],true);controller.configure(operation);
    await handlers.preview();await handlers.apply();await handlers.apply();
    assert.deepEqual(events,['PREVIEW_READY','FAILED']);assert.equal(writes,0);assert.equal(busy,false);
    assert.equal(value,'사용자 X');assert.match(messages.at(-1),/셀을 변경하지 않았어/);
    fail=false;value='새 편집 X';controller.configure(operation);await handlers.preview();await handlers.apply();
    assert.equal(writes,1);assert.equal(busy,false);assert(events.includes('APPLIED'));
});

function setupRecoveryTransition() {
    const {createDOM} = require('../helpers/taskpane_dom.cjs');
    const h = createDOM();
    h.load('common/write_recovery.js');
    h.load('operations/operations.js');
    const jobs = new Map(), refreshes = [];
    const operation = {kind:'replace',column_ids:['input'],find:'X',replacement:'Y'};
    const workspace = {columns:[{column_id:'input',header:'원본'}]};
    let handlers, busy = false, serial = 0, writes = 0, saved = 0, value = '', finishing;
    const recovery = h.window.createWriteRecovery({
        messages:h.messages, getConversationId:()=> 'conversation', getWorkspace:()=>null,
        isBusy:()=>busy, setBusy:value=>{busy=value;},
        api:{requestJson:async(url, options)=>{
            if (options) {
                const job = jobs.get('job-' + serial);
                assert.match(url, /\/check\?/);
                return {...job, checks:[{result:'completed'}]};
            }
            const ids = new URL(url, 'https://example.test').searchParams.getAll('job_id');
            refreshes.push(ids.map(id=>jobs.get(id).status));
            return [...jobs.values()].filter(job=>['APPLYING','UNKNOWN'].includes(job.status) || ids.includes(job.job_id));
        }}
    });
    const ui = new Proxy({bind:value=>{handlers=value;}, operation:()=>operation,
        output:()=>({mode:'new',name:'결과'})}, {get:(object,key)=>object[key] || (()=>{})});
    h.window.createOperationsUI = ()=>ui;
    h.window.operationsSheet = {
        read:async()=>({workspace,columns:workspace.columns,rows:[{excel_row:2,values:['X']}]}),
        write:async(snapshot,values)=>{
            writes++;
            value = values[0][0];
            return {row_count:1,columns:[{column_id:'result',header:'결과'}]};
        }
    };
    const controller = h.window.createOperations({
        api:{}, recovery, isBusy:()=>busy, setBusy:value=>{busy=value;},
        refresh:async()=>false, status(){}, changed(){},
        complete(message) { h.messages.say(message); finishing = recovery.refresh(); },
        async result() {
            await recovery.refresh();
            if (h.failResult) throw new Error('작업표 저장 실패');
            saved++;
        },
        jobs:{
            async create() {
                const id = 'job-' + ++serial;
                jobs.set(id, {kind:'operation',job_id:id,conversation_id:'conversation'});
                return {source:{operation_job_id:id}};
            },
            preview:async(job,rows)=>({headers:['결과'],changed_count:1,rows:rows.map(row=>({...row,values:['Y']}))}),
            beginApply:async job=>{jobs.get(job.source.operation_job_id).status='APPLYING';},
            status:async(job,status)=>{jobs.get(job.source.operation_job_id).status=status;}
        }
    });
    controller.show(workspace, {row_start:1,row_count:1}, ['input'], true);
    return {
        h, jobs, refreshes, recovery,
        get value() { return value; },
        get writes() { return writes; },
        get saved() { return saved; },
        async apply() {
            controller.configure(operation);
            await handlers.preview();
            await handlers.apply();
            await finishing;
        }
    };
}

const recoveryNotice = /완료 여부를 확인할 쓰기가 있어/g;

test('successful operations clear the recovery bubble after a refresh during workspace save', async()=>{
    const scenario = setupRecoveryTransition();
    const {h, refreshes, recovery, apply} = scenario;
    for (let count = 1; count <= 2; count++) {
        await apply();
        assert.deepEqual(refreshes.slice(-2), [['APPLIED'], []]);
        await recovery.refresh();
        assert.equal(scenario.value, 'Y');
        assert.equal(scenario.writes, count);
        assert.equal(scenario.saved, count);
        assert.equal(h.chatText().match(recoveryNotice), null);
        const messages = h.document.getElementById('conversation').querySelectorAll('.message-body');
        assert.equal(messages.length, count);
        for (const message of messages) assert.match(message.textContent, /^완료했어\./);
        assert.equal(h.action('현재 값 대조'), undefined);
    }
});

test('successful operation drops only its own recovery card while other writes remain unresolved', async()=>{
    const {h, jobs, recovery, apply} = setupRecoveryTransition();
    for (const status of ['APPLYING','UNKNOWN']) {
        jobs.set(status, {kind:'operation',job_id:status,status,conversation_id:'conversation'});
    }
    await recovery.refresh();
    await apply();
    await recovery.refresh();
    assert.equal(h.chatText().match(recoveryNotice).length, 1);
    assert.match(h.chatText(), /쓰기 결과 확인 · 정제 · APPLYING/);
    assert.match(h.chatText(), /쓰기 결과 확인 · 정제 · UNKNOWN/);
    assert.doesNotMatch(h.chatText(), /쓰기 결과 확인 · 정제 · job-1/);
    assert.equal(h.document.getElementById('conversation').querySelectorAll('button')
        .filter(button=>button.textContent === '현재 값 대조' && !button.disabled).length, 2);
});

test('APPLIED operation keeps its recovery callback when workspace save fails', async()=>{
    const scenario = setupRecoveryTransition();
    const {h, jobs, refreshes, recovery, apply} = scenario;
    h.failResult = true;
    await apply();
    assert.equal(scenario.value, 'Y');
    assert.equal(jobs.get('job-1').status, 'APPLIED');
    assert.deepEqual(refreshes.slice(-2), [['APPLIED'], ['APPLIED']]);
    assert.match(h.chatText(), /작업표 저장 실패/);
    assert.equal(scenario.saved, 0);
    h.failResult = false;
    await h.action('현재 값 대조').emit('click');
    await recovery.refresh();
    assert.equal(scenario.writes, 1);
    assert.equal(scenario.saved, 1);
    assert.deepEqual(refreshes.at(-1), []);
    assert.equal(h.chatText().match(recoveryNotice), null);
});
