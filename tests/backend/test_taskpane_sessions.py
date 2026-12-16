import asyncio
import gc
import json
import unittest
from unittest.mock import patch
from uuid import uuid4
from weakref import ref

import httpx
from fastapi.testclient import TestClient

from agents.request_router import RequestDecision
from main import app
from services.documents.schemas import DocumentPage
from services.errors import INTERNAL_ERROR
from services.formula.schemas import FormulaPlan

DAY = 24 * 60 * 60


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

    def unconfirmed_write(self, kind, headers, cid):
        jid, apply, kwargs = self.prepare(kind, headers, cid)
        self.call("POST", apply, headers, **kwargs)
        origin = {"conversation_id": cid}
        self.call("PUT", f"/write-recovery/{kind}/{jid}/evidence", headers,
                  params=origin, json=self.evidence)
        if kind == "operation":
            self.call("POST", f"/operation-jobs/{jid}/status", headers, params=origin,
                      json=dict(status="UNKNOWN", error_message="확인 필요"))
        return jid, apply, kwargs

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
                jid, apply, kwargs = self.unconfirmed_write(kind, a, cid)
                recovery = f"/write-recovery/{kind}/{jid}"
                origin = {"conversation_id": cid}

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

    def test_101st_conversation_in_another_session(self):
        windows = [self.session(), self.session()]
        for index in range(100):
            self.conversation(windows[index % 2])
        other = self.session()
        cid = self.conversation(other)
        self.assertEqual(self.call("GET", f"/conversations/{cid}", other)["conversation_id"], cid)

    def test_101st_job_in_another_session_and_replay(self):
        windows = [self.session(), self.session()]
        conversations = [self.conversation(window) for window in windows]
        for kind in ("operation", "formula"):
            with self.subTest(kind=kind):
                path = f"/{kind}-jobs"
                for index in range(100):
                    owner = index % 2
                    payload = self.payload(kind, conversations[owner], str(uuid4()))
                    receipt = self.call("POST", path, windows[owner], json=payload)
                self.assertEqual(self.call("POST", path, windows[owner], json=payload), receipt)
                other = self.session()
                fresh = self.payload(kind, self.conversation(other), str(uuid4()))
                created = self.call("POST", path, other, json=fresh)
                self.assertEqual(created["status"], "CREATED")
                self.assertEqual(self.call("POST", path, other, json=fresh), created)

    @patch("api.sessions.monotonic", return_value=0)
    def test_idle_boundary_and_repeated_cleanup(self, clock):
        older = self.session()
        clock.return_value = 1
        exact = self.session()
        clock.return_value = 2
        active = self.session()
        cid = self.conversation(active)
        jid, _, _ = self.unconfirmed_write("formula", active, cid)
        clock.return_value = DAY + 1
        self.session()
        self.session()
        for expired in (older, exact):
            error = self.call("POST", "/conversations", expired, status=401)
            self.assertIn("새로고침", error["detail"])
        self.assertEqual(self.call("GET", f"/formula-jobs/{jid}", active)["status"], "APPLYING")
        clock.return_value += DAY - 1
        self.session()
        self.call("GET", f"/conversations/{cid}", active)

    @patch("api.sessions.monotonic", return_value=0)
    def test_failed_request_refreshes_activity_until_next_cleanup(self, clock):
        headers = self.session()
        clock.return_value = DAY + 1
        self.call("GET", f"/conversations/{uuid4()}", headers, status=404)
        clock.return_value += DAY - 1
        self.session()
        self.assertIsNotNone(app.state.sessions.get(headers["X-Session-ID"]))
        clock.return_value += 1
        self.session()
        self.call("POST", "/conversations", headers, status=401)

    @patch("api.sessions.monotonic", return_value=0)
    def test_unexpected_error_protects_recovery_until_response_ends(self, clock):
        for delay, idle, status in ((5, DAY - 1, 200), (5, DAY, 401), (DAY, 0, 200)):
            with self.subTest(delay=delay, idle=idle):
                headers = self.session()
                cid = self.conversation(headers)
                jid, _, _ = self.unconfirmed_write("operation", headers, cid)
                session = app.state.sessions.get(headers["X-Session-ID"])
                previous = session.last_activity
                clock.return_value += 1
                during_send = []

                async def delayed_response(scope, receive, send):
                    async def delayed_send(message):
                        if message["type"] == "http.response.body":
                            clock.return_value += delay
                            if delay >= DAY:
                                self.session()
                            during_send.append((session.active_requests, session.last_activity))
                            clock.reset_mock()
                        await send(message)

                    await app(scope, receive, delayed_send)

                with patch.object(session.conversations, "create", side_effect=RuntimeError("boom")):
                    response = TestClient(delayed_response, raise_server_exceptions=False).post(
                        "/conversations", headers=headers)
                self.assertEqual(response.status_code, 500)
                self.assertEqual(response.json(), {"detail": INTERNAL_ERROR})
                self.assertEqual(during_send, [(1, previous)])
                clock.assert_called_once_with()
                self.assertEqual((session.active_requests, session.last_activity), (0, clock.return_value))

                clock.return_value += idle
                self.session()
                pending = self.call("GET", "/write-recovery", headers, params={"conversation_id": cid}, status=status)
                if status == 200:
                    self.assertEqual([(job["job_id"], job["status"]) for job in pending], [(jid, "UNKNOWN")])

    @patch("api.sessions.monotonic", return_value=0)
    def test_idle_session_releases_documents_and_unconfirmed_writes(self, clock):
        for kind in ("operation", "formula"):
            with self.subTest(kind=kind):
                headers = self.session()
                cid = self.conversation(headers)
                did = str(uuid4())
                page = DocumentPage(page_number=1, text="합성 문서", readable=True)
                with patch("api.documents.extract_in_process", return_value=[page]):
                    self.call("POST", f"/conversations/{cid}/documents/{did}", headers,
                              params={"filename": "test.pdf"}, content=b"%PDF-1.7")
                jid, _, _ = self.unconfirmed_write(kind, headers, cid)
                session = app.state.sessions.get(headers["X-Session-ID"])
                conversation = session.conversations._conversations[cid]
                job = (session.operation_jobs if kind == "operation" else session.formula_jobs)[jid]
                records = [ref(conversation), ref(conversation.documents[did]), ref(job)]
                del session, conversation, job
                clock.return_value += DAY
                self.session()
                self.call("GET", "/write-recovery", headers, params={"conversation_id": cid}, status=401)
                gc.collect()
                self.assertEqual([record() for record in records], [None, None, None])

    def test_turn_limit_and_recent_three_pairs(self):
        headers = self.session()
        cid = self.conversation(headers)
        with patch("services.chat.service.route_request") as route:
            for index in range(1, 101):
                route.return_value = (RequestDecision(intent="general", answer=f"답{index}"), [])
                payload = dict(conversation_id=cid, request_id=str(uuid4()), message=f"질문{index}")
                reply = self.call("POST", "/chat", headers, json=payload)
            self.assertEqual([item.content for item in route.await_args.args[1]],
                             ["질문97", "답97", "질문98", "답98", "질문99", "답99", "질문100"])
            self.assertEqual(self.call("POST", "/chat", headers, json=payload), reply)
            error = self.call("POST", "/chat", headers, json=dict(payload, request_id=str(uuid4())), status=409)
            self.assertEqual(error["detail"], "개발용 대화 길이 제한입니다. 새 대화를 시작하세요.")
            self.assertEqual(route.await_count, 100)


