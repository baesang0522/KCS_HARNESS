const test = require('node:test'), assert = require('node:assert/strict');
const {createDOM} = require('../helpers/taskpane_dom.cjs');
const {createInvestigationHost} = require('../helpers/investigation_host.cjs');
const supplier = {target:{kind:'supplier',group:'1',category:'제조사',company_name:'회사(ACME)'},source_pages:[1]};
const item = {target:{kind:'item',group:'1',hs_codes:['7208511000'],specification:'SA516-70',requirements:'134mm 이상'},source_pages:[1]};
const other = {target:{kind:'other',group:'납품',description:'기존 조건'},source_pages:[1]};
async function setup(useTaskpane = false) {
    const h=createDOM(), excel=createInvestigationHost();h.excel=excel;h.node=id=>h.document.getElementById(id);
    let serial=0;const docs=new Map();
    h.state={revision:0,conditions:[],reviews:{},document_notes:{},workspace:null};
    h.calls=[];
    h.api={newRequestId:()=>String(++serial).padStart(12,'0'),requestJson:async(url,opts={})=>{
        h.calls.push({url,opts});
        if(url==='/conversations')return {conversation_id:'conversation'};
        if(url==='/chat'&&h.chatReply)return h.chatReply;
        if(url.endsWith('/documents'))return {documents:[...docs.values()]};
        if(url.includes('/documents/')&&opts.method==='POST'){
            const did=url.split('/documents/')[1].split('?')[0],doc={document_id:did,filename:opts.body.name,page_count:1,unreadable_pages:[]};
            docs.set(did,doc);return doc;
        }
        if(url.includes('/extractions/')){
            const {document_id:did}=JSON.parse(opts.body), filename=docs.get(did).filename;
            const row=filename.includes('품목')?item:filename.includes('기타')?other:supplier;
            h.state.reviews[did]=[structuredClone(row)];h.state.document_notes[did]=[];
            h.state.conditions.push({source_document_id:did,status:'candidate'});h.state.revision++;
        }
        if(url.includes('/reviews/')){
            const did=url.split('/reviews/')[1],payload=JSON.parse(opts.body);
            assert.deepEqual(payload.expected_rows,h.state.reviews[did]);h.state.reviews[did]=payload.rows;
            h.state.conditions.filter(c=>c.source_document_id===did).forEach(c=>c.status='confirmed');h.state.revision++;
        }
        return structuredClone(h.state);
    }};
    excel.window.apiClient=h.api;excel.load('documents/review_sheet.js');h.window.investigationSheet=excel.window.investigationSheet;
    ['chat/chat.js','documents/documents.js','documents/investigation.js'].forEach(h.load);
    if(useTaskpane){
        // 실제 taskpane의 버튼 → localCommand → previewApply 연결과 busy 처리를 사용한다.
        h.window.apiClient=h.api;
        for(const [factory,key] of [['createTaskMessages','messages'],['createDocumentsController','documents'],['createInvestigationController','investigation']]){
            const create=h.window[factory];h.window[factory]=options=>{h[key]=create(options);return h[key];};
        }
        const createChat=h.window.createChatController;
        h.window.createChatController=options=>{
            h.chat=createChat(options);const initialize=h.chat.initialize;
            h.chat.initialize=()=>{h.initializing=initialize();return h.initializing;};return h.chat;
        };
        h.window.createWriteRecovery=()=>({reset(){},async refresh(){}});
        h.window.createWorkspaceController=()=>({reset(){},dismiss(){},cancelPending(){},setBusy(){},
            referenceTarget:()=>null,isProcessing:()=>false,context:async()=>null});
        h.window.createFormulaUI=()=>({});
        h.window.createFormulaController=()=>({pendingQuestion:()=>null,reset(){},dismiss(){},setBusy(){}});
        h.window.createReviewPreprocess=()=>({reset(){}});
        h.window.createAgentController=()=>({async load(){},flush(){},detach(){}});
        h.load('taskpane.js');await h.initializing;
    }else{
    h.chat=h.window.createChatController({api:h.api,getWorkspace:()=>null,closeTaskCards(){},resetTasks(){},handleUIAction(){},
        onConversationChanged:id=>Promise.all([h.documents.load(id),h.investigation.load(id)]),
        onBusy:()=>h.documents?.updateControls()});
    const shared={api:h.api,isBusy:h.chat.isBusy,setBusy:h.chat.setBusy,beginRequest:h.chat.beginRequest,endRequest:h.chat.endRequest,checkRequest:h.chat.checkRequest,reportStop:h.chat.reportStop};
    h.investigation=h.window.createInvestigationController({messages:h.messages,...shared,getWorkspace:()=>null,getDocuments:()=>h.documents.items(),onChanged:()=>h.documents?.render()});
    h.documents=h.window.createDocumentsController({...shared,beforeUpload:h.investigation.prepare,readConditions:h.investigation.extract,
        reviewInfo:h.investigation.info,applyReview:h.investigation.previewApply,preprocessReview:async()=>{}});
    await h.chat.initialize();
    }
    h.upload=async(...names)=>{h.node('document-file').files=names.map(name=>({name}));await h.node('document-file').emit('change');};
    return h;
}
test('supplier then item from file picker keep distinct editable sheets and per-document confirmation',async()=>{
    const h=await setup();await h.upload('거래처.pdf');
    const supplierSheet=h.excel.sheets[0],did1=Object.keys(h.state.reviews)[0];supplierSheet.cells[4][1]='사용자가 수정한 회사';
    await h.upload('품목.pdf');
    assert.equal(h.excel.sheets.length,2);assert.equal(h.chat.isBusy(),false);assert.equal(h.node('document-add').disabled,false);
    assert.equal(h.node('documents-list').children.length,2);assert.equal(supplierSheet.cells[4][1],'사용자가 수정한 회사');
    assert.deepEqual(h.node('documents-list').querySelectorAll('button').map(b=>b.textContent),[]);
    const did2=Object.keys(h.state.reviews)[1];assert.equal(h.excel.active,h.excel.sheets[1]);
    assert.notEqual(h.excel.sheets[0].id,h.excel.sheets[1].id);
    await h.investigation.previewApply([did1]);assert.equal(h.state.conditions[0].status,'candidate');await h.messages.command('적용');assert.equal(h.state.reviews[did1][0].target.company_name,'사용자가 수정한 회사');
    assert.deepEqual(h.state.reviews[did2],[item]);
    h.excel.sheets[1].cells[4][3]='150mm 이상';await h.investigation.previewApply([did2]);await h.messages.command('적용');
    assert.equal(h.state.reviews[did2][0].target.requirements,'150mm 이상');assert.equal(h.state.reviews[did1][0].target.company_name,'사용자가 수정한 회사');
});
test('one file selection processes both PDFs into separate sheets; reattaching does not overwrite either',async()=>{
    const h=await setup();await h.upload('거래처.pdf','품목.pdf');assert.equal(h.excel.sheets.length,2);
    const before=h.excel.sheets.map(s=>structuredClone(s.cells));await h.upload('거래처.pdf');
    assert.equal(h.excel.sheets.length,3);assert.deepEqual(h.excel.sheets.slice(0,2).map(s=>s.cells),before);
    assert.equal(h.node('document-file').value,'');assert.equal(h.chat.isBusy(),false);
});

