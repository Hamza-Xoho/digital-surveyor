"""Add api_quota_usage table for persistent quota tracking.

Revision ID: f6a7b8c9d0e1
Revises: e5f6a7b8c9d0
Create Date: 2025-02-01 10:00:00.000000

"""
from alembic import op
import sqlalchemy as sa
import sqlmodel.sql.sqltypes

# revision identifiers, used by Alembic.
revision = "f6a7b8c9d0e1"
down_revision = "e5f6a7b8c9d0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "apiquotausage",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("api_name", sqlmodel.sql.sqltypes.AutoString(length=50), nullable=False),
        sa.Column("daily_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("monthly_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_daily_reset", sa.Date(), nullable=False),
        sa.Column("last_monthly_reset", sa.Date(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_apiquotausage_api_name", "apiquotausage", ["api_name"], unique=True)


def downgrade() -> None:
    op.drop_index("ix_apiquotausage_api_name", table_name="apiquotausage")
    op.drop_table("apiquotausage")
