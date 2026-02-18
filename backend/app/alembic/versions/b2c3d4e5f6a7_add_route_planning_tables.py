"""add route planning tables (route, routeleg, constraint, routeconstraint)

Revision ID: b2c3d4e5f6a7
Revises: a1b2c3d4e5f6
Create Date: 2026-02-18 10:00:00.000000

"""
from alembic import op
import sqlalchemy as sa
import sqlmodel.sql.sqltypes

# revision identifiers, used by Alembic.
revision = 'b2c3d4e5f6a7'
down_revision = 'a1b2c3d4e5f6'
branch_labels = None
depends_on = None


def upgrade():
    # Enable PostGIS extension (idempotent)
    op.execute("CREATE EXTENSION IF NOT EXISTS postgis")

    # Create route table
    op.create_table('route',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('waypoints_json', sa.Text(), nullable=False),
        sa.Column('route_geom', sa.Text(), nullable=True),
        sa.Column('total_distance_m', sa.Float(), nullable=True),
        sa.Column('total_duration_s', sa.Float(), nullable=True),
        sa.Column('overall_rating', sqlmodel.sql.sqltypes.AutoString(length=10), nullable=True),
        sa.Column('results_json', sa.Text(), nullable=True),
        sa.Column('notes', sqlmodel.sql.sqltypes.AutoString(length=2000), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('owner_id', sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(['owner_id'], ['user.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id')
    )

    # Create routeleg table
    op.create_table('routeleg',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('route_id', sa.Uuid(), nullable=False),
        sa.Column('leg_index', sa.Integer(), nullable=False),
        sa.Column('origin_lat', sa.Float(), nullable=False),
        sa.Column('origin_lon', sa.Float(), nullable=False),
        sa.Column('origin_postcode', sqlmodel.sql.sqltypes.AutoString(length=10), nullable=True),
        sa.Column('origin_label', sqlmodel.sql.sqltypes.AutoString(length=200), nullable=True),
        sa.Column('dest_lat', sa.Float(), nullable=False),
        sa.Column('dest_lon', sa.Float(), nullable=False),
        sa.Column('dest_postcode', sqlmodel.sql.sqltypes.AutoString(length=10), nullable=True),
        sa.Column('dest_label', sqlmodel.sql.sqltypes.AutoString(length=200), nullable=True),
        sa.Column('leg_geom', sa.Text(), nullable=True),
        sa.Column('distance_m', sa.Float(), nullable=True),
        sa.Column('duration_s', sa.Float(), nullable=True),
        sa.Column('overall_rating', sqlmodel.sql.sqltypes.AutoString(length=10), nullable=True),
        sa.Column('results_json', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(['route_id'], ['route.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id')
    )

    # Create constraint table
    op.create_table('constraint',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('constraint_type', sqlmodel.sql.sqltypes.AutoString(length=50), nullable=False),
        sa.Column('source', sqlmodel.sql.sqltypes.AutoString(length=100), nullable=False),
        sa.Column('latitude', sa.Float(), nullable=False),
        sa.Column('longitude', sa.Float(), nullable=False),
        sa.Column('max_height_m', sa.Float(), nullable=True),
        sa.Column('max_weight_kg', sa.Float(), nullable=True),
        sa.Column('max_width_m', sa.Float(), nullable=True),
        sa.Column('description', sqlmodel.sql.sqltypes.AutoString(length=500), nullable=True),
        sa.Column('osm_way_id', sa.BigInteger(), nullable=True),
        sa.Column('source_id', sqlmodel.sql.sqltypes.AutoString(length=255), nullable=True),
        sa.Column('verified', sa.Boolean(), nullable=False, server_default=sa.text('false')),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_constraint_constraint_type'), 'constraint', ['constraint_type'], unique=False)
    op.create_index(op.f('ix_constraint_source_id'), 'constraint', ['source_id'], unique=False)

    # Create routeconstraint table
    op.create_table('routeconstraint',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('leg_id', sa.Uuid(), nullable=False),
        sa.Column('constraint_id', sa.Uuid(), nullable=True),
        sa.Column('distance_along_m', sa.Float(), nullable=True),
        sa.Column('severity', sqlmodel.sql.sqltypes.AutoString(length=10), nullable=False),
        sa.Column('vehicle_class', sqlmodel.sql.sqltypes.AutoString(length=50), nullable=True),
        sa.Column('constraint_type', sqlmodel.sql.sqltypes.AutoString(length=50), nullable=False),
        sa.Column('measured_value', sa.Float(), nullable=True),
        sa.Column('threshold_value', sa.Float(), nullable=True),
        sa.Column('detail', sqlmodel.sql.sqltypes.AutoString(length=500), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(['leg_id'], ['routeleg.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['constraint_id'], ['constraint.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id')
    )


def downgrade():
    op.drop_table('routeconstraint')
    op.drop_index(op.f('ix_constraint_source_id'), table_name='constraint')
    op.drop_index(op.f('ix_constraint_constraint_type'), table_name='constraint')
    op.drop_table('constraint')
    op.drop_table('routeleg')
    op.drop_table('route')
