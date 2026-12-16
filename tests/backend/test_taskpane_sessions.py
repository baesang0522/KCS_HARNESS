import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from main import app
from services.formula.schemas import FormulaPlan


class TaskpaneSessionTests(unittest.TestCase):
    scope = {"worksheet_id": "sheet", "table_id": "table"}
    evidence = {
        **scope, "identity_column_id": "id",
        "blocks": [dict(row_start=1, row_count=1, column_start=1, column_id="out",
                        before="a"*64, expected="b"*64, identities="c"*64)],
    }
    observed = dict(values=["b"*64], identities=["c"*64], formulas=[False])

    def setUp(self):
        self.enterContext(patch("main.create_runtime"))
        self.client = self.enterContext(TestClient(app))

    def call(self, method, path, headers, *, status=200, **kwargs):
        response = self.client.request(method, path, headers=headers, **kwargs)
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def session(self):
        return {"X-Session-ID": self.call("POST", "/sessions", {})["session_id"]}

    def conversation(self, headers):
        return self.call("POST", "/conversations", headers)["conversation_id"]

    def payload(self, kind, cid, jid):
        source = dict(**self.scope, conversation_id=cid, workspace_id=str(uuid4()), row_start=1, row_count=1)
        if kind == "operation":
            return dict(**source, operation_job_id=jid, task_type="investigation",
                        operation=dict(kind="preprocess", column_ids=["in"], rules=[dict(operation="trim")]))
        return dict(**source, formula_job_id=jid, task_type="formula", workspace_task_type="investigation",
                    instruction="두 배", sheet_name="Sheet1", address="Sheet1!A2", column_start=0, column_count=1,
                    input_columns=[dict(column_id="in", column_index=0, header="입력", role="reference")],
                    samples=[dict(cells=["1"])])

    def prepare(self, kind, headers, cid, jid=None):
        jid = jid or str(uuid4())
        self.call("POST", f"/{kind}-jobs", headers, json=self.payload(kind, cid, jid))
        if kind == "operation":
            base = f"/operation-jobs/{jid}"
            params = {"conversation_id": cid}
            self.call("POST", base+"/preview", headers, params=params,
                      json=dict(selected_count=1, rows=[dict(excel_row=2, values=[" x "])]))
            self.call("POST", base+"/status", headers, params=params, json=dict(status="PREVIEW_READY"))
            return jid, base+"/apply", dict(params=params, json=dict(mode="new", anchor="in", name="결과"))

        plan = FormulaPlan(version=1, summary="두 배", actions=[
            dict(target_range="B2:B2", anchor_cell="B2", formula="=A2*2", mode="fill_down")])
        with patch("services.formula.service.generate_formula_plan", return_value=plan):
            preview = self.call("POST", f"/formula-jobs/{jid}/analyze", headers)["preview"]
        return jid, f"/formula-jobs/{jid}/previews/{preview['preview_id']}/approve", {}

    def test_session_required(self):
        for headers in ({}, {"X-Session-ID": str(uuid4())}):
            with self.subTest(headers=headers):
                self.call("POST", "/conversations", headers, status=401)

    def test_isolation_and_same_session_recovery(self):
        for kind in ("operation", "formula"):
            with self.subTest(kind=kind):
                a, b = self.session(), self.session()
                self.assertNotEqual(a, b)
                cid, other = self.conversation(a), self.conversation(b)
                jid, apply, kwargs = self.prepare(kind, a, cid)
                self.call("POST", apply, a, **kwargs)
                recovery = f"/write-recovery/{kind}/{jid}"
                origin = {"conversation_id": cid}
                self.call("PUT", recovery+"/evidence", a, params=origin, json=self.evidence)
                if kind == "operation":
                    self.call("POST", f"/operation-jobs/{jid}/status", a, params=origin,
                              json=dict(status="UNKNOWN", error_message="확인 필요"))

                self.call("GET", f"/conversations/{cid}", b, status=404)
                self.call("POST", apply, b, status=404, **kwargs)
                if kind == "formula":
                    self.call("GET", f"/formula-jobs/{jid}", b, status=404)
                for params in (origin, {"conversation_id": other}):
                    self.call("PUT", recovery+"/evidence", b, params=params, json=self.evidence, status=404)
                    self.call("POST", recovery+"/check", b, params=params, json=self.observed, status=404)
                self.assertEqual(self.call("GET", "/write-recovery", b,
                                           params=dict(**self.scope, conversation_id=other, job_id=jid)), [])
                _, other_apply, other_kwargs = self.prepare(kind, b, other, jid)
                self.call("POST", other_apply, b, **other_kwargs)

                second_scope = dict(worksheet_id="sheet-2", table_id="table-2")
                with patch.object(self, "scope", second_scope):
                    second_cid = self.conversation(a)
                    second, apply_second, kwargs_second = self.prepare("operation", a, second_cid)
                    self.call("POST", apply_second, a, **kwargs_second)
                    self.call("POST", f"/operation-jobs/{second}/status", a,
                              params={"conversation_id": second_cid},
                              json=dict(status="APPLIED", result_column_ids=["out"]))

                next_cid = self.conversation(a)
                detached = dict(conversation_id=next_cid, all_workspaces=True)
                for query in (detached, dict(detached, job_id=jid), dict(second_scope, conversation_id=next_cid, job_id=jid)):
                    self.assertEqual([j["job_id"] for j in self.call("GET", "/write-recovery", a, params=query)], [jid])
                visible = self.call("GET", "/write-recovery", b, params=dict(
                    conversation_id=other, all_workspaces=True, job_id=second))
                self.assertEqual([(job["job_id"], job["conversation_id"]) for job in visible], [(jid, other)])
                params = dict(**self.scope, conversation_id=next_cid)
                pending = self.call("GET", "/write-recovery", a, params=params)
                self.assertEqual([(j["job_id"], j["status"], j["checks"]) for j in pending],
                                 [(jid, "UNKNOWN" if kind == "operation" else "APPLYING", [])])
                next_kind = "formula" if kind == "operation" else "operation"
                _, next_apply, next_kwargs = self.prepare(next_kind, a, next_cid, jid)
                self.call("POST", next_apply, a, status=409, **next_kwargs)
                recovered = self.call("POST", recovery+"/check", a, params=origin, json=self.observed)
                self.assertEqual(recovered["status"], "APPLIED")
                self.assertEqual(self.call("POST", recovery+"/check", a, params=origin, json=self.observed), recovered)
                self.assertEqual(self.call("GET", "/write-recovery", a, params=params), [])
                self.assertEqual(self.call("GET", "/write-recovery", a, params=detached), [])
                terminal = self.call("GET", "/write-recovery", a, params=dict(detached, job_id=jid))
                self.assertEqual([(job["job_id"], job["status"]) for job in terminal], [(jid, "APPLIED")])
                self.call("POST", next_apply, a, **next_kwargs)

    def test_conversation_capacity_across_sessions(self):
        windows = [self.session(), self.session()]
        for index in range(100):
            self.conversation(windows[index % 2])
        response = self.call("POST", "/conversations", self.session(), status=409)
        self.assertEqual(response["detail"], "개발용 대화 개수 제한에 도달했습니다.")

    def test_job_capacity_across_sessions_and_replay(self):
        windows = [self.session(), self.session()]
        conversations = [self.conversation(window) for window in windows]
        for kind, message in (("operation", "서버의 정제 실행 기록 100개 제한에 도달했습니다."),
                              ("formula", "개발용 작업 수 제한에 도달했습니다.")):
            with self.subTest(kind=kind):
                path = f"/{kind}-jobs"
                for index in range(100):
                    owner = index % 2
                    payload = self.payload(kind, conversations[owner], str(uuid4()))
                    receipt = self.call("POST", path, windows[owner], json=payload)
                self.assertEqual(self.call("POST", path, windows[owner], json=payload), receipt)
                fresh = dict(payload, **{kind + "_job_id": str(uuid4())})
                self.assertEqual(self.call("POST", path, windows[owner], json=fresh, status=409)["detail"], message)
