"""add restriction_zone and property_epc tables

Revision ID: c3d4e5f6a7b8
Revises: b2c3d4e5f6a7
Create Date: 2026-02-18 14:00:00.000000

"""
from alembic import op
import sqlalchemy as sa
import sqlmodel.sql.sqltypes

# revision identifiers, used by Alembic.
revision = 'c3d4e5f6a7b8'
down_revision = 'b2c3d4e5f6a7'
branch_labels = None
depends_on = None


def upgrade():
    # Create restriction_zone table (ULEZ, CAZ, congestion charge, LEZ)
    op.create_table('restrictionzone',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('name', sqlmodel.sql.sqltypes.AutoString(length=200), nullable=False),
        sa.Column('zone_type', sqlmodel.sql.sqltypes.AutoString(length=50), nullable=False),
        sa.Column('authority', sqlmodel.sql.sqltypes.AutoString(length=200), nullable=False),
        sa.Column('description', sqlmodel.sql.sqltypes.AutoString(length=1000), nullable=True),
        sa.Column('geometry_geojson', sa.Text(), nullable=True),
        sa.Column('charge_amount', sa.Float(), nullable=True),
        sa.Column('charge_currency', sqlmodel.sql.sqltypes.AutoString(length=3), nullable=False, server_default='GBP'),
        sa.Column('exempt_vehicles', sqlmodel.sql.sqltypes.AutoString(length=500), nullable=True),
        sa.Column('active_hours', sqlmodel.sql.sqltypes.AutoString(length=200), nullable=True),
        sa.Column('source_id', sqlmodel.sql.sqltypes.AutoString(length=255), nullable=True),
        sa.Column('source_url', sqlmodel.sql.sqltypes.AutoString(length=500), nullable=True),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_restrictionzone_zone_type'), 'restrictionzone', ['zone_type'], unique=False)
    op.create_index(op.f('ix_restrictionzone_source_id'), 'restrictionzone', ['source_id'], unique=False)

    # Create property_epc table (EPC register data)
    op.create_table('propertyepc',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('lmk_key', sqlmodel.sql.sqltypes.AutoString(length=100), nullable=False),
        sa.Column('address', sqlmodel.sql.sqltypes.AutoString(length=500), nullable=False),
        sa.Column('postcode', sqlmodel.sql.sqltypes.AutoString(length=10), nullable=False),
        sa.Column('building_reference', sqlmodel.sql.sqltypes.AutoString(length=100), nullable=True),
        sa.Column('property_type', sqlmodel.sql.sqltypes.AutoString(length=50), nullable=True),
        sa.Column('built_form', sqlmodel.sql.sqltypes.AutoString(length=50), nullable=True),
        sa.Column('floor_level', sqlmodel.sql.sqltypes.AutoString(length=50), nullable=True),
        sa.Column('total_floor_area', sa.Float(), nullable=True),
        sa.Column('construction_age_band', sqlmodel.sql.sqltypes.AutoString(length=100), nullable=True),
        sa.Column('current_energy_rating', sqlmodel.sql.sqltypes.AutoString(length=5), nullable=True),
        sa.Column('potential_energy_rating', sqlmodel.sql.sqltypes.AutoString(length=5), nullable=True),
        sa.Column('number_habitable_rooms', sa.Integer(), nullable=True),
        sa.Column('tenure', sqlmodel.sql.sqltypes.AutoString(length=100), nullable=True),
        sa.Column('inspection_date', sqlmodel.sql.sqltypes.AutoString(length=20), nullable=True),
        sa.Column('main_heating', sqlmodel.sql.sqltypes.AutoString(length=200), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('lmk_key')
    )
    op.create_index(op.f('ix_propertyepc_lmk_key'), 'propertyepc', ['lmk_key'], unique=True)
    op.create_index(op.f('ix_propertyepc_postcode'), 'propertyepc', ['postcode'], unique=False)


def downgrade():
    op.drop_index(op.f('ix_propertyepc_postcode'), table_name='propertyepc')
    op.drop_index(op.f('ix_propertyepc_lmk_key'), table_name='propertyepc')
    op.drop_table('propertyepc')
    op.drop_index(op.f('ix_restrictionzone_source_id'), table_name='restrictionzone')
    op.drop_index(op.f('ix_restrictionzone_zone_type'), table_name='restrictionzone')
    op.drop_table('restrictionzone')
