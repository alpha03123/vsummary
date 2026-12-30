"""Keep the job state at the time each progress event was recorded."""
from alembic import op
import sqlalchemy as sa

revision = "0026_job_event_status"
down_revision = "0025_digest_payload"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("job_events", sa.Column("status", sa.String(32), nullable=True))
    op.execute("""UPDATE job_events SET status=CASE
        WHEN stage='lease_recovered' THEN 'retrying'
        WHEN stage='lease_lost' THEN 'failed'
        WHEN stage IN ('queued','retrying','waiting_children','cancelling','succeeded','failed','cancelled') THEN stage
        ELSE 'running' END""")
    op.alter_column("job_events", "status", existing_type=sa.String(32), nullable=False)


def downgrade():
    op.drop_column("job_events", "status")
