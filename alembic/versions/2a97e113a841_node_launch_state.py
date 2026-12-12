"""Persist simulated node launch state.

Revision ID: 2a97e113a841
Revises: 15077d96f5e2
"""
from alembic import op
import sqlalchemy as sa

revision = "2a97e113a841"
down_revision = "15077d96f5e2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("nodes", sa.Column("launch_transition_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("nodes", sa.Column("launch_will_fail", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    op.drop_column("nodes", "launch_will_fail")
    op.drop_column("nodes", "launch_transition_at")