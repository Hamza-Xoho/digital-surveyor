"""Add job and driver_feedback tables.

Revision ID: e5f6a7b8c9d0
Revises: d4e5f6a7b8c9
Create Date: 2025-01-25 10:00:00.000000

"""
from alembic import op
import sqlalchemy as sa
import sqlmodel.sql.sqltypes

# revision identifiers, used by Alembic.
revision = "e5f6a7b8c9d0"
down_revision = "d4e5f6a7b8c9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "job",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("route_id", sa.Uuid(), nullable=True),
        sa.Column("questionnaire_id", sa.Uuid(), nullable=True),
        sa.Column("customer_name", sqlmodel.sql.sqltypes.AutoString(length=200), nullable=False),
        sa.Column("customer_email", sqlmodel.sql.sqltypes.AutoString(length=255), nullable=True),
        sa.Column("customer_phone", sqlmodel.sql.sqltypes.AutoString(length=50), nullable=True),
        sa.Column("pickup_postcode", sqlmodel.sql.sqltypes.AutoString(length=10), nullable=False),
        sa.Column("destination_postcode", sqlmodel.sql.sqltypes.AutoString(length=10), nullable=False),
        sa.Column("scheduled_date", sa.DateTime(timezone=True), nullable=True),
        sa.Column("departure_time", sqlmodel.sql.sqltypes.AutoString(length=10), nullable=True),
        sa.Column("crew_size", sa.Integer(), nullable=False, server_default="2"),
        sa.Column("crew_names", sqlmodel.sql.sqltypes.AutoString(length=500), nullable=True),
        sa.Column("vehicle_class", sqlmodel.sql.sqltypes.AutoString(length=50), nullable=True),
        sa.Column("status", sqlmodel.sql.sqltypes.AutoString(length=20), nullable=False, server_default="scheduled"),
        sa.Column("notes", sqlmodel.sql.sqltypes.AutoString(length=2000), nullable=True),
        sa.Column("estimated_duration_s", sa.Float(), nullable=True),
        sa.Column("actual_duration_s", sa.Float(), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["route_id"], ["route.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["questionnaire_id"], ["questionnaire.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["owner_id"], ["user.id"], ondelete="CASCADE"),
    )
    op.create_index("ix_job_pickup_postcode", "job", ["pickup_postcode"])
    op.create_index("ix_job_owner_id", "job", ["owner_id"])
    op.create_index("ix_job_status", "job", ["status"])
    op.create_index("ix_job_scheduled_date", "job", ["scheduled_date"])

    op.create_table(
        "driverfeedback",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("job_id", sa.Uuid(), nullable=False),
        sa.Column("driver_name", sqlmodel.sql.sqltypes.AutoString(length=200), nullable=False),
        sa.Column("constraint_type", sqlmodel.sql.sqltypes.AutoString(length=50), nullable=True),
        sa.Column("reported_severity", sqlmodel.sql.sqltypes.AutoString(length=10), nullable=True),
        sa.Column("latitude", sa.Float(), nullable=True),
        sa.Column("longitude", sa.Float(), nullable=True),
        sa.Column("description", sqlmodel.sql.sqltypes.AutoString(length=2000), nullable=True),
        sa.Column("actual_measurement", sa.Float(), nullable=True),
        sa.Column("road_condition", sqlmodel.sql.sqltypes.AutoString(length=50), nullable=True),
        sa.Column("access_difficulty", sqlmodel.sql.sqltypes.AutoString(length=20), nullable=True),
        sa.Column("parking_available", sa.Boolean(), nullable=True),
        sa.Column("parking_notes", sqlmodel.sql.sqltypes.AutoString(length=500), nullable=True),
        sa.Column("recommendations", sqlmodel.sql.sqltypes.AutoString(length=2000), nullable=True),
        sa.Column("overall_rating", sa.Integer(), nullable=True),
        sa.Column("verified", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["job_id"], ["job.id"], ondelete="CASCADE"),
    )
    op.create_index("ix_driverfeedback_job_id", "driverfeedback", ["job_id"])


def downgrade() -> None:
    op.drop_index("ix_driverfeedback_job_id", table_name="driverfeedback")
    op.drop_table("driverfeedback")
    op.drop_index("ix_job_scheduled_date", table_name="job")
    op.drop_index("ix_job_status", table_name="job")
    op.drop_index("ix_job_owner_id", table_name="job")
    op.drop_index("ix_job_pickup_postcode", table_name="job")
    op.drop_table("job")
