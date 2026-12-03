"use strict";
(function () {
    var table = window.workspaceTable;
    var batchSize = table.batchSize, layout = table.layout;
    var chunk = table.chunk, selectedColumns = table.selectedColumns;
    async function readAdvice(workspace, target, ids, progress, cancelled) {
        window.workspaceSheet.requireExcel("1.9");
        return Excel.run(async function (context) {
            var info = await layout(context, workspace);
            if (info.stamp !== target.stamp) throw new Error("작업 표가 바뀌었습니다. 다시 요청하세요.");
            if (target.row_count < 1 || target.row_count > 400000 || target.row_start < info.body.rowIndex ||
                target.row_start + target.row_count > info.body.rowIndex + info.body.rowCount) {
                throw new Error("현재 행 범위를 다시 선택하세요.");
            }
            if (!ids.length || new Set(ids).size !== ids.length || ids.some(function (id) {
                return id === String(workspace.source_row_column_id) || !workspace.columns.some(function (column) { return String(column.column_id) === id; });
            })) throw new Error("분석 대상 열이 올바르지 않습니다.");
            var columns = selectedColumns(info, ids);
            var groups = new Map(), matchedCount = 0, seen = new Set();
            var filter = workspace.row_filter || null;
            var filterIds = window.operationsSheet.filterColumns(filter);
            var filterColumns = selectedColumns(info, filterIds), accepts = window.operationsSheet.compileFilter(filter);
            for (var offset = 0; offset < target.row_count; offset += batchSize) {
                cancelled();
                var count = Math.min(batchSize, target.row_count - offset);
                var part = await chunk(context, info, target.row_start + offset, count, columns.concat(filterColumns));
                part.forEach(function (row) {
                    if (!Number.isSafeInteger(row.identity) || row.identity < 1 || seen.has(row.identity)) throw new Error("원본 행 식별값이 없거나 중복되었습니다.");
                    seen.add(row.identity);
                    if (!accepts(function (id) { return row.values[ids.length + filterIds.indexOf(id)]; }, row.identity)) return;
                    row.values = row.values.slice(0, ids.length); matchedCount++;
                    var key = JSON.stringify(row.values.map(function (value) { return value.toUpperCase(); }));
                    var group = groups.get(key);
                    if (group) group.count++;
                    else groups.set(key, {key: key, excel_row: row.excel_row, identity: row.identity, count: 1});
                });
                progress("전체 조합 빈도 집계", offset + count, target.row_count);
            }
            cancelled();
            if (!matchedCount) throw new Error("조건에 맞는 행이 없습니다.");
            var selected = Array.from(groups.values()).sort(function (a, b) {
                return b.count - a.count || a.excel_row - b.excel_row;
            }).slice(0, 100);
            var totalCombinations = groups.size;
            groups.clear();
            var rows = [];
            for (var index = 0; index < selected.length; index++) {
                cancelled();
                var group = selected[index];
                var row = (await chunk(context, info, group.excel_row - 1, 1, columns.concat(filterColumns)))[0];
                if (row.identity !== group.identity || !accepts(function (id) { return row.values[ids.length + filterIds.indexOf(id)]; }, row.identity)) {
                    throw new Error("집계 중 대표 행이나 조건이 바뀌었습니다. 다시 요청하세요.");
                }
                var values = row.values.slice(0, ids.length).map(function (value) { return value.toUpperCase(); });
                var key = JSON.stringify(values);
                if (key !== group.key) throw new Error("집계 중 대표 행의 값이 바뀌었습니다. 다시 요청하세요.");
                rows.push({excel_row: row.excel_row, values: values, count: group.count});
                progress("상위 조합 확인", index + 1, selected.length);
            }
            cancelled();
            if ((await layout(context, workspace)).stamp !== info.stamp) throw new Error("읽는 동안 표 구성이 바뀌었습니다.");
            return {rows: rows, selection: {
                mode: "uppercase_top_combinations", group_column_ids: ids,
                total_rows: matchedCount, total_combinations: totalCombinations,
                selected_combinations: rows.length,
                represented_rows: rows.reduce(function (sum, row) { return sum + row.count; }, 0)
            }};
        });
    }
    window.recommendationSheet = {readAdvice: readAdvice};
})();
