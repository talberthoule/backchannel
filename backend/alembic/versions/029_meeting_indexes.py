"""Index meeting relationships, ordered reads and protected search text."""

from alembic import op

from app import indexes_029

revision = "029_meeting_indexes"
down_revision = "028_pii_variants"
branch_labels = None
depends_on = None


def upgrade():
    indexes_029.install(op.get_bind())


def downgrade():
    indexes_029.remove(op.get_bind())
