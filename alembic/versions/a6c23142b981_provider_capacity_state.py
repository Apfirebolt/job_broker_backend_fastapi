"""Persist simulated provider capacity outages.

Revision ID: a6c23142b981
Revises: 2a97e113a841
"""
from alembic import op
import sqlalchemy as sa

revision = "a6c23142b981"
down_revision = "2a97e113a841"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "provider_state",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("capacity_unavailable_until", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_table("provider_state")