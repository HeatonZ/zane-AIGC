"""Regression: providers without configuration/worker must fail explicitly, never fake success."""
from __future__ import annotations

import asyncio
import unittest
from uuid import uuid4

from backend.engine.contracts import ProviderContext
from backend.engine.providers.core import ComfyUiProvider, CodeWorkerProvider, QwenTtsProvider


def context(config=None, inputs=None):
    return ProviderContext(uuid4(), "step", "single", inputs or {}, config or {}, asyncio.Event())


class NoFakeSuccessTests(unittest.IsolatedAsyncioTestCase):
    async def test_comfyui_without_config_fails(self):
        result = await ComfyUiProvider().execute(context({}, {"prompt": "x"}))
        self.assertEqual(result.status, "failed")
        self.assertNotIn("comfy:", str(result.outputs))
        self.assertTrue(result.error_code)

    async def test_codeworker_without_worker_fails(self):
        result = await CodeWorkerProvider().execute(context({}, {"x": 1}))
        self.assertEqual(result.status, "failed")
        self.assertNotIn("result", result.outputs)
        self.assertTrue(result.error_code)

    async def test_qwentes_never_fakes_audio(self):
        result = await QwenTtsProvider().execute(context({}, {"text": "hello"}))
        self.assertEqual(result.status, "failed")
        self.assertNotIn("qwen_tts:", str(result.outputs))
        self.assertTrue(result.error_code)


if __name__ == "__main__":
    unittest.main()
