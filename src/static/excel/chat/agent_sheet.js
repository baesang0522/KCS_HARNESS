"use strict";
(function () {
    // A workspace sample cannot establish that unsampled supplier rows stayed unchanged.
    window.watchSupplierSheet = async function (workspace) {
        var events = [], edits = [];
        function invalidate() { edits = null; }
        async function finish() {
            if (!events.length) return null;
            try {
                return await Excel.run(events[0].context, async function (context) {
                    context.runtime.load("enableEvents");
                    events.forEach(function (event) { event.remove(); });
                    await context.sync();
                    return context.runtime.enableEvents ? edits : null;
                });
            } catch (_) { return null; }
        }
        try {
            await Excel.run(async function (context) {
                var sheet = context.workbook.worksheets.getItem(workspace.worksheet_id);
                context.runtime.load("enableEvents");
                await context.sync();
                if (!context.runtime.enableEvents) return;
                function edited(event, format) {
                    if (!edits || event.triggerSource === "ThisLocalAddin") return;
                    var range = /^\$?([A-Z]+)\$?(\d+)(?::\$?([A-Z]+)\$?(\d+))?$/.exec(event.address);
                    if (!range || event.changeType && event.changeType !== "RangeEdited") return invalidate();
                    var first = +range[2], last = +(range[4] || range[2]);
                    if (first > last || !first) return invalidate();
                    if (last <= workspace.row_start || first > workspace.row_start + workspace.row_count) return;
                    function index(letters) {
                        return Array.from(letters).reduce(function (n, c) { return n * 26 + c.charCodeAt(0) - 64; }, 0) - 1;
                    }
                    var left = index(range[1]), right = index(range[3] || range[1]);
                    if (left > right) return invalidate();
                    edits.push({first: first, last: last, left: left, right: right, format: format && event.source !== "Remote"});
                }
                events.push(sheet.onChanged.add(function (event) { edited(event, false); }));
                events.push(sheet.onFormatChanged.add(function (event) { edited(event, true); }));
                events.push(sheet.onCalculated.add(invalidate));
                events.push(sheet.onRowSorted.add(invalidate));
                events.push(sheet.onColumnSorted.add(invalidate));
                await context.sync();
            });
        } catch (_) { invalidate(); }
        return finish;
    };

    function supplierCheck(edits, identity, columns, input, outputs, writes, target) {
        if (!edits) return "all";
        var check = "none", writtenRows;
        for (var edit of edits) {
            function touches(column) { return column.column_index >= edit.left && column.column_index <= edit.right; }
            if (touches(identity)) return "all";
            var affected = columns.filter(touches);
            if (!affected.length) continue;
            if (!writes || affected.some(function (column) {
                var id = String(column.column_id);
                return id === input || !outputs.includes(id);
            })) return "all";
            // Only contiguous runs actually written as text can account for result formatting.
            if (!writtenRows) writtenRows = new Map(writes.rows.map(function (row, i) { return [row.excel_row, i]; }));
            var first = Math.max(edit.first, target.row_start + 1), last = Math.min(edit.last, target.row_start + target.row_count);
            if (!writtenRows.has(first) || writtenRows.get(last) - writtenRows.get(first) !== last - first) return "all";
            if (!edit.format) check = "outputs";
        }
        return check;
    }

    // Missing events, recalculation and unattributed writes require checking the displayed values.
    window.sameSupplierData = async function (outcome, observation, edits) {
        if (edits && !edits.length) return true;
        var snapshot = outcome.supplierSnapshot, writes = outcome.supplierWrites;
        var table = window.workspaceTable, sheet = window.operationsSheet;
        var filterIds = Array.from(new Set(sheet.filterColumns(snapshot.row_filter).concat(sheet.filterColumns(snapshot.condition))));
        var accepts = sheet.compileFilter(snapshot.row_filter), condition = sheet.compileFilter(snapshot.condition);
        var outputs = writes ? observation.result.result_column_ids :
            snapshot.output_column_ids || (snapshot.output_column_id ? [snapshot.output_column_id] : []);
        var input = String(snapshot.columns[0].column_id);
        var ids = Array.from(new Set([input].concat(filterIds, outputs)));
        return Excel.run(async function (context) {
            var info = await table.layout(context, snapshot.workspace), columns = table.selectedColumns(info, ids);
            var index = 0, written = 0, target = snapshot.target;
            // Resolve addresses after apply because inserted columns can shift the input and filters.
            var check = supplierCheck(edits, info.identity, columns, input, outputs, writes, target);
            if (check === "none") return true;
            if (check === "outputs") {
                ids = outputs;
                columns = table.selectedColumns(info, ids);
            }
            for (var offset = 0; offset < target.row_count; offset += table.batchSize) {
                var part = await table.chunk(context, info, target.row_start + offset,
                    Math.min(table.batchSize, target.row_count - offset), columns);
                for (var row of part) {
                    var previous = snapshot.rows[index];
                    function value(id) { return row.values[ids.indexOf(id)]; }
                    if (!previous || previous.excel_row !== row.excel_row) {
                        if (check === "all" && accepts(value, row.identity) && condition(value, row.identity)) return false;
                        continue;
                    }
                    if (previous.identity !== row.identity || check === "all" && previous.values[0] !== value(input)) return false;
                    var saved = writes && writes.rows[written] === previous ? writes.values[written++] : null;
                    var expected = saved || previous.destinations || [previous.destination];
                    if (outputs.some(function (id, i) { return value(id) !== expected[i]; })) return false;
                    var scope = snapshot.scope_rows[index++];
                    if (check === "all" && filterIds.some(function (id, i) {
                        return !outputs.includes(id) && value(id) !== scope.filter_values[i];
                    })) return false;
                }
            }
            return index === snapshot.rows.length && (await table.layout(context, snapshot.workspace)).stamp === info.stamp;
        });
    };

    window.readAgentData = async function (getInput, expected, spec, progress, check) {
        var sheet = window.operationsSheet;
        async function read() {
            check();
            var current = await getInput();
            var work = current.workspace, target = current.target;
            if (["workspace_id", "worksheet_id", "table_id", "task_type"].some(function (key) {
                return String(work[key]) !== String(expected[key]);
            }) || target.row_count !== expected.row_count || expected.row_start != null && target.row_start !== expected.row_start ||
                sheet.filterKey(work.row_filter) !== sheet.filterKey(expected.row_filter)) {
                throw new Error("작업표나 현재 범위가 바뀌었습니다. 최신 상태로 다시 요청하세요.");
            }
            return sheet.read(work, target, spec.column_ids, progress, check, null, null, null, spec.condition, true);
        }
        var snapshot = await read();
        async function verify() {
            var latest = await read();
            if (snapshot.stamp !== latest.stamp || JSON.stringify(snapshot.rows) !== JSON.stringify(latest.rows) ||
                JSON.stringify(snapshot.scope_rows) !== JSON.stringify(latest.scope_rows)) {
                throw new Error("읽은 뒤 입력값·행 순서·표 구성이 바뀌었습니다. 최신 값으로 다시 확인하세요.");
            }
            check();
        }
        await verify();
        return {rows: snapshot.rows.map(function (row) {
            return {identity: row.identity, excel_row: row.excel_row, values: row.values};
        }), verify: verify};
    };
})();
