const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const path = require('node:path');
function pane(fetch, window = {location: {pathname: '/prefix/static/excel/taskpane-current.html'}}) {
    vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../../src/static/excel/common/api_client.js'), 'utf8'), {window, fetch, Headers});
    return window.apiClient;
}
function client(fetch) {
    return pane((url, options) => url === '/prefix/sessions'
        ? {ok: true, json: async () => ({session_id: 'test-session'})}
        : fetch(url, options));
}

test('server error text and HTTP status are preserved without client prefixes', async () => {
    const message = '찾을 문자열을 입력하세요.';
    const api = client(async url => {
        assert.equal(url, '/prefix/operation-jobs');
        return {ok: false, status: 422, json: async () => ({detail: message})};
    });
    await assert.rejects(() => api.requestJson('/operation-jobs'), error => error.message === message && error.status === 422);
});
test('proxy HTML and broken successful responses use transport fallback, not HTML or parser errors', async () => {
    const brokenJSON = async () => { throw new SyntaxError('<html>bad gateway secret</html>'); };
    const proxy = client(async () => ({ok: false, status: 502, json: brokenJSON}));
    await assert.rejects(() => proxy.requestJson('/chat'), error => error.status === 502 && error.message.includes('HTTP 502') && !error.message.includes('secret'));
    const invalid = client(async () => ({ok: true, status: 200, json: brokenJSON}));
    await assert.rejects(() => invalid.requestJson('/chat'), /서버 응답을 읽지 못했습니다/);
});
test('network failure has one connection message; cancellation stays an AbortError', async () => {
    const api = client(async () => { throw new TypeError('Failed to fetch'); });
    await assert.rejects(() => api.requestJson('/chat'), /서버에 연결하지 못했습니다/);
    const aborted = new DOMException('cancelled', 'AbortError');
    const cancelled = client(async () => { throw aborted; });
    await assert.rejects(() => cancelled.requestJson('/chat'), error => error === aborted);
});


test('only an explicit server failure marker ends a pending chat request',async()=>{
 for(const failed of [true,undefined]){
  const api=client(async()=>({ok:false,status:502,json:async()=>({detail:'AI 응답 형식 오류',failed})}));
  await assert.rejects(()=>api.requestJson('/chat'),error=>error.failed===(failed===true));
 }
});

test('taskpanes share one session across concurrent requests and new conversations until reload or close', async () => {
    const issued = [], sent = [];
    const fetch = async (url, options) => {
        if (url === '/prefix/sessions') {
            assert.equal(options.method, 'POST');
            const session_id = 'pane-' + issued.length;
            issued.push(session_id);
            return {ok: true, json: async () => ({session_id})};
        }
        sent.push(options);
        return {ok: true, json: async () => ({})};
    };
    const window = {location: {pathname: '/prefix/static/excel/taskpane-current.html'}};
    const first = pane(fetch, window);
    const create = api => api.requestJson('/conversations', {method: 'POST'});
    await Promise.all([create(first), create(first)]);
    await first.requestJson('/documents', {method: 'POST', headers: {'Content-Type': 'application/pdf'}, body: 'pdf'});
    const second = pane(fetch);
    await create(second);
    await create(pane(fetch, window)); // Reload the script in the original pane.
    await create(pane(fetch)); // Close and reopen in a new window.
    assert.equal(issued.length, 4);
    assert.deepEqual(sent.map(options => options.headers.get('X-Session-ID')),
        ['pane-0', 'pane-0', 'pane-0', 'pane-1', 'pane-2', 'pane-3']);
    assert.equal(sent[2].headers.get('Content-Type'), 'application/pdf');
    assert.equal(sent[2].body, 'pdf');
});

test('failed session creation can retry without sending the original request', async () => {
    const paths = [];
    const api = pane(async url => {
        paths.push(url);
        const data = paths.length === 1 ? {} : {session_id: 'issued'};
        return {ok: true, json: async () => data};
    });
    await assert.rejects(() => api.requestJson('/conversations'), /세션/);
    await api.requestJson('/conversations');
    assert.deepEqual(paths, ['/prefix/sessions', '/prefix/sessions', '/prefix/conversations']);
});

test('request IDs stay synchronous UUIDv4 values across calls, concurrent tasks and taskpanes', async () => {
    const {createDOM} = require('../helpers/taskpane_dom.cjs');
    const ids = [];
    await Promise.all(Array.from({length: 4}, async (_, index) => {
        const h = createDOM();
        h.window.location = {pathname: '/static/excel/taskpane.html'};
        if (index % 2) h.window.crypto = require('node:crypto').webcrypto;
        h.load('common/api_client.js');
        for (let i = 0; i < 500; i++) {
            await Promise.resolve();
            const id = h.window.apiClient.newRequestId();
            assert.match(id, /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
            ids.push(id);
        }
    }));
    assert.equal(new Set(ids).size, 2000);
});

test('an unrendered taskpane cannot issue IDs from the template placeholder', () => {
    const {createDOM} = require('../helpers/taskpane_dom.cjs');
    const h = createDOM();
    h.window.location = {pathname: '/static/excel/taskpane.html'};
    h.document.getElementById('request-id-key').setAttribute('content', '__REQUEST_ID_KEY__');
    h.load('common/api_client.js');
    assert.throws(() => h.window.apiClient.newRequestId(), /요청 ID/);
});