test('Excel failure offers only retry until its sheet exists, including after reload',async()=>{
    const h=await setup(),sheet=h.window.investigationSheet,ensure=sheet.ensure;
    sheet.ensure=async()=>{throw Error('Excel 연결 실패');};await h.upload('거래처.pdf');
    const labels=()=>h.node('documents-list').querySelectorAll('button').map(b=>b.textContent);
    assert.deepEqual(labels(),[]);assert.match(h.node('documents-status').textContent,/Excel 연결 실패/);
    await h.investigation.load('conversation');assert.deepEqual(labels(),[]);
    sheet.ensure=ensure;await h.investigation.extract(h.documents.items()[0].document_id,h.documents.items()[0].filename);
    assert.deepEqual(labels(),[]);assert.equal(h.excel.sheets.length,1);
    await h.investigation.load('conversation');assert.deepEqual(labels(),[]);
    assert.equal(h.calls.filter(c=>c.url.includes('/extractions/')).length,1);
});

test('reflection button rechecks an existing edited sheet after a late extraction failure',async()=>{
 const h=await setup(true),sheet=h.window.investigationSheet,ensure=sheet.ensure;
 sheet.ensure=async(...args)=>{await ensure(...args);throw Error('검토 시트 활성화 응답 실패');};
 await h.upload('거래처.pdf');
 const doc=h.documents.items()[0];
 assert.equal(h.investigation.info(doc.document_id).ready,false);
 assert.equal(h.excel.sheets.length,1);
 h.excel.sheets[0].cells[4][1]='실패 후 수정한 회사';
 const button=h.node('documents-apply');
 assert.equal(button.disabled,false,'a stale ready flag must not disable reflection');
 await button.emit('click');
 assert.match(h.chatText(),/실패 후 수정한 회사/);
 assert.equal(h.node('documents-panel').hidden,true);
 await h.messages.command('적용');
 assert.equal(h.state.reviews[doc.document_id][0].target.company_name,'실패 후 수정한 회사');
 assert.equal(h.investigation.info(doc.document_id).ready,true);
 assert.equal(h.calls.filter(c=>c.url.includes('/extractions/')).length,1);
});

test('reflection saves the reuploaded PDF and preserves the unfinished attachment for retry',async()=>{
 const h=await setup(true), button=h.node('documents-apply');
 h.excel.beforeSync=()=>{if(h.excel.sheets[0]?.tables.items.length)throw Error('검토 시트 작성 실패');};
 await h.upload('거래처.pdf');
 h.excel.beforeSync=null;
 const first=h.documents.items()[0], unfinished=h.excel.sheets[0];
 assert.deepEqual(h.state.reviews[first.document_id],[supplier]);
 unfinished.cells[4][1]='이전 첨부의 수정';
 await h.upload('거래처.pdf');
 const second=h.documents.items()[1], ready=h.excel.sheets[1];
 ready.cells[4][1]='새 첨부의 수정';
 await button.emit('click');
 assert.match(h.chatText(),/새 첨부의 수정/);
 assert.match(h.chatText(),/첨부 1 · 거래처\.pdf.*검토 시트.*재시도/s);
 assert.match(h.chatText(),/첨부 2 · 거래처\.pdf/);
 await h.messages.command('취소');
 const saves=()=>h.calls.filter(c=>c.opts.method==='PUT'&&c.url.includes('/reviews/')).map(c=>c.url.split('/').pop());
 assert.deepEqual(saves(),[]);
 assert.equal(h.chat.isBusy(),false);
 await button.emit('click');
 await h.messages.command('적용');
 assert.deepEqual(saves(),[second.document_id]);
 assert.equal(h.state.reviews[second.document_id][0].target.company_name,'새 첨부의 수정');
 assert.deepEqual(h.state.reviews[first.document_id],[supplier]);
 assert.deepEqual(h.state.conditions.map(c=>c.status),['candidate','confirmed']);
 assert.match(h.node('documents-status').textContent,/첨부 2 · 거래처\.pdf/);
 assert.match(h.node('documents-status').textContent,/첨부 1 · 거래처\.pdf.*검토 시트/s);
 await button.emit('click');
 assert.match(h.node('documents-status').textContent,/반영할 수정 내용이 없어요.*첨부 1 · 거래처\.pdf/s);
 assert.equal(h.action('적용'),undefined);
 await assert.rejects(h.investigation.previewApply([first.document_id]),/첨부 1 · 거래처\.pdf.*검토 시트.*재시도/s);
 assert.equal(h.chat.isBusy(),false);
 assert.equal(await h.investigation.extract(first.document_id,first.filename),true);
 assert.equal(h.calls.filter(c=>c.url.includes('/extractions/')).length,2);
 assert.equal(unfinished.cells[4][1],'이전 첨부의 수정');
 assert.equal(ready.cells[4][1],'새 첨부의 수정');
});

