from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
import unittest


from pydantic import BaseModel, model_validator

from backend.shared.llm.litellm_gateway import LiteLLMCompletionGateway, clear_structured_mode_cache
from backend.shared.llm.usage import LlmUsageCategory
from backend.agent_graph.query.models import SeriesAnswerPayload
from backend.video_summary.generation import SummaryPayload


def test_worker_cleanup_closes_only_the_current_loops_clients():
    from litellm import in_memory_llm_clients_cache as cache
    from openai import AsyncOpenAI
    from backend.shared.llm.litellm_gateway import close_loop_clients

    async def register():
        client = AsyncOpenAI(api_key="unused")
        cache.set_cache("worker-client", client)
        return client

    with asyncio.Runner() as first, asyncio.Runner() as second:
        a = first.run(register())
        b = second.run(register())
        first.run(close_loop_clients())
        assert a.is_closed() and a not in cache.cache_dict.values()
        assert not b.is_closed() and b in cache.cache_dict.values()
        second.run(close_loop_clients())
        assert b.is_closed() and b not in cache.cache_dict.values()


class LiteLLMCompletionGatewayStructuredModeTests(unittest.TestCase):
    def setUp(self) -> None:
        clear_structured_mode_cache()

    def test_uses_litellm_pydantic_schema_first_for_openai_models(self) -> None:
        completion = CapturingCompletion(
            '{"answer": "ok", "citations": ["e1"], "used_source_types": ["transcript"]}'
        )
        gateway = LiteLLMCompletionGateway(
            provider="openai",
            model="test-model",
            base_url="https://example.invalid/v1",
            api_key="test-key",
            completion_fn=completion,
            acompletion_fn=unused_async_completion,
        )

        result = gateway.complete_structured(
            [{"role": "user", "content": "回答问题"}],
            response_model=SeriesAnswerPayload,
        )

        self.assertEqual(result.citations, ["e1"])
        self.assertIs(completion.response_formats[0], SeriesAnswerPayload)
        prompt = "\n".join(str(message["content"]) for message in completion.messages[0])
        self.assertNotIn("JSON Schema", prompt)

    def test_adds_v1_suffix_to_root_base_url_for_requests(self) -> None:
        completion = CapturingCompletion("ok")
        gateway = LiteLLMCompletionGateway(
            provider="openai",
            model="test-model",
            base_url="https://jiuuij.de5.net",
            api_key="test-key",
            completion_fn=completion,
            acompletion_fn=unused_async_completion,
        )

        result = gateway.complete_text([{"role": "user", "content": "ping"}])

        self.assertEqual(result, "ok")
        self.assertEqual(completion.api_bases, ["https://jiuuij.de5.net/v1"])

    def test_keeps_existing_v1_suffix_for_requests(self) -> None:
        completion = CapturingCompletion("ok")
        gateway = LiteLLMCompletionGateway(
            provider="openai",
            model="test-model",
            base_url="https://jiuuij.de5.net/v1/",
            api_key="test-key",
            completion_fn=completion,
            acompletion_fn=unused_async_completion,
        )

        gateway.complete_text([{"role": "user", "content": "ping"}])

        self.assertEqual(completion.api_bases, ["https://jiuuij.de5.net/v1"])

    def test_connection_uses_a_45_second_timeout(self) -> None:
        completion = CapturingCompletion("ok")
        gateway = LiteLLMCompletionGateway(
            provider="openai",
            model="test-model",
            base_url="https://example.invalid/v1",
            api_key="test-key",
            completion_fn=completion,
            acompletion_fn=unused_async_completion,
        )

        gateway.test_connection()

        self.assertEqual(completion.timeouts, [45])

    def test_passes_reasoning_effort_to_litellm_requests(self) -> None:
        completion = CapturingCompletion("ok")
        gateway = LiteLLMCompletionGateway(
            provider="openai",
            model="test-model",
            base_url="https://example.invalid/v1",
            api_key="test-key",
            reasoning_effort="high",
            completion_fn=completion,
            acompletion_fn=unused_async_completion,
        )

        gateway.complete_text([{"role": "user", "content": "ping"}])

        self.assertEqual(completion.reasoning_efforts, ["high"])

    def test_allows_reasoning_effort_for_openai_compatible_custom_models(self) -> None:
        completion = CapturingCompletion("ok")
        gateway = LiteLLMCompletionGateway(
            provider="openai",
            model="deepseek-v4-pro",
            base_url="https://example.invalid/v1",
            api_key="test-key",
            reasoning_effort="medium",
            completion_fn=completion,
            acompletion_fn=unused_async_completion,
        )

        gateway.complete_text([{"role": "user", "content": "ping"}])

        self.assertEqual(completion.allowed_openai_params, [["reasoning_effort"]])

    def test_omits_reasoning_effort_when_disabled(self) -> None:
        completion = CapturingCompletion("ok")
        gateway = LiteLLMCompletionGateway(
            provider="openai",
            model="test-model",
            base_url="https://example.invalid/v1",
            api_key="test-key",
            reasoning_effort="none",
            completion_fn=completion,
            acompletion_fn=unused_async_completion,
        )

        gateway.complete_text([{"role": "user", "content": "ping"}])

        self.assertEqual(completion.reasoning_efforts, [None])

    def test_raises_clear_error_when_reasoning_effort_is_not_supported(self) -> None:
        gateway = LiteLLMCompletionGateway(
            provider="openai",
            model="test-model",
            base_url="https://example.invalid/v1",
            api_key="test-key",
            reasoning_effort="high",
            completion_fn=RejectingReasoningEffortCompletion(),
            acompletion_fn=unused_async_completion,
        )

        with self.assertRaisesRegex(RuntimeError, "此模型不支持思考强度"):
            gateway.complete_text([{"role": "user", "content": "ping"}])

    def test_preserves_bare_model_names(self) -> None:
        completion = CapturingCompletion("ok")
        gateway = LiteLLMCompletionGateway(
            provider="deepseek",
            model="deepseek-v4-pro",
            base_url="https://example.invalid/v1",
            api_key="test-key",
            completion_fn=completion,
            acompletion_fn=unused_async_completion,
        )

        gateway.complete_text([{"role": "user", "content": "ping"}])

        self.assertEqual(completion.models, ["deepseek-v4-pro"])

    def test_stream_text_wraps_reasoning_content_as_think_block(self) -> None:
        gateway = LiteLLMCompletionGateway(
            provider="deepseek",
            model="deepseek-reasoner",
            base_url="https://example.invalid/v1",
            api_key="test-key",
            completion_fn=ReasoningStreamCompletion(),
            acompletion_fn=unused_async_completion,
        )

        chunks = list(gateway.stream_text([{"role": "user", "content": "ping"}]))

        self.assertEqual(chunks, ["<think>", "先分析。", "</think>", "最终答案。"])

    def test_allows_ollama_without_api_key(self) -> None:
        completion = CapturingCompletion("ok")
        gateway = LiteLLMCompletionGateway(
            provider="ollama",
            model="qwen2.5:7b",
            base_url="http://127.0.0.1:11434",
            api_key="",
            completion_fn=completion,
            acompletion_fn=unused_async_completion,
        )

        gateway.complete_text([{"role": "user", "content": "ping"}])

        self.assertEqual(completion.models, ["qwen2.5:7b"])
        self.assertEqual(completion.api_keys, [None])
        self.assertEqual(completion.api_bases, ["http://127.0.0.1:11434"])

    def test_records_completion_usage_with_provider_endpoint_and_model(self) -> None:
        recorder = CapturingUsageRecorder()
        gateway = LiteLLMCompletionGateway(
            provider="openai",
            model="gpt-test",
            base_url="https://api.example.test",
            api_key="test-key",
            completion_fn=CapturingCompletionWithUsage(
                "ok",
                {"prompt_tokens": 12, "completion_tokens": 5, "total_tokens": 17},
            ),
            acompletion_fn=unused_async_completion,
            usage_recorder=recorder,
            usage_category=LlmUsageCategory.CHAT,
        )

        gateway.complete_text([{"role": "user", "content": "ping"}])

        self.assertEqual(len(recorder.records), 1)
        record = recorder.records[0]
        self.assertEqual(record.category, "chat")
        self.assertEqual(record.provider, "openai")
        self.assertEqual(record.base_url, "https://api.example.test/v1")
        self.assertEqual(record.model, "gpt-test")
        self.assertEqual(record.prompt_tokens, 12)
        self.assertEqual(record.completion_tokens, 5)
        self.assertEqual(record.total_tokens, 17)

    def test_records_stream_metadata_usage(self) -> None:
        recorder = CapturingUsageRecorder()
        gateway = LiteLLMCompletionGateway(
            provider="openai",
            model="gpt-test",
            base_url="https://api.example.test/v1",
            api_key="test-key",
            completion_fn=UsageStreamCompletion(),
            acompletion_fn=unused_async_completion,
            usage_recorder=recorder,
            usage_category=LlmUsageCategory.CHAT,
        )

        chunks = list(gateway.stream_text_with_metadata([{"role": "user", "content": "ping"}]))

        self.assertEqual([chunk.delta for chunk in chunks], ["hello", ""])
        self.assertEqual(chunks[-1].usage, {"prompt_tokens": 8, "completion_tokens": 3, "total_tokens": 11})
        self.assertEqual(len(recorder.records), 1)
        self.assertEqual(recorder.records[0].total_tokens, 11)

    def test_keeps_api_key_required_for_openai_provider(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "缺少 API Key"):
            LiteLLMCompletionGateway(
                provider="openai",
                model="test-model",
                base_url="https://example.invalid/v1",
                api_key="",
                completion_fn=CapturingCompletion("ok"),
                acompletion_fn=unused_async_completion,
            )

    def test_falls_back_to_json_object_when_schema_is_rejected(self) -> None:
        completion = RejectingFirstResponseFormatCompletion(
            SeriesAnswerPayload,
            '{"answer": "ok", "citations": ["e1"], "used_source_types": ["transcript"]}',
        )
        gateway = LiteLLMCompletionGateway(
            provider="openai",
            model="test-model",
            base_url="https://example.invalid/v1",
            api_key="test-key",
            completion_fn=completion,
            acompletion_fn=unused_async_completion,
        )

        result = gateway.complete_structured(
            [{"role": "user", "content": "回答问题"}],
            response_model=SeriesAnswerPayload,
        )

        self.assertEqual(result.citations, ["e1"])
        self.assertEqual(completion.response_formats, [SeriesAnswerPayload, {"type": "json_object"}])

    def test_falls_back_when_lm_studio_rejects_a_circular_json_schema(self) -> None:
        completion = LmStudioCircularSchemaRejectionCompletion(
            '{"answer": "ok", "citations": [], "used_source_types": []}'
        )
        gateway = LiteLLMCompletionGateway(
            provider="openai",
            model="test-model",
            base_url="https://example.invalid/v1",
            api_key="test-key",
            completion_fn=completion,
            acompletion_fn=unused_async_completion,
        )

        result = gateway.complete_structured(
            [{"role": "user", "content": "回答问题"}],
            response_model=SeriesAnswerPayload,
        )

        self.assertEqual(result.answer, "ok")
        self.assertEqual(completion.response_formats, [SeriesAnswerPayload, {"type": "json_object"}])

    def test_caches_schema_mode_after_success_for_same_endpoint(self) -> None:
        completion = CapturingCompletion(
            '{"answer": "ok", "citations": ["e1"], "used_source_types": ["transcript"]}'
        )
        gateway = LiteLLMCompletionGateway(
            provider="openai",
            model="test-model",
            base_url="https://example.invalid/v1",
            api_key="test-key",
            completion_fn=completion,
            acompletion_fn=unused_async_completion,
        )

        gateway.complete_structured(
            [{"role": "user", "content": "第一次"}],
            response_model=SeriesAnswerPayload,
        )
        gateway.complete_structured(
            [{"role": "user", "content": "第二次"}],
            response_model=SeriesAnswerPayload,
        )

        self.assertEqual(completion.response_formats, [SeriesAnswerPayload, SeriesAnswerPayload])

    def test_cached_schema_mode_falls_back_when_later_schema_is_rejected(self) -> None:
        completion = RejectingBaseModelResponseFormatsCompletion(
            '{"answer": "ok", "citations": ["e1"], "used_source_types": ["transcript"]}'
        )
        gateway = LiteLLMCompletionGateway(
            provider="openai",
            model="test-model",
            base_url="https://example.invalid/v1",
            api_key="test-key",
            completion_fn=completion,
            acompletion_fn=unused_async_completion,
        )

        gateway.complete_structured(
            [{"role": "user", "content": "第一次"}],
            response_model=SeriesAnswerPayload,
        )
        result = gateway.complete_structured(
            [{"role": "user", "content": "第二次"}],
            response_model=SeriesAnswerPayload,
        )

        self.assertEqual(result.citations, ["e1"])
        self.assertEqual(
            completion.response_formats,
            [SeriesAnswerPayload, SeriesAnswerPayload, {"type": "json_object"}],
        )

    def test_caches_json_object_mode_after_schema_rejection_for_same_endpoint(self) -> None:
        completion = RejectingFirstResponseFormatCompletion(
            SeriesAnswerPayload,
            '{"answer": "ok", "citations": ["e1"], "used_source_types": ["transcript"]}',
        )
        gateway = LiteLLMCompletionGateway(
            provider="openai",
            model="test-model",
            base_url="https://example.invalid/v1",
            api_key="test-key",
            completion_fn=completion,
            acompletion_fn=unused_async_completion,
        )

        gateway.complete_structured(
            [{"role": "user", "content": "第一次"}],
            response_model=SeriesAnswerPayload,
        )
        gateway.complete_structured(
            [{"role": "user", "content": "第二次"}],
            response_model=SeriesAnswerPayload,
        )

        self.assertEqual(
            completion.response_formats,
            [SeriesAnswerPayload, {"type": "json_object"}, {"type": "json_object"}],
        )

    def test_cache_is_scoped_by_api_key(self) -> None:
        first_completion = RejectingFirstResponseFormatCompletion(
            SeriesAnswerPayload,
            '{"answer": "ok", "citations": ["e1"], "used_source_types": ["transcript"]}',
        )
        first_gateway = LiteLLMCompletionGateway(
            provider="openai",
            model="test-model",
            base_url="https://example.invalid/v1",
            api_key="first-key",
            completion_fn=first_completion,
            acompletion_fn=unused_async_completion,
        )
        second_completion = CapturingCompletion(
            '{"answer": "ok", "citations": ["e1"], "used_source_types": ["transcript"]}'
        )
        second_gateway = LiteLLMCompletionGateway(
            provider="openai",
            model="test-model",
            base_url="https://example.invalid/v1",
            api_key="second-key",
            completion_fn=second_completion,
            acompletion_fn=unused_async_completion,
        )

        first_gateway.complete_structured(
            [{"role": "user", "content": "第一次"}],
            response_model=SeriesAnswerPayload,
        )
        second_gateway.complete_structured(
            [{"role": "user", "content": "第二次"}],
            response_model=SeriesAnswerPayload,
        )

        self.assertEqual(first_completion.response_formats, [SeriesAnswerPayload, {"type": "json_object"}])
        self.assertEqual(second_completion.response_formats, [SeriesAnswerPayload])

    def test_falls_back_to_prompt_schema_when_response_format_is_rejected(self) -> None:
        completion = RejectingResponseFormatsCompletion(
            '{"answer": "ok", "citations": ["e1"], "used_source_types": ["transcript"]}'
        )
        gateway = LiteLLMCompletionGateway(
            provider="openai",
            model="test-model",
            base_url="https://example.invalid/v1",
            api_key="test-key",
            completion_fn=completion,
            acompletion_fn=unused_async_completion,
        )

        result = gateway.complete_structured(
            [{"role": "user", "content": "回答问题"}],
            response_model=SeriesAnswerPayload,
        )

        self.assertEqual(result.citations, ["e1"])
        self.assertEqual(completion.response_formats, [SeriesAnswerPayload, {"type": "json_object"}, None])
        prompt = "\n".join(str(message["content"]) for message in completion.messages[2])
        self.assertIn("只输出一个 JSON 对象", prompt)
        self.assertIn("不要输出 Markdown", prompt)
        self.assertIn('"SeriesAnswerPayload"', prompt)
        self.assertIn('"citations"', prompt)

    def test_async_acomplete_structured_forwards_timeout_to_acompletion(self) -> None:
        # T1: explicit timeout reaches the litellm layer.
        #
        # Uses SeriesAnswerPayload (already imported at top of file) instead of
        # MindmapNodePayload: the timeout-forwarding logic is independent of the
        # response_model type (acomplete_structured is generic over
        # type[StructuredResponseT] and does not dispatch on it). Keeping
        # SeriesAnswerPayload avoids pulling video_summary.generation into this
        # shared-layer test.
        recorded_timeouts: list[object] = []

        async def recording_acompletion(**kwargs):
            recorded_timeouts.append(kwargs.get("timeout"))
            return {"choices": [{"message": {"content": '{"answer": "ok", "citations": [], "used_source_types": []}'}}]}

        gateway = LiteLLMCompletionGateway(
            provider="openai",
            model="test-model",
            base_url="https://example.invalid/v1",
            api_key="test-key",
            acompletion_fn=recording_acompletion,
        )

        result = asyncio.run(
            gateway.acomplete_structured(
                [{"role": "user", "content": "生成思维导图"}],
                response_model=SeriesAnswerPayload,
                timeout=120,
            )
        )

        self.assertEqual(result.answer, "ok")
        self.assertEqual(recorded_timeouts, [120])

    def test_async_acomplete_structured_default_timeout_is_none(self) -> None:
        # T2: when timeout is omitted, inner acomplete_text sees None.
        recorded_timeouts: list[object] = []

        async def recording_acompletion(**kwargs):
            recorded_timeouts.append(kwargs.get("timeout"))
            return {"choices": [{"message": {"content": '{"answer": "ok", "citations": [], "used_source_types": []}'}}]}

        gateway = LiteLLMCompletionGateway(
            provider="openai",
            model="test-model",
            base_url="https://example.invalid/v1",
            api_key="test-key",
            acompletion_fn=recording_acompletion,
        )

        asyncio.run(
            gateway.acomplete_structured(
                [{"role": "user", "content": "生成思维导图"}],
                response_model=SeriesAnswerPayload,
            )
        )

        self.assertEqual(recorded_timeouts, [None])

    def test_async_structured_validation_error_retries_after_serializing_value_error(self) -> None:
        responses = iter(
            [
                '{"value": "bad"}',
                '{"value": "ok"}',
            ]
        )
        calls = 0

        async def retrying_acompletion(**kwargs):
            nonlocal calls
            calls += 1
            return {"choices": [{"message": {"content": next(responses)}}]}

        gateway = LiteLLMCompletionGateway(
            provider="openai",
            model="test-model",
            base_url="https://example.invalid/v1",
            api_key="test-key",
            acompletion_fn=retrying_acompletion,
        )

        result = asyncio.run(
            gateway.acomplete_structured(
                [{"role": "user", "content": "生成结构化结果"}],
                response_model=ValueCheckedPayload,
                retries=1,
            )
        )

        self.assertEqual(result.value, "ok")
        self.assertEqual(calls, 2)

    def test_async_structured_retry_repairs_overlapping_summary_chapters(self) -> None:
        chapters = [
            {"id": "chapter-1", "title": "第一章", "start_seconds": 0, "end_seconds": 10},
            {"id": "chapter-2", "title": "第二章", "start_seconds": 9, "end_seconds": 20},
        ]
        invalid = json.dumps({"title": "概况", "chapters": chapters})
        repaired = json.dumps({"title": "概况", "chapters": [chapters[0], {**chapters[1], "start_seconds": 10}]})
        responses = iter([invalid, repaired])
        calls = []

        async def completion(**kwargs):
            calls.append(kwargs["messages"])
            return {"choices": [{"message": {"content": next(responses)}}]}

        gateway = LiteLLMCompletionGateway(
            provider="openai", model="test-model", base_url="https://example.invalid/v1",
            api_key="test-key", acompletion_fn=completion,
        )
        result = asyncio.run(gateway.acomplete_structured(
            [{"role": "user", "content": "生成视频概况"}], response_model=SummaryPayload, retries=1,
        ))
        self.assertEqual(len(calls), 2)
        self.assertEqual(result.chapters[1].start_seconds, result.chapters[0].end_seconds)

    def test_async_structured_retry_repairs_a_reversed_summary_chapter_range(self) -> None:
        responses = iter(
            [
                '{"title":"概况","chapters":[{"id":"chapter-2","title":"第二章","start_seconds":37,"end_seconds":27}]}',
                '{"title":"概况","chapters":[{"id":"chapter-2","title":"第二章","start_seconds":37,"end_seconds":71}]}',
            ]
        )
        messages: list[list[dict[str, object]]] = []

        async def retrying_acompletion(**kwargs):
            messages.append(list(kwargs["messages"]))
            return {"choices": [{"message": {"content": next(responses)}}]}

        gateway = LiteLLMCompletionGateway(
            provider="openai",
            model="test-model",
            base_url="https://example.invalid/v1",
            api_key="test-key",
            acompletion_fn=retrying_acompletion,
        )

        result = asyncio.run(
            gateway.acomplete_structured(
                [{"role": "user", "content": "生成视频概况"}],
                response_model=SummaryPayload,
                retries=1,
            )
        )

        self.assertEqual(result.chapters[0].start_seconds, 37)
        self.assertEqual(result.chapters[0].end_seconds, 71)
        retry_prompt = "\n".join(str(message["content"]) for message in messages[1])
        self.assertIn("end_seconds 必须严格大于 start_seconds", retry_prompt)


