"""Real HTTP image scene regression tests; no external service or production data."""
from __future__ import annotations

import asyncio
import base64
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

import httpx

from backend.engine.contracts import ProviderContext
from backend.engine.http_client import SafeHttpClient
from backend.engine.providers.core import HttpRequestProvider, CodeWorkerProvider, build_default_provider_registry
from backend.js_worker.client import BunJsWorkerClient

PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4//8/AAX+Av4N70a4AAAAAElFTkSuQmCC')


def context(config=None, inputs=None):
    return ProviderContext(uuid4(), 'gpt_generate', 'single', inputs or {}, config or {}, asyncio.Event())


class TestHttpImageProvider(unittest.IsolatedAsyncioTestCase):
    async def test_no_client_must_not_fake_success(self):
        result = await HttpRequestProvider().execute(context({'url': 'https://images.example/v1/images/generations'}))
        self.assertEqual(result.status, 'failed')
        self.assertEqual(result.error_code, 'HTTP_CLIENT_UNAVAILABLE')
        self.assertNotIn('body', result.outputs)

    async def test_real_json_body_auth_and_archived_images(self):
        requests = []
        def handle(request):
            requests.append(request)
            return httpx.Response(200, json={'data': [{'b64_json': base64.b64encode(PNG).decode()}]})
        client = SafeHttpClient(transport=httpx.MockTransport(handle), resolver=lambda *_: ['8.8.8.8'])
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'TEST_IMAGE_KEY': 'test-secret-value'}):
            provider = build_default_provider_registry(client, artifacts_root=Path(tmp)).get('core.http_request')
            ctx = context({'url': 'https://images.example/v1/images/generations', 'method': 'POST',
                           'apiKeyEnv': 'TEST_IMAGE_KEY', 'apiKeyHeader': 'Authorization', 'apiKeyPrefix': 'Bearer ',
                           'bodyFormat': 'json', 'bodyTemplate': {'n': 1, 'model': '{{model}}', 'prompt': '{{prompt}}',
                           'quality': 'auto', 'response_format': 'b64_json'},
                           'responseImages': {'path': 'data', 'base64Field': 'b64_json', 'expectedCount': 1},
                           'timeoutSeconds': 360}, {'model': 'gpt-image-2.6-sunburst', 'prompt': 'test'})
            result = await provider.execute(ctx)
            self.assertEqual(result.status, 'completed', result.error_message)
            self.assertEqual(json.loads(requests[0].content), {'n': 1, 'model': 'gpt-image-2.6-sunburst',
                             'prompt': 'test', 'quality': 'auto', 'response_format': 'b64_json'})
            self.assertEqual(requests[0].headers['Authorization'], 'Bearer test-secret-value')
            media = result.outputs['images']
            self.assertEqual(media['__zaneRuntime'], 'media')
            self.assertEqual(len(media['items']), 1)
            item = media['items'][0]
            self.assertEqual((Path(tmp) / str(ctx.run_id) / 'outputs/media' / item['filename']).read_bytes(), PNG)
            self.assertIn(str(ctx.run_id), item['locator']['value'])
            self.assertNotIn(base64.b64encode(PNG).decode(), json.dumps(result.outputs))
            self.assertNotIn('test-secret-value', json.dumps(result.outputs))
        await client.aclose()

    async def test_invalid_image_results_fail_instead_of_completed(self):
        cases = ['ok', {'data': []}, {'data': [{'b64_json': 'not-base64'}]},
                 {'data': [{'b64_json': base64.b64encode(b'not an image').decode()}]},
                 {'data': [{'b64_json': base64.b64encode(PNG[:16]).decode()}]},
                 {'data': [{'url': 'https://images.example/image.png'}]}]
        for payload in cases:
            with self.subTest(payload=payload), tempfile.TemporaryDirectory() as tmp:
                def handle(request):
                    return httpx.Response(200, text=payload) if isinstance(payload, str) else httpx.Response(200, json=payload)
                client = SafeHttpClient(transport=httpx.MockTransport(handle), resolver=lambda *_: ['8.8.8.8'])
                provider = build_default_provider_registry(client, artifacts_root=Path(tmp)).get('core.http_request')
                result = await provider.execute(context({'url': 'https://images.example/generate',
                    'responseImages': {'path': 'data', 'base64Field': 'b64_json', 'expectedCount': 1}}))
                self.assertEqual(result.status, 'failed')
                self.assertEqual(result.error_code, 'INVALID_THIRD_PARTY_IMAGE')
                self.assertEqual(list(Path(tmp).rglob('*.png')), [])
                await client.aclose()

    async def test_non_success_and_missing_credentials_fail(self):
        requests = []
        def handle(request):
            requests.append(request)
            return httpx.Response(401, text='Unauthorized secret echo')
        client = SafeHttpClient(transport=httpx.MockTransport(handle), resolver=lambda *_: ['8.8.8.8'])
        try:
            provider = HttpRequestProvider(client)
            result = await provider.execute(context({'url': 'https://images.example/generate'}))
            self.assertEqual(result.status, 'failed')
            with patch.dict(os.environ, {}, clear=True):
                result = await provider.execute(context({'url': 'https://images.example/generate', 'apiKeyEnv': 'MISSING_KEY'}))
            self.assertEqual(result.status, 'failed')
            self.assertEqual(len(requests), 1)
        finally:
            await client.aclose()

    async def test_multipart_uploads_only_current_run_images(self):
        requests = []
        def handle(request):
            requests.append(request)
            return httpx.Response(200, json={'ok': True})
        client = SafeHttpClient(transport=httpx.MockTransport(handle), resolver=lambda *_: ['8.8.8.8'])
        with tempfile.TemporaryDirectory() as tmp:
            ctx = context({'url': 'https://images.example/v1/images/edits', 'bodyFormat': 'multipart',
                'bodyTemplate': {'model': '{{model}}', 'prompt': '{{prompt}}', 'n': 1},
                'multipartImages': [{'inputKey': 'input_images', 'fieldName': 'image[]'}]},
                {'model': 'gpt-image-2.6-sunburst', 'prompt': 'edit'})
            directory = Path(tmp) / str(ctx.run_id) / 'inputs/files'
            directory.mkdir(parents=True)
            image = directory / 'input.png'
            image.write_bytes(PNG)
            ctx.inputs['input_images'] = {'__zaneRuntime': 'media', 'mediaKind': 'image',
                'items': [{'kind': 'image', 'filename': image.name, 'locator': {'type': 'path', 'value': str(image)}}]}
            provider = build_default_provider_registry(client, artifacts_root=Path(tmp)).get('core.http_request')
            result = await provider.execute(ctx)
            self.assertEqual(result.status, 'completed', result.error_message)
            self.assertIn('multipart/form-data', requests[0].headers['content-type'])
            self.assertIn(b'name="image[]"', requests[0].content)
            self.assertIn(PNG, requests[0].content)
            self.assertIn(b'gpt-image-2.6-sunburst', requests[0].content)
            ctx.inputs['input_images']['items'][0]['locator']['value'] = str(Path(tmp) / 'outside.png')
            result = await provider.execute(ctx)
            self.assertEqual(result.status, 'failed')
            self.assertEqual(len(requests), 1)
        await client.aclose()

    async def test_old_code_selection_accepts_media_and_preserves_runtime_value(self):
        media = {'kind': 'media', '__zaneRuntime': 'media', 'mediaKind': 'image', 'items': [
            {'kind': 'image', 'filename': 'one.png', 'locator': {'type': 'url', 'value': '/api/v1/runs/test/media/one.png'}}]}
        provider = CodeWorkerProvider(js_worker=BunJsWorkerClient())
        result = await provider.execute(context({'code':
            'const items = Object.values(inputs).find(items => items?.length); if (!items) throw new Error("没有生成图片"); return {result: items};'},
            {'empty': [], 'generated': media}))
        self.assertEqual(result.status, 'completed', result.error_message)
        self.assertEqual(result.outputs['result'], media)


if __name__ == '__main__':
    unittest.main()
