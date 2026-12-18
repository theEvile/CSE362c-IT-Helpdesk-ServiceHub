"""Live request tracing for the Helpdesk (in-memory, single process, stdlib only).

Design rules:
  * Tracing must never break a request: every public entry point swallows its own errors.
  * Events describe things that actually happened. A stage is reported as passed only
    after the code that performs it has finished without raising.
  * No request bodies, passwords, tokens, cookies, or ticket text are ever recorded.
    Exception *messages* are never recorded either, only the exception type.
"""
import asyncio, contextlib, contextvars, functools, json, logging, os, re, secrets, threading, time, traceback
from collections import deque
from datetime import datetime, timezone
from http import HTTPStatus
from pathlib import Path

log = logging.getLogger("helpdesk.trace")
APP_DIR = str(Path(__file__).resolve().parent)


def _int_env(name, default, lo, hi):
    try: return min(hi, max(lo, int(os.getenv(name, default))))
    except ValueError: return default

ENABLED = os.getenv("TRACE_ENABLED", "true").strip().lower() not in ("0", "false", "no", "off")
BUFFER = _int_env("TRACE_BUFFER_SIZE", 2000, 100, 20000)
SKIP = ("/api/v1/trace/", "/api/v1/health", "/api/v1/docs", "/api/v1/openapi.json")

STAGE = {"received": "Request routing", "authentication": "Authentication", "authorization": "Authorization",
         "validation": "Input validation", "category": "Category verification", "database": "Database transaction",
         "route": "Route logic", "response": "HTTP response"}
DURING = {"received": "request routing", "authentication": "authentication", "authorization": "authorization",
          "validation": "input validation", "category": "category verification", "database": "the database transaction",
          "route": "request handling"}
FAIL_TITLE = {"authentication": "Authentication failed", "authorization": "Authorization denied",
              "validation": "Input validation failed", "category": "Category verification failed",
              "database": "Database operation failed"}
OPS = [("POST", r"/api/v1/auth/register", "Register an account"), ("POST", r"/api/v1/auth/login", "Sign in"),
       ("POST", r"/api/v1/auth/logout", "Sign out"), ("GET", r"/api/v1/auth/me", "Load the signed-in user"),
       ("POST", r"/api/v1/auth/password", "Change password"), ("GET", r"/api/v1/categories", "List categories"),
       ("POST", r"/api/v1/tickets", "Create a support ticket"), ("GET", r"/api/v1/tickets", "List tickets"),
       ("GET", r"/api/v1/tickets/\d+", "View a ticket"), ("PATCH", r"/api/v1/tickets/\d+", "Update a ticket"),
       ("POST", r"/api/v1/tickets/\d+/comments", "Add a reply to a ticket"), ("GET", r"/api/v1/stats", "Load ticket statistics"),
       ("GET", r"/api/v1/admin/users", "List users"), ("POST", r"/api/v1/admin/agents", "Create an IT Support account"),
       ("PATCH", r"/api/v1/admin/users/\d+", "Update a user"), ("POST", r"/api/v1/admin/categories", "Add a category"),
       ("PUT", r"/api/v1/admin/categories/\d+", "Edit a category")]
ROWS = {"Ticket": "ticket", "History": "status-history entry", "Comment": "reply", "User": "user", "Category": "category"}


def clip(v, n=300):
    s = v if isinstance(v, str) else str(v)
    return s if len(s) <= n else s[:n - 1] + "…"

def operation(method, path):
    for m, rx, label in OPS:
        if m == method and re.fullmatch(rx, path): return label
    return "Request"

def tracked(path):
    return path.startswith("/api/v1/") and not path.startswith(SKIP)