class ValueCheckedPayload(BaseModel):
    value: str

    @model_validator(mode="after")
    def reject_bad_value(self) -> "ValueCheckedPayload":
        if self.value == "bad":
            raise ValueError("value 不能为 bad")
        return self


class CapturingCompletion:
    def __init__(self, content: str) -> None:
        self._content = content
        self.messages: list[list[dict[str, object]]] = []
        self.response_formats: list[object] = []
        self.api_bases: list[str] = []
        self.reasoning_efforts: list[object] = []
        self.allowed_openai_params: list[object] = []
        self.models: list[str] = []
        self.api_keys: list[object] = []
        self.timeouts: list[object] = []

    def __call__(self, **kwargs):
        self.messages.append(list(kwargs["messages"]))
        self.response_formats.append(kwargs.get("response_format"))
        self.api_bases.append(kwargs["api_base"])
        self.reasoning_efforts.append(kwargs.get("reasoning_effort"))
        self.allowed_openai_params.append(kwargs.get("allowed_openai_params"))
        self.models.append(kwargs["model"])
        self.api_keys.append(kwargs.get("api_key"))
        self.timeouts.append(kwargs.get("timeout"))
        return {"choices": [{"message": {"content": self._content}}]}


class CapturingCompletionWithUsage(CapturingCompletion):
    def __init__(self, content: str, usage: dict[str, int]) -> None:
        super().__init__(content)
        self._usage = usage

    def __call__(self, **kwargs):
        super().__call__(**kwargs)
        return {
            "choices": [{"message": {"content": self._content}}],
            "usage": self._usage,
        }


