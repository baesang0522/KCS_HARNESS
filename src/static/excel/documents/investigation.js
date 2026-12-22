"use strict";
(function () {
    window.createInvestigationController = function (options) {
        var cid = null, state = null, version = 0, binding = null, readySheets = new Set(), extracting = new Set(), notices = new Map();
        var sheet = options.sheet || window.investigationSheet;
        function endpoint() { return '/conversations/' + encodeURIComponent(cid) + '/investigation'; }
        function status(text) { document.getElementById('documents-status').textContent = text; if (options.messages) options.messages.say(text); }
        function progress(text) {
            document.getElementById('documents-status').textContent = text;
            document.getElementById('notice').textContent = text + ' · 보내기 위치의 중지 버튼으로 멈출 수 있어요.';
        }
        function waitForRead(run, pending) {
            if (!run) return pending;
            // Excel.run 자체는 중단할 수 없으므로 읽기 응답 대기만 해제하고 늦은 결과는 버린다.
            return new Promise(function (resolve, reject) {
                var signal = run.controller.signal, settled = false;
                function finish(callback, value) {
                    if (settled) return;
                    settled = true; signal.removeEventListener('abort', stop); callback(value);
                }
                function stop() { finish(reject, new DOMException('수정 내용 확인을 중지했습니다.', 'AbortError')); }
                signal.addEventListener('abort', stop);
                Promise.resolve(pending).then(function (value) { finish(resolve, value); }, function (error) { finish(reject, error); });
                if (signal.aborted) stop();
            });
        }
        function show() {
            document.getElementById('documents-panel').hidden = false;
            document.getElementById('documents-toggle').textContent = '추출내용 닫기';
            document.getElementById('documents-toggle').setAttribute('aria-expanded', 'true');
        }
        function render() {
            var target = document.getElementById('investigation-workspace');
            target.textContent = state && state.workspace ? '작업표: ' + state.workspace.sheet_name : '작업표를 준비하면 자동으로 연결돼요.';
            if (options.onChanged) options.onChanged();
        }
        async function refresh(run) {
            var expected = version, result = await waitForRead(run, options.api.requestJson(endpoint(), run ? {signal: run.controller.signal} : undefined));
            if (run) options.checkRequest(run);
            if (expected !== version) throw new Error('대화가 바뀌었어요.');
            state = result; render(); return state;
        }
        async function reviewReadiness(conversationId, did, rows) {
            var issue;
            var ready = await sheet.isReady(conversationId, did, rows, function (message) { issue = message; });
            return {ready: ready, issue: issue};
        }
        async function load(id) {
            version++; cid = id; state = null; binding = null; readySheets = new Set(); extracting = new Set(); notices = new Map();
            var expected = version;
            try {
                await refresh();
                for (var did of Object.keys(state.reviews || {})) {
                    var check = await reviewReadiness(id, did, state.reviews[did]);
                    if (expected !== version) return;
                    if (check.ready) readySheets.add(did);
                    else if (check.issue) notices.set(did, check.issue);
                }
                render();
            } catch (error) { if (expected === version) status(error.message); }
        }
        function sameTarget(a, b) {
            return a && b && ['workspace_id', 'worksheet_id', 'table_id'].every(function (key) { return String(a[key]) === String(b[key]); });
        }
        function validateWorkspace(target) {
            if (!state) throw new Error('조사 정보를 아직 읽지 못했어요. 화면을 새로 불러와 주세요.');
            if (state.workspace && !sameTarget(state.workspace, target)) throw new Error('이 대화는 이미 작업표 하나로 조사 중이에요. 새 조사는 새 대화에서 시작하세요.');
        }
        async function bind(target, run) {
            if (!cid || !target) return;
            validateWorkspace(target);
            if (state && state.workspace && sameTarget(state.workspace, target) && state.workspace.sheet_name === target.sheet_name) return;
            if (binding) return waitForRead(run, binding);
            var expected = version, url = endpoint();
            binding = (async function () {
                var result = await waitForRead(run, options.api.requestJson(url + '/workspace', {
                    method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(target), signal: run && run.controller.signal}));
                if (run) options.checkRequest(run);
                if (expected !== version) throw new Error('대화가 바뀌었어요.');
                state = result; render();
            })();
            try { await binding; } finally { if (expected === version) binding = null; }
        }
        async function prepare(run) {
            await refresh(run);
            await bind(options.getWorkspace(), run);
            if (run) options.checkRequest(run);
        }
        async function extract(documentId, filename) {
            if (options.isBusy() || !cid) return;
            var expected = version, run = options.beginRequest(), url = endpoint();
            var stage = 'prepare', saved = null, linked = null, warning = '', reused = false, requestId;
            var labels = {prepare: '조사 상태 확인', extract: '서버 추출·저장', write: 'Excel 작성',
                link: 'Excel 연결 확인', save: 'Excel 연결 저장', activate: 'Excel 시트 활성화'};
            function trace(error) {
                var cause = error && (error.cause || error);
                console.info('pdf.review', {conversation_id: cid, document_id: documentId, request_id: requestId || documentId,
                    stage: stage, kind: error && error.kind, saved: saved, reused: reused, linked: linked,
                    error_type: cause && cause.name, code: cause && (cause.code || cause.status)});
            }
            extracting.add(documentId); notices.delete(documentId);
            options.setBusy(true); show(); render();
            try {
                await prepare(run); options.checkRequest(run);
                if (expected !== version) return;
                saved = reused = Object.prototype.hasOwnProperty.call(state.document_notes, documentId);
                if (!saved) {
                    stage = 'extract';
                    requestId = options.api.newRequestId();
                    run.request = {conversation_id: cid, request_id: requestId};
                    status(filename + ' · AI가 회사·품목과 근거를 정리하고 있어요…');
                    try {
                        var result = await options.api.requestJson(url + '/extractions/' + requestId, {
                            method: 'POST', headers: {'Content-Type': 'application/json'},
                            body: JSON.stringify({document_id: documentId, revision: state.revision}), signal: run.controller.signal});
                        options.checkRequest(run);
                        if (expected !== version) return;
                        state = result; render();
                        saved = Object.prototype.hasOwnProperty.call(state.document_notes, documentId);
                        if (!saved) throw new Error('추출 결과가 응답에 없어요.');
                    } catch (error) {
                        if (expected !== version || run.cancelled || error.name === 'AbortError') throw error;
                        saved = null;
                        try { await refresh(run); }
                        catch (lookupError) { options.checkRequest(run); throw error; }
                        saved = Object.prototype.hasOwnProperty.call(state.document_notes, documentId);
                        if (!saved) throw error;
                        reused = true;
                        trace(error);
                        warning = '서버 추출 응답 오류 후 저장된 결과를 확인했어요. ';
                    }
                }
                options.checkRequest(run);
                // Excel 작성 중에는 중지 버튼 대신 완료/실패를 기다린다. 사용자 수정 시트는 재작성하지 않는다.
                options.endRequest(run); options.setBusy(true);
                stage = 'write';
                var rows = state.reviews[documentId] || [];
                try {
                    var ensured = await sheet.ensure(cid, documentId, filename, rows);
                } catch (error) {
                    stage = error.stage || stage;
                    if (expected !== version || (stage !== 'save' && stage !== 'activate')) throw error;
                    var check;
                    try { check = await reviewReadiness(cid, documentId, rows); }
                    catch (lookupError) { throw error; }
                    if (expected !== version) return;
                    linked = check.ready;
                    if (!linked) throw error;
                    trace(error);
                    warning += labels[stage] + ' 오류 후 연결을 확인했어요. Excel 탭에서 직접 열어 주세요. ';
                }
                if (expected === version) {
                    readySheets.add(documentId);
                    if (warning) notices.set(documentId, warning);
                    if (!linked) { linked = true; trace(null); }
                    var restored = ensured && ensured.restored;
                    var message = restored && restored.length
                        ? '저장된 조건으로 ' + restored.join(', ') + ' 검토 시트를 복구했어요. 사라진 시트에서 저장하지 않은 수정값은 돌아오지 않아요.'
                        : '검토 시트가 준비됐어요.';
                    status(filename + ' · ' + warning + message + ' Excel 시트 탭에서 확인·수정한 뒤 ‘수정 내용 반영’을 눌러 주세요.');
                }
                return true;
            } catch (error) {
                if (expected === version) {
                    if (run.cancelled || error.name === 'AbortError') { await options.reportStop(run); status('추출을 중지했어요. 첨부한 PDF는 유지돼요.'); }
                    else {
                        readySheets.delete(documentId);
                        trace(error);
                        var detail = warning + labels[stage] + ' 실패 · ' + (saved === null ? '저장 여부를 확인하지 못했어요. '
                            : saved ? '서버 추출 결과는 보존됐어요. ' : '저장된 추출 결과가 없어요. ') + error.message;
                        if (stage === 'activate' || stage === 'save') detail += ' 시트 연결을 확인하지 못했어요.';
                        notices.set(documentId, detail);
                        status(filename + ' · ' + detail);
                    }
                }
                return false;
            } finally { if (expected === version) extracting.delete(documentId); options.endRequest(run); options.setBusy(false); render(); }
        }
        async function apply(documentId, approvedDraft, batch) {
            if (options.isBusy() || !cid) return;
            var expected = version, conversationId = cid, url = endpoint();
            options.setBusy(true);
            try {
                await prepare();
                var check = await reviewReadiness(conversationId, documentId, state.reviews[documentId] || []);
                if (!check.ready) throw new Error(check.issue || '검토 시트 작성이 완료되지 않았어요. 해당 PDF의 검토 시트 재시도를 요청해 주세요. 기존 시트의 수정 내용은 유지돼요.');
                var draft = await sheet.read(conversationId, documentId);
                if (!draft) throw new Error('먼저 검토 시트를 열어 주세요.');
                if (approvedDraft && sheet.canonical(draft.rows) !== sheet.canonical(approvedDraft.rows)) throw new Error('확인 이후 검토 시트가 바뀌었어요. 수정 반영을 다시 요청하세요.');
                if (expected !== version) return;
                // 저장 응답 유실/시트 메타데이터 저장 실패 후에도 같은 수정값을 안전하게 재반영한다.
                var current = state.reviews[documentId] || [];
                var confirmed = state.conditions.filter(function (c) { return c.source_document_id === documentId; }).every(function (c) { return c.status === 'confirmed'; });
                if (sheet.canonical(current) !== sheet.canonical(draft.rows) || !confirmed) {
                    var saved = await options.api.requestJson(url + '/reviews/' + encodeURIComponent(documentId), {
                        method: 'PUT', headers: {'Content-Type': 'application/json'},
                        body: JSON.stringify({revision: state.revision, expected_rows: draft.baseline, rows: draft.rows})});
                    if (expected !== version) return;
                    state = saved;
                }
                try { await sheet.markSaved(conversationId, documentId, state.reviews[documentId] || []); }
                catch (error) { throw new Error('서버에는 반영했지만 시트 기록 저장에 실패했어요. 채팅으로 수정 내용 반영을 다시 요청해 주세요. ' + error.message); }
                if (expected === version) { render(); if (!batch) status('수정 내용을 반영했어요. 이후 대화에서는 이 값을 사용해요.'); return true; }
            } catch (error) { if (expected === version) status((batch && batch.completed ? 'PDF ' + batch.completed + '개는 반영했지만 나머지 반영을 중단했어요. ' : '') + error.message); }
            finally { options.setBusy(false); }
        }
        async function ensureSynced() {
            if (!cid) return;
            await prepare();
            for (var did of Object.keys(state.reviews || {})) {
                var draft = await sheet.read(cid, did);
                if (draft && sheet.canonical(draft.rows) !== sheet.canonical(state.reviews[did])) {
                    show(); throw new Error('검토 시트에 반영하지 않은 수정이 있어요. 추출내용의 ‘수정 내용 반영’을 눌러 주세요. 채팅으로도 요청할 수 있어요.');
                }
            }
        }
        async function previewApply(documentIds) {
            if (options.isBusy()) return;
            var run = options.beginRequest();
            options.setBusy(true);
            var drafts = [], conversationId = cid, expected = version;
            try {
                progress('PDF 수정 반영 준비 · 서버의 조사 상태를 확인하고 있어요…');
                await prepare(run);
                var attachments = options.getDocuments ? options.getDocuments() : [];
                var names = new Map(attachments.map(function (doc, index) {
                    return [doc.document_id, '첨부 ' + (index + 1) + ' · ' + doc.filename];
                }));
                var ids = documentIds || Array.from(new Set([...names.keys(), ...Object.keys(state.reviews || {})]));
                if (!ids.length) throw new Error('PDF 추출이 완료되지 않아 반영할 검토 시트가 없어요. 채팅으로 해당 PDF의 추출 재시도를 요청해 주세요.');
                var skipped = [];
                for (var [index, id] of ids.entries()) {
                    options.checkRequest(run);
                    progress('PDF 수정 반영 준비 · Excel 검토 시트를 읽고 있어요… ' + (index + 1) + '/' + ids.length);
                    var extracted = Object.prototype.hasOwnProperty.call(state.document_notes, id);
                    var check = extracted ? await waitForRead(run, reviewReadiness(conversationId, id, state.reviews[id] || [])) : {};
                    options.checkRequest(run);
                    if (version !== expected) return;
                    var draft = check.ready ? await waitForRead(run, sheet.read(conversationId, id)) : null;
                    options.checkRequest(run);
                    if (version !== expected) return;
                    var name = names.get(id) || id;
                    if (!draft) {
                        readySheets.delete(id);
                        if (check.issue) notices.set(id, check.issue);
                        skipped.push(name + ' (' + (extracted ? '검토 시트 작성 미완료' : 'PDF 추출 미완료') + ')' + (check.issue ? ' · ' + check.issue : ''));
                        continue;
                    }
                    readySheets.add(id); notices.delete(id);
                    var current = state.reviews[id] || [];
                    var changed = sheet.canonical(draft.rows) !== sheet.canonical(current) || sheet.canonical(draft.baseline) !== sheet.canonical(current);
                    var pending = state.conditions.some(function (condition) { return condition.source_document_id === id && condition.status !== 'confirmed'; });
                    drafts.push({id: id, name: name, draft: draft, changed: changed, pending: pending});
                }
                var exclusion = skipped.length ? '\n반영 제외: ' + skipped.join(', ') + '. 채팅으로 해당 첨부의 미완료 작업 재시도를 요청해 주세요.' : '';
                if (!drafts.length) throw new Error('반영할 검토 시트가 없어요.' + exclusion);
                var changedDrafts = drafts.filter(function (item) { return item.changed; });
                drafts = changedDrafts.length ? changedDrafts : drafts.filter(function (item) { return item.pending; });
                if (!drafts.length) { status('반영할 수정 내용이 없어요.' + exclusion); return; }
                var label = changedDrafts.length ? '수정 내용' : '검토 내용';
                var target = skipped.length ? drafts.map(function (item) { return item.name; }).join(', ') : 'PDF ' + drafts.length + '개';
                if (version !== expected) return;
                var rows = drafts.flatMap(function (item) { return item.draft.rows.map(function (row) { return [{supplier: '거래처', item: '품목', other: '기타'}[row.target.kind] + ' · ' + sheet.values(row).slice(0, -1).join(' · '), (row.source_pages || []).join(', ')]; }); });
                options.messages.confirm(target + '의 ' + label + ' ' + rows.length + '건을 반영할까?' + exclusion, {apply: async function () {
                    if (cid !== conversationId || version !== expected) throw new Error('조사가 바뀌었어요. 다시 요청하세요.');
                    var batch = {completed: 0};
                    for (var item of drafts) {
                        if (!await apply(item.id, item.draft, batch)) return;
                        batch.completed++;
                    }
                    status(target + '의 ' + label + '을 반영했어요.' + exclusion);
                }, cancel: function () { status('조사 조건 반영을 취소했어요. 검토 시트 수정값은 남아 있어요.'); }}, ['조건 내용', '근거 페이지'], rows);
            } catch (error) {
                if (run.cancelled || error.name === 'AbortError') {
                    await options.reportStop(run);
                    if (version === expected) status('수정 반영 준비를 중지했어요. 검토 시트의 수정값은 그대로이며 다시 반영을 요청할 수 있어요.');
                    return;
                }
                throw error;
            } finally {
                options.endRequest(run);
                document.getElementById('notice').textContent = '';
                options.setBusy(false); if (version === expected) render();
            }
        }
        function info(did) {
            var extracted = !!state && Object.prototype.hasOwnProperty.call(state.document_notes, did);
            return {ready: extracted && readySheets.has(did),
                processing: extracting.has(did), failed: notices.has(did) && !readySheets.has(did), failure: notices.get(did), extracted: extracted,
                count: extracted ? (state.reviews[did] || []).length : 0, warnings: extracted ? state.document_notes[did] : []};
        }
        async function conditionVersions() {
            if (!cid) return null;
            await refresh();
            return Object.assign({}, state.condition_versions || {});
        }
        async function reviewContext() {
            if (!cid || !state || !sheet || !sheet.context) return [];
            var expected = version, entries = [];
            for (var did of Object.keys(state.reviews || {})) {
                entries = entries.concat(await sheet.context(cid, did));
                if (expected !== version) throw new Error('대화가 바뀌었어요.');
            }
            return entries;
        }
        return {reviewContext: reviewContext, conditionVersions: conditionVersions, load: load, refresh: refresh, prepare: prepare, bind: bind, validateWorkspace: validateWorkspace,
            extract: extract, apply: apply, previewApply: previewApply, info: info, ensureSynced: ensureSynced,
            open: async function () { show(); await refresh(); }};
    };
})();
