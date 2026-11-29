from __future__ import annotations

import unittest

from pydantic import ValidationError

from backend.video_summary.domain.models import Transcript, TranscriptSegment
from backend.video_summary.generation.chapter_timeline_fallback import (
    ChapterBlockAnchorPayload,
    ChapterTimelineAlignmentPayload,
    apply_chapter_block_alignment,
    build_transcript_timeline_blocks,
    is_chapter_time_validation_error,
)
from backend.video_summary.generation.schemas import SummaryPayload, repair_chapters, summary_repair_context


class SummarySchemaTests(unittest.TestCase):
    def test_rejects_overlapping_or_out_of_order_chapters(self) -> None:
        for start, end in [(9, 20), (0, 5)]:
            with self.subTest(start=start, end=end), self.assertRaises(ValidationError):
                SummaryPayload.model_validate({
                    "title": "概况", "chapters": [
                        {"id": "chapter-1", "title": "第一章", "start_seconds": 0, "end_seconds": 10},
                        {"id": "chapter-2", "title": "第二章", "start_seconds": start, "end_seconds": end},
                    ],
                })

    def test_accepts_a_shared_boundary_without_overlapping_chapters(self) -> None:
        result = SummaryPayload.model_validate({
            "title": "概况", "chapters": [
                {"id": "chapter-1", "title": "第一章", "start_seconds": 0, "end_seconds": 10},
                {"id": "chapter-2", "title": "第二章", "start_seconds": 10, "end_seconds": 20},
            ],
        })
        self.assertEqual(len(result.chapters), 2)

    def test_rejects_non_finite_chapter_timestamps(self) -> None:
        with self.assertRaises(ValidationError) as raised:
            SummaryPayload.model_validate(
                {
                    "title": "概况",
                    "chapters": [
                        {"id": "chapter-1", "title": "第一章", "start_seconds": float("nan"), "end_seconds": 10},
                    ],
                }
            )

        self.assertIn("finite number", str(raised.exception))

    def test_rejects_reversed_chapter_time_range(self) -> None:
        with self.assertRaises(ValidationError) as raised:
            SummaryPayload.model_validate(
                {
                    "title": "概况",
                    "chapters": [
                        {"id": "chapter-2", "title": "第二章", "start_seconds": 37, "end_seconds": 27},
                    ],
                }
            )

        self.assertIn("end_seconds 必须严格大于 start_seconds", str(raised.exception))

    def test_rejects_chapter_image_outside_its_time_range(self) -> None:
        with self.assertRaises(ValidationError) as raised:
            SummaryPayload.model_validate(
                {
                    "title": "概况",
                    "chapters": [
                        {
                            "id": "chapter-1",
                            "title": "第一章",
                            "start_seconds": 10,
                            "end_seconds": 20,
                            "image_timestamp_seconds": 25,
                        },
                    ],
                }
            )

        self.assertIn("image_timestamp_seconds 必须位于章节时间范围内", str(raised.exception))

    def test_repair_chapters_clamps_target_end_after_merging_minor_inverted_chapter(self) -> None:
        chapters = [
            {"id": "chapter-1", "title": "第一章", "start_seconds": 0.0, "end_seconds": 50.0, "key_points": ["A"]},
            {"id": "chapter-2", "title": "第二章", "start_seconds": 50.0, "end_seconds": 120.0, "key_points": ["B"]},
            {"id": "chapter-3", "title": "第三章", "start_seconds": 120.0, "end_seconds": 100.0, "key_points": ["C"]},
            {"id": "chapter-4", "title": "第四章", "start_seconds": 100.0, "end_seconds": 200.0, "key_points": ["D"]},
        ]

        result = SummaryPayload.model_validate(
            {"title": "概况", "chapters": chapters},
            context=summary_repair_context(200.0),
        )

        self.assertEqual([chapter.id for chapter in result.chapters], ["chapter-1", "chapter-2", "chapter-4"])
        self.assertEqual(result.chapters[1].start_seconds, 50.0)
        self.assertEqual(result.chapters[1].end_seconds, 100.0)
        self.assertEqual(result.chapters[2].start_seconds, 100.0)
        self.assertEqual(result.chapters[1].key_points, ["B", "C"])

    def test_repair_chapters_does_not_silently_merge_severe_inverted_chapter(self) -> None:
        chapters = [
            {"id": "chapter-1", "title": "引言", "start_seconds": 17.3, "end_seconds": 62.2, "image_timestamp_seconds": 109.2},
            {"id": "chapter-2", "title": "第一问", "start_seconds": 62.2, "end_seconds": 1490.8, "image_timestamp_seconds": 206.1},
            {"id": "chapter-3", "title": "第二问", "start_seconds": 1490.8, "end_seconds": 303.2, "image_timestamp_seconds": 880.4},
            {"id": "chapter-4", "title": "第三问", "start_seconds": 303.2, "end_seconds": 454.1, "image_timestamp_seconds": 1625.3},
            {"id": "chapter-5", "title": "总结", "start_seconds": 454.1, "end_seconds": 6559.0, "image_timestamp_seconds": 6320.1},
        ]

        repaired, actions = repair_chapters(chapters, 6559.0)
        self.assertEqual(actions, [])
        self.assertEqual(len(repaired), 5)

        with self.assertRaises(ValidationError) as raised:
            SummaryPayload.model_validate(
                {"title": "专题讲座", "chapters": chapters},
                context=summary_repair_context(6559.0),
            )

        self.assertTrue(is_chapter_time_validation_error(raised.exception))
        self.assertIn("end_seconds 必须严格大于 start_seconds", str(raised.exception))

    def test_repair_chapters_does_not_silently_merge_severe_cross_boundary_backward_jump(self) -> None:
        chapters = [
            {"id": "chapter-1", "title": "第一章", "start_seconds": 0.0, "end_seconds": 1000.0},
            {"id": "chapter-2", "title": "第二章", "start_seconds": 1000.0, "end_seconds": 1500.0},
            {"id": "chapter-3", "title": "第三章", "start_seconds": 300.0, "end_seconds": 2000.0},
        ]

        repaired, actions = repair_chapters(chapters, 2000.0)
        self.assertEqual(actions, [])
        self.assertEqual(len(repaired), 3)

    def test_apply_chapter_block_alignment_recovers_monotonic_ranges_and_images(self) -> None:
        transcript = Transcript(
            language="zh",
            segments=[
                TranscriptSegment(start_seconds=0.0, end_seconds=100.0, text="开场白"),
                TranscriptSegment(start_seconds=100.0, end_seconds=200.0, text="第一个主题"),
                TranscriptSegment(start_seconds=200.0, end_seconds=300.0, text="第二个主题"),
                TranscriptSegment(start_seconds=300.0, end_seconds=400.0, text="第三个主题"),
            ],
        )
        blocks = build_transcript_timeline_blocks(transcript, video_duration_seconds=400.0)
        raw_summary = {
            "title": "专题讲座",
            "chapters": [
                {"id": "chapter-1", "title": "引言", "start_seconds": 0.0, "end_seconds": 50.0, "image_timestamp_seconds": 40.0},
                {"id": "chapter-2", "title": "主题一", "start_seconds": 300.0, "end_seconds": 100.0, "image_timestamp_seconds": 150.0},
                {"id": "chapter-3", "title": "主题二", "start_seconds": 100.0, "end_seconds": 400.0, "image_timestamp_seconds": 999.0},
            ],
        }
        alignment = ChapterTimelineAlignmentPayload(
            chapters=[
                ChapterBlockAnchorPayload(id="chapter-1", start_block=1),
                ChapterBlockAnchorPayload(id="chapter-2", start_block=2),
                # 故意重复 block 2，验证冲突锚点仍可确定性展开为严格递增区间。
                ChapterBlockAnchorPayload(id="chapter-3", start_block=2),
            ]
        )

        result = apply_chapter_block_alignment(raw_summary, alignment, blocks, video_duration_seconds=400.0)

        self.assertEqual([c.id for c in result.chapters], ["chapter-1", "chapter-2", "chapter-3"])
        self.assertEqual(result.chapters[0].start_seconds, 0.0)
        self.assertEqual(result.chapters[0].end_seconds, 100.0)
        self.assertEqual(result.chapters[1].start_seconds, 100.0)
        self.assertEqual(result.chapters[1].end_seconds, 250.0)
        self.assertEqual(result.chapters[2].start_seconds, 250.0)
        self.assertEqual(result.chapters[2].end_seconds, 400.0)
        # chapter-1 / chapter-2 的原配图时间落在对齐区间内应保留，chapter-3 越界应回到中点。
        self.assertEqual(result.chapters[0].image_timestamp_seconds, 40.0)
        self.assertEqual(result.chapters[1].image_timestamp_seconds, 150.0)
        self.assertEqual(result.chapters[2].image_timestamp_seconds, 325.0)

    def test_is_chapter_time_validation_error_rejects_non_time_errors(self) -> None:
        with self.assertRaises(ValidationError) as raised:
            SummaryPayload.model_validate({"chapters": []})

        self.assertFalse(is_chapter_time_validation_error(raised.exception))


if __name__ == "__main__":
    unittest.main()
