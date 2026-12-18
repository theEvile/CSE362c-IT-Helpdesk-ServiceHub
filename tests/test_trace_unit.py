"""Tracing unit tests. They need only the standard library (no FastAPI/DB), so they run anywhere:
    python -m pytest tests/test_trace_unit.py      (or)      python tests/test_trace_unit.py
"""
import asyncio, json, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import trace as T

class HTTPError(Exception):            # stands in for fastapi.HTTPException (has status_code)
    def __init__(self, status, detail): self.status_code, self.detail = status, detail

class FakeDB:
    def __init__(self, fail_rollback=False): self.rolled, self.fail_rollback = 0, fail_rollback
    def rollback(self):
        if self.fail_rollback: raise RuntimeError("connection gone")
        self.rolled += 1

def call(handler, path="/api/v1/tickets", method="POST"):
    """Run one request through TraceMiddleware; return (status, body, headers, events_for_this_request, raised)."""
    out, raised = {"status": None, "body": b"", "headers": {}}, None
    async def app(scope, receive, send):
        await handler()
        await send({"type": "http.response.start", "status": 201, "headers": []})
        await send({"type": "http.response.body", "body": b"{}"})
    async def send(m):
        if m["type"] == "http.response.start": out["status"], out["headers"] = m["status"], dict(m["headers"])
        else: out["body"] += m.get("body", b"")
    async def run():
        await T.TraceMiddleware(app)({"type": "http", "method": method, "path": path}, None, send)
    before = hub_seq()
    try: asyncio.run(run())
    except Exception as e: raised = e
    rid = out["headers"].get(b"x-request-id", b"").decode()
    evs = [e for e in T.hub.buf if e["seq"] > before]
    return out["status"], out["body"], rid, evs, raised

def hub_seq(): return T.hub.seq
def titles(evs): return [e["title"] for e in evs]
def final(evs): return evs[-1]["detail"]["analysis"]


def test_successful_ticket_flow_is_ordered_and_correlated():
    async def h():
        c = T._cur.get()
        T.stage("authentication"); T.user(5, "requester"); T.step("authentication", "Authentication passed", "ok")
        T.stage("authorization"); T.step("authorization", "Authorization passed", "ok"); T.stage("route")
        T.step("validation", "Input validation passed", "ok"); T.step("category", "Category verified", "Wi-Fi")
        c.db_begin("Creating ticket"); c.db_flush(["Ticket"], [], []); c.db_before_commit(); c.db_commit()
    status, body, rid, evs, raised = call(h)
    assert status == 201 and raised is None and len(rid) == 12
    assert titles(evs) == ["Request received", "Authentication passed", "Authorization passed", "Input validation passed",
                           "Category verified", "Database operation started", "Rows written (not committed yet)",
                           "Transaction committed", "HTTP 201 returned"]
    assert {e["rid"] for e in evs} == {rid}                      # one correlation id
    assert evs[-1]["status"] == "ok" and evs[-1]["detail"]["http_status"] == 201
    a = final(evs); assert a["outcome"] == "success" and a["transaction"]["state"] == "committed" and a["fault"] is None
    assert [e["ms"] for e in evs] == sorted(e["ms"] for e in evs)


def test_http_rejection_shows_only_stages_that_happened():
    async def h2():
        T.stage("authentication"); T.why("No session cookie was sent."); T.on_http_exception(401, "Not signed in or session expired")
    async def app(scope, receive, send):
        await h2(); await send({"type": "http.response.start", "status": 401, "headers": []}); await send({"type": "http.response.body", "body": b""})
    out = {}
    async def send(m):
        if m["type"] == "http.response.start": out["h"] = dict(m["headers"])
    before = hub_seq()
    asyncio.run(T.TraceMiddleware(app)({"type": "http", "method": "POST", "path": "/api/v1/tickets"}, None, send))
    evs = [e for e in T.hub.buf if e["seq"] > before]
    assert titles(evs) == ["Request received", "Authentication failed", "HTTP 401 returned"]   # nothing invented
    assert evs[1]["status"] == "warn" and "No session cookie" in evs[1]["message"]
    a = final(evs)
    assert a["outcome"] == "rejected" and a["completed"] == ["Request received"] and a["stage"] == "authentication"
    assert a["transaction"]["state"] == "none" and a["fault"]["cause"] == "known"