test('reflection approval rejects edits after preview and a switch to another investigation',async()=>{
 const h=await setup(true);
 await h.upload('거래처.pdf');
 const sheet=h.excel.sheets[0], button=h.node('documents-apply');
 await button.emit('click');
 sheet.cells[4][1]='확인 후 변경';
 await h.messages.command('적용');
 assert.match(h.node('documents-status').textContent,/확인 이후 검토 시트가 바뀌었어요/);
 await button.emit('click');
 await h.investigation.load('other');
 await h.messages.command('적용');
 assert.match(h.chatText(),/조사가 바뀌었어요/);
 assert.equal(h.calls.filter(c=>c.url.includes('/reviews/')).length,0);
 assert.equal(sheet.cells[4][1],'확인 후 변경');
 assert.equal(h.chat.isBusy(),false);
});

test('reflection click after model extraction failure explains the missing review instead of doing nothing',async()=>{
 const h=await setup(true),original=h.api.requestJson;
 h.api.requestJson=async(url,opts)=>{if(url.includes('/extractions/'))throw Error('모델 추출 실패');return original(url,opts);};
 await h.upload('거래처.pdf');
 assert.equal(h.node('documents-apply').disabled,false);
 await h.node('documents-apply').emit('click');
 assert.equal(h.node('documents-panel').hidden,false);
 assert.match(h.node('documents-status').textContent,/추출.*완료.*재시도/);
 assert.equal(h.calls.filter(c=>c.url.includes('/reviews/')).length,0);
 assert.equal(h.action('적용'),undefined);
 h.api.requestJson=original;
 await h.upload('거래처.pdf');
 const second=h.documents.items()[1];
 h.excel.sheets[0].cells[4][1]='재첨부 후 수정';
 await h.node('documents-apply').emit('click');
 assert.match(h.chatText(),/첨부 1 · 거래처\.pdf.*추출.*재시도/s);
 await h.messages.command('적용');
 assert.equal(h.state.reviews[second.document_id][0].target.company_name,'재첨부 후 수정');
 assert.equal(Object.keys(h.state.reviews).length,1);
});

for(const phase of ['server','excel','metadata']) test(`reflection waiting on ${phase} can be stopped and chat resumes before the late response`,async()=>{
 const h=await setup(true);await h.upload('거래처.pdf');
 const original=h.api.requestJson,read=h.window.investigationSheet.read,isReady=h.window.investigationSheet.isReady;
 let entered,release;
 const waiting=new Promise(resolve=>entered=resolve),held=new Promise(resolve=>release=resolve);
 if(phase==='excel')h.window.investigationSheet.read=async(...args)=>{entered();await held;return read(...args);};
 else if(phase==='metadata')h.window.investigationSheet.isReady=async(...args)=>{entered();await held;return isReady(...args);};
 else h.api.requestJson=async(url,opts)=>{
  if(url.endsWith('/investigation')){entered();await held;return structuredClone(h.state);}
  return original(url,opts);
 };
 assert.equal(h.node('documents-apply').disabled,false);
 const clicking=h.node('documents-apply').emit('click');await waiting;
 const send=h.document.querySelector('.send');
 try{
  assert.equal(send.disabled,false,'reflection must expose the existing stop action while waiting');
  assert.equal(send.getAttribute('aria-label'),'요청 중지');
  await h.node('composer').emit('submit');
  await Promise.race([clicking,new Promise((_,reject)=>{setTimeout(()=>reject(Error('reflection stop did not release chat')),500).unref();})]);
  assert.equal(h.chat.isBusy(),false);
  assert.match(h.chatText(),/수정.*중지/);
  assert.equal(h.action('적용'),undefined);
  assert.equal(h.calls.filter(c=>c.url.includes('/reviews/')).length,0);
  h.window.investigationSheet.read=read;
  h.window.investigationSheet.isReady=isReady;
  h.api.requestJson=async(url,opts)=>url==='/chat'?{answer:'다시 응답합니다.',ui_action:null}:original(url,opts);
  h.node('message').value='현재 상태 알려줘';await h.chat.sendMessage();
  assert.match(h.chatText(),/다시 응답합니다/);
 }finally{release();await clicking;}
 await new Promise(resolve=>setImmediate(resolve));
 assert.equal(h.action('적용'),undefined,'late reads must never resurrect a cancelled approval');
 assert.equal(h.chat.isBusy(),false);
});

test('reflection button previews both PDFs without typing and saves only after chat approval',async()=>{
 const h=await setup();await h.upload('거래처.pdf','품목.pdf');const ids=Object.keys(h.state.reviews);
 h.excel.sheets[0].cells[4][1]='수정된 회사';h.excel.sheets[1].cells[4][3]='150mm 이상';
 h.node('message').value='아직 보내지 않은 질문';assert.equal(h.node('documents-apply').disabled,false);
 await h.node('documents-apply').emit('click');assert.equal(h.node('documents-panel').hidden,true);
 assert.equal(h.calls.filter(c=>c.url.includes('/reviews/')).length,0);assert.match(h.chatText(),/PDF 2개/);
 assert.equal(h.node('message').value,'아직 보내지 않은 질문');assert.equal(h.calls.some(c=>c.url==='/chat'),false);
 await h.messages.command('적용');assert.equal(h.state.reviews[ids[0]][0].target.company_name,'수정된 회사');
 assert.equal(h.state.reviews[ids[1]][0].target.requirements,'150mm 이상');assert(h.state.conditions.every(c=>c.status==='confirmed'));
 assert.equal(h.node('documents-panel').hidden,true);
});
test('normal reading and sheet creation never show retry guidance; actual failure does',async()=>{
 const h=await setup(),original=h.api.requestJson;let release,entered;
 const started=new Promise(resolve=>entered=resolve);
 h.api.requestJson=async(url,opts)=>{if(url.includes('/extractions/')){entered();await new Promise(resolve=>release=resolve);}return original(url,opts);};
 const uploading=h.upload('거래처.pdf');await started;
 assert.match(h.node('documents-list').textContent,/추출 중/);assert.doesNotMatch(h.node('documents-list').textContent,/재시도/);
 release();await uploading;h.api.requestJson=original;assert.doesNotMatch(h.node('documents-list').textContent,/재시도/);
 const ensure=h.window.investigationSheet.ensure;h.window.investigationSheet.ensure=async()=>{throw Error('시트 작성 실패');};
 await h.upload('품목.pdf');assert.match(h.node('documents-list').textContent,/Excel 작성 실패.*보존.*검토 시트 재시도/s);
 assert.doesNotMatch(h.node('documents-list').textContent,/추출 재시도/);
 h.window.investigationSheet.ensure=ensure;const doc=h.documents.items()[1];await h.investigation.extract(doc.document_id,doc.filename);
 assert.equal(h.calls.filter(c=>c.url.includes('/extractions/')).length,2);
 assert.doesNotMatch(h.node('documents-list').textContent,/재시도/);
});

