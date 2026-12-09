"""Identidad de reintentos de turnos DATA-004."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = "0008_turn_attempts"
down_revision = "0007_characterization_compatibility"
branch_labels = None
depends_on = None


def upgrade():
    columns = {x["name"] for x in inspect(op.get_bind()).get_columns("turns")}
    if "attempt" not in columns:
        op.add_column(
            "turns",
            sa.Column("attempt", sa.Integer(), nullable=False, server_default="1"),
        )
    if "retry_of_turn_id" not in columns:
        op.add_column(
            "turns",
            sa.Column(
                "retry_of_turn_id",
                sa.String(length=64),
                sa.ForeignKey("turns.id", name="fk_turns_retry_of_turn_id_turns"),
                nullable=True,
            ),
        )
    if "logical_turn_id" not in columns:
        op.add_column(
            "turns", sa.Column("logical_turn_id", sa.String(length=64), nullable=True)
        )
    op.execute("UPDATE turns SET logical_turn_id=id WHERE logical_turn_id IS NULL")


def downgrade():
    op.drop_column("turns", "logical_turn_id")
    op.drop_column("turns", "retry_of_turn_id")
    op.drop_column("turns", "attempt")
