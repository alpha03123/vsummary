from copy import deepcopy
from os.path import commonprefix
from pathlib import Path

from backend.video_summary.domain.models import Transcript, TranscriptSegment, VideoAsset
from backend.video_summary.generation.prompts import build_transcript_document_prompt, segments_to_text
from backend.video_summary.infrastructure.llm.litellm_knowledge_card_generator import build_knowledge_card_prompt
from backend.video_summary.infrastructure.llm.litellm_mindmap_generator import build_mindmap_prompt
from backend.video_summary.infrastructure.llm.prompts.notes import build_ai_note_prompt
from backend.video_summary.infrastructure.persistence.sql_video_workspace import _attach_chapter_transcript


def test_sql_chapters_reuse_transcript_prefix_without_duplicating_or_mutating_segments():
    video = VideoAsset(Path("video.mp4"), "实验记录", 60)
    segments = [TranscriptSegment(i + 0.123, i + 0.987, f"记录 {i} 的实验结果。") for i in range(60)]
    summary = _attach_chapter_transcript(
        {"chapters": [{"start_seconds": i, "end_seconds": i + 30, "image_filename": "frame.jpg"}
                      for i in (0, 30)]},
        [vars(s) for s in segments],
    )
    original = deepcopy(summary)
    text = segments_to_text(segments)
    prompts = [
        build_transcript_document_prompt(video, Transcript(language="zh", segments=segments)),
        build_ai_note_prompt(title=video.title, transcript_text=text),
        build_knowledge_card_prompt(title=video.title, summary_data=summary),
        build_mindmap_prompt(title=video.title, duration_seconds=60, summary_data=summary,
                             transcript_text="\n".join(s.text for s in segments)),
    ]
    assert text in commonprefix(prompts)
    assert all(p.count(segments[-1].text) == 1 for p in prompts)
    assert summary == original


def test_mindmap_preserves_excerpt_when_chapter_ranges_miss_the_beginning():
    summary = {"chapters": [{"transcript_segments": [
        {"start_seconds": 2.1, "end_seconds": 3.4, "text": "后半段"},
    ]}]}
    prompt = build_mindmap_prompt(title="实验", duration_seconds=4, summary_data=summary,
                                  transcript_text="前半段\n后半段")
    assert "前半段" in prompt and "后半段" in prompt
