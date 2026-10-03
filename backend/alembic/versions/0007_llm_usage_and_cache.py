"""LLM usage per call (run, estimated cost, cache hit, attempts) and the prompt cache

Revision ID: 0007
Revises: 0006
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("ai_generations", sa.Column("run_id", sa.String(36)))
    op.add_column("ai_generations", sa.Column("cost_usd", sa.Float()))
    op.add_column("ai_generations", sa.Column("cached", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("ai_generations", sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"))
    op.create_index("ix_ai_generations_run_id", "ai_generations", ["run_id"])
    op.create_table(
        "llm_cache",
        sa.Column("key", sa.String(64), primary_key=True),
        sa.Column("purpose", sa.String(40), nullable=False),
        sa.Column("model", sa.String(120), nullable=False),
        sa.Column("data", postgresql.JSONB(), nullable=False),
        sa.Column("raw_text", sa.Text(), nullable=False, server_default=""),
        sa.Column("tokens_in", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("tokens_out", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("hits", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("llm_cache")
    op.drop_index("ix_ai_generations_run_id", table_name="ai_generations")
    for col in ("attempts", "cached", "cost_usd", "run_id"):
        op.drop_column("ai_generations", col)
