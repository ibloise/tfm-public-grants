"""Artefactos derivados enlazados a conversaciones."""

from alembic import op
from public_grants.persistence.models import Base

revision = "0005_conversation_results"
down_revision = "0004_investigation_provenance"
branch_labels = None
depends_on = None


def upgrade():
    Base.metadata.create_all(bind=op.get_bind())


def downgrade():
    op.get_bind().exec_driver_sql("DROP TABLE IF EXISTS conversation_results")
