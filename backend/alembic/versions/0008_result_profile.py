"""Browser/viewport profile per result: one run can cover several browsers and screen sizes (Part 6)

Revision ID: 0008
Revises: 0007
"""
import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # '' = the run's single default profile (every run before this migration).
    op.add_column("test_results", sa.Column("profile", sa.String(60), nullable=False, server_default=""))
    op.drop_constraint("uq_result_attempt", "test_results", type_="unique")
    op.create_unique_constraint("uq_result_attempt", "test_results", ["run_id", "test_case_id", "profile", "attempt"])


def downgrade() -> None:
    op.drop_constraint("uq_result_attempt", "test_results", type_="unique")
    op.create_unique_constraint("uq_result_attempt", "test_results", ["run_id", "test_case_id", "attempt"])
    op.drop_column("test_results", "profile")
