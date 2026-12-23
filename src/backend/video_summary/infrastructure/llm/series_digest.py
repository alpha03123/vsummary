"""Generate a series digest from summary revisions captured before the first model call."""

import json

from backend.shared.llm.output_language import build_output_language_rule
from backend.video_summary.infrastructure.llm.litellm_series_mindmap_generator import compact_series_summaries
from backend.video_summary.infrastructure.llm.litellm_summarizer import estimate_tokens


def _batches(lines: list[str], budget: int) -> list[str]:
    if budget <= 2:
        raise ValueError("模型上下文不足以容纳全局概括提示词。")
    batches = []
    current = []
    used = 0
    for line in lines:
        size = estimate_tokens(line) + 1
        if size > budget:
            if current:
                batches.append("\n".join(current))
                current, used = [], 0
            # A single unusually large episode can exceed even the compact input budget.
            width = (budget - 1) * 3 // 4  # at most four UTF-8 bytes per character
            batches.extend(line[start:start + width] for start in range(0, len(line), width))
            continue
        if used + size > budget:
            batches.append("\n".join(current))
            current, used = [], 0
        current.append(line)
        used += size
    if current:
        batches.append("\n".join(current))
    return batches


async def generate_series_digest(workspace, series_id: str, gateway, context, reporter) -> None:
    reporter.update("prepare", 5, "正在整理各集概括")
    source = workspace.series_digest_source(series_id, include_summaries=True)
    if not source or not source.summaries:
        raise LookupError("系列中还没有可用的单集概括。")
    lines = [
        json.dumps({"episode": summary["episode"], **brief,
                    "core_problem": summary.get("core_problem"), "key_takeaways": summary.get("key_takeaways")},
                   ensure_ascii=False)
        for summary, brief in zip(source.summaries, compact_series_summaries(source.summaries), strict=True)
    ]
    instruction = (
        f"请根据给定资料，简明写出《{source.title}》整个系列的重点，不要逐集复述。"
        "可以注明内容来自哪几集。直接输出 Markdown 正文。"
        + build_output_language_rule(gateway.output_language)
    )
    budget = int((context.window_tokens - context.reserved_output_tokens) * context.direct_summary_threshold_ratio)
    budget -= estimate_tokens(instruction)
    batches = _batches(lines, budget)
    start = 15
    while True:
        outputs = []
        for index, batch in enumerate(batches, 1):
            reporter.raise_if_cancelled()
            detail = "正在提炼系列重点" if len(batches) == 1 else f"正在归纳第 {index}/{len(batches)} 批概括"
            reporter.update("generate", start + (80 - start) * (index - 1) / len(batches), detail)
            content = await gateway.acomplete_text(
                [{"role": "system", "content": instruction}, {"role": "user", "content": batch}],
                timeout=300, num_retries=0,
            )
            if not content.strip():
                raise ValueError("模型返回了空的全局概括。")
            outputs.append(content.strip())
        if len(outputs) == 1:
            break
        reduced = _batches(outputs, budget)
        if len(reduced) >= len(batches):
            raise ValueError("分批概括仍超出上下文窗口，请增大模型上下文窗口。")
        start = 80 - (80 - start) / len(batches)
        batches = reduced

    reporter.raise_if_cancelled()
    reporter.update("save", 90, "正在保存全局概括")
    workspace.save_series_digest(series_id, content=outputs[0], versions=source.versions)
