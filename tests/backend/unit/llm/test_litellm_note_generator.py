import asyncio

import pytest

from backend.video_summary.infrastructure.llm.litellm_note_generator import LiteLLMNoteGenerator, _resolve_visual_evidence_timestamp
from backend.video_summary.infrastructure.llm.litellm_note_generator import (
    AiSummaryCitationPayload,
    AiSummaryEvidencePayload,
    AiSummaryPayload,
    _build_ai_summary_citations,
    _to_generated_note,
    _to_generated_note_with_degraded_citations,
)
from backend.video_summary.library.models import AiSummaryVisualEvidenceDTO, TranscriptSegmentDTO, VideoAiNoteVisualContextDTO, VideoTranscriptDTO
from backend.video_summary.library.note_images import parse_note_image_markers


def test_resolves_second_precision_grid_label_to_real_frame_timestamp() -> None:
    assert _resolve_visual_evidence_timestamp(58.0, (51.443, 58.302, 61.731)) == 58.302


def test_rejects_timestamp_outside_grid_label_tolerance() -> None:
    assert _resolve_visual_evidence_timestamp(60.0, (51.443, 58.302)) is None


def test_builds_seekable_citations_only_from_real_transcript_and_visual_evidence() -> None:
    transcript = VideoTranscriptDTO(
        series_id="series-1",
        video_id="video-1",
        title="视频标题",
        duration_seconds=20,
        segments=[TranscriptSegmentDTO(2.5, 5.0, "真实转写内容")],
    )
    citations = _build_ai_summary_citations(
        markdown="转写事实[1]，画面事实[2]。",
        citations=[
            AiSummaryCitationPayload(citation_id=1, source_type="transcript", timestamp_seconds=2.5),
            AiSummaryCitationPayload(citation_id=2, source_type="visual", timestamp_seconds=8.25),
        ],
        transcript=transcript,
        visual_evidence=[AiSummaryVisualEvidenceDTO(timestamp_seconds=8.25, text="真实画面描述")],
    )

    assert citations[0].slots[0].start_seconds == 2.5
    assert citations[0].slots[1].text == "真实转写内容"
    assert citations[1].slots[0].start_seconds == 8.25


def test_rejects_markers_without_matching_declared_citation() -> None:
    transcript = VideoTranscriptDTO("series-1", "video-1", "视频标题", 20, [TranscriptSegmentDTO(0, 1, "内容")])
    try:
        _build_ai_summary_citations(
            markdown="没有对应引用[1]。",
            citations=[],
            transcript=transcript,
            visual_evidence=[],
        )
    except ValueError as error:
        assert "一一对应" in str(error)
    else:
        raise AssertionError("缺少声明引用时必须失败")


def test_discards_unverified_visual_evidence_and_its_citation_without_rejecting_note() -> None:
    transcript = VideoTranscriptDTO(
        "series-1", "video-1", "视频标题", 20, [TranscriptSegmentDTO(2.5, 5.0, "真实转写内容")]
    )
    note = _to_generated_note(
        payload=AiSummaryPayload(
            markdown="转写事实[1]，模型推断的画面事实[2]。",
            visual_evidence=[AiSummaryEvidencePayload(timestamp_seconds=15.0, text="不存在的帧")],
            citations=[
                AiSummaryCitationPayload(citation_id=1, source_type="transcript", timestamp_seconds=2.5),
                AiSummaryCitationPayload(citation_id=2, source_type="visual", timestamp_seconds=15.0),
            ],
        ),
        transcript=transcript,
        allowed_timestamps=(8.25,),
        note_visual_mode="off",
        note_max_images=0,
        note_image_min_gap_seconds=0,
    )

    assert note.content == "转写事实[1]，模型推断的画面事实。"
    assert note.visual_evidence == ()
    assert [citation.id for citation in note.citations] == ["1"]