test('failed PDF model extraction retries the same attachment with a new request and restores editing',async()=>{
 const h=await setup(),original=h.api.requestJson,attempts=[];
 h.api.requestJson=async(url,opts)=>{
  if(url.includes('/extractions/')){
   attempts.push({url,document:JSON.parse(opts.body).document_id});
   if(attempts.length===1)throw Error('모델 응답 실패');
  }
  return original(url,opts);
 };
 await h.upload('거래처.pdf');
 assert.equal(h.documents.items().length,1);assert.equal(h.chat.isBusy(),false);
 assert.match(h.node('documents-list').textContent,/추출 실패/);
 const doc=h.documents.items()[0];
 assert.equal(await h.investigation.extract(doc.document_id,doc.filename),true);
 assert.equal(attempts.length,2);assert.equal(attempts[0].document,attempts[1].document);
 assert.notEqual(attempts[0].url,attempts[1].url);
 assert.equal(h.calls.filter(c=>c.url.includes('/documents/')&&c.opts.method==='POST').length,1);
 h.excel.sheets[0].cells[4][1]='재시도 후 수정';
 await h.investigation.previewApply();await h.messages.command('적용');
 assert.equal(h.state.reviews[doc.document_id][0].target.company_name,'재시도 후 수정');
 assert.equal(h.chat.isBusy(),false);
});
test('one changed review among three only reflects that PDF and emits one completion',async()=>{
 const h=await setup();await h.upload('거래처.pdf','품목.pdf','추가거래처.pdf');const ids=Object.keys(h.state.reviews);
 h.excel.sheets[1].cells[4][3]='150mm 이상';const untouched=structuredClone([h.state.reviews[ids[0]],h.state.reviews[ids[2]]]);
 const messages=[],say=h.messages.say;h.messages.say=(text)=>{messages.push(text);return say(text);};
 await h.node('documents-apply').emit('click');assert.match(h.chatText(),/PDF 1개의 수정 내용/);await h.messages.command('적용');
 assert.deepEqual(h.calls.filter(c=>c.url.includes('/reviews/')).map(c=>c.url.split('/reviews/')[1]),[ids[1]]);
 assert.deepEqual([h.state.reviews[ids[0]],h.state.reviews[ids[2]]],untouched);
 assert.deepEqual(messages,['PDF 1개의 수정 내용을 반영했어요.']);
 assert.deepEqual(h.state.conditions.map(c=>c.status),['candidate','confirmed','candidate']);
});
test('multiple changed PDFs emit one completion; confirmed unchanged reviews do not post again',async()=>{
 const h=await setup();await h.upload('거래처.pdf','품목.pdf','추가거래처.pdf');
 h.excel.sheets[0].cells[4][1]='회사 A';h.excel.sheets[1].cells[4][3]='150mm 이상';h.excel.sheets[2].cells[4][1]='회사 B';
 const messages=[],say=h.messages.say;h.messages.say=(text)=>{messages.push(text);return say(text);};
 await h.investigation.previewApply();await h.messages.command('적용');
 assert.deepEqual(messages,['PDF 3개의 수정 내용을 반영했어요.']);assert.equal(h.calls.filter(c=>c.url.includes('/reviews/')).length,3);
 await h.investigation.previewApply();assert.equal(messages.at(-1),'반영할 수정 내용이 없어요.');assert.equal(h.action('적용'),undefined);
 assert.equal(h.calls.filter(c=>c.url.includes('/reviews/')).length,3);
});
test('unchanged initial reviews can be confirmed once and saved-record failure remains retryable',async()=>{
 const h=await setup();await h.upload('거래처.pdf','품목.pdf');
 await h.investigation.previewApply();assert.match(h.chatText(),/PDF 2개의 검토 내용/);await h.messages.command('적용');
 assert(h.state.conditions.every(c=>c.status==='confirmed'));
 h.excel.sheets[0].cells[4][1]='재시도 회사';const mark=h.window.investigationSheet.markSaved;
 h.window.investigationSheet.markSaved=async()=>{throw Error('기록 실패');};
 await h.investigation.previewApply();await h.messages.command('적용');assert.match(h.node('documents-status').textContent,/기록 실패/);
 const count=h.calls.filter(c=>c.url.includes('/reviews/')).length;h.window.investigationSheet.markSaved=mark;
 await h.investigation.previewApply();await h.messages.command('적용');
 assert.equal(h.calls.filter(c=>c.url.includes('/reviews/')).length,count);assert.match(h.node('documents-status').textContent,/PDF 1개의 수정 내용을 반영/);
});
test('a failed batch reports partial completion once and retries only remaining changes',async()=>{
 const h=await setup();await h.upload('거래처.pdf','품목.pdf');const ids=Object.keys(h.state.reviews);
 h.excel.sheets[0].cells[4][1]='반영된 회사';h.excel.sheets[1].cells[4][3]='150mm 이상';
 const original=h.api.requestJson,messages=[],say=h.messages.say;h.messages.say=text=>{messages.push(text);return say(text);};
 h.api.requestJson=async(url,opts)=>{if(url.endsWith('/reviews/'+ids[1]))throw Error('저장 실패');return original(url,opts);};
 await h.investigation.previewApply();await h.messages.command('적용');
 assert.deepEqual(messages,['PDF 1개는 반영했지만 나머지 반영을 중단했어요. 저장 실패']);
 assert.equal(h.state.reviews[ids[0]][0].target.company_name,'반영된 회사');
 assert.equal(h.state.reviews[ids[1]][0].target.requirements,item.target.requirements);
 h.api.requestJson=original;await h.investigation.previewApply();await h.messages.command('적용');
 assert.equal(messages.at(-1),'PDF 1개의 수정 내용을 반영했어요.');
 assert.equal(h.calls.filter(c=>c.url.endsWith('/reviews/'+ids[0])).length,1);
});


