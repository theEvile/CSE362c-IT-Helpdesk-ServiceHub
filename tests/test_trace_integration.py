"""End-to-end tracing tests against the real app (needs the project requirements; see README "Tests").
Each request is correlated through the X-Request-ID response header."""
import json
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session as SASession
from app.main import app
from app import trace as T
from app.cli import seed
from test_flow import client   # pytest puts tests/ on sys.path

def events(r): return [e for e in T.hub.buf if e["rid"] == r.headers["x-request-id"]]
def titles(r): return [e["title"] for e in events(r)]
def body(c, **kw): return c.post("/api/v1/tickets", json=dict(subject="Wi-Fi down", description="No signal in lab", category_id=1) | kw)

def test_successful_ticket_is_traced_with_real_commit():
    seed(); c = client("tr1@x.edu")
    r = body(c); assert r.status_code == 201
    t = titles(r)
    assert t[0] == "Request received" and t[-1] == "HTTP 201 returned"
    for need in ("Authentication passed", "Authorization passed", "Input validation passed", "Category verified",
                 "Database operation started", "Rows written (not committed yet)", "Transaction committed"): assert need in t
    assert t.index("Transaction committed") < t.index("HTTP 201 returned")       # commit happens before the response
    assert len({e["rid"] for e in events(r)}) == 1
    blob = json.dumps(events(r)); assert "No signal in lab" not in blob and "long-password-1" not in blob

def test_validation_auth_and_authorization_failures_are_visible():
    seed(); c = client("tr2@x.edu")
    r = body(c, subject="x"); assert r.status_code == 422 and "Input validation failed" in titles(r)
    r = body(c, category_id=9999); assert r.status_code == 422 and "Category verification failed" in titles(r) and "Transaction committed" not in titles(r)
    anon = TestClient(app, base_url="https://testserver").post("/api/v1/tickets", json=dict(subject="Wi-Fi down", description="No signal", category_id=1))
    assert anon.status_code == 401 and "Authentication failed" in titles(anon) and "Input validation passed" not in titles(anon)
    agent = client("tr3@x.edu", "agent"); r = body(agent)
    assert r.status_code == 403 and "Authorization denied" in titles(r) and "Database operation started" not in titles(r)
    assert client("tr4@x.edu").get("/api/v1/tickets/999999").status_code == 404

def failing(hook, c):
    def boom(session, *a): raise OperationalError("insert", {}, Exception("connection refused password=hunter2"))
    event.listen(SASession, hook, boom)
    try: return body(c)
    finally: event.remove(SASession, hook, boom)

def test_database_failure_rolls_back_and_is_not_reported_as_commit():
    seed(); c = client("tr5@x.edu")
    r = failing("before_flush", c)                      # fails while writing the ticket, before any commit
    assert r.status_code == 500 and r.json()["request_id"] == r.headers["x-request-id"]
    t = titles(r); assert "Database operation failed" in t and "Transaction committed" not in t and t[-1] == "HTTP 500 returned"
    assert any(x in t for x in ("Rollback issued", "Transaction rolled back"))
    a = events(r)[-1]["detail"]["analysis"]
    assert a["fault"]["category"] == "database_connection" and a["transaction"]["state"] in ("rolled_back", "rollback_issued")
    assert "hunter2" not in json.dumps(events(r))
    assert body(c).status_code == 201                    # the app recovers afterwards

def test_commit_hook_failure_followed_by_confirmed_rollback_is_reported_as_rolled_back():
    seed(); c = client("tr5b@x.edu")
    r = failing("before_commit", c)
    a = events(r)[-1]["detail"]["analysis"]
    assert r.status_code == 500 and "Transaction committed" not in titles(r) and a["transaction"]["state"] == "rolled_back"

def test_unexpected_exception_is_captured_centrally(monkeypatch):
    seed(); c = client("tr6@x.edu")
    import app.main as m
    monkeypatch.setattr(m, "row", lambda o: (_ for _ in ()).throw(RuntimeError("secret detail")))
    r = body(c); assert r.status_code == 500
    a = events(r)[-1]["detail"]["analysis"]
    assert a["fault"]["cause"] == "unknown" and a["transaction"]["state"] == "committed"   # honest: commit happened before the failure
    assert "secret detail" not in json.dumps(events(r))

def test_polling_endpoint_access_and_incremental_events():
    seed()
    anon = TestClient(app, base_url="https://testserver")
    assert anon.get("/api/v1/trace/events").status_code == 401
    student = client("poll-student@x.edu")
    assert student.get("/api/v1/trace/events").status_code == 403
    agent = client("poll-agent@x.edu", "agent")
    first = agent.get("/api/v1/trace/events?after=0&limit=10")
    assert first.status_code == 200
    payload = first.json()
    assert payload["boot"] and payload["capacity"] >= 100
    assert len(payload["events"]) <= 10
    cursor = payload["events"][-1]["seq"] if payload["events"] else 0
    student.get("/api/v1/categories")
    next_page = agent.get(f"/api/v1/trace/events?after={cursor}&limit=1000")
    assert next_page.status_code == 200
    assert all(e["seq"] > cursor for e in next_page.json()["events"])
    assert next_page.json()["latest_seq"] >= cursor
    assert agent.get("/api/v1/trace/events?limit=1001").status_code == 422

def test_dashboard_access_control():
    seed(); anon = TestClient(app, base_url="https://testserver")
    assert anon.get("/trace.html").status_code == 401 and anon.get("/api/v1/trace/stream").status_code == 401
    stu = client("tr7@x.edu")
    assert stu.get("/trace.html").status_code == 403 and stu.get("/api/v1/trace/stream").status_code == 403
    agent, adm = client("tr8@x.edu", "agent"), client("tr9@x.edu", "admin")
    T.hub.lifetime = 0.3                       # make the SSE stream end quickly so TestClient can read it
    try:
        for who in (agent, adm):
            assert who.get("/trace.html").status_code == 200
            s = who.get("/api/v1/trace/stream")
            assert s.status_code == 200 and "text/event-stream" in s.headers["content-type"] and "event: hello" in s.text
        body(stu)                                # a student action is visible to IT Support through the stream
        assert "Request received" in agent.get("/api/v1/trace/stream").text
    finally: T.hub.lifetime = 30.0
