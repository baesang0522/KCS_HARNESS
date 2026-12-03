"""조언에 사용할 조합의 집계·선정."""
from services.recommendation.schemas import AdviceRequest, TOP_COMBINATIONS


def top_combinations(data: AdviceRequest, columns: list[dict]) -> tuple[list[dict], dict]:
    if data.column_ids != [str(column["column_id"]) for column in columns]:
        raise ValueError("집계 대상 열과 데이터가 일치하지 않습니다.")
    if data.selection is not None:
        return [
            {"excel_row": row.excel_row, "values": [value.upper() for value in row.values], "count": row.count}
            for row in data.rows
        ], data.selection.model_dump()

    groups = {}
    for row in data.rows:
        key = tuple(value.upper() for value in row.values)
        if key not in groups:
            groups[key] = {"row": row, "count": 0}
        if row.excel_row < groups[key]["row"].excel_row:
            groups[key]["row"] = row
        groups[key]["count"] += 1

    selected = sorted(groups.values(), key=lambda item: (-item["count"], item["row"].excel_row))[:TOP_COMBINATIONS]
    rows = [
        {"excel_row": item["row"].excel_row,
         "values": [value.upper() for value in item["row"].values],
         "count": item["count"]}
        for item in selected
    ]
    return rows, {
        "mode": "uppercase_top_combinations",
        "group_column_ids": data.column_ids,
        "total_rows": data.row_count,
        "total_combinations": len(groups),
        "selected_combinations": len(rows),
        "represented_rows": sum(row["count"] for row in rows),
    }