test('renaming specification header on an existing item sheet still previews and confirms edited models',async()=>{
 const h=await setup();await h.upload('품목.pdf');const did=Object.keys(h.state.reviews)[0],sheet=h.excel.sheets[0];
 delete h.excel.settings.get('kcs.pdf-review.conversation.'+did).entries[0].column_ids;
 sheet.cells[3][2]='모델명';sheet.cells[4][2]='EDITED-MODEL';
 await h.node('documents-apply').emit('click');assert.equal(h.node('documents-panel').hidden,true);
 assert.match(h.chatText(),/PDF 1개의 수정 내용/);assert.equal(h.calls.filter(c=>c.url.includes('/reviews/')).length,0);
 await h.messages.command('적용');assert.equal(h.state.reviews[did][0].target.specification,'EDITED-MODEL');
 assert.match(h.node('documents-status').textContent,/PDF 1개의 수정 내용을 반영했어요/);
});

test('retry repairs a missing legacy review sheet, keeps the edited model and allows reflection',async()=>{
 const h=await setup(true);await h.upload('품목.pdf');const [doc]=h.documents.items(),did=doc.document_id;
 const rows=[item,supplier],key='kcs.pdf-review.conversation.'+did,review=h.window.investigationSheet;
 h.state.reviews[did]=rows;h.excel.settings.delete(key);h.excel.sheets.length=0;
 await review.ensure('conversation',did,doc.filename,rows);
 const [model,missing]=h.excel.sheets,modelEntry=structuredClone(h.excel.settings.get(key).entries[0]);
 model.cells[4][2]='EDITED-MODEL';missing.cells[4][1]='저장하지 않은 회사';
 delete h.excel.settings.get(key).entries[1].column_ids;
 h.excel.sheets.pop();
 const unrelated=h.excel.addSheet(missing.name,[['별도 자료']]);
 assert.equal(await review.isReady('conversation',did,rows),false);
 h.chatReply={answer:'검토 시트를 확인할게.',ui_action:{type:'document_action',action:'extract',document_id:did}};
 h.node('message').value=doc.filename+' 추출 재시도';
 assert.equal(await h.chat.sendMessage(),true);
 assert.equal(h.investigation.info(did).ready,true);
 assert.match(h.node('documents-status').textContent,/저장된.*복구.*저장하지 않은/);
 assert.deepEqual(JSON.parse(h.calls.find(c=>c.url==='/chat').opts.body).review_sheets,
  [{document_id:did,kind:'item',sheet_name:model.name}]);
 assert.equal(await h.investigation.extract(did,doc.filename),true);
 assert.equal(h.calls.filter(c=>c.url.includes('/extractions/')).length,1);
 assert.equal(h.excel.sheets.length,3);
 assert.deepEqual(h.excel.settings.get(key).entries[0],modelEntry);
 assert.equal(model.cells[4][2],'EDITED-MODEL');assert.deepEqual(unrelated.cells,[['별도 자료']]);
 assert.equal(h.excel.sheets[2].cells[4][1],supplier.target.company_name);
 await h.node('documents-apply').emit('click');assert.match(h.chatText(),/EDITED-MODEL/);
 assert.equal(h.calls.filter(c=>c.url.includes('/reviews/')).length,0);
 await h.messages.command('적용');
 assert.deepEqual(h.state.reviews[did],[{...item,target:{...item.target,specification:'EDITED-MODEL'}},supplier]);
 await h.investigation.ensureSynced();assert.equal(h.chat.isBusy(),false);
});

test('retry reports the PDF and preserves a sheet when the linked table is gone',async()=>{
 const h=await setup(true);await h.upload('품목.pdf','거래처.pdf');const [doc,other]=h.documents.items();
 const [sheet]=h.excel.sheets,table=sheet.tables.items.pop();
 sheet.cells[4][2]='아직 저장하지 않은 모델';
 const replacement=sheet.tables.add(sheet.getRange('A4:E5'));replacement.name=table.name='동일한 이름';
 const key='kcs.pdf-review.conversation.'+doc.document_id,before=structuredClone(h.excel.settings.get(key)),writes=h.excel.writes.length;
 assert.equal(await h.investigation.extract(doc.document_id,doc.filename),false);
 assert.equal(h.investigation.info(doc.document_id).ready,false);
 assert.equal(h.chat.isBusy(),false);assert.equal(h.node('documents-panel').hidden,false);
 assert.match(h.node('documents-status').textContent,/품목\.pdf.*품목.*표.*되돌/);
 assert.doesNotMatch(h.node('documents-status').textContent,/만들었어요|복구했어요/);
 await h.node('documents-apply').emit('click');
 assert.match(h.node('documents-list').children[0].textContent,/품목\.pdf.*미완료.*되돌/);
 await h.messages.command('적용');
 assert.deepEqual(h.calls.filter(c=>c.url.includes('/reviews/')).map(c=>c.url.split('/reviews/')[1]),[other.document_id]);
 assert.deepEqual(h.excel.settings.get(key),before);assert.equal(h.excel.writes.length,writes);
 assert.equal(sheet.cells[4][2],'아직 저장하지 않은 모델');
});