def test_degraded_citations_keep_verified_transcript_references_and_remove_useless_markers() -> None:
    transcript = VideoTranscriptDTO(
        "series-1", "video-1", "视频标题", 20, [TranscriptSegmentDTO(2.5, 5.0, "真实转写内容")]
    )
    note = _to_generated_note_with_degraded_citations(
        payload=AiSummaryPayload(
            markdown="真实依据[3]，不存在的时间[4]，未声明角标[9]。",
            citations=[
                AiSummaryCitationPayload(citation_id=3, source_type="transcript", timestamp_seconds=2.5),
                AiSummaryCitationPayload(citation_id=4, source_type="transcript", timestamp_seconds=15.0),
            ],
        ),
        transcript=transcript,
        allowed_timestamps=(),
        note_visual_mode="off",
        note_max_images=0,
        note_image_min_gap_seconds=0,
    )

    assert note.content == "真实依据[1]，不存在的时间，未声明角标。"
    assert [citation.id for citation in note.citations] == ["1"]


@pytest.mark.parametrize("asynchronous", [False, True])
def test_discards_invalid_citation_markers_immediately_without_regenerating(asynchronous: bool) -> None:
    payload = AiSummaryPayload(
        markdown="保留真实引用[2]，抹除错误时间角标[1]，抹除未声明角标[9]。",
        citations=[
            AiSummaryCitationPayload(citation_id=1, source_type="transcript", timestamp_seconds=15.0),
            AiSummaryCitationPayload(citation_id=2, source_type="transcript", timestamp_seconds=2.5),
        ],
    )
    gateway = _SequencedGateway([payload])
    generator = LiteLLMNoteGenerator(gateway)
    arguments = dict(
        transcript=VideoTranscriptDTO(
            "series-1", "video-1", "视频标题", 20, [TranscriptSegmentDTO(2.5, 5.0, "真实转写内容")]
        ),
        summary=None,
        visual_context=VideoAiNoteVisualContextDTO(frames=[]),
        template="general",
        multimodal_enabled=False,
        note_visual_mode="off",
        note_max_images=0,
        note_image_min_gap_seconds=0,
    )

    note = asyncio.run(generator.arun_ai_summary(**arguments)) if asynchronous else generator.run_ai_summary(**arguments)

    assert len(gateway.messages) == 1
    assert note.content == "保留真实引用[1]，抹除错误时间角标，抹除未声明角标。"
    assert [citation.id for citation in note.citations] == ["1"]


def test_accepts_out_of_range_or_empty_citation_payload_without_structured_schema_retry() -> None:
    segments = [TranscriptSegmentDTO(float(i), float(i) + 0.5, f"片段{i}") for i in range(1, 25)]
    payload = AiSummaryPayload(
        markdown=" ".join(f"要点{i}[{i}]" for i in range(1, 23)) + " 无效角标[0] 负时间[99]",
        citations=[
            *[
                AiSummaryCitationPayload(citation_id=i, source_type="transcript", timestamp_seconds=float(i))
                for i in range(1, 23)
            ],
            AiSummaryCitationPayload(citation_id=0, source_type="transcript", timestamp_seconds=1.0),
            AiSummaryCitationPayload(citation_id=99, source_type="transcript", timestamp_seconds=-1.0),
        ],
    )
    gateway = _SequencedGateway([payload])
    note = LiteLLMNoteGenerator(gateway).run_ai_summary(
        transcript=VideoTranscriptDTO("series-1", "video-1", "视频标题", 60, segments),
        summary=None,
        visual_context=VideoAiNoteVisualContextDTO(frames=[]),
        template="general",
        multimodal_enabled=False,
        note_visual_mode="off",
        note_max_images=0,
        note_image_min_gap_seconds=0,
    )

    assert len(gateway.messages) == 1
    assert "无效角标 " in note.content and "[0]" not in note.content and "[99]" not in note.content
    assert [citation.id for citation in note.citations] == [str(i) for i in range(1, 23)]


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("image_seconds", [[], [5, 7, 20, 35]])
def test_accepts_sparse_images_without_retry_and_preserves_image_limits(asynchronous, image_seconds) -> None:
    markdown = "\n".join(f"## {index}. Section\nContent" for index in range(1, 6))
    markdown += "\nFact[1].\n" + "\n".join(f"[[IMG:{seconds}]]" for seconds in image_seconds)
    payload = AiSummaryPayload(
        markdown=markdown,
        citations=[AiSummaryCitationPayload(citation_id=1, source_type="transcript", timestamp_seconds=2.5)],
    )
    gateway = _SequencedGateway([payload])
    generator = LiteLLMNoteGenerator(gateway)
    arguments = dict(
        transcript=VideoTranscriptDTO(
            "series-1", "video-1", "Video", 60, [TranscriptSegmentDTO(2.5, 5.0, "Fact")]
        ),
        summary=None,
        visual_context=VideoAiNoteVisualContextDTO(frames=[]),
        template="general",
        multimodal_enabled=False,
        note_visual_mode="screenshots",
        note_max_images=2,
        note_image_min_gap_seconds=10,
    )

    note = asyncio.run(generator.arun_ai_summary(**arguments)) if asynchronous else generator.run_ai_summary(**arguments)

    assert len(gateway.messages) == 1
    assert [marker.seconds for marker in parse_note_image_markers(note.content)] == ([5, 20] if image_seconds else [])
    assert [citation.id for citation in note.citations] == ["1"]


