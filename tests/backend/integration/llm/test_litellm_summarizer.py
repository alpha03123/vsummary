from __future__ import annotations

import asyncio
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch


from backend.shared.llm import LiteLLMCompletionGateway
from backend.video_summary.domain.models import SummaryDocument, Transcript, TranscriptSegment, VideoAsset
from backend.video_summary.infrastructure.llm.litellm_summarizer import LiteLLMCompletionSummarizer
from backend.video_summary.generation import SummaryPayload


class LiteLLMSummarizerModeTests(unittest.IsolatedAsyncioTestCase):
    async def test_uses_single_pass_when_transcript_fits_context_budget(self) -> None:
        gateway = FakeGateway()
        summarizer = LiteLLMCompletionSummarizer(
            gateway=gateway,
            context_window_tokens=4_000,
            reserved_output_tokens=200,
            direct_summary_threshold_ratio=0.9,
        )

        document = await summarizer.summarize(
            _build_video(),
            Transcript(
                language="zh",
                segments=[
                    TranscriptSegment(start_seconds=0.0, end_seconds=5.0, text="第一段内容"),
                    TranscriptSegment(start_seconds=5.0, end_seconds=10.0, text="第二段内容"),
                ],
            ),
        )

        self.assertIsInstance(document, SummaryDocument)
        self.assertEqual(gateway.text_call_count, 0)
        self.assertEqual(gateway.structured_call_count, 1)
        self.assertIn("[0.0-5.0] 第一段内容", gateway.structured_messages[0][0]["content"])

    async def test_falls_back_to_chunk_pipeline_when_transcript_exceeds_budget(self) -> None:
        gateway = FakeGateway()
        summarizer = LiteLLMCompletionSummarizer(
            gateway=gateway,
            context_window_tokens=120,
            reserved_output_tokens=20,
            direct_summary_threshold_ratio=0.9,
        )

        transcript = Transcript(
            language="zh",
            segments=[
                TranscriptSegment(start_seconds=0.0, end_seconds=5.0, text="A" * 180),
                TranscriptSegment(start_seconds=5.0, end_seconds=10.0, text="B" * 180),
            ],
        )

        document = await summarizer.summarize(_build_video(), transcript)

        self.assertIsInstance(document, SummaryDocument)
        self.assertGreaterEqual(gateway.text_call_count, 1)
        self.assertEqual(gateway.structured_call_count, 1)

    async def test_chunk_pipeline_can_run_multiple_chunk_requests_in_parallel(self) -> None:
        gateway = BlockingChunkGateway()
        summarizer = LiteLLMCompletionSummarizer(
            gateway=gateway,
            context_window_tokens=120,
            reserved_output_tokens=20,
            direct_summary_threshold_ratio=0.9,
            summary_chunk_concurrency=2,
        )
        transcript = _build_large_transcript()

        with patch(
            "backend.video_summary.infrastructure.llm.litellm_summarizer.chunk_segments",
            return_value=[
                [transcript.segments[0]],
                [transcript.segments[1]],
                [transcript.segments[2]],
            ],
        ):
            task = asyncio.create_task(summarizer.summarize(_build_video(), transcript))
            await asyncio.wait_for(gateway.started_two.wait(), timeout=1.0)
            self.assertGreaterEqual(gateway.max_active_calls, 2)
            gateway.release_calls.set()
            await task

    async def test_chunk_pipeline_preserves_prompt_order_when_chunk_requests_finish_out_of_order(self) -> None:
        gateway = OutOfOrderChunkGateway()
        summarizer = LiteLLMCompletionSummarizer(
            gateway=gateway,
            context_window_tokens=120,
            reserved_output_tokens=20,
            direct_summary_threshold_ratio=0.9,
            summary_chunk_concurrency=3,
        )
        transcript = _build_large_transcript()

        with patch(
            "backend.video_summary.infrastructure.llm.litellm_summarizer.chunk_segments",
            return_value=[
                [transcript.segments[0]],
                [transcript.segments[1]],
                [transcript.segments[2]],
            ],
        ):
            await summarizer.summarize(_build_video(), transcript)

        structured_prompt = gateway.structured_messages[0][0]["content"]
        self.assertLess(structured_prompt.index("chunk-1"), structured_prompt.index("chunk-2"))
        self.assertLess(structured_prompt.index("chunk-2"), structured_prompt.index("chunk-3"))

    async def test_chunk_pipeline_fails_whole_summary_when_any_chunk_fails(self) -> None:
        gateway = FailingChunkGateway()
        summarizer = LiteLLMCompletionSummarizer(
            gateway=gateway,
            context_window_tokens=120,
            reserved_output_tokens=20,
            direct_summary_threshold_ratio=0.9,
            summary_chunk_concurrency=2,
        )
        transcript = _build_large_transcript()

        with patch(
            "backend.video_summary.infrastructure.llm.litellm_summarizer.chunk_segments",
            return_value=[
                [transcript.segments[0]],
                [transcript.segments[1]],
            ],
        ):
            with self.assertRaisesRegex(RuntimeError, "chunk-2 failed"):
                await summarizer.summarize(_build_video(), transcript)

        self.assertEqual(gateway.structured_call_count, 0)

    async def test_forwards_configured_summary_temperature(self) -> None:
        gateway = FakeGateway()
        summarizer = LiteLLMCompletionSummarizer(
            gateway=gateway,
            context_window_tokens=120,
            reserved_output_tokens=20,
            direct_summary_threshold_ratio=0.9,
            summary_temperature=0.35,
        )

        await summarizer.summarize(_build_video(), _build_large_transcript())

        self.assertTrue(gateway.text_temperatures)
        self.assertTrue(all(value == 0.35 for value in gateway.text_temperatures))
        self.assertEqual(gateway.structured_temperatures, [0.35])

    async def test_falls_back_to_segment_block_alignment_on_severe_inverted_chapters(self) -> None:
        # 复现 Issue #82：第 1、3 轮输出严重倒序 chapter-3 [1490.8, 303.2]，第 2 轮输出坏 JSON，
        # 常规重试耗尽后应自动进入分段编号对齐 fallback，保留全部章节并还原合法时间轴。
        broken_summary = json.dumps(
            {
                "title": "中共党史专题讲座",
                "one_sentence_summary": "系统阐述各个历史阶段成就并总结六个特质。",
                "core_problem": "为什么能够取得历史成就？",
                "chapters": [
                    {
                        "id": "chapter-1",
                        "title": "引言",
                        "start_seconds": 17.3,
                        "end_seconds": 62.2,
                        "summary": "开篇引言。",
                        "key_points": ["要点一"],
                        "image_timestamp_seconds": 109.2,
                    },
                    {
                        "id": "chapter-2",
                        "title": "第一个问题：抗日救国",
                        "start_seconds": 62.2,
                        "end_seconds": 1490.8,
                        "summary": "抗日救国。",
                        "key_points": ["要点二"],
                        "image_timestamp_seconds": 206.1,
                    },
                    {
                        "id": "chapter-3",
                        "title": "第二个问题：解决土地问题",
                        "start_seconds": 1490.8,
                        "end_seconds": 303.2,
                        "summary": "土地问题。",
                        "key_points": ["要点三"],
                        "image_timestamp_seconds": 880.4,
                    },
                    {
                        "id": "chapter-4",
                        "title": "第三个问题：高度民主",
                        "start_seconds": 303.2,
                        "end_seconds": 454.1,
                        "summary": "高度民主。",
                        "key_points": ["要点四"],
                        "image_timestamp_seconds": 1625.3,
                    },
                    {
                        "id": "chapter-5",
                        "title": "第四个问题：改革开放",
                        "start_seconds": 454.1,
                        "end_seconds": 6559.0,
                        "summary": "改革开放。",
                        "key_points": ["要点五"],
                        "image_timestamp_seconds": 5509.8,
                    },
                ],
                "key_takeaways": ["总结一"],
            },
            ensure_ascii=False,
        )
        alignment_json = json.dumps(
            {
                "chapters": [
                    {"id": "chapter-1", "start_block": 1},
                    {"id": "chapter-2", "start_block": 2},
                    {"id": "chapter-3", "start_block": 3},
                    {"id": "chapter-4", "start_block": 4},
                    {"id": "chapter-5", "start_block": 5},
                ]
            },
            ensure_ascii=False,
        )
        responses = iter([broken_summary, "not-valid-json", broken_summary, alignment_json])
        recorded_calls: list[dict[str, object]] = []

        async def fake_acompletion(**kwargs):
            recorded_calls.append(kwargs)
            return {"choices": [{"message": {"content": next(responses)}}]}

        gateway = LiteLLMCompletionGateway(
            provider="openai",
            model="gemma4-e4b",
            base_url="https://example.invalid/v1",
            api_key="test-key",
            acompletion_fn=fake_acompletion,
        )
        summarizer = LiteLLMCompletionSummarizer(
            gateway=gateway,
            context_window_tokens=100_000,
            reserved_output_tokens=2_000,
            direct_summary_threshold_ratio=0.9,
            summary_temperature=0.2,
        )
        video = VideoAsset(source_path=Path("lecture.mp4"), title="中共党史专题讲座", duration_seconds=6559.0)
        transcript = Transcript(
            language="zh",
            segments=[
                TranscriptSegment(start_seconds=17.3, end_seconds=180.0, text="讲座开篇引言"),
                TranscriptSegment(start_seconds=180.0, end_seconds=1500.0, text="第一个问题抗日救国"),
                TranscriptSegment(start_seconds=1500.0, end_seconds=3100.0, text="第二个问题解决土地问题"),
                TranscriptSegment(start_seconds=3100.0, end_seconds=4900.0, text="第三个问题高度民主"),
                TranscriptSegment(start_seconds=4900.0, end_seconds=6559.0, text="第四个问题改革开放"),
            ],
        )

        document = await summarizer.summarize(video, transcript)

        self.assertEqual(len(recorded_calls), 4)
        self.assertTrue(all(call["temperature"] == 0.2 for call in recorded_calls))
        fallback_prompt = str(recorded_calls[-1]["messages"][0]["content"])
        self.assertIn("[#1] 讲座开篇引言", fallback_prompt)
        self.assertIn("[#3] 第二个问题解决土地问题", fallback_prompt)
        chapters = document.summary_data["chapters"]
        # 完整保留所有 5 个章节（chapter-3 不再被静默删掉），且时间严格单调递增不重叠。
        self.assertEqual([chapter["id"] for chapter in chapters], [f"chapter-{i}" for i in range(1, 6)])
        self.assertEqual(chapters[2]["title"], "第二个问题：解决土地问题")
        self.assertEqual(chapters[2]["start_seconds"], 1500.0)
        self.assertEqual(chapters[2]["end_seconds"], 3100.0)
        self.assertEqual(chapters[-1]["end_seconds"], 6559.0)
        for prev_ch, cur_ch in zip(chapters, chapters[1:]):
            self.assertLess(prev_ch["start_seconds"], prev_ch["end_seconds"])
            self.assertEqual(prev_ch["end_seconds"], cur_ch["start_seconds"])
        for chapter in chapters:
            self.assertLessEqual(chapter["start_seconds"], chapter["image_timestamp_seconds"])
            self.assertLessEqual(chapter["image_timestamp_seconds"], chapter["end_seconds"])

    async def test_does_not_trigger_timeline_fallback_for_non_time_validation_failure(self) -> None:
        missing_title = json.dumps({"chapters": [{"id": "chapter-1", "title": "第一章", "start_seconds": 0, "end_seconds": 10}]})
        call_count = 0

        async def fake_acompletion(**kwargs):
            nonlocal call_count
            del kwargs
            call_count += 1
            return {"choices": [{"message": {"content": missing_title}}]}

        gateway = LiteLLMCompletionGateway(
            provider="openai",
            model="gemma4-e4b",
            base_url="https://example.invalid/v1",
            api_key="test-key",
            acompletion_fn=fake_acompletion,
        )
        summarizer = LiteLLMCompletionSummarizer(
            gateway=gateway,
            context_window_tokens=100_000,
            reserved_output_tokens=2_000,
            direct_summary_threshold_ratio=0.9,
        )
        transcript = Transcript(
            language="zh",
            segments=[TranscriptSegment(start_seconds=0.0, end_seconds=10.0, text="示例")],
        )

        with self.assertRaises(RuntimeError):
            await summarizer.summarize(_build_video(), transcript)

        # 仅尝试常规 3 轮，不应额外触发时间对齐 fallback。
        self.assertEqual(call_count, 3)