test('deleted specification column stays incomplete after retry and reload while another PDF can be approved',async()=>{
 const h=await setup(true);await h.upload('품목.pdf','거래처.pdf');
 const [itemDoc,supplierDoc]=h.documents.items(),[itemSheet,supplierSheet]=h.excel.sheets;
 itemSheet.tables.items[0].columns.items.splice(2,1);
 itemSheet.cells.slice(3).forEach(row=>row.splice(2,1));
 supplierSheet.cells[4][1]='수정한 거래처';
 assert.equal(await h.investigation.extract(itemDoc.document_id,itemDoc.filename),false);
 assert.match(h.node('documents-status').textContent,/품목\.pdf.*연결된 열이 삭제.*되돌/);
 await h.investigation.load('conversation');
 assert.equal(h.investigation.info(itemDoc.document_id).ready,false);
 assert.equal(h.investigation.info(supplierDoc.document_id).ready,true);
 assert.match(h.node('documents-list').children[0].textContent,/품목\.pdf.*미완료.*열 삭제를 되돌/s);
 const saves=()=>h.calls.filter(c=>c.opts.method==='PUT'&&c.url.includes('/reviews/'));
 await h.node('documents-apply').emit('click');
 assert.match(h.chatText(),/수정한 거래처/);
 assert.match(h.chatText(),/품목\.pdf.*미완료.*열 삭제를 되돌/s);
 assert.equal(saves().length,0);
 await h.messages.command('적용');
 assert.deepEqual(saves().map(c=>c.url.split('/reviews/')[1]),[supplierDoc.document_id]);
 assert.equal(h.state.reviews[supplierDoc.document_id][0].target.company_name,'수정한 거래처');
 assert.deepEqual(h.state.reviews[itemDoc.document_id],[item]);
});

test('loading a legacy other review binds its roles before headers are renamed and moved',async()=>{
 const h=await setup(true);await h.upload('기타 조건.pdf');
 const [doc]=h.documents.items(),[sheet]=h.excel.sheets,key='kcs.pdf-review.conversation.'+doc.document_id;
 const entry=h.excel.settings.get(key).entries[0],ids=entry.column_ids.slice();
 delete entry.column_ids;delete entry.legacy;
 await h.investigation.load('conversation');
 assert.equal(h.investigation.info(doc.document_id).ready,true);
 assert.deepEqual(h.excel.settings.get(key).entries[0].column_ids,ids);
 sheet.cells[3]=['구분 이름','조건 이름','근거 페이지'];
 sheet.cells[4][1]='편집한 기타 조건';h.excel.moveColumn(sheet,1,0);
 await h.node('documents-apply').emit('click');
 assert.match(h.chatText(),/편집한 기타 조건/);
 assert.equal(h.calls.filter(c=>c.url.includes('/reviews/')).length,0);
 await h.messages.command('적용');
 assert.deepEqual(h.state.reviews[doc.document_id],[{...other,target:{...other.target,description:'편집한 기타 조건'}}]);
});

test('reloading an incomplete PDF binds surviving legacy columns before retry and approval',async()=>{
 const h=await setup(true);await h.upload('품목.pdf');
 const [doc]=h.documents.items(),did=doc.document_id,key='kcs.pdf-review.conversation.'+did,rows=[item,other];
 h.state.reviews[did]=rows;h.excel.settings.delete(key);h.excel.sheets.length=0;
 await h.window.investigationSheet.ensure('conversation',did,doc.filename,rows);
 const [,sheet]=h.excel.sheets,meta=h.excel.settings.get(key),entry=meta.entries[1],ids=entry.column_ids.slice();
 delete meta.entries[0].column_ids;delete entry.column_ids;delete entry.legacy;
 h.excel.sheets.shift();
 const writes=h.excel.writes.length;
 await h.investigation.load('conversation');
 assert.equal(h.investigation.info(did).ready,false);
 assert.match(h.node('documents-list').children[0].textContent,/미완료/);
 assert.deepEqual(h.excel.settings.get(key).entries[1].column_ids,ids);
 assert.notEqual(h.excel.settings.get(key),meta);
 assert.deepEqual(h.excel.sheets,[sheet]);assert.equal(h.excel.writes.length,writes);
 sheet.cells[3]=['구분 이름','조건 이름','근거 페이지'];
 sheet.cells[4][1]='편집 C';h.excel.moveColumn(sheet,1,0);
 h.chatReply={answer:'검토 시트를 확인할게.',ui_action:{type:'document_action',action:'extract',document_id:did}};
 h.node('message').value=doc.filename+' 추출 재시도';
 assert.equal(await h.chat.sendMessage(),true);
 assert.equal(h.investigation.info(did).ready,true);
 assert.match(h.node('documents-status').textContent,/품목 검토 시트를 복구했어요/);
 assert.equal(h.excel.sheets.length,2);assert.equal(h.excel.sheets[0],sheet);
 assert.deepEqual(h.excel.settings.get(key).entries[1].column_ids,ids);
 assert.equal(h.excel.writes.slice(writes).some(write=>write.sheet===sheet.id),false);
 await h.node('documents-apply').emit('click');assert.match(h.chatText(),/납품.*편집 C/);
 const saves=()=>h.calls.filter(c=>c.opts.method==='PUT'&&c.url.includes('/reviews/'));
 assert.equal(saves().length,0);
 await h.messages.command('적용');
 assert.equal(saves().length,1);
 assert.deepEqual(h.state.reviews[did],[item,{...other,target:{...other.target,description:'편집 C'}}]);
});

test('preview rejects ambiguous legacy roles and still binds the next intact table',async()=>{
 const h=await setup(true);await h.upload('품목.pdf');
 const [doc]=h.documents.items(),did=doc.document_id,key='kcs.pdf-review.conversation.'+did,rows=[item,other];
 h.state.reviews[did]=rows;h.excel.settings.delete(key);h.excel.sheets.length=0;
 await h.window.investigationSheet.ensure('conversation',did,doc.filename,rows);
 const [ambiguous]=h.excel.sheets,meta=h.excel.settings.get(key),ids=meta.entries[1].column_ids.slice();
 for(const entry of meta.entries)delete entry.column_ids;
 ambiguous.cells[3][0]='구분 이름';ambiguous.cells[3][2]='규격 이름';
 const writes=h.excel.writes.length;
 await h.node('documents-apply').emit('click');
 assert.equal(h.investigation.info(did).ready,false);
 assert.match(h.node('documents-status').textContent,/반영할 검토 시트가 없어요.*열 연결을 확인할 수 없어요/s);
 assert.equal(h.excel.settings.get(key).entries[0].column_ids,undefined);
 assert.deepEqual(h.excel.settings.get(key).entries[1].column_ids,ids);
 assert.notEqual(h.excel.settings.get(key),meta);
 assert.equal(await h.investigation.extract(did,doc.filename),false);
 assert.match(h.node('documents-status').textContent,/열 연결을 확인할 수 없어요/);
 assert.equal(h.excel.writes.length,writes);assert.equal(h.excel.sheets.length,2);
 assert.equal(h.calls.filter(c=>c.url.includes('/reviews/')).length,0);
});