# ---------------------------------------------------------------- fault interpretation
def classify(exc):
    """Describe an unexpected exception without exposing its message."""
    cls = type(exc)
    names = {c.__name__ for c in cls.__mro__}
    mod = cls.__module__ or ""
    qual = f"{mod}.{cls.__name__}"
    db = mod.startswith(("sqlalchemy", "psycopg", "sqlite3"))
    if not db: return dict(category="unexpected", type=qual, explanation=
        f"The application raised an unexpected {cls.__name__}. The root cause is unknown from the information the "
        "application records; the full details are in the server log.")
    if getattr(exc, "connection_invalidated", False) or names & {"OperationalError", "InterfaceError", "TimeoutError"}:
        return dict(category="database_connection", type=qual, explanation=
            "The database reported an operational or connection error. This usually means it was unreachable, "
            "restarting, timed out, or the connection was lost. The exact cause is not shown here.")
    if "IntegrityError" in names: return dict(category="database_integrity", type=qual, explanation=
        "The database rejected the data because it violates a constraint (for example a duplicate value or a "
        "reference to a row that does not exist).")
    if names & {"DataError", "ProgrammingError", "DBAPIError", "StatementError"}: return dict(
        category="database_query", type=qual, explanation="The database rejected the query or its data.")
    return dict(category="database_other", type=qual, explanation=
        f"The database layer raised {cls.__name__}. The root cause is unknown from the information recorded.")

def origin(exc):
    """Innermost application frame (file:function) - no source lines, no values."""
    try:
        for f in reversed(traceback.extract_tb(exc.__traceback__)):
            if os.path.abspath(f.filename).startswith(APP_DIR): return f"{Path(f.filename).name}:{f.name}()"
    except Exception: pass
    return None

def explain_http(status, stage, detail, why):
    d = clip(detail, 160)
    if status == 401: return why or "The request did not carry a valid signed-in session."
    if status == 403 and stage == "authentication": return why or "The anti-forgery (CSRF) check failed."
    if status == 403: return why or "The signed-in user is not allowed to perform this action."
    if status == 404: return "The requested resource does not exist or is not visible to this user."
    if status == 405: return "This URL does not support that HTTP method."
    if status == 409: return f"The request conflicts with the current state of the data: {d}."
    if status == 422: return why or f"The request was understood but rejected: {d}."
    if status == 429: return "Too many requests were sent in a short time."
    if status >= 500: return "The application reported a server-side error."
    return why or f"The request was rejected with HTTP {status}: {d}."

def phrase(status):
    try: return HTTPStatus(status).phrase
    except ValueError: return ""


# ---------------------------------------------------------------- hub
class _Sub:
    def __init__(self, loop): self.loop, self.q, self.dropped = loop, asyncio.Queue(maxsize=1000), 0
    def _put(self, ev):
        try: self.q.put_nowait(ev)
        except asyncio.QueueFull: self.dropped += 1
    def push(self, ev): self.loop.call_soon_threadsafe(self._put, ev)

def frame(event, data, eid=None):
    return (f"id: {eid}\n" if eid is not None else "") + f"event: {event}\ndata: {json.dumps(data, separators=(',', ':'), default=str)}\n\n"

class Hub:
    """Bounded in-memory event buffer plus live fan-out to SSE subscribers."""
    def __init__(self, size=BUFFER):
        self.enabled, self.buf, self.subs, self.lock = ENABLED, deque(maxlen=size), set(), threading.Lock()
        self.seq, self.boot, self.errors = int(time.time()) * 1000, secrets.token_hex(4), 0
        self.lifetime, self.heartbeat = 30.0, 10.0   # streams are short-lived: restarts stay fast, auth is re-checked

    def note_error(self):
        self.errors += 1
        if self.errors <= 5 or self.errors % 100 == 0: log.warning("trace failure (ignored)", exc_info=True)

    def publish(self, ev):
        try:
            with self.lock:                      # push inside the lock so every subscriber sees events in seq order
                self.seq += 1; ev["seq"] = self.seq; self.buf.append(ev)
                for s in list(self.subs):
                    try: s.push(ev)
                    except Exception: self.subs.discard(s)   # its event loop is gone
        except Exception: self.note_error()

    def snapshot(self, after=0, limit=500):
        """Return a bounded, consistent event snapshot for HTTP polling clients."""
        after = max(0, int(after))
        limit = max(1, min(1000, int(limit)))
        with self.lock:
            oldest = self.buf[0]["seq"] if self.buf else self.seq + 1
            latest = self.seq
            events = [e.copy() for e in self.buf if e["seq"] > after][:limit]
            dropped = max(0, oldest - after - 1) if after > 0 and after < oldest - 1 else 0
            return dict(boot=self.boot, events=events, latest_seq=latest, oldest_seq=oldest,
                        dropped=dropped, capacity=self.buf.maxlen, errors=self.errors,
                        has_more=bool(events and events[-1]["seq"] < latest))

    async def stream(self, after=0, role=""):
        sub = _Sub(asyncio.get_running_loop())
        with self.lock:
            backlog = [e for e in self.buf if e["seq"] > after]
            self.subs.add(sub)
        try:
            yield "retry: 2000\n\n"
            yield frame("hello", dict(boot=self.boot, role=role, buffered=len(backlog), capacity=self.buf.maxlen, errors=self.errors))
            last = after
            for e in backlog: last = e["seq"]; yield frame("trace", e, last)
            end, warned = time.monotonic() + self.lifetime, 0
            while (left := end - time.monotonic()) > 0:
                try: e = await asyncio.wait_for(sub.q.get(), min(self.heartbeat, left))
                except asyncio.TimeoutError:
                    yield ": ping\n\n"; continue
                if sub.dropped != warned: warned = sub.dropped; yield frame("notice", dict(dropped=warned))
                if e["seq"] > last: last = e["seq"]; yield frame("trace", e, last)
        finally:
            with self.lock: self.subs.discard(sub)