class FakeGateway:
    def __init__(self) -> None:
        self.text_call_count = 0
        self.structured_call_count = 0
        self.text_messages: list[list[dict[str, str]]] = []
        self.structured_messages: list[list[dict[str, str]]] = []
        self.text_temperatures: list[float] = []
        self.structured_temperatures: list[float] = []

    async def acomplete_text(self, messages, *, temperature=0, response_format=None) -> str:
        del response_format
        self.text_call_count += 1
        self.text_messages.append(list(messages))
        self.text_temperatures.append(temperature)
        return "## 片段主题\n- 示例片段摘要"

    async def acomplete_structured(self, messages, *, response_model, temperature=0, retries=2, validation_context=None):
        del response_model, retries, validation_context
        self.structured_call_count += 1
        self.structured_messages.append(list(messages))
        self.structured_temperatures.append(temperature)
        return SummaryPayload(
            title="视频标题",
            one_sentence_summary="一句话总结",
            core_problem="核心问题",
            chapters=[
                {
                    "id": "chapter-1",
                    "title": "章节一",
                    "start_seconds": 0.0,
                    "end_seconds": 10.0,
                    "summary": "章节摘要",
                    "key_points": ["要点"],
                }
            ],
            key_takeaways=["结论"],
        )


class BlockingChunkGateway(FakeGateway):
    def __init__(self) -> None:
        super().__init__()
        self.active_calls = 0
        self.max_active_calls = 0
        self.started_two = asyncio.Event()
        self.release_calls = asyncio.Event()

    async def acomplete_text(self, messages, *, temperature=0, response_format=None) -> str:
        del messages, temperature, response_format
        self.text_call_count += 1
        self.active_calls += 1
        self.max_active_calls = max(self.max_active_calls, self.active_calls)
        if self.active_calls >= 2:
            self.started_two.set()
        await self.release_calls.wait()
        self.active_calls -= 1
        return f"chunk-{self.text_call_count}"


