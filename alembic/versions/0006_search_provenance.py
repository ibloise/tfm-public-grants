"""Procedencia documental de cada resultado de recuperación."""

from alembic import op
from sqlalchemy import Column, ForeignKey, String, inspect
from public_grants.persistence.models import Base

revision = "0006_search_provenance"
down_revision = "0005_conversation_results"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    Base.metadata.create_all(bind=bind)
    columns = {row["name"] for row in inspect(bind).get_columns("search_results")}
    for name in (
        "lexical_documents_ai",
        "lexical_documents_ad",
        "lexical_documents_au",
        "grant_lexical_ai",
        "grant_lexical_ad",
        "grant_lexical_au",
        "chunk_lexical_ai",
        "chunk_lexical_ad",
        "chunk_lexical_au",
    ):
        bind.exec_driver_sql(f"DROP TRIGGER IF EXISTS {name}")
    with op.batch_alter_table("search_results", recreate="always") as batch:
        if "document_representation_id" not in columns:
            batch.add_column(
                Column(
                    "document_representation_id",
                    String(36),
                    ForeignKey(
                        "document_representations.id",
                        name="fk_search_results_document_representation_id_document_representations",
                    ),
                )
            )
        if "capture_id" not in columns:
            batch.add_column(
                Column(
                    "capture_id",
                    String(36),
                    ForeignKey(
                        "grant_captures.id",
                        name="fk_search_results_capture_id_grant_captures",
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
                        name="fk_search_results_reference_id_document_references",
                    ),
                )
            )
    # Rebuild lexical triggers that are paused for SQLite's table rename.
    bind.exec_driver_sql(
        "CREATE TRIGGER IF NOT EXISTS lexical_documents_ai AFTER INSERT ON lexical_documents BEGIN INSERT INTO document_fts(rowid,text,context) VALUES(new.rowid,new.text,new.context); END"
    )
    bind.exec_driver_sql(
        "CREATE TRIGGER IF NOT EXISTS lexical_documents_ad AFTER DELETE ON lexical_documents BEGIN INSERT INTO document_fts(document_fts,rowid,text,context) VALUES('delete',old.rowid,old.text,old.context); END"
    )
    bind.exec_driver_sql(
        "CREATE TRIGGER IF NOT EXISTS lexical_documents_au AFTER UPDATE ON lexical_documents BEGIN INSERT INTO document_fts(document_fts,rowid,text,context) VALUES('delete',old.rowid,old.text,old.context); INSERT INTO document_fts(rowid,text,context) VALUES(new.rowid,new.text,new.context); END"
    )
    for table, fts in (
        ("grant_lexical_index", "grant_fts"),
        ("chunk_lexical_index", "chunk_fts"),
    ):
        prefix = "grant" if table.startswith("grant") else "chunk"
        bind.exec_driver_sql(
            f"CREATE TRIGGER IF NOT EXISTS {prefix}_lexical_ai AFTER INSERT ON {table} BEGIN INSERT INTO {fts}(rowid,text,context) VALUES(new.rowid,new.text,new.context); END"
            if prefix == "chunk"
            else f"CREATE TRIGGER IF NOT EXISTS {prefix}_lexical_ai AFTER INSERT ON {table} BEGIN INSERT INTO {fts}(rowid,text) VALUES(new.rowid,new.text); END"
        )
        if prefix == "chunk":
            bind.exec_driver_sql(
                f"CREATE TRIGGER IF NOT EXISTS {prefix}_lexical_ad AFTER DELETE ON {table} BEGIN INSERT INTO {fts}({fts},rowid,text,context) VALUES('delete',old.rowid,old.text,old.context); END"
            )
            bind.exec_driver_sql(
                f"CREATE TRIGGER IF NOT EXISTS {prefix}_lexical_au AFTER UPDATE ON {table} BEGIN INSERT INTO {fts}({fts},rowid,text,context) VALUES('delete',old.rowid,old.text,old.context); INSERT INTO {fts}(rowid,text,context) VALUES(new.rowid,new.text,new.context); END"
            )
        else:
            bind.exec_driver_sql(
                f"CREATE TRIGGER IF NOT EXISTS {prefix}_lexical_ad AFTER DELETE ON {table} BEGIN INSERT INTO {fts}({fts},rowid,text) VALUES('delete',old.rowid,old.text); END"
            )
            bind.exec_driver_sql(
                f"CREATE TRIGGER IF NOT EXISTS {prefix}_lexical_au AFTER UPDATE ON {table} BEGIN INSERT INTO {fts}({fts},rowid,text) VALUES('delete',old.rowid,old.text); INSERT INTO {fts}(rowid,text) VALUES(new.rowid,new.text); END"
            )


def downgrade():
    with op.batch_alter_table("search_results") as batch:
        batch.drop_constraint(
            "fk_search_results_capture_id_grant_captures", type_="foreignkey"
        )
        batch.drop_constraint(
            "fk_search_results_reference_id_document_references", type_="foreignkey"
        )
        batch.drop_constraint(
            "fk_search_results_document_representation_id_document_representations",
            type_="foreignkey",
        )
        batch.drop_column("reference_id")
        batch.drop_column("capture_id")
        batch.drop_column("document_representation_id")
