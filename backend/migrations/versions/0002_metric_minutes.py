"""metric minutes

Per-minute telemetry aggregates for the admin metrics API, and the markers that make
saving them safe to retry. No foreign keys: nothing here belongs to a user.

Revision ID: 0002
Revises: 0001
"""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "metric_minutes",
        sa.Column("minute", sa.BigInteger(), nullable=False),
        sa.Column("series", sa.String(length=32), nullable=False),
        sa.Column("dim_a", sa.String(length=24), nullable=False),
        sa.Column("dim_b", sa.String(length=24), nullable=False),
        sa.Column("count", sa.BigInteger(), nullable=False),
        sa.Column("sum_value", sa.Float(), nullable=False),
        sa.Column("max_value", sa.Float(), nullable=False),
        sa.Column("last_value", sa.Float(), nullable=False),
        sa.Column("bucket_version", sa.SmallInteger(), nullable=False),
        # Histogram buckets, as app.db.models.BUCKET_COLUMNS: written out, so this
        # migration never changes with the application code.
        sa.Column("b00", sa.Integer(), nullable=False),
        sa.Column("b01", sa.Integer(), nullable=False),
        sa.Column("b02", sa.Integer(), nullable=False),
        sa.Column("b03", sa.Integer(), nullable=False),
        sa.Column("b04", sa.Integer(), nullable=False),
        sa.Column("b05", sa.Integer(), nullable=False),
        sa.Column("b06", sa.Integer(), nullable=False),
        sa.Column("b07", sa.Integer(), nullable=False),
        sa.Column("b08", sa.Integer(), nullable=False),
        sa.Column("b09", sa.Integer(), nullable=False),
        sa.Column("b10", sa.Integer(), nullable=False),
        sa.Column("b11", sa.Integer(), nullable=False),
        sa.Column("b12", sa.Integer(), nullable=False),
        sa.Column("b13", sa.Integer(), nullable=False),
        sa.Column("b14", sa.Integer(), nullable=False),
        sa.Column("b15", sa.Integer(), nullable=False),
        sa.Column("b16", sa.Integer(), nullable=False),
        sa.Column("b17", sa.Integer(), nullable=False),
        sa.Column("b18", sa.Integer(), nullable=False),
        sa.Column("b19", sa.Integer(), nullable=False),
        sa.Column("b20", sa.Integer(), nullable=False),
        sa.Column("b21", sa.Integer(), nullable=False),
        sa.Column("b22", sa.Integer(), nullable=False),
        sa.Column("b23", sa.Integer(), nullable=False),
        sa.Column("b24", sa.Integer(), nullable=False),
        sa.Column("b25", sa.Integer(), nullable=False),
        sa.Column("b26", sa.Integer(), nullable=False),
        sa.Column("b27", sa.Integer(), nullable=False),
        sa.Column("b28", sa.Integer(), nullable=False),
        sa.Column("b29", sa.Integer(), nullable=False),
        sa.Column("b30", sa.Integer(), nullable=False),
        sa.Column("b31", sa.Integer(), nullable=False),
        sa.Column("b32", sa.Integer(), nullable=False),
        sa.Column("b33", sa.Integer(), nullable=False),
        sa.Column("b34", sa.Integer(), nullable=False),
        sa.Column("b35", sa.Integer(), nullable=False),
        sa.Column("b36", sa.Integer(), nullable=False),
        sa.Column("b37", sa.Integer(), nullable=False),
        sa.Column("b38", sa.Integer(), nullable=False),
        sa.Column("b39", sa.Integer(), nullable=False),
        sa.Column("b40", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint(
            "minute", "series", "dim_a", "dim_b", name=op.f("pk_metric_minutes")
        ),
    )
    with op.batch_alter_table("metric_minutes", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_metric_minutes_series_minute"), ["series", "minute"], unique=False
        )

    op.create_table(
        "metric_flushes",
        sa.Column("id", sa.String(length=48), nullable=False),
        sa.Column("minute", sa.BigInteger(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_metric_flushes")),
    )
    with op.batch_alter_table("metric_flushes", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_metric_flushes_minute"), ["minute"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("metric_flushes", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_metric_flushes_minute"))
    op.drop_table("metric_flushes")
    with op.batch_alter_table("metric_minutes", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_metric_minutes_series_minute"))
    op.drop_table("metric_minutes")
