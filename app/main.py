import secrets, time
from typing import Literal
import jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.exception_handlers import http_exception_handler, request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select, text
from .core import SECRET, SECURE, TTL, get_db
from .models import User, Category, Ticket, Comment, History
from . import trace

ph = PasswordHasher()
DUMMY = ph.hash("timing-equaliser")
api = APIRouter(prefix="/api/v1")
NEXT = {"New": {"In Progress"}, "In Progress": {"Resolved"}, "Resolved": {"Closed", "In Progress"}, "Closed": set()}
Role = Literal["requester", "agent", "admin"]
Priority = Literal["Low", "Normal", "High"]

class In(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
class Password(BaseModel):
    password: str = Field(min_length=10, max_length=128)
class Register(Password):
    model_config = ConfigDict(extra="forbid")
    full_name: str = Field(min_length=2, max_length=120)
    email: str = Field(max_length=254, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    user_type: Literal["student", "faculty", "staff"]
    @field_validator("email")
    def lower(cls, v): return v.lower()
    @field_validator("full_name")
    def name_ok(cls, v):
        if len(v.strip()) < 2: raise ValueError("enter your name")
        return v.strip()
class Login(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str
    password: str = Field(max_length=128)
class Change(Password):
    current_password: str = Field(max_length=128)
class NewTicket(In):
    subject: str = Field(min_length=3, max_length=150)
    description: str = Field(min_length=5, max_length=5000)
    category_id: int
    priority: Priority = "Normal"
class Edit(In):
    status: Literal["New", "In Progress", "Resolved", "Closed"] | None = None
    priority: Priority | None = None
    assigned_agent_id: int | None = None
class Message(In):
    message: str = Field(min_length=1, max_length=5000)
class UserEdit(In):
    role: Role | None = None
    is_active: bool | None = None
class NewAgent(Register):
    pass
class NewCategory(In):
    name: str = Field(min_length=2, max_length=80)
    description: str = Field("", max_length=255)
    is_active: bool = True

def row(o):
    return {c.name: getattr(o, c.name) for c in o.__table__.columns if c.name != "password_hash"}

def current(request: Request, db=Depends(get_db)):
    trace.stage("authentication")
    token = request.cookies.get("session", "")
    try:
        claims = jwt.decode(token, SECRET, algorithms=["HS256"])
    except jwt.ExpiredSignatureError:
        trace.why("The session token has expired.")
        raise HTTPException(401, "Not signed in or session expired")
    except jwt.PyJWTError:
        trace.why("No session cookie was sent." if not token else "The session token was not valid.")
        raise HTTPException(401, "Not signed in or session expired")
    user = db.get(User, int(claims["sub"]))
    if not user or not user.is_active:
        trace.why("The account no longer exists." if not user else "The account is deactivated.")
        raise HTTPException(401, "Account unavailable")
    if request.method not in ("GET", "HEAD"):
        if not secrets.compare_digest(request.headers.get("x-csrf-token", "").encode(), claims["csrf"].encode()):
            trace.why("The CSRF header was missing or did not match the session.")
            raise HTTPException(403, "CSRF check failed")
    trace.user(user.id, user.role)
    trace.step("authentication", "Authentication passed", f"Signed in as {user.role} (user #{user.id}).")
    trace.stage("route")
    return user

def roles(*allowed):
    def check(user=Depends(current)):
        trace.stage("authorization")
        if user.role not in allowed:
            trace.why(f"Role '{user.role}' may not use this endpoint (allowed: {', '.join(allowed)}).")
            raise HTTPException(403, "Not allowed")
        trace.step("authorization", "Authorization passed", f"Role '{user.role}' may use this endpoint.")
        trace.stage("route")
        return user
    return check
staff, admin = roles("agent", "admin"), roles("admin")

def make_user(db, data, role="requester"):
    if db.scalar(select(User).where(User.email == data.email)):
        raise HTTPException(409, "Email already registered")
    user = User(full_name=data.full_name, email=data.email, user_type=data.user_type,
                role=role, password_hash=ph.hash(data.password))
    db.add(user); db.commit()
    return user

def verify(hash_, password):
    try: return ph.verify(hash_, password)
    except VerificationError: return False

@api.get("/health")
def health(db=Depends(get_db)):
    db.execute(text("select 1")); return {"status": "ok"}

@api.post("/auth/register", status_code=201)
def register(data: Register, db=Depends(get_db)):
    return row(make_user(db, data))

@api.post("/auth/login")
def login(data: Login, response: Response, db=Depends(get_db)):
    user = db.scalar(select(User).where(User.email == data.email.strip().lower()))
    valid = verify(user.password_hash if user else DUMMY, data.password)
    if not (user and valid and user.is_active): raise HTTPException(401, "Invalid credentials")
    csrf = secrets.token_urlsafe(32)
    token = jwt.encode({"sub": str(user.id), "csrf": csrf, "exp": int(time.time()) + TTL * 60}, SECRET, "HS256")
    for name, value, hidden in (("session", token, True), ("csrf", csrf, False)):
        response.set_cookie(name, value, max_age=TTL * 60, httponly=hidden, secure=SECURE, samesite="strict")
    return row(user)

@api.post("/auth/logout", status_code=204)
def logout(response: Response, user=Depends(current)):
    response.delete_cookie("session"); response.delete_cookie("csrf")

@api.get("/auth/me")
def me(user=Depends(current)): return row(user)

@api.post("/auth/password", status_code=204)
def password(data: Change, user=Depends(current), db=Depends(get_db)):
    if not verify(user.password_hash, data.current_password): raise HTTPException(400, "Current password is wrong")
    user.password_hash = ph.hash(data.password); db.commit()

def own_ticket(db, user, tid, lock=False):
    t = db.get(Ticket, tid, with_for_update=lock)
    if not t or (user.role == "requester" and t.requester_id != user.id):
        raise HTTPException(404, "Ticket not found")
    return t

def people(db, ids):
    return {u.id: u for u in db.scalars(select(User).where(User.id.in_(set(ids))))}

def owned(t, who):
    u = who[t.requester_id]
    return row(t) | {"requester_name": u.full_name, "requester_email": u.email}

@api.get("/categories")
def categories(user=Depends(current), db=Depends(get_db)):
    q = select(Category).order_by(Category.name)
    if user.role != "admin": q = q.where(Category.is_active)
    return [row(c) for c in db.scalars(q)]

@api.post("/tickets", status_code=201)
def create(data: NewTicket, user=Depends(roles("requester")), db=Depends(get_db)):
    trace.step("validation", "Input validation passed", f"Ticket data accepted (priority {data.priority}).")
    trace.stage("category")
    cat = db.get(Category, data.category_id)
    if not cat or not cat.is_active:
        trace.why(f"Category id {data.category_id} " + ("does not exist." if not cat else "is inactive."))
        raise HTTPException(422, "Unknown category")
    trace.step("category", "Category verified", f"Category '{cat.name}' exists and is active.")
    with trace.transaction(db, "Creating the ticket and its first history entry"):
        t = Ticket(**data.model_dump(), requester_id=user.id)
        db.add(t); db.flush()
        db.add(History(ticket_id=t.id, new_status="New", changed_by=user.id)); db.commit()
    trace.stage("route")
    return row(t)

@api.get("/tickets")
def tickets(page: int = Query(1, ge=1, le=100000), status: str | None = None, category_id: int | None = None,
            search: str | None = None, user=Depends(current), db=Depends(get_db)):
    q = select(Ticket).order_by(Ticket.created_at.desc(), Ticket.id.desc())
    if user.role == "requester": q = q.where(Ticket.requester_id == user.id)
    if status: q = q.where(Ticket.status == status)
    if category_id: q = q.where(Ticket.category_id == category_id)
    if search: q = q.where(Ticket.subject.icontains(search, autoescape=True))
    found = db.scalars(q.offset((page - 1) * 20).limit(20)).all()
    who = people(db, [t.requester_id for t in found])
    return [owned(t, who) for t in found]

@api.get("/tickets/{tid}")
def detail(tid: int, user=Depends(current), db=Depends(get_db)):
    t = own_ticket(db, user, tid)
    related = lambda m: [row(x) for x in db.scalars(select(m).where(m.ticket_id == tid).order_by(m.id))]
    comments = related(Comment)
    who = people(db, [t.requester_id] + [c["author_id"] for c in comments])
    for c in comments: c["author_name"] = who[c["author_id"]].full_name
    agent = db.get(User, t.assigned_agent_id) if t.assigned_agent_id else None
    return owned(t, who) | {"assignee_name": agent and agent.full_name, "comments": comments, "history": related(History)}

@api.patch("/tickets/{tid}")
def edit(tid: int, data: Edit, user=Depends(staff), db=Depends(get_db)):
    t = own_ticket(db, user, tid, lock=True)
    if data.status and data.status != t.status:
        if data.status not in NEXT[t.status]: raise HTTPException(409, "Invalid status transition")
        db.add(History(ticket_id=t.id, old_status=t.status, new_status=data.status, changed_by=user.id))
        t.status = data.status
    if data.priority: t.priority = data.priority
    if "assigned_agent_id" in data.model_fields_set:
        if data.assigned_agent_id is not None:
            a = db.get(User, data.assigned_agent_id)
            if not a or not a.is_active or a.role == "requester": raise HTTPException(422, "Invalid assignee")
        t.assigned_agent_id = data.assigned_agent_id
    db.commit(); return row(t)

@api.post("/tickets/{tid}/comments", status_code=201)
def comment(tid: int, data: Message, user=Depends(current), db=Depends(get_db)):
    t = own_ticket(db, user, tid)
    if t.status == "Closed": raise HTTPException(409, "Ticket is closed")
    c = Comment(ticket_id=tid, author_id=user.id, message=data.message)
    t.updated_at = c.created_at = __import__("datetime").datetime.now(__import__("datetime").timezone.utc)
    db.add(c); db.commit(); return row(c)

@api.get("/admin/users")
def users(page: int = Query(1, ge=1, le=100000), user=Depends(admin), db=Depends(get_db)):
    return [row(u) for u in db.scalars(select(User).order_by(User.id).offset((max(page, 1) - 1) * 20).limit(20))]

@api.post("/admin/agents", status_code=201)
def agent(data: NewAgent, user=Depends(admin), db=Depends(get_db)):
    return row(make_user(db, data, "agent"))

@api.patch("/admin/users/{uid}")
def edit_user(uid: int, data: UserEdit, user=Depends(admin), db=Depends(get_db)):
    if uid == user.id: raise HTTPException(409, "You cannot change your own role or status")
    target = db.get(User, uid)
    if not target: raise HTTPException(404, "User not found")
    for k, v in data.model_dump(exclude_none=True).items(): setattr(target, k, v)
    db.commit(); return row(target)

@api.post("/admin/categories", status_code=201)
def add_category(data: NewCategory, user=Depends(admin), db=Depends(get_db)):
    if db.scalar(select(Category).where(Category.name == data.name)): raise HTTPException(409, "Category exists")
    c = Category(**data.model_dump()); db.add(c); db.commit(); return row(c)

@api.put("/admin/categories/{cid}")
def edit_category(cid: int, data: NewCategory, user=Depends(admin), db=Depends(get_db)):
    c = db.get(Category, cid)
    if not c: raise HTTPException(404, "Category not found")
    if db.scalar(select(Category).where(Category.name == data.name, Category.id != cid)): raise HTTPException(409, "Category exists")
    for k, v in data.model_dump().items(): setattr(c, k, v)
    db.commit(); return row(c)

app = FastAPI(title="MSA IT Helpdesk", docs_url="/api/v1/docs", openapi_url="/api/v1/openapi.json")
app.include_router(api)
app.add_middleware(trace.TraceMiddleware)
trace.install_db_hooks()

@app.exception_handler(StarletteHTTPException)
async def http_error(request, exc):
    trace.on_http_exception(exc.status_code, exc.detail)
    return await http_exception_handler(request, exc)

@app.exception_handler(RequestValidationError)
async def validation_error(request, exc):
    trace.on_validation_error(exc.errors())
    return await request_validation_exception_handler(request, exc)

from pathlib import Path
from sqlalchemy import func
from fastapi.staticfiles import StaticFiles

@app.get("/api/v1/stats")
def stats(user=Depends(current), db=Depends(get_db)):
    q = select(Ticket.status, func.count()).group_by(Ticket.status)
    if user.role == "requester": q = q.where(Ticket.requester_id == user.id)
    return dict(db.execute(q).all())

DENIED = ("<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'><title>Live trace</title>"
          "<link rel=stylesheet href=s.css><main><div class=card><h2>Live Request Trace</h2><p>%s</p><p><a href='/'>Open the Helpdesk</a></p></div></main>")

@app.get("/trace.html", include_in_schema=False)
def trace_page(request: Request, db=Depends(get_db)):
    """The dashboard page itself is also limited to IT Support / Admin."""
    try: staff(current(request, db))
    except HTTPException as e:
        msg = "Sign in as IT Support or Admin in the Helpdesk, then reload this page." if e.status_code == 401 else "Only IT Support and Admin accounts can open this page."
        return HTMLResponse(DENIED % msg, status_code=e.status_code, headers={"Cache-Control": "no-store"})
    return FileResponse(Path(__file__).parent.parent / "static" / "trace.html", headers={"Cache-Control": "no-store"})

@app.get("/api/v1/trace/events", include_in_schema=False)
def trace_events(after: int = Query(0, ge=0), limit: int = Query(500, ge=1, le=1000),
                 user=Depends(staff), db=Depends(get_db)):
    """Bounded event snapshots for polling clients (compatible with Cloudflare Quick Tunnels)."""
    db.close()
    if not trace.hub.enabled: raise HTTPException(503, "Tracing is disabled (TRACE_ENABLED=false)")
    return trace.hub.snapshot(after, limit)

@app.get("/api/v1/trace/stream", include_in_schema=False)
def trace_stream(request: Request, after: int = Query(0, ge=0), user=Depends(staff), db=Depends(get_db)):
    db.close()  # do not hold a pooled database connection for the life of the stream
    if not trace.hub.enabled: raise HTTPException(503, "Tracing is disabled (TRACE_ENABLED=false)")
    try: after = max(after, int(request.headers.get("last-event-id", "0") or 0))
    except ValueError: pass
    return StreamingResponse(trace.hub.stream(after, user.role), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"})

app.mount("/", StaticFiles(directory=Path(__file__).parent.parent / "static", html=True))
