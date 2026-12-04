"""선정된 조합을 입력 예산에 맞게 검토하고 제안을 종합·근거 확인한다."""
from services.errors import ModelProcessingError, EVIDENCE_ERROR
from services.workspace import summarize_row_scopes
from models.structured import ask, available_bytes, batches, byte_size
from services.recommendation.selection import top_combinations
from services.recommendation.schemas import AdviceRequest, Review


def check_evidence(review: Review, allowed: set[int]):
    for finding in review.findings:
        if not set(finding.excel_rows) <= allowed:
            raise ModelProcessingError(EVIDENCE_ERROR)


def review_parts(prompt, base, columns, rows, proposals=None):
    """선정 후 분할하며, 검증 근거도 함께 담을 수 없으면 범위를 표시해 나눈다."""
    context = {**base, "columns": columns,
               "selection": {**base["selection"], "group_column_ids": [column["column_id"] for column in columns]},
               "partial_columns": len(columns) != len(base["selection"]["group_column_ids"])}
    if proposals is not None:
        context["proposals"] = proposals
        supplied = {row["excel_row"] for row in rows}
        context["partial_rows"] = any(
            not set(finding["excel_rows"]) <= supplied for finding in proposals)
    try:
        limit = available_bytes(prompt, context, Review)
    except ModelProcessingError:
        limit = 0
    needed = byte_size(rows) if proposals is not None else max(byte_size([row]) + 1 for row in rows)
    if needed <= limit:
        for part in ([rows] if proposals is not None else batches(rows, limit)):
            yield {**context, "rows": part}
    elif proposals is not None and len(proposals) > 1:
        middle = len(proposals) // 2
        for part in (proposals[:middle], proposals[middle:]):
            evidence = {number for finding in part for number in finding["excel_rows"]}
            yield from review_parts(prompt, base, columns,
                                    [row for row in rows if row["excel_row"] in evidence], part)
    elif len(columns) > 1:
        middle = len(columns) // 2
        for start, end in ((0, middle), (middle, len(columns))):
            yield from review_parts(prompt, base, columns[start:end],
                                    [{**row, "values": row["values"][start:end]} for row in rows], proposals)
    elif proposals is not None and len(rows) > 1:
        middle = len(rows) // 2
        for part in (rows[:middle], rows[middle:]):
            yield from review_parts(prompt, base, columns, part, proposals)
    else:
        raise ModelProcessingError("한 열의 값·설명과 요청이 분석 입력 예산을 초과했습니다. 데이터를 생략하지 않았습니다.")


async def generate_advice(runtime, question: str, workspace: dict, data: AdviceRequest, progress=None):
    model = runtime.advice_model
    if model is None:
        raise ModelProcessingError("조언용 모델이 설정되지 않았습니다.")
    prompt = runtime.recommendation_prompt
    by_id = {str(column["column_id"]): column for column in workspace["columns"]}
    columns = [by_id[column_id] for column_id in data.column_ids]
    rows, selection = top_combinations(data, columns)
    by_row = {row["excel_row"]: row for row in rows}
    base = {"question": question, "selection": selection}
    if workspace.get("row_filter"):
        base["row_filter"] = summarize_row_scopes(workspace["row_filter"])

    merge_base = {**base, "selection": {key: value for key, value in selection.items() if key != "group_column_ids"}}

    async def merge_reports(reports):
        while len(reports) > 1:
            if progress:
                progress("검토 결과를 통합하고 있습니다…")
            parts = list(batches(reports, available_bytes(prompt, merge_base, Review)))
            if len(parts) == len(reports):
                raise ModelProcessingError("검토 결과를 통합할 입력 공간이 부족합니다.")
            merged = []
            for part in parts:
                allowed = {number for report in part for finding in report["findings"]
                           for number in finding["excel_rows"]}
                review = await ask(model, prompt, "merge", {**merge_base, "reviews": part}, Review)
                check_evidence(review, allowed)
                if review.findings:
                    merged.append(review.model_dump())
            reports = merged
        return Review.model_validate(reports[0]) if reports else Review()

    reports = []
    parts = list(review_parts(prompt, base, columns, rows))
    for index, part in enumerate(parts, 1):
        if progress:
            progress(f"1/2 · 빈도 상위 {len(rows)}개 조합 분석 중 · {index}/{len(parts)}묶음…")
        review = await ask(model, prompt, "scan", part, Review)
        check_evidence(review, {row["excel_row"] for row in part["rows"]})
        if review.findings:
            reports.append(review.model_dump())

    final = await merge_reports(reports)
    verified = []
    if final.findings:
        evidence_ids = dict.fromkeys(number for finding in final.findings for number in finding.excel_rows)
        if progress:
            progress(f"2/2 · 제안 {len(final.findings)}개 전체를 근거와 대조해 검증하고 있습니다…")
        for part in review_parts(prompt, base, columns, [by_row[number] for number in evidence_ids],
                                 [finding.model_dump() for finding in final.findings]):
            result = await ask(model, prompt, "verify", part, Review)
            check_evidence(result, {row["excel_row"] for row in part["rows"]})
            if result.findings:
                verified.append(result.model_dump())
    checked = (await merge_reports(verified)).findings

    names = ", ".join(column["header"] for column in columns)
    lines = [
        f"분석 대상: {names}",
        f"분석 범위 {data.row_count:,}행을 대문자로 변환해 대상 열 조합별로 집계하고, "
        f"전체 {selection['total_combinations']:,}개 고유 조합 중 빈도 상위 {len(rows):,}개를 검토했습니다.\n"
        f"선정 조합에 해당하는 원본은 {selection['represented_rows']:,}행입니다.",
        "아래는 우선 확인할 제안이며 모든 행 쌍의 비교 결과는 아닙니다. 셀은 변경하지 않았습니다.",
    ]
    if len(parts) > 1:
        lines.append(f"선정 조합의 값과 열 설명을 {len(parts)}묶음으로 나눠 검토하고 종합했습니다. "
                     "서로 다른 묶음의 값 관계는 직접 비교하지 못할 수 있습니다.")
    if not checked:
        lines.append("원본 근거를 확인한 추가 전처리·그룹화 제안을 확정하지 못했습니다.")
    for index, finding in enumerate(checked, 1):
        numbers = ", ".join(map(str, dict.fromkeys(finding.excel_rows)))
        lines.append(f"{index}. {finding.advice}\n근거: 현재 작업 시트의 {numbers}행")
    return "\n\n".join(lines)
