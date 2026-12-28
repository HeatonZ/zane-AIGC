"""Settings-layer tests: direct-llm provider baseUrl loopback opt-in validation."""
from __future__ import annotations

import asyncio
import unittest

from backend.core.errors import ApiError
from backend.domains.settings.repo import MemorySettingsRepo
from backend.domains.settings.system_service import (
    DirectLlmCreateRequest,
    DirectLlmUpdateRequest,
    SystemSettingsService,
)


class DirectLlmSettingsLoopbackTests(unittest.IsolatedAsyncioTestCase):
    async def test_create_loopback_requires_opt_in(self):
        svc = SystemSettingsService(MemorySettingsRepo())
        base = dict(providerId="local", name="Local", protocol="openai-chat",
                    baseUrl="http://127.0.0.1:1234/v1", apiKey="k", models=["m"])

        # Without opt-in -> rejected by SSRF guard.
        with self.assertRaises(ApiError) as denied:
            await svc.create_direct_llm(DirectLlmCreateRequest(**base, allowLoopback=False))
        self.assertIn("SSRF", str(denied.exception.code))

        # With opt-in -> stored, and projection reports the flag.
        created = await svc.create_direct_llm(DirectLlmCreateRequest(**base, allowLoopback=True))
        self.assertEqual(created["baseUrl"], "http://127.0.0.1:1234/v1")
        self.assertTrue(created["allowLoopback"])

    async def test_update_loopback_opt_in(self):
        svc = SystemSettingsService(MemorySettingsRepo())
        created = await svc.create_direct_llm(DirectLlmCreateRequest(
            providerId="local", name="Local", protocol="openai-chat",
            baseUrl="https://llm.example/v1", apiKey="k", models=["m"], allowLoopback=False,
        ))
        rev = created["revision"]
        updated = await svc.update_direct_llm("local", DirectLlmUpdateRequest(
            revision=rev, name="Local", protocol="openai-chat",
            baseUrl="http://localhost:1234/v1", apiKey="k", models=["m"], allowLoopback=True,
        ))
        self.assertEqual(updated["baseUrl"], "http://localhost:1234/v1")
        self.assertTrue(updated["allowLoopback"])


if __name__ == "__main__":
    unittest.main()
