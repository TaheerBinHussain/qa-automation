"""test conditions on test cases; per-test-case check counts on results

Revision ID: 0003
Revises: 0002
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("test_cases", sa.Column("test_condition", sa.String(300), nullable=False, server_default=""))
    for col in ("checks_total", "checks_passed", "checks_failed", "checks_not_run"):
        op.add_column("test_results", sa.Column(col, sa.Integer(), nullable=False, server_default="0"))
    op.add_column("test_results", sa.Column("check_failures", postgresql.JSONB(), nullable=False, server_default="[]"))


def downgrade() -> None:
    op.drop_column("test_results", "check_failures")
    for col in ("checks_total", "checks_passed", "checks_failed", "checks_not_run"):
        op.drop_column("test_results", col)
    op.drop_column("test_cases", "test_condition")