hub = Hub()
_cur = contextvars.ContextVar("helpdesk_trace", default=None)

def _safe(fn):
    @functools.wraps(fn)
    def w(*a, **k):
        try: return fn(*a, **k)
        except Exception: hub.note_error()
    return w


# ---------------------------------------------------------------- per-request trace
class Req:
    def __init__(self, rid, method, path):
        self.rid, self.method, self.path, self.t0 = rid, method, path, time.monotonic()
        self.op, self.stage, self.why_text, self.user = operation(method, path), "received", None, None
        self.steps, self.fault, self.fault_at, self.n, self.status = [], None, 0, 0, None
        self.written, self.committing, self.committed, self.rollback = [], False, False, None

    def emit(self, stage, status, title, message, **detail):
        ev = dict(rid=self.rid, method=self.method, path=self.path, stage=stage, status=status, title=title,
                  message=clip(message), t=datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                  ms=round((time.monotonic() - self.t0) * 1000),
                  detail={k: (clip(v, 200) if isinstance(v, str) else v) for k, v in detail.items() if v is not None})
        self.steps.append((stage, status, title)); self.n += 1
        hub.publish(ev)
        return ev

    def mark_fault(self, **f):
        if self.fault is None: self.fault, self.fault_at = dict(stage=self.stage, **f), len(self.steps)

    # -- stages reported by application code
    @_safe
    def set_stage(self, name): self.stage, self.why_text = name, None
    @_safe
    def why(self, text): self.why_text = clip(text, 200)
    @_safe
    def who(self, uid, role): self.user = f"{role} (user #{uid})"
    @_safe
    def step(self, stage, title, message, status="ok", **detail): self.emit(stage, status, title, message, **detail)

    # -- database (called from SQLAlchemy hooks and transaction())
    @_safe
    def db_begin(self, label):
        self.stage = "database"; self.why_text = None
        self.emit("database", "info", "Database operation started", label)
    @_safe
    def db_flush(self, inserted, updated, deleted):
        parts = [f"{verb} {', '.join(sorted({ROWS.get(n, n) for n in names}))}"
                 for verb, names in (("inserted", inserted), ("updated", updated), ("deleted", deleted)) if names]
        if not parts: return
        self.written += inserted + updated + deleted
        self.emit("database", "ok", "Rows written (not committed yet)", "; ".join(parts).capitalize() + ". Still inside the open transaction.")
    @_safe
    def db_before_commit(self): self.committing = True
    @_safe
    def db_commit(self):
        self.committing, self.committed = False, True
        self.emit("database", "ok", "Transaction committed", "The database confirmed the commit.")
    @_safe
    def db_rollback(self):
        if self.rollback is None:
            self.rollback = "confirmed"; self.committing = False
            self.emit("database", "info", "Transaction rolled back", "The database transaction was rolled back; its changes were discarded.")
    @_safe
    def rollback_issued(self, ok):
        if self.rollback == "confirmed": return
        self.rollback = "issued" if ok else "failed"
        if ok: self.emit("database", "info", "Rollback issued", "Rollback was requested and completed without error. No commit was recorded." if not self.committed
                         else "Rollback was requested, but an earlier commit in this request had already been committed.")
        else: self.emit("database", "warn", "Rollback not completed", "The rollback request itself failed, so the transaction state cannot be confirmed.")
    @_safe
    def db_failed(self, exc):
        info = classify(exc); self.stage = self.stage if self.stage == "database" else "database"
        db = info["category"].startswith("database")
        self.mark_fault(kind="exception", status=500, cause="known" if db else "unknown", origin=origin(exc), exc_id=id(exc), **info)
        self.emit("database", "fail", "Database operation failed" if db else "Unexpected error", info["explanation"],
                  error_type=info["type"], category=info["category"], origin=origin(exc))

    # -- failures seen by the central error path
    @_safe
    def on_http(self, status, detail):
        stage = self.stage
        msg = explain_http(status, stage, detail, self.why_text)
        title = FAIL_TITLE.get(stage) if status < 500 or stage != "route" else None
        title = title or ("Request rejected" if status < 500 else "Application error")
        self.mark_fault(kind="http", status=status, type="HTTPException", category="application", cause="known",
                        explanation=msg, app_message=clip(detail, 160))
        self.emit(stage, "warn" if status < 500 else "fail", title, msg, http_status=status, error_type="HTTPException",
                  app_message=clip(detail, 160))
    @_safe
    def on_validation(self, errors):
        items = [dict(field=".".join(str(p) for p in e.get("loc", ()) if p != "body") or "body", message=clip(e.get("msg", ""), 120))
                 for e in (errors or [])[:8]]
        msg = f"{len(errors or [])} problem(s) in the submitted data: " + "; ".join(f"{i['field']}: {i['message']}" for i in items)
        self.stage = "validation"
        self.mark_fault(kind="validation", status=422, type="RequestValidationError", category="validation", cause="known", explanation=msg)
        self.emit("validation", "warn", "Input validation failed", msg, http_status=422, error_type="RequestValidationError", fields=items)
    @_safe
    def on_exception(self, exc):
        if self.fault and self.fault.get("exc_id") == id(exc): return
        if type(exc).__name__ == "ClientDisconnect":
            self.emit(self.stage, "warn", "Client disconnected", "The browser closed the connection before the request finished."); return
        info = classify(exc); db = info["category"].startswith("database")
        self.mark_fault(kind="exception", status=500, cause="known" if db else "unknown", origin=origin(exc), exc_id=id(exc), **info)
        title = f"Database error during {DURING.get(self.stage, 'request handling')}" if db else "Unexpected error"
        self.emit(self.stage, "fail", title, info["explanation"], error_type=info["type"], category=info["category"], origin=origin(exc))

    # -- outcome
    def tx(self, problem):
        if self.committed: return "committed", ("Changes were already committed before the failure, so the data exists even though the request ended with an error." if problem else "Changes were committed to the database.")
        if self.rollback == "confirmed": return "rolled_back", "The transaction was rolled back. Nothing was committed."
        if self.committing: return "commit_unconfirmed", "The failure happened while committing and no commit confirmation was received, so the final state in the database cannot be confirmed from the application."
        if self.rollback == "issued": return "rollback_issued", "A rollback was issued. No commit was recorded."
        if self.rollback == "failed": return "rollback_failed", "The rollback could not be completed. No commit was recorded."
        if self.written: return "uncommitted", "Rows had been written but no commit was recorded; an uncommitted session is discarded when it closes."
        return "none", "No database write was recorded."

    def analysis(self, status):
        problem = status >= 400 or self.fault is not None
        f = self.fault or ({} if not problem else dict(stage=self.stage, type="HTTP", category="application", cause="unknown",
                           explanation=f"The application returned HTTP {status}; no further detail was recorded.", status=status))
        state, text = self.tx(problem)
        done = [t for (st, s, t) in (self.steps[:self.fault_at] if self.fault else self.steps) if s == "ok" and st != "response"]
        return dict(outcome="success" if not problem else ("rejected" if status < 500 else "failed"), operation=self.op,
                    request=f"{self.method} {self.path}", stage=f.get("stage", self.stage), stage_label=STAGE.get(f.get("stage", self.stage), ""),
                    completed=done, fault=({k: v for k, v in f.items() if k != "exc_id"} if problem else None),
                    transaction=dict(state=state, text=text), request_stopped=problem, http_status=status, http_phrase=phrase(status),
                    events=self.n + 1, user=self.user)

    @_safe
    def on_response(self, status):
        if self.status is not None: return
        self.status = status
        a = self.analysis(status)
        self.stage = "response"
        st = "ok" if a["outcome"] == "success" else ("warn" if a["outcome"] == "rejected" else "fail")
        self.emit("response", st, f"HTTP {status} returned", f"The application returned HTTP {status} {phrase(status)}".strip() + f" after {round((time.monotonic() - self.t0) * 1000)} ms.",
                  http_status=status, analysis=a)


