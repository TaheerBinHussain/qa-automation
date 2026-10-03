"""ENVIRONMENT result status (rate limiting, bot protection, outages) and its per-run count

Revision ID: 0005
Revises: 0004
"""
import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column("test_results", "status", type_=sa.String(16), existing_type=sa.String(10), existing_nullable=False)
    op.add_column("test_runs", sa.Column("environment", sa.Integer(), nullable=False, server_default="0"))


def downgrade() -> None:
    op.drop_column("test_runs", "environment")
    op.execute("UPDATE test_results SET status = 'BLOCKED' WHERE status = 'ENVIRONMENT'")
    op.alter_column("test_results", "status", type_=sa.String(10), existing_type=sa.String(16), existing_nullable=False)