def test_accepts_rounded_and_in_segment_transcript_citation_timestamps() -> None:
    transcript = VideoTranscriptDTO(
        series_id="series-1",
        video_id="video-1",
        title="视频标题",
        duration_seconds=300,
        segments=[
            TranscriptSegmentDTO(123.456, 127.890, "第一段重点"),
            TranscriptSegmentDTO(200.123, 204.500, "第二段重点"),
        ],
    )
    citations = _build_ai_summary_citations(
        markdown="四舍五入时间[1]，段内时间[2]，边界容差内[3]。",
        citations=[
            AiSummaryCitationPayload(citation_id=1, source_type="transcript", timestamp_seconds=123.5),
            AiSummaryCitationPayload(citation_id=2, source_type="transcript", timestamp_seconds=125.0),
            AiSummaryCitationPayload(citation_id=3, source_type="transcript", timestamp_seconds=206.0),
        ],
        transcript=transcript,
        visual_evidence=[],
    )
    assert [c.slots[0].start_seconds for c in citations] == [123.456, 123.456, 200.123]


def test_ignores_years_code_spans_and_markdown_links_and_keeps_repeated_citations() -> None:
    transcript = VideoTranscriptDTO(
        "series-1",
        "video-1",
        "2027年江苏省考复盘",
        60,
        [TranscriptSegmentDTO(10.0, 15.0, "增长率公式")],
    )
    note = _to_generated_note(
        payload=AiSummaryPayload(
            markdown="[2027] 年真题见 [1](https://example.com)，代码 `arr[1]` 中索引不变；核心结论[1]，再次引用[1]。",
            citations=[
                AiSummaryCitationPayload(citation_id=1, source_type="transcript", timestamp_seconds=12.0),
                AiSummaryCitationPayload(citation_id=2, source_type="transcript", timestamp_seconds=10.0),
            ],
        ),
        transcript=transcript,
        allowed_timestamps=(),
        note_visual_mode="off",
        note_max_images=0,
        note_image_min_gap_seconds=0,
    )
    assert note.content == "[2027] 年真题见 [1](https://example.com)，代码 `arr[1]` 中索引不变；核心结论[1]，再次引用[1]。"
    assert [c.id for c in note.citations] == ["1"]


def test_degraded_citations_preserve_repeated_valid_marker_and_year_brackets() -> None:
    transcript = VideoTranscriptDTO(
        "series-1",
        "video-1",
        "视频",
        60,
        [TranscriptSegmentDTO(10.0, 15.0, "真实内容")],
    )
    note = _to_generated_note_with_degraded_citations(
        payload=AiSummaryPayload(
            markdown="[2027] 事实一[2]，事实二复用[2]，无效时间[3]。",
            citations=[
                AiSummaryCitationPayload(citation_id=2, source_type="transcript", timestamp_seconds=11.0),
                AiSummaryCitationPayload(citation_id=3, source_type="transcript", timestamp_seconds=50.0),
            ],
        ),
        transcript=transcript,
        allowed_timestamps=(),
        note_visual_mode="off",
        note_max_images=0,
        note_image_min_gap_seconds=0,
    )
    assert note.content == "[2027] 事实一[1]，事实二复用[1]，无效时间。"
    assert [c.id for c in note.citations] == ["1"]


class _SequencedGateway:
    def __init__(self, payloads: list[AiSummaryPayload]) -> None:
        self._payloads = iter(payloads)
        self.messages = []

    def complete_structured(self, messages, **_kwargs):
        self.messages.append(messages)
        return next(self._payloads)

    async def acomplete_structured(self, messages, **kwargs):
        return self.complete_structured(messages, **kwargs)
