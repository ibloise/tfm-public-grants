"""Índices vigentes, procedencia de chunks y progreso del pipeline DATA-002."""

from alembic import op
from sqlalchemy import inspect
from public_grants.persistence.models import Base

revision = "0002_integrated_pipeline"
down_revision = "0001_operational_schema"
branch_labels = None
depends_on = None


def _columns(table):
    return {col["name"] for col in inspect(op.get_bind()).get_columns(table)}


def upgrade():
    bind = op.get_bind()
    # Crea las tablas nuevas. create_all no altera las existentes.
    Base.metadata.create_all(bind=bind)
    additions = {
        "chunks": {"chunking_version": ("VARCHAR(120)", "'structural-v2'")},
        "chunk_occurrences": {
            "relation": ("VARCHAR(100)", None),
            "provenance": ("TEXT", "'{}'"),
        },
        "chunk_embeddings": {
            "dimensions": ("INTEGER", "384"),
            "dtype": ("VARCHAR(24)", "'float32'"),
            "normalized": ("BOOLEAN", "1"),
            "representation_hash": ("VARCHAR(64)", "''"),
        },
        "grant_embeddings": {
            "dimensions": ("INTEGER", "384"),
            "dtype": ("VARCHAR(24)", "'float32'"),
            "normalized": ("BOOLEAN", "1"),
            "representation_hash": ("VARCHAR(64)", "''"),
        },
        "grant_search_representations": {"fingerprint": ("VARCHAR(64)", "''")},
        "grant_classifications": {"context_fingerprint": ("VARCHAR(64)", "''")},
        "investigations": {
            "objective": ("VARCHAR(240)", "'general'"),
            "scope": ("TEXT", "'{}'"),
            "configuration_fingerprint": ("VARCHAR(64)", "''"),
        },
    }
    for table, wanted in additions.items():
        if table not in inspect(bind).get_table_names():
            continue
        for name, (kind, default) in wanted.items():
            if name in _columns(table):
                continue
            declaration = f"ALTER TABLE {table} ADD COLUMN {name} {kind}"
            if default is not None:
                declaration += f" NOT NULL DEFAULT {default}"
            bind.exec_driver_sql(declaration)
    if "uq_representation_processing" in {
        x.get("name")
        for x in inspect(bind).get_unique_constraints("document_representations")
    }:
        with op.batch_alter_table(
            "document_representations", recreate="always"
        ) as batch:
            batch.drop_constraint("uq_representation_processing", type_="unique")
            batch.create_unique_constraint(
                "uq_representation_processing_kind",
                ["object_id", "processor", "version", "config_hash", "kind"],
            )
    # DATA-001 tenía unicidad solo por convocatoria y documentos; permite ahora
    # separar objetivos y configuración de investigación.
    if "uq_investigation_docs" in {
        x.get("name") for x in inspect(bind).get_unique_constraints("investigations")
    }:
        with op.batch_alter_table("investigations", recreate="always") as batch:
            batch.drop_constraint("uq_investigation_docs", type_="unique")
            batch.create_unique_constraint(
                "uq_investigation_identity",
                [
                    "grant_id",
                    "document_fingerprint",
                    "objective",
                    "configuration_fingerprint",
                ],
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
    bind = op.get_bind()
    for name in (
        "grant_lexical_au",
        "grant_lexical_ad",
        "grant_lexical_ai",
        "lexical_documents_au",
    ):
        bind.exec_driver_sql(f"DROP TRIGGER IF EXISTS {name}")
    # Deliberadamente no elimina tablas de datos ni revierte la identidad de investigaciones.
