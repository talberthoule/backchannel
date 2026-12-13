"""Keep observed spellings encrypted in the existing per-session vault."""

import sqlalchemy as sa
from alembic import op

revision = "028_pii_variants"
down_revision = "027_transcript_refinement"
branch_labels = None
depends_on = None


def _present():
    return any(c["name"] == "variants_encrypted"
               for c in sa.inspect(op.get_bind()).get_columns("pii_vault_entries"))


def upgrade():
    if not _present():
        op.add_column("pii_vault_entries", sa.Column("variants_encrypted", sa.Text(), nullable=True))


def downgrade():
    if _present():
        op.drop_column("pii_vault_entries", "variants_encrypted")
