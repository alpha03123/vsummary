"""Recover known human transcript origins and retire abandoned synchronous edits."""
from alembic import op


revision = "0027_content_origins"
down_revision = "0026_job_event_status"
branch_labels = None
depends_on = None


def upgrade():
    # A summary-only edit copied the previous transcript into the next content version.
    op.execute("""UPDATE transcripts t
        JOIN jobs j ON j.resource_type='video' AND j.resource_id=t.video_id
            AND j.result_content_version<=t.content_version AND j.operation<>'summary_edit'
        LEFT JOIN jobs newer ON newer.resource_type='video' AND newer.resource_id=t.video_id
            AND newer.operation<>'summary_edit'
            AND newer.result_content_version>j.result_content_version
            AND newer.result_content_version<=t.content_version
        SET t.source_type=IF(j.operation='transcript_edit','edited','manual_srt')
        WHERE newer.id IS NULL AND t.source_type='generated'
            AND (j.operation='transcript_edit' OR JSON_TYPE(JSON_EXTRACT(j.request_payload,'$.manual_transcript'))='OBJECT')""")
    op.execute("""UPDATE jobs SET status='failed', active_key=NULL, finished_at=NOW(),
        failure_code='interrupted_edit', failure_detail='保存未完成，请重新提交编辑。'
        WHERE operation IN ('summary_edit','transcript_edit') AND status='queued'
        AND claimed_by IS NULL AND result_content_version IS NULL""")


def downgrade():
    # No safe inverse for recovered user content or for interrupted edits.
    pass
