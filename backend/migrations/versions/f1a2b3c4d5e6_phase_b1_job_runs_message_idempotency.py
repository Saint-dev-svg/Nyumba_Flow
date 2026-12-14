"""phase b1: scheduled_job_runs table + message_logs.idempotency_key"""
from alembic import op
import sqlalchemy as sa

revision = "f1a2b3c4d5e6"
down_revision = "e5f60718293a"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "scheduled_job_runs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("job_name", sa.String(100), nullable=False),
        sa.Column("scheduled_for", sa.Date(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="running"),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("counts", sa.JSON(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("job_name", "scheduled_for", name="uq_scheduled_job_run_occurrence"),
        sa.CheckConstraint("status IN ('running', 'succeeded', 'failed')", name="ck_scheduled_job_run_status"),
    )
    op.create_index("ix_scheduled_job_runs_job_name", "scheduled_job_runs", ["job_name"])
    op.create_index("ix_scheduled_job_runs_scheduled_for", "scheduled_job_runs", ["scheduled_for"])
    op.create_index("ix_scheduled_job_runs_status_started", "scheduled_job_runs", ["status", "started_at"])

    # Nullable: existing/manual messages keep NULL; unique index in
    # PostgreSQL ignores NULLs, so only keyed sends are deduplicated.
    op.add_column("message_logs", sa.Column("idempotency_key", sa.String(255), nullable=True))
    op.create_index(
        "ix_message_logs_idempotency_key", "message_logs",
        ["idempotency_key"], unique=True,
    )


def downgrade():
    op.drop_index("ix_message_logs_idempotency_key", table_name="message_logs")
    op.drop_column("message_logs", "idempotency_key")
    op.drop_index("ix_scheduled_job_runs_status_started", table_name="scheduled_job_runs")
    op.drop_index("ix_scheduled_job_runs_scheduled_for", table_name="scheduled_job_runs")
    op.drop_index("ix_scheduled_job_runs_job_name", table_name="scheduled_job_runs")
    op.drop_table("scheduled_job_runs")
