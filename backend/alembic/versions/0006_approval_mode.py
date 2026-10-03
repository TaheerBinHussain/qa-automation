"""how a test case was approved: individually or in bulk

Revision ID: 0006
Revises: 0005
"""
import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("test_cases", sa.Column("approval_mode", sa.String(20), nullable=False, server_default=""))
    # Backfill: approvals by the same person within two seconds of other approvals in the project were one bulk action
    # (e.g. 198 tests of the Zahrun project share one timestamp); anything else was approved on its own.
    op.execute("""
        UPDATE test_cases t SET approval_mode = CASE WHEN EXISTS (
            SELECT 1 FROM test_cases o
            WHERE o.project_id = t.project_id AND o.id <> t.id AND o.approved_at IS NOT NULL
              AND o.approved_by IS NOT DISTINCT FROM t.approved_by
              AND abs(extract(epoch FROM (o.approved_at - t.approved_at))) < 2
        ) THEN 'bulk' ELSE 'individual' END
        WHERE t.approved_at IS NOT NULL
    """)


def downgrade() -> None:
    op.drop_column("test_cases", "approval_mode")
