"""Esquema operativo inicial DATA-001."""

from alembic import op
from public_grants.persistence.models import Base

revision = "0001_operational_schema"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    Base.metadata.create_all(bind=bind)
    bind.exec_driver_sql(
        "CREATE VIRTUAL TABLE IF NOT EXISTS document_fts USING fts5(text, context, content='lexical_documents', content_rowid='rowid')"
    )
    bind.exec_driver_sql(
        "CREATE VIRTUAL TABLE IF NOT EXISTS grant_fts USING fts5(text, content='grant_lexical_index', content_rowid='rowid')"
    )
    bind.exec_driver_sql(
        "CREATE TRIGGER IF NOT EXISTS lexical_documents_ai AFTER INSERT ON lexical_documents BEGIN INSERT INTO document_fts(rowid,text,context) VALUES(new.rowid,new.text,new.context); END"
    )
    bind.exec_driver_sql(
        "CREATE TRIGGER IF NOT EXISTS lexical_documents_ad AFTER DELETE ON lexical_documents BEGIN INSERT INTO document_fts(document_fts,rowid,text,context) VALUES('delete',old.rowid,old.text,old.context); END"
    )
    bind.exec_driver_sql(
        "CREATE TRIGGER IF NOT EXISTS grant_lexical_ai AFTER INSERT ON grant_lexical_index BEGIN INSERT INTO grant_fts(rowid,text) VALUES(new.rowid,new.text); END"
    )
    bind.exec_driver_sql(
        "CREATE TRIGGER IF NOT EXISTS grant_lexical_ad AFTER DELETE ON grant_lexical_index BEGIN INSERT INTO grant_fts(grant_fts,rowid,text) VALUES('delete',old.rowid,old.text); END"
    )
    bind.exec_driver_sql(
        "CREATE TRIGGER IF NOT EXISTS lexical_documents_au AFTER UPDATE ON lexical_documents BEGIN INSERT INTO document_fts(document_fts,rowid,text,context) VALUES('delete',old.rowid,old.text,old.context); INSERT INTO document_fts(rowid,text,context) VALUES(new.rowid,new.text,new.context); END"
    )
    bind.exec_driver_sql(
        "CREATE TRIGGER IF NOT EXISTS grant_lexical_au AFTER UPDATE ON grant_lexical_index BEGIN INSERT INTO grant_fts(grant_fts,rowid,text) VALUES('delete',old.rowid,old.text); INSERT INTO grant_fts(rowid,text) VALUES(new.rowid,new.text); END"
    )


def downgrade():
    bind = op.get_bind()
    for name in (
        "grant_lexical_au",
        "grant_lexical_ad",
        "grant_lexical_ai",
        "lexical_documents_au",
        "lexical_documents_ad",
        "lexical_documents_ai",
    ):
        bind.exec_driver_sql(f"DROP TRIGGER IF EXISTS {name}")
    bind.exec_driver_sql("DROP TABLE IF EXISTS grant_fts")
    bind.exec_driver_sql("DROP TABLE IF EXISTS document_fts")
    Base.metadata.drop_all(bind=bind)