class CapturingUsageRecorder:
    def __init__(self) -> None:
        self.records = []

    def record(self, record) -> None:
        self.records.append(record)


class RejectingFirstResponseFormatCompletion(CapturingCompletion):
    def __init__(self, rejected_format: object, content: str) -> None:
        super().__init__(content)
        self._rejected_format = rejected_format

    def __call__(self, **kwargs):
        self.messages.append(list(kwargs["messages"]))
        response_format = kwargs.get("response_format")
        self.response_formats.append(response_format)
        if response_format is self._rejected_format:
            raise RuntimeError("response_format json_schema is not supported")
        return {"choices": [{"message": {"content": self._content}}]}


class LmStudioCircularSchemaRejectionCompletion(CapturingCompletion):
    def __call__(self, **kwargs):
        self.messages.append(list(kwargs["messages"]))
        response_format = kwargs.get("response_format")
        self.response_formats.append(response_format)
        if isinstance(response_format, type) and issubclass(response_format, BaseModel):
            raise RuntimeError(
                "Invalid JSON Schema: Converting circular structure to JSON"
            )
        return {"choices": [{"message": {"content": self._content}}]}


class RejectingResponseFormatsCompletion(CapturingCompletion):
    def __call__(self, **kwargs):
        self.messages.append(list(kwargs["messages"]))
        response_format = kwargs.get("response_format")
        self.response_formats.append(response_format)
        if response_format is not None:
            raise RuntimeError("response_format is not supported")
        return {"choices": [{"message": {"content": self._content}}]}