def test_validation_failure_hides_values_and_lists_fields():
    async def h():
        T.on_validation_error([dict(loc=("body", "subject"), msg="String should have at least 3 characters", type="x", input="SECRET-VALUE"),
                               dict(loc=("body", "category_id"), msg="Field required", type="missing")])
    async def app(scope, receive, send):
        await h(); await send({"type": "http.response.start", "status": 422, "headers": []}); await send({"type": "http.response.body", "body": b""})
    before = hub_seq()
    async def send(m): pass
    asyncio.run(T.TraceMiddleware(app)({"type": "http", "method": "POST", "path": "/api/v1/tickets"}, None, send))
    evs = [e for e in T.hub.buf if e["seq"] > before]
    v = evs[1]; assert v["title"] == "Input validation failed" and v["status"] == "warn"
    assert [f["field"] for f in v["detail"]["fields"]] == ["subject", "category_id"]
    assert "SECRET-VALUE" not in json.dumps(list(evs))


def test_database_failure_rolls_back_and_is_reported_accurately():
    class OperationalError(Exception): pass
    OperationalError.__module__ = "sqlalchemy.exc"
    db = FakeDB()
    async def h():
        T.stage("route"); T.step("category", "Category verified", "Wi-Fi")
        try:
            with T.transaction(db, "Creating ticket"):
                T._cur.get().db_flush(["Ticket"], [], [])
                raise OperationalError("password=hunter2 host=10.0.0.5")
        except OperationalError: raise
    status, body, rid, evs, raised = call(h)
    assert status == 500 and raised is None and json.loads(body)["request_id"] == rid
    assert titles(evs) == ["Request received", "Category verified", "Database operation started", "Rows written (not committed yet)",
                           "Database operation failed", "Rollback issued", "HTTP 500 returned"]
    assert db.rolled == 1
    a = final(evs)
    assert a["outcome"] == "failed" and a["fault"]["category"] == "database_connection" and a["transaction"]["state"] == "rollback_issued"
    assert a["completed"] == ["Request received", "Category verified", "Rows written (not committed yet)"] or "Category verified" in a["completed"]
    assert "hunter2" not in json.dumps(list(evs)) and "10.0.0.5" not in json.dumps(list(evs))   # exception text never recorded


def test_failed_rollback_is_not_reported_as_rolled_back():
    async def h():
        with T.transaction(FakeDB(fail_rollback=True), "x"): raise ValueError("boom")
    _, _, _, evs, _r = call(h)
    assert "Rollback not completed" in titles(evs) and "Transaction rolled back" not in titles(evs)
    assert final(evs)["transaction"]["state"] == "rollback_failed"


def test_commit_failure_is_reported_as_unconfirmed():
    async def h():
        c = T._cur.get(); c.db_begin("x"); c.db_before_commit(); raise RuntimeError("link down")
    _, _, _, evs, _r = call(h)
    assert final(evs)["transaction"]["state"] == "commit_unconfirmed"


def test_unexpected_exception_after_commit_reports_committed():
    async def h():
        c = T._cur.get(); c.db_begin("x"); c.db_before_commit(); c.db_commit(); raise KeyError("secret-key-name")
    status, body, rid, evs, raised = call(h)
    assert status == 500 and raised is None
    a = final(evs)
    assert a["fault"]["category"] == "unexpected" and a["fault"]["cause"] == "unknown" and a["fault"]["type"] == "builtins.KeyError"
    assert a["transaction"]["state"] == "committed" and "already committed" in a["transaction"]["text"]
    assert "secret-key-name" not in json.dumps(list(evs)) and "Traceback" not in json.dumps(list(evs))


