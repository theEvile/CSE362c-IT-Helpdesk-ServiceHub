from datetime import datetime, timezone
from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column as col

class Base(DeclarativeBase): pass
now = lambda: datetime.now(timezone.utc)
stamp = lambda **kw: col(DateTime(timezone=True), default=now, **kw)

class User(Base):
    __tablename__ = "users"
    __table_args__ = (CheckConstraint("role in ('requester','agent','admin')", name="ck_role"),)
    id: Mapped[int] = col(primary_key=True)
    full_name: Mapped[str] = col(String(120))
    email: Mapped[str] = col(String(254), unique=True)
    password_hash: Mapped[str] = col(String(255))
    role: Mapped[str] = col(String(20), default="requester")
    user_type: Mapped[str] = col(String(20))
    is_active: Mapped[bool] = col(default=True)
    created_at: Mapped[datetime] = stamp()
    updated_at: Mapped[datetime] = stamp(onupdate=now)

class Category(Base):
    __tablename__ = "categories"
    id: Mapped[int] = col(primary_key=True)
    name: Mapped[str] = col(String(80), unique=True)
    description: Mapped[str] = col(String(255), default="")
    is_active: Mapped[bool] = col(default=True)
    created_at: Mapped[datetime] = stamp()

class Ticket(Base):
    __tablename__ = "tickets"
    __table_args__ = (
        CheckConstraint("priority in ('Low','Normal','High')", name="ck_priority"),
        CheckConstraint("status in ('New','In Progress','Resolved','Closed')", name="ck_status"))
    id: Mapped[int] = col(primary_key=True)
    subject: Mapped[str] = col(String(150))
    description: Mapped[str] = col(Text)
    priority: Mapped[str] = col(String(10), default="Normal")
    status: Mapped[str] = col(String(20), default="New", index=True)
    requester_id: Mapped[int] = col(ForeignKey("users.id"), index=True)
    category_id: Mapped[int] = col(ForeignKey("categories.id"), index=True)
    assigned_agent_id: Mapped[int | None] = col(ForeignKey("users.id"), index=True)
    created_at: Mapped[datetime] = stamp(index=True)
    updated_at: Mapped[datetime] = stamp(onupdate=now)

class Comment(Base):
    __tablename__ = "ticket_comments"
    id: Mapped[int] = col(primary_key=True)
    ticket_id: Mapped[int] = col(ForeignKey("tickets.id"), index=True)
    author_id: Mapped[int] = col(ForeignKey("users.id"))
    message: Mapped[str] = col(Text)
    created_at: Mapped[datetime] = stamp()

class History(Base):
    __tablename__ = "ticket_status_history"
    id: Mapped[int] = col(primary_key=True)
    ticket_id: Mapped[int] = col(ForeignKey("tickets.id"), index=True)
    old_status: Mapped[str | None] = col(String(20))
    new_status: Mapped[str] = col(String(20))
    changed_by: Mapped[int] = col(ForeignKey("users.id"))
    created_at: Mapped[datetime] = stamp()