# ---------------------------------------------------------------- helpers used by application code (all no-ops without a request)
def _c(): return _cur.get()
def stage(name):
    c = _c()
    if c: c.set_stage(name)
def why(text):
    c = _c()
    if c: c.why(text)
def user(uid, role):
    c = _c()
    if c: c.who(uid, role)
def step(st, title, message, status="ok", **detail):
    c = _c()
    if c: c.step(st, title, message, status, **detail)
def on_http_exception(status, detail):
    c = _c()
    if c: c.on_http(status, detail)
def on_validation_error(errors):
    c = _c()
    if c: c.on_validation(errors)

@contextlib.contextmanager
def transaction(db, label):
    """Wrap a unit of database work. Commit/flush/rollback evidence comes from the SQLAlchemy hooks;
    this adds the start marker and makes a failed transaction roll back explicitly and visibly."""
    c = _c()
    if c: c.db_begin(label)
    try:
        yield
    except Exception as exc:
        if c and not hasattr(exc, "status_code"): c.db_failed(exc)
        try: db.rollback()
        except Exception:
            if c: c.rollback_issued(False)
        else:
            if c: c.rollback_issued(True)
        raise

def install_db_hooks():
    """Report real flush / commit / rollback events of every Session. Requires SQLAlchemy."""
    try:
        from sqlalchemy import event
        from sqlalchemy.orm import Session
    except Exception: log.warning("SQLAlchemy hooks unavailable; commit/rollback events disabled", exc_info=True); return
    def names(objs): return [type(o).__name__ for o in objs]
    @_safe
    def flush(s, ctx_):
        c = _c()
        if c: c.db_flush(names(s.new), names(s.dirty), names(s.deleted))
    @_safe
    def before_commit(s):
        c = _c()
        if c: c.db_before_commit()
    @_safe
    def after_commit(s):
        c = _c()
        if c: c.db_commit()
    @_safe
    def after_rollback(s):
        c = _c()
        if c: c.db_rollback()
    for name, fn in (("after_flush", flush), ("before_commit", before_commit), ("after_commit", after_commit), ("after_rollback", after_rollback)):
        try: event.listen(Session, name, fn)
        except Exception: log.warning("could not register %s hook (ignored)", name, exc_info=True)


