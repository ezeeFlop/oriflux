"""Scoped agent keys, expiry and security audit trail."""
from alembic import op
import sqlalchemy as sa
revision = "e016audit"
down_revision = "d5f1a9c3b720"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("alert_rules", sa.Column("last_evaluated_at", sa.DateTime(timezone=True)))
    for column in ("firing_notified_at", "resolved_notified_at", "notification_attempt_at"):
        op.add_column("alert_events", sa.Column(column, sa.DateTime(timezone=True)))
    # Existing alerts predate the delivery ledger; do not replay historical mail.
    op.execute("UPDATE alert_events SET firing_notified_at = fired_at, "
               "resolved_notified_at = resolved_at")
    op.add_column("api_keys", sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id")))
    op.add_column("api_keys", sa.Column("expires_at", sa.DateTime(timezone=True)))
    op.add_column("api_keys", sa.Column("last_used_at", sa.DateTime(timezone=True)))
    op.add_column("api_keys", sa.Column("allowed_operations", sa.JSON()))
    op.create_table("audit_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("org_id", sa.Uuid(), sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("actor_id", sa.String(64), nullable=False),
        sa.Column("action", sa.String(64), nullable=False),
        sa.Column("target_id", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False))
    op.create_index("ix_audit_events_org_id", "audit_events", ["org_id"])


def downgrade() -> None:
    op.drop_column("alert_rules", "last_evaluated_at")
    for column in ("firing_notified_at", "resolved_notified_at", "notification_attempt_at"):
        op.drop_column("alert_events", column)
    op.drop_table("audit_events")
    for column in ("allowed_operations", "last_used_at", "expires_at", "project_id"):
        op.drop_column("api_keys", column)
