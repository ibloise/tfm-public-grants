"""Compatibilidad explícita de caracterizaciones y su inferencia."""

from alembic import op
from sqlalchemy import Column, ForeignKey, String, inspect
from public_grants.persistence.models import Base

revision = "0007_characterization_compatibility"
down_revision = "0006_search_provenance"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    Base.metadata.create_all(bind=bind)
    columns = {
        row["name"] for row in inspect(bind).get_columns("grant_classifications")
    }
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
    with op.batch_alter_table("grant_classifications", recreate="always") as batch:
        if "status" not in columns:
            batch.add_column(
                Column("status", String(24), nullable=False, server_default="complete")
            )
        if "classifier_version" not in columns:
            batch.add_column(
                Column(
                    "classifier_version",
                    String(120),
                    nullable=False,
                    server_default="agent-001-v2",
                )
            )
        if "configuration_fingerprint" not in columns:
            batch.add_column(
                Column(
                    "configuration_fingerprint",
                    String(64),
                    nullable=False,
                    server_default="",
                )
            )
        if "inference_id" not in columns:
            batch.add_column(
                Column(
                    "inference_id",
                    String(36),
                    ForeignKey(
                        "model_inferences.id",
                        name="fk_grant_classifications_inference_id_model_inferences",
                    ),
                )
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
    for prefix, table, fts, has_context in (
        ("grant", "grant_lexical_index", "grant_fts", False),
        ("chunk", "chunk_lexical_index", "chunk_fts", True),
    ):
        if has_context:
            bind.exec_driver_sql(
                f"CREATE TRIGGER IF NOT EXISTS {prefix}_lexical_ai AFTER INSERT ON {table} BEGIN INSERT INTO {fts}(rowid,text,context) VALUES(new.rowid,new.text,new.context); END"
            )
            bind.exec_driver_sql(
                f"CREATE TRIGGER IF NOT EXISTS {prefix}_lexical_ad AFTER DELETE ON {table} BEGIN INSERT INTO {fts}({fts},rowid,text,context) VALUES('delete',old.rowid,old.text,old.context); END"
            )
            bind.exec_driver_sql(
                f"CREATE TRIGGER IF NOT EXISTS {prefix}_lexical_au AFTER UPDATE ON {table} BEGIN INSERT INTO {fts}({fts},rowid,text,context) VALUES('delete',old.rowid,old.text,old.context); INSERT INTO {fts}(rowid,text,context) VALUES(new.rowid,new.text,new.context); END"
            )
        else:
            bind.exec_driver_sql(
                f"CREATE TRIGGER IF NOT EXISTS {prefix}_lexical_ai AFTER INSERT ON {table} BEGIN INSERT INTO {fts}(rowid,text) VALUES(new.rowid,new.text); END"
            )
            bind.exec_driver_sql(
                f"CREATE TRIGGER IF NOT EXISTS {prefix}_lexical_ad AFTER DELETE ON {table} BEGIN INSERT INTO {fts}({fts},rowid,text) VALUES('delete',old.rowid,old.text); END"
            )
            bind.exec_driver_sql(
                f"CREATE TRIGGER IF NOT EXISTS {prefix}_lexical_au AFTER UPDATE ON {table} BEGIN INSERT INTO {fts}({fts},rowid,text) VALUES('delete',old.rowid,old.text); INSERT INTO {fts}(rowid,text) VALUES(new.rowid,new.text); END"
            )


def downgrade():
    with op.batch_alter_table("grant_classifications") as batch:
        batch.drop_constraint(
            "fk_grant_classifications_inference_id_model_inferences", type_="foreignkey"
        )
        for column in (
            "inference_id",
            "configuration_fingerprint",
            "classifier_version",
            "status",
        ):
            batch.drop_column(column)
