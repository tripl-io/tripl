"""Keep hourly notification timing separate from anomaly visibility."""

import sqlalchemy as sa
from alembic import op

revision = "a1c73de90bf2"
down_revision = "e2a4c6f8b0d1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "alert_rules",
        sa.Column(
            "confirm_hourly_anomalies", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
    )
    op.add_column(
        "metric_anomalies",
        sa.Column("notification_timing", sa.String(16), nullable=False, server_default="immediate"),
    )


def downgrade() -> None:
    op.drop_column("alert_rules", "confirm_hourly_anomalies")
    op.drop_column("metric_anomalies", "notification_timing")