def test_client_error_does_not_pretend_a_rollback_or_write():
    async def h(): T.stage("route"); T.on_http_exception(409, "Invalid status transition")
    async def app(scope, receive, send):
        await h(); await send({"type": "http.response.start", "status": 409, "headers": []}); await send({"type": "http.response.body", "body": b""})
    before = hub_seq()
    async def send(m): pass
    asyncio.run(T.TraceMiddleware(app)({"type": "http", "method": "PATCH", "path": "/api/v1/tickets/3"}, None, send))
    evs = [e for e in T.hub.buf if e["seq"] > before]
    a = final(evs)
    assert a["transaction"]["state"] == "none" and "Rollback" not in " ".join(titles(evs)) and a["operation"] == "Update a ticket"
    assert "Invalid status transition" in a["fault"]["explanation"]


def test_tracing_failure_never_breaks_the_request():
    orig = T.hub.publish
    T.hub.publish = lambda ev: (_ for _ in ()).throw(RuntimeError("hub broken"))
    try:
        async def h(): T.step("route", "Anything", "x")
        status, body, rid, evs, raised = call(h)
    finally: T.hub.publish = orig
    assert status == 201 and raised is None and body == b"{}"


def test_untracked_paths_and_disabled_hub_pass_through():
    async def h(): pass
    before = hub_seq()
    _, _, rid, _, _ = call(h, path="/api/v1/trace/stream", method="GET"); assert rid == "" and hub_seq() == before
    _, _, rid, _, _ = call(h, path="/app.js", method="GET"); assert rid == "" and hub_seq() == before
    T.hub.enabled = False
    try: _, _, rid, _, _ = call(h); assert rid == "" and hub_seq() == before
    finally: T.hub.enabled = True


def test_buffer_is_bounded():
    h = T.Hub(size=100)
    for i in range(500): h.publish({"i": i})
    assert len(h.buf) == 100 and h.buf[0]["i"] == 400 and h.buf[-1]["seq"] == h.seq


def test_stream_replays_then_streams_live_and_ends():
    h = T.Hub(size=100); h.lifetime, h.heartbeat = 0.6, 0.2
    h.publish({"rid": "a", "n": 1}); h.publish({"rid": "a", "n": 2})
    async def run():
        got = []
        async def reader():
            async for chunk in h.stream(after=h.seq - 1, role="agent"): got.append(chunk)
        t = asyncio.create_task(reader()); await asyncio.sleep(0.1)
        await asyncio.get_running_loop().run_in_executor(None, h.publish, {"rid": "b", "n": 3})   # publish from another thread
        await t; return "".join(got)
    text = asyncio.run(run())
    assert text.startswith("retry: 2000") and "event: hello" in text and '"role":"agent"' in text
    assert '"n":2' in text and '"n":1' not in text          # after= skips older events
    assert '"n":3' in text and ": ping" in text              # live event + heartbeat
    assert not h.subs                                         # subscriber cleaned up


def test_exception_after_response_started_is_reraised():
    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []}); raise RuntimeError("late")
    async def send(m): pass
    try: asyncio.run(T.TraceMiddleware(app)({"type": "http", "method": "GET", "path": "/api/v1/tickets"}, None, send)); assert False
    except RuntimeError: pass


if __name__ == "__main__":
    fails = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            try: fn(); print("PASS", name)
            except Exception as e: fails += 1; print("FAIL", name, type(e).__name__, e)
    sys.exit(1 if fails else 0)


def test_poll_snapshot_paging_and_buffer_rollover():
    h = T.Hub(size=3)
    for i in range(5):
        h.publish({"rid": str(i), "stage": "route"})
    first = h.snapshot(0, 2)
    assert len(first["events"]) == 2 and first["has_more"] is True
    oldest = h.buf[0]["seq"]
    stale = h.snapshot(oldest - 2, 10)
    assert stale["dropped"] == 1
    assert stale["events"][0]["seq"] == oldest
    assert stale["has_more"] is False