class OutOfOrderChunkGateway(FakeGateway):
    async def acomplete_text(self, messages, *, temperature=0, response_format=None) -> str:
        del temperature, response_format
        self.text_call_count += 1
        self.text_messages.append(list(messages))
        current_call = self.text_call_count
        await asyncio.sleep(0.03 * (4 - current_call))
        return f"chunk-{current_call}"


class FailingChunkGateway(FakeGateway):
    async def acomplete_text(self, messages, *, temperature=0, response_format=None) -> str:
        del messages, temperature, response_format
        self.text_call_count += 1
        if self.text_call_count == 2:
            raise RuntimeError("chunk-2 failed")
        return "chunk-1"


def _build_video() -> VideoAsset:
    return VideoAsset(
        source_path=Path("video.mp4"),
        title="视频标题",
        duration_seconds=10.0,
    )


def _build_large_transcript() -> Transcript:
    return Transcript(
        language="zh",
        segments=[
            TranscriptSegment(start_seconds=0.0, end_seconds=5.0, text="A" * 180),
            TranscriptSegment(start_seconds=5.0, end_seconds=10.0, text="B" * 180),
            TranscriptSegment(start_seconds=10.0, end_seconds=15.0, text="C" * 180),
        ],
    )


if __name__ == "__main__":
    unittest.main()