test('retry never announces success for a renamed sheet left by an interrupted repair',async()=>{
 const h=await setup(true);await h.upload('품목.pdf');
 const [doc]=h.documents.items();h.excel.sheets.pop();
 h.excel.beforeSync=()=>{if(h.excel.sheets.some(sheet=>sheet.tables.items.length))throw Error('복구 쓰기 확인 실패');};
 assert.equal(await h.investigation.extract(doc.document_id,doc.filename),false);
 h.excel.beforeSync=null;
 const [partial]=h.excel.sheets,writes=h.excel.writes.length;
 partial.name='편집한 검토 시트';partial.cells[4][2]='편집 C';
 assert.equal(await h.investigation.extract(doc.document_id,doc.filename),false);
 assert.match(h.node('documents-status').textContent,/품목\.pdf.*복구 연결이 미완료/);
 assert.doesNotMatch(h.node('documents-status').textContent,/복구했어요|준비됐어요/);
 assert.deepEqual(h.excel.sheets,[partial]);assert.equal(partial.tables.items.length,1);
 assert.equal(partial.cells[4][2],'편집 C');assert.equal(h.excel.writes.length,writes);
 await h.investigation.load('conversation');
 assert.match(h.node('documents-list').children[0].textContent,/미완료.*복구 연결이 미완료/s);
 h.excel.sheets.pop();
 assert.equal(await h.investigation.extract(doc.document_id,doc.filename),true);
 assert.equal(h.excel.sheets.length,1);
 assert.match(h.node('documents-status').textContent,/저장된 조건.*복구했어요/);
});

for(const phase of ['write','link','lost link','activate']) test('initial review retry preserves edits after '+phase,async()=>{
 const h=await setup(true),settings=h.excel.context.workbook.settings,add=settings.add;
 let injected=false;
 settings.add=(key,value)=>{
  if(phase==='link'&&!injected&&value.entries.length){injected=true;throw Error('연결 실패');}
  return add(key,value);
 };
 h.excel.beforeSync=()=>{
  if(injected||!h.excel.sheets[0]?.tables.items.length)return;
  if(phase==='write'||phase==='lost link'&&[...h.excel.settings.values()][0]?.entries.length||phase==='activate'&&h.excel.active){
   injected=true;throw Error('응답 유실');
  }
 };
 await h.upload('거래처.pdf');
 const [doc]=h.documents.items(),[sheet]=h.excel.sheets;
 assert.ok(injected);
 sheet.cells[4][1]='첫 시트 수정';sheet.name='이름 변경';
 const writes=h.excel.writes.length;
 if(phase==='activate'||phase==='lost link'){
  assert.equal(h.investigation.info(doc.document_id).ready,true);
  assert.doesNotMatch(h.node('documents-list').textContent,/재시도/);
  assert.match(h.node('documents-list').textContent,phase==='activate'?/활성화/:/연결/);
 }
 await h.investigation.load('conversation');
 for(let i=0;i<2;i++)assert.equal(await h.investigation.extract(doc.document_id,doc.filename),true);
 assert.equal(h.excel.sheets.length,1);assert.equal(sheet.tables.items.length,1);
 assert.equal(h.excel.writes.length,writes);
 assert.equal(h.calls.filter(c=>c.url.includes('/extractions/')).length,1);
 await h.node('documents-apply').emit('click');assert.match(h.chatText(),/첫 시트 수정/);
 await h.messages.command('적용');assert.equal(h.state.reviews[doc.document_id][0].target.company_name,'첫 시트 수정');
});

test('an untracked new sheet blocks retry even after rename and a same-name replacement',async()=>{
 const h=await setup();
 h.excel.beforeSync=()=>{if(h.excel.sheets.length)throw Error('시트 추가 응답 유실');};
 await h.upload('거래처.pdf');h.excel.beforeSync=null;
 const [doc]=h.documents.items(),[partial]=h.excel.sheets;
 partial.name='이름 변경';partial.cells[0]=['보존'];
 const other=h.excel.addSheet('거래처',[['별도 자료']]);
 await h.investigation.load('conversation');
 for(let i=0;i<2;i++)assert.equal(await h.investigation.extract(doc.document_id,doc.filename),false);
 assert.match(h.node('documents-list').textContent,/거래처.pdf.*원래 표와 열/s);
 assert.deepEqual(h.excel.sheets,[partial,other]);assert.equal(h.excel.writes.length,0);
 assert.deepEqual(partial.cells,[['보존']]);assert.deepEqual(other.cells,[['별도 자료']]);
});

