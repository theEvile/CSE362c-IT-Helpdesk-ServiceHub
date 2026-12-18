from fastapi.testclient import TestClient
from app.main import app, make_user, Register
from app.core import Session
from app.cli import seed

PW = "long-password-1"
def client(email, role=None):
    c = TestClient(app, base_url="https://testserver")
    body = dict(full_name="Test User", email=email, password=PW, user_type="student")
    if role:
        with Session() as db: make_user(db, Register(**body), role)
    else:
        assert c.post("/api/v1/auth/register", json=body).status_code == 201
    r = c.post("/api/v1/auth/login", json={"email": email, "password": PW})
    assert r.status_code == 200 and "password_hash" not in r.json()
    c.headers["x-csrf-token"] = c.cookies["csrf"]
    return c

def test_full_flow():
    seed(); seed()
    a, b, s = client("a@x.edu"), client("b@x.edu"), client("s@x.edu", "agent")
    assert len(a.get("/api/v1/categories").json()) == 4
    t = a.post("/api/v1/tickets", json=dict(subject="Wi-Fi down", description="No signal in lab", category_id=1))
    assert t.status_code == 201
    url = f"/api/v1/tickets/{t.json()['id']}"
    assert b.get(url).status_code == 404 and b.get("/api/v1/tickets").json() == []
    assert b.post(url + "/comments", json={"message": "hi"}).status_code == 404
    assert a.patch(url, json={"status": "Closed"}).status_code == 403
    assert a.get("/api/v1/admin/users").status_code == 403
    assert s.post(url + "/comments", json={"message": "Checking"}).status_code == 201
    assert s.patch(url, json={"status": "Resolved"}).status_code == 409
    assert s.patch(url, json={"status": "In Progress"}).status_code == 200
    d = a.get(url).json()
    assert d["status"] == "In Progress" and d["comments"] and len(d["history"]) == 2
    del a.headers["x-csrf-token"]
    assert a.post("/api/v1/auth/logout").status_code == 403

def test_cannot_self_assign_role():
    r = TestClient(app).post("/api/v1/auth/register", json=dict(full_name="Evil", email="e@x.edu", password=PW, user_type="student", role="admin"))
    assert r.status_code == 422

def test_demo_workflows():
    seed()
    u, s, adm = client("stu@x.edu"), client("it@x.edu", "agent"), client("boss@x.edu", "admin")
    hw = next(c["id"] for c in u.get("/api/v1/categories").json() if c["name"] == "Hardware")
    t = u.post("/api/v1/tickets", json=dict(subject="Broken mouse", description="Mouse is dead", category_id=hw)).json()
    url = f"/api/v1/tickets/{t['id']}"
    assert t["status"] == "New"
    assert s.get(url).json()["requester_email"] == "stu@x.edu"
    assert s.post(url + "/comments", json={"message": "Swapping it"}).status_code == 201
    for st in ("In Progress", "Resolved"): assert s.patch(url, json={"status": st}).status_code == 200
    d = u.get(url).json()
    assert d["status"] == "Resolved" and d["comments"][0]["message"] == "Swapping it"
    assert s.get("/api/v1/admin/users").status_code == 403
    assert adm.get("/api/v1/admin/users").status_code == 200
    new = adm.post("/api/v1/admin/categories", json={"name": "Printing"}).json()
    assert adm.put(f"/api/v1/admin/categories/{new['id']}", json={"name": "Printers", "is_active": False}).status_code == 200
    uid = u.get("/api/v1/auth/me").json()["id"]
    assert adm.patch(f"/api/v1/admin/users/{uid}", json={"is_active": False}).status_code == 200
    assert u.get(url).status_code == 401

def test_password_with_spaces_can_log_in():
    c = TestClient(app, base_url="https://testserver")
    body = dict(full_name="Space User", email="sp@x.edu", password=" spaced password ", user_type="faculty")
    assert c.post("/api/v1/auth/register", json=body).status_code == 201
    assert c.post("/api/v1/auth/login", json={"email": body["email"], "password": body["password"]}).status_code == 200
