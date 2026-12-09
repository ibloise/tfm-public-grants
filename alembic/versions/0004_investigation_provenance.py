"""Procedencia directa de evidencias documentales."""

from alembic import op
from sqlalchemy import inspect
from public_grants.persistence.models import Base

revision = "0004_investigation_provenance"
down_revision = "0003_agent_operational_indexes"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    Base.metadata.create_all(bind=bind)
    # SQLite vuelve a crear la tabla con batch mode; se pausan temporalmente
    # triggers FTS para que no apunten a tablas shadow durante el rename.
    for name in (
        "lexical_documents_ai",
        "lexical_documents_ad",
        "lexical_documents_au",
        "grant_lexical_ai",
        "grant_lexical_ad",
        "grant_lexical_au",
    ):
        bind.exec_driver_sql(f"DROP TRIGGER IF EXISTS {name}")
    columns = {row["name"] for row in inspect(bind).get_columns("evidences")}
    from sqlalchemy import Column, ForeignKey, String

    with op.batch_alter_table("evidences", recreate="always") as batch:
        if "capture_id" not in columns:
            batch.add_column(
                Column(
                    "capture_id",
                    String(36),
                    ForeignKey(
                        "grant_captures.id",
                        name="fk_evidences_capture_id_grant_captures",
                    ),
                )
            )
        if "reference_id" not in columns:
            batch.add_column(
                Column(
                    "reference_id",
                    String(36),
                    ForeignKey(
                        "document_references.id",
                        name="fk_evidences_reference_id_document_references",
                    ),
                )
            )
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
        "CREATE TRIGGER IF NOT EXISTS lexical_documents_au AFTER UPDATE ON lexical_documents BEGIN INSERT INTO document_fts(document_fts,rowid,text,context) VALUES('delete',old.rowid,old.text,old.context); INSERT INTO document_fts(rowid,text,context) VALUES(new.rowid,new.text,new.context); END"
    )
    bind.exec_driver_sql(
        "CREATE TRIGGER IF NOT EXISTS grant_lexical_ai AFTER INSERT ON grant_lexical_index BEGIN INSERT INTO grant_fts(rowid,text) VALUES(new.rowid,new.text); END"
    )
    bind.exec_driver_sql(
        "CREATE TRIGGER IF NOT EXISTS grant_lexical_ad AFTER DELETE ON grant_lexical_index BEGIN INSERT INTO grant_fts(grant_fts,rowid,text) VALUES('delete',old.rowid,old.text); END"
    )
    bind.exec_driver_sql(
        "CREATE TRIGGER IF NOT EXISTS grant_lexical_au AFTER UPDATE ON grant_lexical_index BEGIN INSERT INTO grant_fts(grant_fts,rowid,text) VALUES('delete',old.rowid,old.text); INSERT INTO grant_fts(rowid,text) VALUES(new.rowid,new.text); END"
    )


def downgrade():
    with op.batch_alter_table("evidences") as batch:
        batch.drop_constraint(
            "fk_evidences_reference_id_document_references", type_="foreignkey"
        )
        batch.drop_constraint(
            "fk_evidences_capture_id_grant_captures", type_="foreignkey"
        )
        batch.drop_column("reference_id")
        batch.drop_column("capture_id")