test('mixed review retries only reconnect the interrupted kind, leaving unrelated names alone',async()=>{
 const h=await setup(),original=h.api.requestJson;
 h.api.requestJson=async(url,opts)=>{
  const result=await original(url,opts);
  if(url.includes('/extractions/')){
   h.state.reviews[JSON.parse(opts.body).document_id].push(structuredClone(item));
   return structuredClone(h.state);
  }
  return result;
 };
 h.excel.beforeSync=()=>{if(h.excel.sheets[1]?.tables.items.length)throw Error('품목 작성 응답 유실');};
 await h.upload('혼합.pdf');h.excel.beforeSync=null;
 const [doc]=h.documents.items(),[first,second]=h.excel.sheets,writes=h.excel.writes.length;
 first.cells[4][1]='거래처 수정';second.cells[4][2]='품목 수정';
 second.name='이름 변경';const unrelated=h.excel.addSheet('혼합 1',[['보존']]);
 second.cells[3][2]='다른 열';
 assert.equal(await h.investigation.extract(doc.document_id,doc.filename),false);
 assert.match(h.node('documents-list').textContent,/품목.*원래 표와 열/s);
 second.cells[3][2]='규격';
 assert.equal(await h.investigation.extract(doc.document_id,doc.filename),true);
 assert.deepEqual(h.excel.sheets,[first,second,unrelated]);assert.equal(h.excel.writes.length,writes);
 assert.equal(h.calls.filter(c=>c.url.includes('/extractions/')).length,1);
 await h.investigation.previewApply();await h.messages.command('적용');
 const rows=h.state.reviews[doc.document_id];
 assert.equal(rows[0].target.company_name,'거래처 수정');assert.equal(rows[1].target.specification,'품목 수정');
});

for(const phase of ['upload','extract','unknown']) test('lost server response rechecks '+phase,async()=>{
 const h=await setup(),original=h.api.requestJson;
 let lost=false;
 h.api.requestJson=async(url,opts)=>{
  if(lost&&phase==='unknown'&&url.endsWith('/investigation'))throw Error('재조회 실패');
  const result=await original(url,opts);
  if(!lost&&url.includes(phase==='upload'?'/documents/':'/extractions/')){lost=true;throw Error('응답 유실');}
  return result;
 };
 await h.upload('거래처.pdf');
 assert.equal(h.documents.items().length,1);
 const [doc]=h.documents.items();
 if(phase==='upload')assert.match(h.node('documents-list').textContent,/PDF 읽기 응답 오류.*저장된 첨부/);
 if(phase==='extract')assert.match(h.node('documents-list').textContent,/서버 추출 응답 오류.*저장된 결과/);
 if(phase==='unknown'){
  assert.equal(h.excel.sheets.length,0);
  assert.match(h.node('documents-list').textContent,/서버 추출.*저장 여부를 확인하지 못/s);
  h.api.requestJson=original;await h.investigation.extract(doc.document_id,doc.filename);
 }
 assert.equal(h.investigation.info(doc.document_id).ready,true);assert.equal(h.excel.sheets.length,1);
 assert.equal(h.calls.filter(c=>c.url.includes('/extractions/')).length,1);
});

test('activation and verification both failing cannot report a ready sheet',async()=>{
 const h=await setup();
 h.excel.beforeSync=()=>{if(h.excel.active)throw Error('Excel 응답 없음');};
 await h.upload('거래처.pdf');h.excel.beforeSync=null;
 const [doc]=h.documents.items();
 assert.equal(h.investigation.info(doc.document_id).ready,false);
 assert.match(h.node('documents-list').textContent,/활성화 실패.*보존.*연결을 확인하지 못/s);
 assert.equal(await h.investigation.extract(doc.document_id,doc.filename),true);
 assert.equal(h.excel.sheets.length,1);assert.equal(h.calls.filter(c=>c.url.includes('/extractions/')).length,1);
});

test('stopping a lost upload lookup ignores the late list and stops the queue',async()=>{
 const h=await setup(),original=h.api.requestJson;
 let release,entered,signal;
 const started=new Promise(resolve=>entered=resolve);
 h.api.requestJson=async(url,opts)=>{
  const result=await original(url,opts);
  if(url.includes('/documents/'))throw Error('응답 유실');
  if(url.endsWith('/documents')&&!release){
   signal=opts?.signal;entered();await new Promise(resolve=>release=resolve);
  }
  return result;
 };
 const pending=h.upload('첫째.pdf','둘째.pdf');
 await started;await h.node('composer').emit('submit');release();await pending;
 assert.equal(h.calls.filter(c=>c.url.includes('/documents/')).length,1);
 assert.equal(h.calls.filter(c=>c.url.endsWith('/cancel')).length,1);
 assert.equal(h.calls.filter(c=>c.url.includes('/extractions/')).length,0);
 assert.equal(signal.aborted,true);
 assert.equal(h.documents.items().length,0);assert.equal(h.node('documents-list').children.length,0);
 assert.match(h.node('documents-status').textContent,/중지했어요/);
 assert.equal(h.node('notice').textContent,'');assert.equal(h.chat.isBusy(),false);
});

for(const saved of [true,false]) test('reopening the drawer resolves unknown upload storage: '+saved,async()=>{
 const h=await setup(true),original=h.api.requestJson;
 let did,lookups=0,posts=0;
 h.api.requestJson=async(url,opts)=>{
  if(url.includes('/documents/')){
   posts++;did=url.split('/documents/')[1].split('?')[0];
   if(saved)await original(url,opts);
   throw Error('응답 유실');
  }
  if(url.endsWith('/documents')&&++lookups<=2)throw Error('목록 조회 실패');
  return original(url,opts);
 };
 await h.upload('거래처.pdf');
 const reopen=async()=>{await h.node('documents-close').emit('click');await h.node('documents-toggle').emit('click');};
 const status=h.node('documents-status');
 const first=status.textContent;await reopen();const retry=status.textContent;
 assert.equal(h.documents.items().length,0);assert.equal(h.chat.isBusy(),false);
 await reopen();assert.equal(lookups,3);
 assert.match(first,/저장 여부.*추출내용/);assert.match(retry,/저장 여부.*추출내용/);
 if(saved){
  assert.equal(h.documents.items()[0].document_id,did);
  assert.match(status.textContent,/저장된 첨부.*추출 재시도/);
  h.chatReply={answer:'추출할게.',ui_action:{type:'document_action',action:'extract',document_id:did}};
  h.node('message').value='거래처.pdf 추출 재시도';await h.chat.sendMessage();
  assert.equal(h.investigation.info(did).ready,true);
 }else{
  assert.match(status.textContent,/첨부되지.*다시 첨부/);assert.equal(h.documents.items().length,0);
 }
 assert.equal(posts,1);assert.equal(h.excel.sheets.length,Number(saved));
 assert.equal(h.calls.filter(c=>c.url.includes('/extractions/')).length,Number(saved));
});
