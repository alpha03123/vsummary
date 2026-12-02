"""Output language for generated artifacts (summary, notes, cards, mindmaps, study plans) and talk answers.

`auto` follows the language of the video material; `zh` / `en` force Simplified Chinese / English.
The prompts themselves stay in Chinese, so the rule says explicitly that it overrides that.
"""

from __future__ import annotations

from backend.core.preferences import VALID_OUTPUT_LANGUAGES

OUTPUT_LANGUAGE_AUTO = "auto"
DEFAULT_OUTPUT_LANGUAGE = OUTPUT_LANGUAGE_AUTO

_KEEP_ORIGINAL = "专有名词、技术术语、品牌名和人名保留原文，不要硬译。"
_STRUCTURE = "JSON 字段名、固定取值和 Markdown 标记保持原样；上面示例里的中文只是占位说明，不代表输出语言。"


def normalize_output_language(value: object) -> str:
    """Map unknown or missing values to `auto` so a bad setting never blocks generation."""
    if isinstance(value, str) and value.strip().lower() in VALID_OUTPUT_LANGUAGES:
        return value.strip().lower()
    return DEFAULT_OUTPUT_LANGUAGE


def build_output_language_rule(language: str | None) -> str:
    """Language instruction appended to every artifact prompt."""
    resolved = normalize_output_language(language)
    if resolved == "zh":
        target = "输出语言：所有面向读者的文字都用简体中文撰写，即使视频是其他语言。"
    elif resolved == "en":
        target = (
            "Output language: write all reader-facing text in English, even if the video and these "
            "instructions are in Chinese. 所有面向读者的文字都用英文撰写。"
        )
    else:
        target = (
            "输出语言：和视频本身使用同一种语言撰写（以转写或所给视频资料的语言为准）："
            "视频是英文就用英文，是中文就用简体中文，其他语言同理。"
        )
    return f"\n\n{target}{_KEEP_ORIGINAL}{_STRUCTURE}\n"


def build_answer_language_rule(language: str | None) -> str:
    """Default answer language for talk; the user's own request in the question or talk preference wins."""
    resolved = normalize_output_language(language)
    if resolved == "auto":
        return ""
    name = "简体中文" if resolved == "zh" else "英文（English）"
    return f"\n回答语言：默认用{name}回答；用户在问题或对话偏好里明确要求其他语言时，按用户的要求。\n"
