from __future__ import annotations

import asyncio
import unittest

from pydantic import ValidationError

from backend.shared.llm.litellm_gateway import LiteLLMCompletionGateway, clear_structured_mode_cache
from backend.video_summary.generation import FlatMindmapPayload
from backend.video_summary.infrastructure.llm.litellm_mindmap_generator import (
    LiteLLMMindmapGenerator,
    build_mindmap_prompt,
)


class FlatMindmapPayloadTests(unittest.TestCase):
    def test_converts_flat_nodes_to_the_existing_tree_shape(self) -> None:
        payload = FlatMindmapPayload.model_validate(
            {
                "root_id": "root",
                "nodes": [
                    {"id": "root", "parent_id": None, "title": "课程"},
                    {"id": "topic", "parent_id": "root", "title": "主题"},
                    {"id": "detail", "parent_id": "topic", "title": "细节"},
                ],
            }
        )

        tree = payload.to_tree()

        self.assertEqual(tree.id, "root")
        self.assertEqual(tree.children[0].id, "topic")
        self.assertEqual(tree.children[0].children[0].id, "detail")

    def test_rejects_orphan_nodes(self) -> None:
        with self.assertRaisesRegex(ValidationError, "parent_id 不存在"):
            FlatMindmapPayload.model_validate(
                {
                    "root_id": "root",
                    "nodes": [
                        {"id": "root", "parent_id": None, "title": "课程"},
                        {"id": "topic", "parent_id": "missing", "title": "主题"},
                    ],
                }
            )

    def test_rejects_parent_cycles(self) -> None:
        with self.assertRaisesRegex(ValidationError, "不能形成父子环"):
            FlatMindmapPayload.model_validate(
                {
                    "root_id": "root",
                    "nodes": [
                        {"id": "root", "parent_id": None, "title": "课程"},
                        {"id": "first", "parent_id": "second", "title": "一"},
                        {"id": "second", "parent_id": "first", "title": "二"},
                    ],
                }
            )

    def test_build_mindmap_prompt_strips_screenshot_fields_losslessly(self) -> None:
        summary_data = {
            "title": "一小时速通生理学",
            "one_sentence_summary": "完整总结",
            "chapters": [
                {
                    "id": "ch-1",
                    "title": "细胞膜转运",
                    "start_seconds": 0.0,
                    "end_seconds": 300.0,
                    "summary": "详细解释钠钾泵与主动转运机制，保留全部细节。",
                    "key_points": ["钠钾泵消耗 ATP", "3 Na+ 出 2 K+ 进"],
                    "image_filename": "chapter-01.jpg",
                    "image_timestamp_seconds": 42.5,
                }
            ],
        }
        prompt = build_mindmap_prompt(
            title="一小时速通生理学",
            duration_seconds=3600,
            summary_data=summary_data,
        )
        self.assertIn("详细解释钠钾泵与主动转运机制，保留全部细节。", prompt)
        self.assertIn("钠钾泵消耗 ATP", prompt)
        self.assertNotIn("image_filename", prompt)
        self.assertNotIn("image_timestamp_seconds", prompt)
        self.assertNotIn("chapter-01.jpg", prompt)
        # Ensure original summary_data dict was not mutated
        self.assertEqual(summary_data["chapters"][0]["image_filename"], "chapter-01.jpg")

    def test_mindmap_generator_uses_300s_timeout_and_zero_sdk_retries(self) -> None:
        clear_structured_mode_cache()
        captured_kwargs: list[dict[str, object]] = []

        async def fake_acompletion(**kwargs):
            captured_kwargs.append(kwargs)
            return {
                "choices": [
                    {
                        "message": {
                            "content": '{"root_id":"root","nodes":[{"id":"root","parent_id":null,"title":"课程","summary":"总览","start_seconds":0,"end_seconds":60}]}'
                        }
                    }
                ]
            }

        gateway = LiteLLMCompletionGateway(
            provider="openai",
            model="gpt-6-luna",
            base_url="https://example.invalid/v1",
            api_key="test-key",
            acompletion_fn=fake_acompletion,
        )
        generator = LiteLLMMindmapGenerator(gateway)
        tree = asyncio.run(
            generator.generate(
                title="一小时速通生理学",
                duration_seconds=3600,
                summary_data={"title": "一小时速通生理学", "chapters": []},
            )
        )
        self.assertEqual(tree["id"], "root")
        self.assertEqual(len(captured_kwargs), 1)
        self.assertEqual(captured_kwargs[0]["timeout"], 300)
        self.assertEqual(captured_kwargs[0]["num_retries"], 0)


if __name__ == "__main__":
    unittest.main()
