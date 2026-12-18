from alembic import context
from app.core import engine
from app.models import Base
with engine.connect() as c:
    context.configure(connection=c, target_metadata=Base.metadata)
    with context.begin_transaction():
        context.run_migrations()
