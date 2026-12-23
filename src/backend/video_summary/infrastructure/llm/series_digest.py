"""Generate a series digest from summary revisions captured before the first model call."""

import json
from dataclasses import dataclass

from backend.shared.llm.output_language import build_output_language_rule
from backend.video_summary.infrastructure.llm.litellm_series_mindmap_generator import compact_series_summaries
from backend.video_summary.infrastructure.llm.litellm_summarizer import estimate_tokens


@dataclass(frozen=True)
class _Batch:
    titles: tuple[str, ...]
    text: str

    @property
    def source_label(self) -> str:
        return f"来源：{'、'.join(self.titles)}\n"


def _combine(items: list[_Batch]) -> _Batch:
    titles = dict.fromkeys(title for item in items for title in item.titles)
    return _Batch(tuple(titles), "\n".join(item.text for item in items))


def _batches(inputs: list[_Batch], budget: int) -> list[_Batch]:
    if budget <= 2:
        raise ValueError("模型上下文不足以容纳全局概括提示词。")
    batches = []
    current = []
    used = 0
    for item in inputs:
        size = estimate_tokens(item.text) + 1
        if current and used + size > budget:
            batches.append(_combine(current))
            current, used = [], 0
        if size > budget:
            # A split summary must identify its source even on continuation chunks.
            prefix = item.source_label
            width = (budget - estimate_tokens(prefix) - 1) * 3 // 4
            if width < 1:
                raise ValueError("视频标题超出上下文窗口，请增大模型上下文窗口。")
            batches.extend(_Batch(item.titles, prefix + item.text[start:start + width])
                           for start in range(0, len(item.text), width))
            continue
        current.append(item)
        used += size
    if current:
        batches.append(_combine(current))
    return batches


def plan_series_digest(source, context, output_language):
    """Share the exact input records, prompts and split points with host estimators."""
    inputs = []
    for summary, brief in zip(source.summaries, compact_series_summaries(source.summaries), strict=True):
        record = {**brief, "core_problem": summary.get("core_problem"), "key_takeaways": summary.get("key_takeaways")}
        inputs.append(_Batch((summary["title"],), json.dumps(record, ensure_ascii=False)))

    language = build_output_language_rule(output_language)
    attribution = "来源只用视频标题或标题中的集数，不按顺序编号。"
    instruction = (
        f"用一句话概括《{source.title}》的主线，再按主题合并多集要点，说明它们之间的联系。"
        "不要每集写一段，不罗列细节。只依据材料，简短标注出处。"
        + attribution + "直接输出 Markdown 正文。" + language
    )
    batch_instruction = "简明归纳本批资料，保留各重点对应的来源。" + attribution + language
    budget = int((context.window_tokens - context.reserved_output_tokens) * context.direct_summary_threshold_ratio)
    budget -= max(estimate_tokens(instruction), estimate_tokens(batch_instruction))
    return _batches(inputs, budget), budget, instruction, batch_instruction


async def generate_series_digest(workspace, series_id: str, gateway, context, reporter) -> None:
    reporter.update("prepare", 5, "正在整理各集概括")
    source = workspace.series_digest_source(series_id, include_summaries=True)
    if not source or not source.summaries:
        raise LookupError("系列中还没有可用的单集概括。")
    batches, budget, instruction, batch_instruction = plan_series_digest(source, context, gateway.output_language)
    start = 15
    while True:
        prompt = instruction if len(batches) == 1 else batch_instruction
        outputs = []
        for index, batch in enumerate(batches, 1):
            reporter.raise_if_cancelled()
            detail = "正在提炼系列重点" if len(batches) == 1 else f"正在归纳第 {index}/{len(batches)} 批概括"
            reporter.update("generate", start + (80 - start) * (index - 1) / len(batches), detail)
            content = await gateway.acomplete_text(
                [{"role": "system", "content": prompt}, {"role": "user", "content": batch.text}],
                timeout=300, num_retries=0,
            )
            if not content.strip():
                raise ValueError("模型返回了空的全局概括。")
            if len(batches) == 1:
                reporter.raise_if_cancelled()
                reporter.update("save", 90, "正在保存全局概括")
                workspace.save_series_digest(series_id, content=content.strip(), versions=source.versions)
                return
            outputs.append(_Batch(batch.titles, batch.source_label + content.strip()))
        reduced = _batches(outputs, budget)
        if len(reduced) >= len(batches):
            raise ValueError("分批概括仍超出上下文窗口，请增大模型上下文窗口。")
        start = 80 - (80 - start) / len(batches)
        batches = reduced
