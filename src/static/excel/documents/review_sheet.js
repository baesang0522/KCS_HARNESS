"use strict";
(function () {
    var headers = {supplier: ['그룹명', '회사명', '근거 페이지'],
        item: ['그룹', 'HS', '규격', '조건', '근거 페이지'], other: ['그룹', '내용', '근거 페이지']};
    var legacySupplierHeaders = ['그룹', '구분', '회사명', '근거 페이지'];
    var kindNames = {supplier: '거래처', item: '품목', other: '기타 조건'};
    function key(cid, did) { return 'kcs.pdf-review.' + cid + '.' + did; }
    function canonical(rows) {
        var suppliers = [], other = [];
        rows.forEach(function (row) {
            var t = row.target, fields = t.kind === 'supplier' ? [t.category || t.company_name, t.company_name]
                : t.kind === 'item' ? [t.group, t.hs_codes, t.specification, t.requirements] : [t.group, t.description];
            var value = JSON.stringify([t.kind, fields, row.source_pages.slice().sort(function (a, b) { return a - b; })]);
            (t.kind === 'supplier' ? suppliers : other).push(value);
        });
        return JSON.stringify([suppliers, other.sort()]);
    }
    function values(row) {
        var t = row.target, cells = t.kind === 'supplier' ? [t.category || t.company_name, t.company_name]
            : t.kind === 'item' ? [t.group, t.hs_codes.join(', '), t.specification, t.requirements] : [t.group, t.description];
        return cells.concat([row.source_pages.join(', ')]);
    }
    function parse(kind, rows, legacy, baseline) {
        var originals = new Map();
        (baseline || []).slice().reverse().forEach(function (item) {
            if (item.target.kind !== 'supplier') return;
            var key = JSON.stringify(values(item));
            if (!originals.has(key)) originals.set(key, []);
            originals.get(key).push(item);
        });
        return rows.filter(function (row) { return row.some(function (value) { return String(value).trim(); }); }).map(function (row, index) {
            var cells = row.map(function (value) { return String(value).trim(); });
            var pages = cells[cells.length - 1], sourcePages = [];
            if (pages) {
                if (!/^\d+(\s*[,，]\s*\d+)*$/.test(pages)) throw new Error('근거 페이지는 1 또는 1, 2처럼 입력하세요. (' + (index + 1) + '번째 항목)');
                sourcePages = Array.from(new Set(pages.split(/[,，]/).map(Number)));
                if (sourcePages.some(function (n) { return !Number.isSafeInteger(n) || n < 1; })) throw new Error('근거 페이지는 1 이상의 정수여야 해요.');
            }
            if (!cells[0]) throw new Error('빈 그룹을 채워 주세요. (' + (index + 1) + '번째 항목)');
            var target = {kind: kind, group: cells[0]};
            if (kind === 'supplier') {
                var name = cells[legacy ? 2 : 1];
                if (!name) throw new Error('회사명을 채워 주세요. (' + (index + 1) + '번째 항목)');
                target.category = legacy ? cells[1] : cells[0]; target.company_name = name;
                if (!legacy) {
                    var matches = originals.get(JSON.stringify(cells)), original = matches && matches.pop();
                    if (original) target = Object.assign({}, original.target);
                }
            } else if (kind === 'item') {
                target.hs_codes = cells[1] ? cells[1].split(/[,，\n]/).map(function (s) { return s.trim(); }) : [];
                target.specification = cells[2]; target.requirements = cells[3];
                if (!cells[1] && !cells[2] && !cells[3]) throw new Error('HS, 규격, 조건 중 하나는 입력하세요.');
            } else {
                if (!cells[1]) throw new Error('조건 내용을 채워 주세요.');
                target.description = cells[1];
            }
            return {target: target, source_pages: sourcePages};
        });
    }
    function requireExcel() { window.workspaceSheet.requireExcel('1.9'); }
    async function storedMetadata(context, cid, did) {
        var setting = context.workbook.settings.getItemOrNullObject(key(cid, did));
        setting.load('value'); await context.sync();
        return setting.isNullObject ? null : setting.value;
    }
    async function bindLegacyColumns(context, entry, table) {
        var header = table.getHeaderRowRange();
        header.load('values'); table.columns.load('items/id,items/index'); await context.sync();
        var names = header.values[0], legacy = entry.kind === 'supplier' && names.length === legacySupplierHeaders.length;
        var expected = legacy ? legacySupplierHeaders : headers[entry.kind];
        var indexes = expected.map(function (name) { return names.indexOf(name); });
        var missing = indexes.map(function (index, role) { return index < 0 ? role : -1; }).filter(function (role) { return role >= 0; });
        var unused = names.map(function (_, index) { return index; }).filter(function (index) { return !indexes.includes(index); });
        // 예전 시트에는 열 ID가 없다. 남은 역할과 열이 하나씩일 때만 이름 변경을 복원한다.
        if (missing.length === 1 && unused.length === 1) indexes[missing[0]] = unused[0];
        if (indexes.some(function (index) { return index < 0; })) throw new Error('이전 검토 시트의 열 연결을 확인할 수 없어요. 열 이름을 한 번만 원래대로 복원하고 다시 반영해 주세요. 이후에는 이름을 바꿀 수 있어요.');
        entry.column_ids = indexes.map(function (index) { return String(table.columns.items.find(function (column) { return column.index === index; }).id); });
        entry.legacy = legacy;
    }
    async function metadata(context, cid, did) {
        var meta = await storedMetadata(context, cid, did), changed = false;
        if (!meta) return null;
        for (var entry of meta.entries) {
            if (entry.column_ids) continue;
            var table = context.workbook.worksheets.getItem(entry.worksheet_id).tables.getItem(entry.table_id);
            await bindLegacyColumns(context, entry, table); changed = true;
        }
        if (changed) { context.workbook.settings.add(key(cid, did), meta); await context.sync(); }
        return meta;
    }
    async function reviewLink(context, entry) {
        var sheet = context.workbook.worksheets.getItemOrNullObject(entry.worksheet_id);
        var table = context.workbook.tables.getItemOrNullObject(entry.table_id);
        sheet.load('id,name'); table.load('id'); await context.sync();
        if ((!sheet.isNullObject && sheet.id !== entry.worksheet_id) || (!table.isNullObject && String(table.id) !== entry.table_id)) {
            return {error: '저장된 ID와 다른 시트나 표가 조회됐어요. 통합문서에서 원래 시트와 표를 복원한 뒤 다시 시도해 주세요.'};
        }
        if (table.isNullObject) {
            if (sheet.isNullObject) return {missing: true};
            return {error: '‘' + sheet.name + '’ 시트는 남아 있지만 연결된 표를 찾을 수 없어요. 셀의 수정값을 보존하려면 표 삭제나 범위 변환을 되돌리거나, 원래 표가 있는 통합문서 버전을 복원한 뒤 다시 시도해 주세요.'};
        }
        table.worksheet.load('id'); await context.sync();
        if (table.worksheet.id !== entry.worksheet_id || sheet.isNullObject) {
            return {error: '연결된 표가 다른 시트에 있어요. 원래 시트와 표가 함께 있는 통합문서 버전을 복원한 뒤 다시 시도해 주세요.'};
        }
        return {table: table};
    }
    function ambiguousLinks(entries) {
        return ['kind', 'worksheet_id', 'table_id'].some(function (field) {
            return new Set(entries.map(function (entry) { return entry[field]; })).size !== entries.length;
        });
    }
    async function validateColumns(context, table, entry) {
        if (!entry.column_ids) {
            await bindLegacyColumns(context, entry, table);
            return true;
        }
        table.columns.load('items/id,items/index'); await context.sync();
        columnOrder(table, entry);
        return false;
    }
    async function isReady(cid, did, rows, onIssue) {
        requireExcel();
        return Excel.run(async function (context) {
            var meta = await storedMetadata(context, cid, did), upgraded = false;
            if (!meta) return false;
            if (ambiguousLinks(meta.entries)) {
                if (onIssue) onIssue('검토 종류나 시트·표 ID가 중복됐어요. 원래 연결을 복원해 주세요.');
                return false;
            }
            if (meta.pending_repair) {
                var repairIssue = meta.pending_repair.table_name
                    ? (await initialLink(context, meta.pending_repair)).error
                    : await pendingRepairIssue(context, meta.pending_repair);
                if (repairIssue && onIssue) onIssue(repairIssue);
                return false;
            }
            if (!meta.entries.length) return false;
            var incomplete = false, issue;
            for (var entry of meta.entries) {
                var link = await reviewLink(context, entry);
                if (!link.table) {
                    incomplete = true;
                    if (!issue && link.error) issue = kindNames[entry.kind] + ' · ' + link.error;
                    continue;
                }
                try {
                    if (await validateColumns(context, link.table, entry)) upgraded = true;
                } catch (error) {
                    incomplete = true;
                    if (!issue) issue = kindNames[entry.kind] + ' · ' + error.message;
                }
            }
            if (upgraded) { context.workbook.settings.add(key(cid, did), meta); await context.sync(); }
            if (issue && onIssue) onIssue(issue);
            return !incomplete && rows.every(function (row) { return meta.entries.some(function (entry) { return entry.kind === row.target.kind; }); });
        });
    }
    async function worksheetIds(context) {
        var sheets = context.workbook.worksheets;
        sheets.load('items/id'); await context.sync();
        return sheets.items.map(function (sheet) { return sheet.id; });
    }
    function createdEntry(kind, sheet, table) {
        return {kind: kind, worksheet_id: sheet.id, table_id: String(table.id),
            column_ids: table.columns.items.slice().sort(function (a, b) { return a.index - b.index; }).map(function (column) { return String(column.id); }), legacy: false};
    }
    async function initialLink(context, pending) {
        var table = context.workbook.tables.getItemOrNullObject(pending.table_name);
        table.load('id,name');
        var ids = await worksheetIds(context);
        var conflict = {error: kindNames[pending.kind] + ' 검토 시트의 원래 표와 열을 확인할 수 없어요. 수정값을 보관하고 원래 표와 열 또는 작성 전 통합문서 버전을 복원한 뒤 다시 시도해 주세요.'};
        if (table.isNullObject) {
            var remains = pending.worksheet_id ? ids.includes(pending.worksheet_id)
                : ids.some(function (id) { return !pending.prior_worksheet_ids.includes(id); });
            return remains ? conflict : {};
        }
        var sheet = table.worksheet, header = table.getHeaderRowRange();
        sheet.load('id'); header.load('values'); table.columns.load('items/id,items/index');
        await context.sync();
        if (table.name !== pending.table_name || sheet.id !== pending.worksheet_id ||
            JSON.stringify(header.values[0]) !== JSON.stringify(headers[pending.kind])) return conflict;
        return {entry: createdEntry(pending.kind, sheet, table)};
    }
    async function pendingRepairIssue(context, pending) {
        var message = kindNames[pending.kind] + ' 검토 시트 복구 연결이 미완료예요. ';
        if (!pending.worksheet_id && !pending.prior_worksheet_ids) {
            return message + '이전 복구 기록에는 시트 ID가 없어 남은 시트를 확인할 수 없어요. 필요한 수정값을 별도로 보관하고 복구 전 통합문서 버전을 열어 다시 시도해 주세요.';
        }
        var ids = await worksheetIds(context);
        if (pending.worksheet_id) {
            if (!ids.includes(pending.worksheet_id)) return null;
        } else {
            var prior = new Set(pending.prior_worksheet_ids);
            if (ids.every(function (id) { return prior.has(id); })) return null;
        }
        return message + '‘' + pending.name + '’으로 생성된 시트의 값을 확인해 주세요. 이 복구에서 생성된 시트임을 확인할 수 있으면 필요한 값을 별도로 보관하고 시트를 제거한 뒤 다시 시도해 주세요.';
    }
    async function availableSheetName(context, filename, kind) {
        var base = filename.normalize('NFC').replace(/\.pdf$/i, '').trim();
        if (Array.from(base).length > 5) base = {supplier: '거래처검토', item: '품목검토', other: '조건검토'}[kind];
        base = base.replace(/[\\/:*?\[\]\x00-\x1f]/g, '_').replace(/^'+|'+$/g, '') || 'PDF';
        for (var index = 0; ; index++) {
            var suffix = index ? ' ' + index : '';
            // Excel sheet names allow 31 characters; keep a surrogate pair intact.
            var name = base.slice(0, 31 - suffix.length).replace(/[\uD800-\uDBFF]$/, '').replace(/'+$/g, '') + suffix;
            if (name.toLowerCase() === 'history') continue; // Excel reserves this sheet name.
            var existing = context.workbook.worksheets.getItemOrNullObject(name);
            existing.load('isNullObject'); await context.sync();
            if (existing.isNullObject) return name;
        }
    }
    async function ensure(cid, did, filename, rows) {
        var stage = 'link', kind;
        requireExcel();
        return Excel.run(async function (context) {
            var saved = await storedMetadata(context, cid, did), meta = saved || {entries: [], baseline: rows, original_rows: rows};
            if (saved && canonical(meta.baseline) !== canonical(rows)) throw new Error('기존 검토 시트와 저장된 조건이 달라요. 시트의 수정 내용부터 확인하세요.');
            if (ambiguousLinks(meta.entries)) throw new Error('검토 종류나 시트·표 ID가 중복되어 원래 연결을 확인할 수 없어요. 연결이 정상인 통합문서 버전을 사용해 주세요.');
            if (meta.pending_repair) {
                var pending = meta.pending_repair;
                kind = pending.kind;
                if (pending.table_name) {
                    var initial = await initialLink(context, pending);
                    if (initial.error) throw new Error(initial.error);
                    if (initial.entry) {
                        meta.entries.push(initial.entry);
                        if (ambiguousLinks(meta.entries)) throw new Error('검토 시트 연결이 중복됐어요. 원래 연결을 복원해 주세요.');
                    }
                } else {
                    var issue = await pendingRepairIssue(context, pending);
                    if (issue) throw new Error(issue);
                }
                stage = 'save';
                delete meta.pending_repair;
                context.workbook.settings.add(key(cid, did), meta); await context.sync();
            }
            stage = 'link';
            var kinds = Array.from(new Set(rows.map(function (row) { return row.target.kind; })));
            var missing = new Map(), upgraded = false, restored = [];
            for (var [index, entry] of meta.entries.entries()) {
                kind = entry.kind;
                try {
                    var link = await reviewLink(context, entry);
                    if (link.error) throw new Error(link.error);
                    if (link.missing) { missing.set(entry.kind, index); continue; }
                    if (await validateColumns(context, link.table, entry)) upgraded = true;
                } catch (error) {
                    throw new Error(kindNames[entry.kind] + ' 검토 연결을 확인하지 못했어요. ' + error.message, {cause: error});
                }
            }
            missing.forEach(function (_, kind) { if (!kinds.includes(kind)) kinds.push(kind); });
            if (!kinds.length && !meta.entries.length) kinds.push('other');
            if (upgraded) { context.workbook.settings.add(key(cid, did), meta); await context.sync(); }
            for (kind of kinds) {
                var replacement = missing.has(kind);
                if (!replacement && meta.entries.some(function (entry) { return entry.kind === kind; })) continue;
                stage = 'write';
                var name = await availableSheetName(context, filename, kind);
                var data = meta.baseline.filter(function (row) { return row.target.kind === kind; }).map(values);
                if (!data.length) data = [headers[kind].map(function () { return ''; })];
                try {
                    // 최초 작성 응답이 유실돼도 미리 기록한 고유 표 이름으로 생성물을 찾는다.
                    meta.pending_repair = {kind: kind, name: name, prior_worksheet_ids: await worksheetIds(context)};
                    if (!replacement) meta.pending_repair.table_name = 'KCS_Review_' + window.apiClient.newRequestId().replace(/-/g, '');
                    context.workbook.settings.add(key(cid, did), meta); await context.sync();
                    var sheet = context.workbook.worksheets.add(name);
                    sheet.load('id'); await context.sync();
                    meta.pending_repair.worksheet_id = sheet.id;
                    context.workbook.settings.add(key(cid, did), meta);
                    sheet.getRange('A1').numberFormat = [['@']];
                    sheet.getRange('A1').values = [["'" + filename]];
                    sheet.getRange('A2').values = [['표 안에서 수정·추가·행 삭제 후 추가 기능의 수정 내용 반영을 누르세요.']];
                    var grid = [headers[kind]].concat(data), range = sheet.getRangeByIndexes(3, 0, grid.length, headers[kind].length);
                    range.numberFormat = grid.map(function (row) { return row.map(function () { return '@'; }); });
                    range.values = grid.map(function (row) { return row.map(function (value) { return value ? "'" + value : ''; }); });
                    var table = sheet.tables.add(range, true);
                    if (!replacement) table.name = meta.pending_repair.table_name;
                    sheet.load('id,name'); table.load('id'); table.columns.load('items/id,items/index');
                    range.format.columnWidth = 120; range.format.wrapText = true;
                    sheet.getRange(kind === 'item' ? 'D:D' : 'B:B').format.columnWidth = 280;
                    sheet.freezePanes.freezeRows(4);
                    await context.sync();
                    stage = 'save';
                    var created = createdEntry(kind, sheet, table);
                    if (replacement) meta.entries[missing.get(kind)] = created;
                    else meta.entries.push(created);
                    delete meta.pending_repair;
                    context.workbook.settings.add(key(cid, did), meta); await context.sync();
                    if (replacement) restored.push(kindNames[kind]);
                } catch (error) {
                    if (stage === 'save') throw error;
                    throw new Error(kindNames[kind] + ' 검토 시트 작성이 완료되지 않았어요. ‘' + name + '’ 시트가 남아 있을 수 있어요. Excel에서 시트와 연결 상태를 확인한 뒤 다시 시도해 주세요. ' + error.message, {cause: error});
                }
            }
            if (meta.entries.length) {
                stage = 'activate'; kind = meta.entries[0].kind;
                context.workbook.worksheets.getItem(meta.entries[0].worksheet_id).activate();
                await context.sync();
            }
            return Object.assign({restored: restored}, meta);
        }).catch(function (error) {
            throw Object.assign(new Error(error.message), {stage: stage, kind: kind, cause: error.cause || error});
        });
    }
    async function read(cid, did) {
        requireExcel();
        return Excel.run(async function (context) {
            var meta = await metadata(context, cid, did);
            if (!meta || !meta.entries.length) return null;
            var rows = [];
            for (var entry of meta.entries) {
                var snapshot = await tableSnapshot(context, entry);
                rows = rows.concat(parse(entry.kind, snapshot.values.map(function (row) { return snapshot.column_order.map(function (index) { return row[index]; }); }), snapshot.legacy, meta.baseline));
            }
            return {rows: rows, baseline: meta.baseline};
        });
    }
    function columnOrder(table, entry) {
        return entry.column_ids.map(function (id) {
            var column = table.columns.items.find(function (item) { return String(item.id) === id; });
            if (!column) throw new Error('검토 표에서 연결된 열이 삭제됐어요. 열 삭제를 되돌린 뒤 다시 반영해 주세요. 열 이름과 순서는 바꿀 수 있어요.');
            return column.index;
        });
    }
    async function tableSnapshot(context, entry) {
        var table = context.workbook.worksheets.getItem(entry.worksheet_id).tables.getItem(entry.table_id);
        var header = table.getHeaderRowRange(), count = table.rows.getCount();
        header.load('values'); table.columns.load('items/id,items/index'); await context.sync();
        var snapshot = {worksheet_id: entry.worksheet_id, table_id: entry.table_id, kind: entry.kind, legacy: !!entry.legacy,
            column_order: columnOrder(table, entry), headers: header.values[0], values: []};
        if (!count.value) return snapshot;
        var body = table.getDataBodyRange();
        body.load('rowIndex,columnIndex,rowCount,columnCount'); await context.sync();
        body.load('values,formulas'); await context.sync();
        if (body.formulas.some(function (row) { return row.some(function (v) { return typeof v === 'string' && v[0] === '='; }); })) throw new Error('검토 표에는 수식 대신 값을 입력하세요.');
        snapshot.row_start = body.rowIndex; snapshot.column_start = body.columnIndex; snapshot.values = body.values;
        return snapshot;
    }
    async function preprocessTargets(cid, did) {
        requireExcel();
        return Excel.run(async function (context) {
            var meta = await metadata(context, cid, did);
            if (!meta) throw new Error('먼저 검토 시트를 열어 주세요.');
            var targets = [];
            for (var entry of meta.entries) {
                var snapshot = await tableSnapshot(context, entry);
                targets = targets.concat(snapshot.headers.map(function (header, index) {
                    return {table_id: entry.table_id, column_index: index, kind: entry.kind,
                        label: (meta.entries.length > 1 ? {supplier: '거래처', item: '품목', other: '기타'}[entry.kind] + ' · ' : '') + header};
                }));
            }
            return targets;
        });
    }
    async function preprocessSnapshot(context, cid, did, target) {
        var meta = await metadata(context, cid, did);
        var entry = meta && meta.entries.find(function (item) { return item.table_id === target.table_id; });
        if (!entry || !Number.isInteger(target.column_index) || target.column_index < 0) throw new Error('이 PDF 검토 표의 열을 다시 선택하세요.');
        var snapshot = await tableSnapshot(context, entry);
        if (target.column_index >= snapshot.headers.length) throw new Error('이 PDF 검토 표의 열을 다시 선택하세요.');
        if (!snapshot.values.length) throw new Error('검토 표에 처리할 행이 없어요.');
        snapshot.column_index = target.column_index;
        return snapshot;
    }
    async function readPreprocess(cid, did, target) {
        requireExcel();
        return Excel.run(function (context) { return preprocessSnapshot(context, cid, did, target); });
    }
    async function writePreprocess(cid, did, snapshot, values) {
        requireExcel();
        if (!Array.isArray(values) || values.length !== snapshot.values.length || values.some(function (v) { return typeof v !== 'string' || v.length > 32767; })) throw new Error('전처리 결과의 행 수나 값이 올바르지 않아요.');
        return Excel.run(async function (context) {
            var current = await preprocessSnapshot(context, cid, did, snapshot);
            if (JSON.stringify(current) !== JSON.stringify(snapshot)) throw new Error('미리보기 이후 검토 표가 바뀌었어요. 변경 내용을 다시 확인해 주세요.');
            var column = context.workbook.worksheets.getItem(snapshot.worksheet_id).getRangeByIndexes(
                snapshot.row_start, snapshot.column_start + snapshot.column_index, values.length, 1);
            try {
                column.numberFormat = values.map(function () { return ['@']; });
                column.values = values.map(function (value) { return [value ? "'" + value : '']; });
                await context.sync();
            } catch (error) {
                throw new Error('검토 시트 적용을 완료했는지 확인하지 못했어요. 셀을 확인하고 새 미리보기로 진행해 주세요. ' + error.message);
            }
        });
    }
    async function sheetContext(cid, did) {
        requireExcel();
        return Excel.run(async function (context) {
            var meta = await storedMetadata(context, cid, did);
            if (!meta) return [];
            var entries = meta.entries.map(function (entry) {
                var sheet = context.workbook.worksheets.getItemOrNullObject(entry.worksheet_id);
                sheet.load('id,name'); return {entry: entry, sheet: sheet};
            });
            await context.sync();
            return entries.filter(function (link) { return !link.sheet.isNullObject && link.sheet.id === link.entry.worksheet_id; }).map(function (link) {
                return {document_id: did, kind: link.entry.kind, sheet_name: link.sheet.name};
            });
        });
    }
    async function markSaved(cid, did, rows) {
        requireExcel();
        await Excel.run(async function (context) {
            var meta = await metadata(context, cid, did);
            if (!meta) throw new Error('검토 시트 정보를 찾을 수 없어요.');
            if (!meta.original_rows) meta.original_rows = meta.baseline;
            meta.baseline = rows;
            context.workbook.settings.add(key(cid, did), meta); await context.sync();
        });
    }
    window.investigationSheet = {context: sheetContext, ensure: ensure, isReady: isReady, read: read, markSaved: markSaved, canonical: canonical, parse: parse, values: values,
        preprocessTargets: preprocessTargets, readPreprocess: readPreprocess, writePreprocess: writePreprocess};
})();
