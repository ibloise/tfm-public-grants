"""Índice léxico por fragmento para recuperación y trazabilidad DATA-003."""

from alembic import op
from sqlalchemy import inspect
from public_grants.persistence.models import Base

revision = "0003_agent_operational_indexes"
down_revision = "0002_integrated_pipeline"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    Base.metadata.create_all(bind=bind)
    bind.exec_driver_sql(
        "CREATE VIRTUAL TABLE IF NOT EXISTS chunk_fts USING fts5(text, context, content='chunk_lexical_index', content_rowid='rowid')"
    )
    bind.exec_driver_sql(
        "CREATE TRIGGER IF NOT EXISTS chunk_lexical_ai AFTER INSERT ON chunk_lexical_index BEGIN INSERT INTO chunk_fts(rowid,text,context) VALUES(new.rowid,new.text,new.context); END"
    )
    bind.exec_driver_sql(
        "CREATE TRIGGER IF NOT EXISTS chunk_lexical_ad AFTER DELETE ON chunk_lexical_index BEGIN INSERT INTO chunk_fts(chunk_fts,rowid,text,context) VALUES('delete',old.rowid,old.text,old.context); END"
    )
    bind.exec_driver_sql(
        "CREATE TRIGGER IF NOT EXISTS chunk_lexical_au AFTER UPDATE ON chunk_lexical_index BEGIN INSERT INTO chunk_fts(chunk_fts,rowid,text,context) VALUES('delete',old.rowid,old.text,old.context); INSERT INTO chunk_fts(rowid,text,context) VALUES(new.rowid,new.text,new.context); END"
    )


def downgrade():
    bind = op.get_bind()
    for name in ("chunk_lexical_au", "chunk_lexical_ad", "chunk_lexical_ai"):
        bind.exec_driver_sql(f"DROP TRIGGER IF EXISTS {name}")
    bind.exec_driver_sql("DROP TABLE IF EXISTS chunk_fts")
    bind.exec_driver_sql("DROP TABLE IF EXISTS chunk_lexical_index")