class RejectingBaseModelResponseFormatsCompletion(CapturingCompletion):
    def __init__(self, content: str) -> None:
        super().__init__(content)
        self._has_seen_schema_success = False

    def __call__(self, **kwargs):
        self.messages.append(list(kwargs["messages"]))
        response_format = kwargs.get("response_format")
        self.response_formats.append(response_format)
        if isinstance(response_format, type) and issubclass(response_format, BaseModel):
            if self._has_seen_schema_success:
                raise RuntimeError("response_format json_schema is not supported")
            self._has_seen_schema_success = True
        return {"choices": [{"message": {"content": self._content}}]}


class RejectingReasoningEffortCompletion:
    def __call__(self, **kwargs):
        del kwargs
        raise RuntimeError("openai does not support parameters: ['reasoning_effort']")


class ReasoningStreamCompletion:
    def __call__(self, **kwargs):
        self.kwargs = kwargs
        return iter(
            [
                {"choices": [{"delta": {"reasoning_content": "先分析。"}}]},
                {"choices": [{"delta": {"content": "最终答案。"}}]},
            ]
        )


class UsageStreamCompletion:
    def __call__(self, **kwargs):
        self.kwargs = kwargs
        return iter(
            [
                {"choices": [{"delta": {"content": "hello"}}]},
                {
                    "choices": [{"delta": {}}],
                    "usage": {"prompt_tokens": 8, "completion_tokens": 3, "total_tokens": 11},
                },
            ]
        )


async def unused_async_completion(**kwargs):
    del kwargs
    raise AssertionError("async completion should not be called")


if __name__ == "__main__":
    unittest.main()
