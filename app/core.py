import os
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

def require(name):
    v = os.getenv(name)
    if not v: raise RuntimeError(f"Missing required setting: {name}")
    return v

SECRET = require("JWT_SECRET_KEY")
if len(SECRET) < 32: raise RuntimeError("JWT_SECRET_KEY needs 32+ characters")
TTL = int(os.getenv("JWT_ACCESS_TOKEN_EXPIRE_MINUTES", "60"))
SECURE = os.getenv("COOKIE_SECURE", "true").lower() == "true"
engine = create_engine(require("DATABASE_URL"), pool_pre_ping=True)
Session = sessionmaker(engine, expire_on_commit=False)

def get_db():
    with Session() as s:
        yield s
