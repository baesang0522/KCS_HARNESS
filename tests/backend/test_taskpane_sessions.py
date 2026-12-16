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

    def prepare(self, kind, headers, cid, jid=None):
        jid = jid or str(uuid4())
        source = dict(**self.scope, conversation_id=cid, workspace_id=str(uuid4()), row_start=1, row_count=1)
        if kind == "operation":
            self.call("POST", "/operation-jobs", headers, json=dict(
                **source, operation_job_id=jid, task_type="investigation",
                operation=dict(kind="preprocess", column_ids=["in"], rules=[dict(operation="trim")])))
            base = f"/operation-jobs/{jid}"
            params = {"conversation_id": cid}
            self.call("POST", base+"/preview", headers, params=params,
                      json=dict(selected_count=1, rows=[dict(excel_row=2, values=[" x "])]))
            self.call("POST", base+"/status", headers, params=params, json=dict(status="PREVIEW_READY"))
            return jid, base+"/apply", dict(params=params, json=dict(mode="new", anchor="in", name="결과"))

        self.call("POST", "/formula-jobs", headers, json=dict(
            **source, formula_job_id=jid, task_type="formula", workspace_task_type="investigation",
            instruction="두 배", sheet_name="Sheet1", address="Sheet1!A2", column_start=0, column_count=1,
            input_columns=[dict(column_id="in", column_index=0, header="입력", role="reference")],
            samples=[dict(cells=["1"])]))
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

                next_cid = self.conversation(a)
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
                self.call("POST", next_apply, a, **next_kwargs)
