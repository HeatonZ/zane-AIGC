"""Memory-store and mock HTTP regressions; no external generation or production writes."""
from __future__ import annotations

import base64
from copy import deepcopy
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import UUID, uuid4

import httpx

from backend.contracts.registry import OperationRegistry
from backend.domains.compat.models import SubmitOwnSceneCompatRequest, SubmitSceneCompatRequest
from backend.domains.compat.routes import register_compat_routes
from backend.domains.runs.models import SubmitRunRequest
from backend.domains.runs.routes import register_run_routes
from backend.domains.runs.service import RunService, _apply_input_defaults
from backend.engine.contracts import ProviderRegistry
from backend.engine.executor import WorkflowExecutor
from backend.engine.http_client import SafeHttpClient
from backend.engine.providers.core import HttpRequestProvider
from backend.engine.queue import MemoryRunStore
from backend.engine.scheduler import ResourceScheduler

PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4//8/AAX+Av4N70a4AAAAAElFTkSuQmCC')
MODEL = 'gpt-image-2.6-sunburst'


class SubmissionDefaultsTests(unittest.IsolatedAsyncioTestCase):
    async def test_missing_hidden_model_is_persisted_from_fixed_workflow(self):
        service = RunService(MemoryRunStore())
        request = SubmitRunRequest(workflow={'inputs': [
            {'key': 'model', 'type': 'select', 'hidden': True, 'required': True, 'defaultValue': MODEL},
            {'key': 'provider', 'defaultValue': 'auto'},
        ]}, inputValues={'prompt': 'a cat'})
        original = request.model_dump()
        result = await service.submit_run(request, owner_user_id=None, enforce_user_cap=False)
        self.assertEqual(result.inputValues, {'prompt': 'a cat', 'model': MODEL, 'provider': 'auto'})
        self.assertEqual(result.submission['inputValues'], result.inputValues)
        self.assertEqual((await service.get_run(result.runId)).inputValues, result.inputValues)
        self.assertEqual(request.model_dump(), original)

    async def test_explicit_values_including_empty_values_are_not_replaced(self):
        values = {'model': 'chosen-model', 'zero': 0, 'false': False, 'empty': '', 'null': None, 'list': []}
        fields = [{'key': key, 'defaultValue': 'default'} for key in values]
        result = await RunService(MemoryRunStore()).submit_run(
            SubmitRunRequest(workflow={'inputs': fields}, inputValues=values),
            owner_user_id=None, enforce_user_cap=False,
        )
        self.assertEqual(result.inputValues, values)

    async def test_mutable_and_falsy_defaults_are_copied_without_guessing_inputs(self):
        workflow = {'inputs': [
            {'key': 'settings', 'defaultValue': {'nested': ['one']}},
            {'key': 'seed', 'defaultValue': 0}, {'key': 'enabled', 'defaultValue': False},
            {'key': 'text', 'defaultValue': ''}, {'key': 'nullable', 'defaultValue': None},
            {'key': 'required', 'required': True}, {'key': '', 'defaultValue': 'invalid'}, None,
        ]}
        service = RunService(MemoryRunStore())
        request = SubmitRunRequest(workflow=workflow, inputValues={'extra': 'kept'})
        result = await service.submit_run(request, owner_user_id=None, enforce_user_cap=False)
        self.assertEqual(result.inputValues, {
            'extra': 'kept', 'settings': {'nested': ['one']}, 'seed': 0,
            'enabled': False, 'text': '', 'nullable': None,
        })
        result.inputValues['settings']['nested'].append('changed')
        self.assertEqual(request.workflow['inputs'][0]['defaultValue'], {'nested': ['one']})
        self.assertEqual((await service.get_run(result.runId)).inputValues['settings'], {'nested': ['one']})

    async def test_default_asset_reference_is_materialized_before_storage(self):
        workflow = {'inputs': [{'key': 'images', 'type': 'image_list', 'defaultValue': [
            {'assetId': 'asset-one', 'assetVersion': 1},
        ]}]}
        materialized = SimpleNamespace(input_values={'images': 'archived'}, created_paths=(), created_dirs=())
        with tempfile.TemporaryDirectory() as directory, patch(
            'backend.domains.runs.service.materialize_asset_references', return_value=materialized
        ) as resolve:
            result = await RunService(MemoryRunStore(), data_dir=Path(directory), asset_service=object()).submit_run(
                SubmitRunRequest(workflow=workflow), owner_user_id=None, enforce_user_cap=False,
                principal=SimpleNamespace(user_id='tester'),
            )
        resolve.assert_awaited_once()
        self.assertEqual(resolve.call_args.args[0]['images'], workflow['inputs'][0]['defaultValue'])
        self.assertEqual(result.inputValues, {'images': 'archived'})

    def test_helper_defaults_do_not_alias_workflow_or_caller_values(self):
        workflow = {'inputs': [
            {'key': 'settings', 'defaultValue': {'nested': ['one']}},
            {'key': 'explicit', 'defaultValue': {'nested': ['default']}},
        ]}
        values = {'explicit': {'nested': ['caller']}}
        result = _apply_input_defaults(workflow, values)
        result['settings']['nested'].append('changed')
        result['explicit']['nested'].append('changed')
        self.assertEqual(workflow['inputs'][0]['defaultValue'], {'nested': ['one']})
        self.assertEqual(values, {'explicit': {'nested': ['caller']}})

    async def test_http_and_mcp_submit_paths_send_default_model_to_image_provider(self):
        for tool in ('submit_run', 'submit_own_run', 'submit_scene', 'submit_own_scene'):
            for body_format in ('json', 'multipart'):
                with self.subTest(tool=tool, body_format=body_format), tempfile.TemporaryDirectory() as directory:
                    run_id, root = str(uuid4()), Path(directory)
                    image = root / run_id / 'inputs' / 'files' / 'reference.png'
                    image.parent.mkdir(parents=True)
                    image.write_bytes(PNG)
                    values = {'prompt': 'a cat', 'images': {
                        '__zaneRuntime': 'media', 'mediaKind': 'image', 'items': [{
                            'kind': 'image', 'filename': image.name, 'locator': {'type': 'path', 'value': str(image)},
                        }],
                    }}
                    requests = []

                    def handle(request):
                        requests.append(request)
                        if body_format == 'json' and not isinstance(json.loads(request.content)['model'], str):
                            return httpx.Response(422, json={'error': {'message': 'model: Input should be a valid string'}})
                        return httpx.Response(200, json={'data': [{'b64_json': base64.b64encode(PNG).decode()}]})

                    client = SafeHttpClient(transport=httpx.MockTransport(handle), resolver=lambda *_: ['8.8.8.8'])
                    try:
                        providers = ProviderRegistry()
                        providers.register(HttpRequestProvider(client, artifacts_root=root))
                        store = MemoryRunStore()
                        executor = WorkflowExecutor(store, providers, ResourceScheduler())
                        service = RunService(store, executor=executor)
                        workflow = {'sceneId': 'image_generation', 'inputs': [
                            {'key': 'model', 'type': 'select', 'hidden': True, 'required': True, 'defaultValue': MODEL},
                        ], 'steps': [{
                            'id': 'gpt', 'kind': 'capability', 'capabilityId': 'core.http_request',
                            'inputs': [{'key': key, 'sourceRef': 'input.' + key} for key in ('model', 'prompt', 'images')],
                            'outputs': [{'key': 'images', 'type': 'image_list'}],
                            'capabilityConfig': {
                                'url': 'https://images.example/generate', 'bodyFormat': body_format,
                                'bodyTemplate': {'model': '{{model}}', 'prompt': '{{prompt}}'},
                                'multipartImages': [{'inputKey': 'images', 'fieldName': 'image[]'}],
                                'responseImages': {'path': 'data', 'base64Field': 'b64_json', 'expectedCount': 1},
                            },
                        }]}
                        registry = OperationRegistry()
                        register_run_routes(registry, service)

                        async def versions(*args, **kwargs):
                            return SimpleNamespace(items=[SimpleNamespace(version=3, publicationId='fixed-publication')])

                        async def version(*args, **kwargs):
                            return SimpleNamespace(snapshot={'workflow': deepcopy(workflow)})

                        scenes = SimpleNamespace(authorize_scene=lambda *_: None, list_versions=versions, get_version=version)
                        register_compat_routes(registry, scenes, service, release_id='test')
                        context = SimpleNamespace(principal=SimpleNamespace(user_id='tester', role='admin'))
                        if tool in ('submit_scene', 'submit_own_scene'):
                            model = SubmitSceneCompatRequest if tool == 'submit_scene' else SubmitOwnSceneCompatRequest
                            request = model(runId=run_id, sceneId='image_generation', versionId='fixed-publication', inputValues=values)
                        else:
                            request = SubmitRunRequest(runId=run_id, workflow=workflow, inputValues=values)
                        await registry.get_by_mcp(tool).handler(context, request)
                        claimed = await store.claim_next('default', uuid4(), 30)
                        self.assertIsNotNone(claimed)
                        finished = await executor.execute_claimed(claimed)
                        self.assertEqual(finished.status, 'completed', finished.snapshot.get('error'))
                        self.assertEqual(len(requests), 1)
                        if body_format == 'json':
                            self.assertEqual(json.loads(requests[0].content)['model'], MODEL)
                        else:
                            self.assertIn(b'name="model"\r\n\r\n' + MODEL.encode(), requests[0].content)
                            self.assertIn(PNG, requests[0].content)
                        self.assertEqual(len(list((root / run_id / 'outputs' / 'media').glob('*.png'))), 1)
                    finally:
                        await client.aclose()


class RunErrorSummaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_structured_failure_message_is_visible_in_detail_and_list(self):
        store = MemoryRunStore()
        row = await store.submit_run(
            run_id=uuid4(), project_key='default', scene_id='image_generation', scene_version=3,
            owner_user_id=None, package_run_id=None, resumed_from_run_id=None, rerun_from_run_id=None,
            step_count=1, max_reserved_credits=0, submission={}, snapshot={'error': {
                'code': 'THIRD_PARTY_HTTP_ERROR', 'stepId': 'gpt_edit',
                'message': '第三方服务返回 HTTP 502', 'outcomeUnknown': False,
            }},
        )
        service = RunService(store)
        detail = await service.get_run(str(row.run_id))
        listing = await service.list_runs()
        self.assertEqual(detail.error, '第三方服务返回 HTTP 502')
        self.assertEqual(listing.runs[0].error, detail.error)
        self.assertEqual(detail.snapshot['error']['code'], 'THIRD_PARTY_HTTP_ERROR')

    async def test_legacy_unknown_missing_and_sensitive_error_messages(self):
        from backend.domains.runs.service import _to_run_response

        store = MemoryRunStore()
        service = RunService(store)
        result = await service.submit_run(SubmitRunRequest(), owner_user_id=None, enforce_user_cap=False)
        row = await store.get_run(UUID(result.runId))
        for error in ('legacy failure', {'message': '外部请求结果未知，严禁自动重提', 'outcomeUnknown': True}):
            row.snapshot['error'] = error
            self.assertEqual(_to_run_response(row).error, error if isinstance(error, str) else error['message'])
        for error in ('Authorization: Bearer test-secret-value', {'message': 'Authorization: Bearer test-secret-value'}):
            row.snapshot['error'] = error
            self.assertNotIn('test-secret-value', _to_run_response(row).error)
        for error in (None, {}, {'message': None}, {'message': {'nested': 'invalid'}}):
            row.snapshot['error'] = error
            self.assertIsNone(_to_run_response(row).error)


    def test_select_prefix_shorthand_is_canonicalized(self):
        workflow = {'inputs': [
            {
                'key': 'ratio',
                'type': 'select',
                'options': ['1:1 (Square)', '9:16 (Portrait Widescreen)', '16:9 (Widescreen)'],
                'defaultValue': '9:16 (Portrait Widescreen)',
            },
        ]}
        self.assertEqual(_apply_input_defaults(workflow, {'ratio': '9:16'})['ratio'], '9:16 (Portrait Widescreen)')
        self.assertEqual(_apply_input_defaults(workflow, {'ratio': '16:9'})['ratio'], '16:9 (Widescreen)')
        self.assertEqual(_apply_input_defaults(workflow, {'ratio': '16:9 (Widescreen)'})['ratio'], '16:9 (Widescreen)')
        self.assertEqual(_apply_input_defaults(workflow, {'ratio': 'unknown'})['ratio'], 'unknown')


if __name__ == '__main__':
    unittest.main()
