"""Add questionnaire table.

Revision ID: d4e5f6a7b8c9
Revises: c3d4e5f6a7b8
Create Date: 2025-01-20 14:00:00.000000

"""
from alembic import op
import sqlalchemy as sa
import sqlmodel.sql.sqltypes

# revision identifiers, used by Alembic.
revision = "d4e5f6a7b8c9"
down_revision = "c3d4e5f6a7b8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "questionnaire",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("token", sqlmodel.sql.sqltypes.AutoString(length=64), nullable=False),
        sa.Column("route_id", sa.Uuid(), nullable=True),
        sa.Column("assessment_id", sa.Uuid(), nullable=True),
        sa.Column("customer_name", sqlmodel.sql.sqltypes.AutoString(length=200), nullable=True),
        sa.Column("customer_email", sqlmodel.sql.sqltypes.AutoString(length=255), nullable=True),
        sa.Column("customer_phone", sqlmodel.sql.sqltypes.AutoString(length=50), nullable=True),
        sa.Column("pickup_postcode", sqlmodel.sql.sqltypes.AutoString(length=10), nullable=True),
        sa.Column("destination_postcode", sqlmodel.sql.sqltypes.AutoString(length=10), nullable=True),
        sa.Column("prefilled_json", sa.Text(), nullable=True),
        sa.Column("responses_json", sa.Text(), nullable=True),
        sa.Column("status", sqlmodel.sql.sqltypes.AutoString(length=20), nullable=False, server_default="pending"),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["route_id"], ["route.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["assessment_id"], ["assessment.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["owner_id"], ["user.id"], ondelete="CASCADE"),
    )
    op.create_index("ix_questionnaire_token", "questionnaire", ["token"], unique=True)
    op.create_index("ix_questionnaire_owner_id", "questionnaire", ["owner_id"])


def downgrade() -> None:
    op.drop_index("ix_questionnaire_owner_id", table_name="questionnaire")
    op.drop_index("ix_questionnaire_token", table_name="questionnaire")
    op.drop_table("questionnaire")