# ---------------------------------------------------------------- ASGI middleware
class TraceMiddleware:
    """Pure ASGI middleware: correlation ID, lifecycle events, the real response status, and the central 500 path."""
    def __init__(self, app): self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not hub.enabled or not tracked(scope.get("path", "")):
            return await self.app(scope, receive, send)
        c = token = None
        try:
            c = Req(secrets.token_hex(6), scope.get("method", "?"), clip(scope["path"], 200))
            token = _cur.set(c)
            c.emit("received", "ok", "Request received", f"{c.method} {c.path} - {c.op}")
        except Exception: hub.note_error()
        if c is None: return await self.app(scope, receive, send)
        started = False

        async def tsend(msg):
            nonlocal started
            if msg["type"] == "http.response.start":
                started = True
                msg = {**msg, "headers": [*msg.get("headers", []), (b"x-request-id", c.rid.encode())]}
                c.on_response(msg["status"])
            await send(msg)
        try:
            await self.app(scope, receive, tsend)
        except Exception as exc:
            c.on_exception(exc)
            if started or type(exc).__name__ == "ClientDisconnect": raise
            logging.getLogger("uvicorn.error").error("Exception in ASGI application", exc_info=exc)
            body = json.dumps({"detail": "Internal server error", "request_id": c.rid}).encode()
            await tsend({"type": "http.response.start", "status": 500, "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
            await tsend({"type": "http.response.body", "body": body})
        finally:
            if token is not None: _cur.reset(token)
