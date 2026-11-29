"""add containers

Revision ID: a4c1d2e3f5b6
Revises: 31d25ffbf143
Create Date: 2026-11-29 04:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'a4c1d2e3f5b6'
down_revision: Union[str, None] = '31d25ffbf143'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'containers',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('source', sa.String(), nullable=False),
        sa.Column('environment_id', sa.String(), nullable=False),
        sa.Column('environment_name', sa.String(), nullable=False),
        sa.Column('host', sa.String(), nullable=True),
        sa.Column('name', sa.String(), nullable=False),
        sa.Column('image', sa.String(), nullable=False),
        sa.Column('state', sa.String(), nullable=False),
        sa.Column('status', sa.String(), nullable=False),
        sa.Column('ports', sa.JSON(), nullable=False),
        sa.Column('ip_addresses', sa.JSON(), nullable=False),
        sa.Column('last_seen_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('source', 'environment_id', 'name', name='uq_container_source_env_name'),
    )


def downgrade() -> None:
    op.drop_table('containers')
