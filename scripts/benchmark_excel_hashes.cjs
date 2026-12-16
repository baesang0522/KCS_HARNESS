// 합성 작업표의 적용 시간과 16ms UI 타이머 간격을 비교한다.
const assert = require('node:assert/strict');
const {webcrypto} = require('node:crypto');
const {createDOM} = require('../tests/helpers/taskpane_dom.cjs');
const {createInvestigationHost} = require('../tests/helpers/investigation_host.cjs');

async function measure(legacy, count) {
    const host = createInvestigationHost(), pane = createDOM();
    pane.sandbox.Excel = host.Excel;
    if (legacy) pane.window.jsonDigest = async value => {
        const bytes = new TextEncoder().encode(JSON.stringify(value));
        const hash = await webcrypto.subtle.digest('SHA-256', bytes);
        return Array.from(new Uint8Array(hash), b => b.toString(16).padStart(2, '0')).join('');
    };
    ['workspace/workspace_sheet.js', 'workspace/table_reader.js', 'operations/operations_sheet.js',
        'workspace/result_dependencies.js', 'common/write_recovery.js'].forEach(pane.load);
    const rows = Array.from({length: count}, (_, i) => [count-i, '혼합😀 입력 '+i+' 한글'.repeat(24), i%113, '']);
    const {work, target, sheet} = host.workspace(['id', '이름', '수량', '결과'], rows);
    work.row_count = count;
    const ids = work.columns.map(c => c.column_id), values = rows.map((_, i) => ['확인 '+i]);
    pane.window.workspaceSheet.requireExcel = () => {};
    const api = pane.window.operationsSheet, noop = () => {};
    const snapshot = await api.read(work, target, ids.slice(0, 2), noop, noop, ids[2]);
    const recovery = pane.window.createWriteRecovery({getConversationId: () => 'fixture', api: {requestJson: noop}});
    const output = {mode: 'existing', column_id: ids[2]};
    let last = performance.now(), maxInterval = 0;
    const timer = setInterval(() => {
        const now = performance.now();
        maxInterval = Math.max(maxInterval, now-last);
        last = now;
    }, 16);
    try {
        const start = performance.now();
        const record = await pane.window.resultDependencies.fromSnapshot(snapshot, [ids[2]]);
        const hashMs = performance.now()-start;
        await api.write(snapshot, values, ['결과'], output, noop, null, (context, info, columns) =>
            recovery.operation({source: {operation_job_id: 'fixture'}}, context, info, snapshot, columns, values));
        const applyMs = performance.now()-start;
        await new Promise(resolve => setTimeout(resolve, 16));
        assert.deepEqual(sheet.cells.slice(1).map(row => row[3]), values.map(row => row[0]));
        return {digest: record.digest, coverage: record.coverage, hashMs, applyMs, maxInterval};
    } finally {
        clearInterval(timer);
    }
}

async function main() {
    const results = [];
    for (const legacy of [true, false]) await measure(legacy, 100);
    for (let round = 0; round < 5; round++) {
        for (const legacy of [round % 2 === 0, round % 2 !== 0]) {
            results.push({legacy, ...await measure(legacy, 12000)});
        }
    }
    assert.equal(new Set(results.map(r => r.digest + r.coverage)).size, 1);
    for (const legacy of [true, false]) {
        const runs = results.filter(r => r.legacy === legacy);
        const median = key => runs.map(r => r[key]).sort((a, b) => a-b)[2].toFixed(1);
        console.log(legacy ? 'Web Crypto' : 'js-sha256', '· 12,000행 5회 중앙값(ms)',
            '· 원본/범위 해시', median('hashMs'), '· 적용', median('applyMs'), '· 최대 타이머 간격', median('maxInterval'));
    }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
