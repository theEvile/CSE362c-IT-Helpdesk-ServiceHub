import sys, getpass
from sqlalchemy import select
from .core import Session
from .models import Category
from .main import Register, make_user

def seed():
    with Session() as db:
        rows = {c.name: c for c in db.scalars(select(Category))}
        for old, new in {"Network and Wi-Fi": "Wi-Fi", "Account and Password": "Account Issues"}.items():
            if old in rows and new not in rows:
                rows[old].name = new; rows[new] = rows.pop(old)
        have = set(rows)
        for n in ["Wi-Fi", "Software", "Hardware", "Account Issues"]:
            if n not in have: db.add(Category(name=n))
        db.commit()

def create_admin():
    data = Register(full_name=input("Name: "), email=input("Email: "), user_type="staff",
                    password=getpass.getpass("Password (10+ chars): "))
    with Session() as db: make_user(db, data, "admin")
    print("Admin created")

if __name__ == "__main__":
    {"seed": seed, "create-admin": create_admin}[sys.argv[1]]()
