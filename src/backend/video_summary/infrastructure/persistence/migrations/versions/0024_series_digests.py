"""Store the last successful series digest and its input revisions."""

from alembic import op
import sqlalchemy as sa

revision = "0024_series_digests"
down_revision = "0023_courseware_decks"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "series_digests",
        sa.Column("series_id", sa.String(26), sa.ForeignKey("series.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("versions", sa.JSON(), nullable=False),
    )


def downgrade():
    op.drop_table("series_digests")
