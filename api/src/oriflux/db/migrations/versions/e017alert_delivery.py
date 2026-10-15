"""Per-channel alert delivery and recovery measurements."""
from alembic import op
import sqlalchemy as sa
revision = "e017delivery"
down_revision = "e016audit"
branch_labels = None
depends_on = None

def upgrade() -> None:
    op.add_column("alert_events", sa.Column("resolved_value", sa.Float()))
    op.add_column("alert_events", sa.Column("delivery_status", sa.JSON()))
    op.add_column("alert_events", sa.Column("diagnosis", sa.String(4096)))
    op.add_column("alert_events", sa.Column("diagnosis_attempted_at", sa.DateTime(timezone=True)))
    op.execute("UPDATE alert_events SET diagnosis_attempted_at = fired_at")

def downgrade() -> None:
    for column in ("diagnosis_attempted_at", "diagnosis", "delivery_status", "resolved_value"):
        op.drop_column("alert_events", column)
