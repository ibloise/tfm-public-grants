"""Formato detectado y estado de procesamiento de originales."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = "0009_document_format_classification"
down_revision = "0008_turn_attempts"
branch_labels = None
depends_on = None


def upgrade():
    columns = {
        item["name"] for item in inspect(op.get_bind()).get_columns("document_objects")
    }
    if "detected_format" not in columns:
        op.add_column(
            "document_objects",
            sa.Column("detected_format", sa.String(length=40), nullable=True),
        )
    if "format_detection_source" not in columns:
        op.add_column(
            "document_objects",
            sa.Column("format_detection_source", sa.String(length=40), nullable=True),
        )
    if "processing_status" not in columns:
        op.add_column(
            "document_objects",
            sa.Column(
                "processing_status",
                sa.String(length=32),
                nullable=False,
                server_default="pending",
            ),
        )
    if "processing_detail" not in columns:
        op.add_column(
            "document_objects", sa.Column("processing_detail", sa.Text(), nullable=True)
        )


def downgrade():
    op.drop_column("document_objects", "processing_detail")
    op.drop_column("document_objects", "processing_status")
    op.drop_column("document_objects", "format_detection_source")
    op.drop_column("document_objects", "detected_format")
