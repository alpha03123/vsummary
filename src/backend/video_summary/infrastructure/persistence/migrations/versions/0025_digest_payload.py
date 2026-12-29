"""Keep structured series insights alongside existing Markdown."""
from alembic import op
import sqlalchemy as sa

revision = "0025_digest_payload"
down_revision = "0024_series_digests"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("series_digests", sa.Column("payload", sa.JSON(), nullable=True))


def downgrade():
    op.drop_column("series_digests", "payload")