class SessionActivityTests(unittest.IsolatedAsyncioTestCase):
    @patch("api.sessions.monotonic", return_value=0)
    async def test_cancelled_request_releases_session(self, clock):
        self.enterContext(patch("main.create_runtime"))
        await self.enterAsyncContext(app.router.lifespan_context(app))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            sid = (await client.post("/sessions")).json()["session_id"]
            session = app.state.sessions.get(sid)
            clock.return_value = 5
            with patch.object(session.conversations, "create", side_effect=asyncio.CancelledError):
                with self.assertRaises(asyncio.CancelledError):
                    await client.post("/conversations", headers={"X-Session-ID": sid})
            self.assertEqual((session.active_requests, session.last_activity), (0, 5))

    @patch("api.sessions.monotonic", return_value=0)
    async def test_overlapping_requests_protect_session_until_last_response(self, clock):
        self.enterContext(patch("main.create_runtime"))
        await self.enterAsyncContext(app.router.lifespan_context(app))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            sid = (await client.post("/sessions")).json()["session_id"]
            headers = {"X-Session-ID": sid, "Content-Type": "application/json"}
            cid = (await client.post("/conversations", headers=headers)).json()["conversation_id"]

            async def body():
                self.assertEqual((await client.post("/conversations", headers=headers)).status_code, 200)
                clock.return_value = DAY + 1
                self.assertEqual((await client.post("/sessions")).status_code, 200)
                yield json.dumps(dict(conversation_id=cid, request_id=str(uuid4()), message="질문")).encode()

            async def route(*args, **kwargs):
                clock.return_value += DAY
                self.assertEqual((await client.post("/sessions")).status_code, 200)
                return RequestDecision(intent="general", answer="답"), []

            with patch("services.chat.service.route_request", new=route):
                response = await client.post("/chat", headers=headers, content=body())
            self.assertEqual(response.status_code, 200, response.text)
            clock.return_value += DAY - 1
            await client.post("/sessions")
            self.assertIsNotNone(app.state.sessions.get(sid))
            clock.return_value += 1
            await client.post("/sessions")
            self.assertEqual((await client.get(f"/conversations/{cid}", headers=headers)).status_code, 401)
