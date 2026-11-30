from __future__ import annotations

from types import SimpleNamespace

from backend.video_summary.infrastructure.rag.agent_memory.retrieval import _build_transcript_documents


def _transcript(segments: list[tuple[float, float, str]]):
    return SimpleNamespace(
        series_id="series-1",
        video_id="video-1",
        title="测试课程",
        segments=[
            SimpleNamespace(start_seconds=start, end_seconds=end, text=text)
            for start, end, text in segments
        ],
    )


def test_merges_dense_short_subtitles_into_semantic_chunks_with_accurate_bounds() -> None:
    # Simulate 1 hour of dense Bilibili subtitles: 1800 segments, 2s each, ~12 chars each
    segments = [
        (float(i * 2), float(i * 2 + 2), f"这是第{i:04d}句简短字幕")
        for i in range(1800)
    ]
    docs = _build_transcript_documents(_transcript(segments))

    # 1800 tiny segments should compress by >10x into bounded ~260-char / 45s semantic chunks
    assert 60 <= len(docs) <= 160
    assert docs[0].metadata["start_seconds"] == 0.0
    assert docs[-1].metadata["end_seconds"] == 3600.0
    for doc in docs:
        assert doc.metadata["source_type"] == "transcript_chunk"
        assert doc.metadata["source_family"] == "transcript"
        assert doc.metadata["end_seconds"] - doc.metadata["start_seconds"] <= 45.0
        assert len(doc.text) <= 260


def test_splits_chunks_across_silence_gaps_and_skips_blank_segments() -> None:
    segments = [
        (0.0, 2.0, "第一段开头"),
        (2.0, 4.0, "   "),
        (4.0, 6.0, "第一段继续"),
        (20.0, 22.0, "停顿后的新话题"),
    ]
    docs = _build_transcript_documents(_transcript(segments))

    assert len(docs) == 2
    assert docs[0].text == "第一段开头 第一段继续"
    assert docs[0].metadata["start_seconds"] == 0.0
    assert docs[0].metadata["end_seconds"] == 6.0
    assert docs[1].text == "停顿后的新话题"
    assert docs[1].metadata["start_seconds"] == 20.0
    assert docs[1].metadata["end_seconds"] == 22.0


def test_keeps_oversized_single_segment_intact() -> None:
    long_text = "这是一条非常长的单段转写内容" * 30
    docs = _build_transcript_documents(_transcript([(10.0, 35.0, long_text)]))

    assert len(docs) == 1
    assert docs[0].text == long_text
    assert docs[0].metadata["start_seconds"] == 10.0
    assert docs[0].metadata["end_seconds"] == 35.0
