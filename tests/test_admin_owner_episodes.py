"""End-to-end operator boundaries with a temporary store, synthetic owners, no live provider."""
from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path
import json
import os
import tempfile
import unittest
from unittest.mock import patch
import secrets
from uuid import uuid4

import httpx

from backend.app import create_app
from backend.core.config import BackendSettings
from backend.core.errors import ApiError
from backend.core.security import Principal
from backend.domains.assets.repo import MemoryAssetRepo
from backend.domains.assets.service import AssetService
from backend.domains.auth.repo import MemoryAuthRepo
from backend.domains.auth.service import AuthService
from backend.domains.credits.repo import MemoryCreditRepo, StoredBatch
from backend.domains.credits.service import CreditService
from backend.domains.packages.operator_episode import BASE, PACKAGE, _digest, _store_hash
from backend.domains.packages.repo import MemoryPackageRepo
from backend.domains.packages.service import CodePackageService
from backend.domains.runs.asset_media import materialize_asset_references

ROOT = Path(__file__).resolve().parents[1]
MCP = "/mcp/admin/drama-episodes"


class SyntheticIdentity(AuthService):
    async def resolve_operator_subject(self, owner_id):
        if owner_id == "named-owner":
            return Principal(owner_id, "synthetic", "user", True, package_ids=(PACKAGE,))
        return await super().resolve_operator_subject(owner_id)


class OperatorEpisodeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.read_key, self.write_key = secrets.token_hex(32), secrets.token_hex(32)
        # Legacy fixture cannot discover or read an operator's actual private directory.
        # The native private test overrides the mode and uses its own temporary secured folder.
        self.enterContext(patch("backend.domains.packages.episode_credentials._private_claimed", return_value=False))
        self.enterContext(patch.dict("os.environ", {"ZANE_DRAMA_ADMIN_KEY_SOURCE": "env",
                                                    "ZANE_DRAMA_ADMIN_READ_KEY": self.read_key,
                                                    "ZANE_DRAMA_ADMIN_OPS_KEY": self.write_key}))
        self.admin = Principal("demo-operator", "operator", "admin", True)
        self.actor = self.admin
        self.credit = MemoryCreditRepo()
        credit_svc = CreditService(self.credit)
        self.auth = SyntheticIdentity(MemoryAuthRepo(), credit_port=credit_svc)
        self.repo = MemoryPackageRepo(credit_repo=self.credit)
        self.svc = CodePackageService(self.repo, packages_root=ROOT / "scene-packages")
        # This is the actual Bun package. No network/media service is bound; the native select action is local only.
        for id_, pkg in (("sample-a", PACKAGE), ("sample-b", PACKAGE), ("sample-wrong", "other")):
            batch = StoredBatch(id_, "synthetic", 4000, 1, pkg, None, None, "2000-01-01T00:00:00Z")
            await self.credit.create_batch(batch, [(id_, "fixture-" + id_, "TEST-ONLY")])
        self.fixture = {"key": "导演样本 #1", "series": "导演样本", "episode_no": "1"}
        self.shard = "ep_" + _store_hash("导演样本\0" + "1")
        for uid in ("card:sample-a", "card:sample-b", "named-owner"):
            await self.credit.apply_delta(user_id=uid, delta_units=4000, kind="adjustment", ref_type="fixture",
                                          ref_id=uid, idempotency_key="seed-" + uid, actor_user_id=None, note="test")
            await self.repo.kv_set(PACKAGE, uid + "/episode-state", expected_revision=0,
                value={"episodes": {self.fixture["key"]: self.fixture}, "activeEpisode": "different"})
            await self.repo.kv_set(PACKAGE, uid + "/" + self.shard, expected_revision=0,
                value={**self.fixture, "segments":{"S1":{"segment":"S1","status":"completed","activeTakeId":"first",
                       "takes":[{"takeId":"first","status":"completed"},{"takeId":"second","status":"completed"}]}}})
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        settings = BackendSettings(source_root=ROOT, data_dir=self.tmp, release_id="fixture")
        async def principal(_):
            return self.actor
        args = dict(auth_service=self.auth, auth_resolver=principal, package_service=self.svc,
                    credit_service=credit_svc, local_only=False)
        self.app = create_app(settings, **args)
        public = create_app(settings, public_user_only=True, is_public_entry=True, **args)
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://localhost"))
        self.public = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=public), base_url="http://localhost"))
        self.a = {"ownerType": "card", "ownerId": "sample-a"}

    async def post(self, route, data, *, key=None):
        return await self.client.post(BASE + route, headers={"X-Zane-Episode-Key": self.write_key if key is None else key}, json=data)

    async def rpc(self, method, params=None, *, key=None, client=None, path=MCP):
        return await (client or self.client).post(path, headers={"X-Zane-Episode-Key": self.write_key if key is None else key},
            json={"jsonrpc":"2.0","id":1,"method":method,"params":params or {}})

    async def selected(self, owner=None):
        owner = owner or self.a
        cat = await self.post("/list",owner)
        self.assertEqual(cat.status_code, 200, cat.text)
        entry, = cat.json()["items"]
        return {**owner,"episodeKey":entry["episodeKey"],"episodeRef":entry["episodeRef"]}

    async def action(self):
        body = await self.selected()
        detail = await self.post("/inspect",body)
        self.assertEqual(detail.status_code,200,detail.text)
        return {**body, "expectedRevision":detail.json()["revision"], "action":"select_take","segment":"S1",
                "takeId":"second","requestId":"example-idempotency-1"}

    async def test_native_take_mcp_owner_wallet_actor_and_replay(self):
        owner = "card:sample-a"
        owner_balance_before = (await self.credit.get_balance_summary(owner))[0]
        operator_wallet_before = await self.credit.get_balance_summary(self.admin.user_id)
        body = await self.action()
        result = (await self.rpc("tools/call", {"name":"admin_act_on_owner_episode","arguments":body})).json()["result"]
        self.assertFalse(result["isError"], result)
        receipt = result["structuredContent"]["data"]
        rid = receipt["packageRunId"]
        task = self.svc._active_tasks.get(rid)
        if task is not None:
            await asyncio.wait_for(asyncio.shield(task), 30)
        row = await self.repo.get_package_run(rid)
        self.assertEqual(row.status,"completed",row.snapshot.get("error"))
        self.assertEqual(row.owner_user_id,"card:sample-a")
        self.assertEqual(row.snapshot["operatorAction"]["actorUserId"],self.admin.user_id)
        a = await self.repo.kv_get(PACKAGE,"card:sample-a/"+self.shard)
        b = await self.repo.kv_get(PACKAGE,"card:sample-b/"+self.shard)
        self.assertEqual(a.value["segments"]["S1"]["activeTakeId"],"second")
        self.assertEqual(b.value["segments"]["S1"]["activeTakeId"],"first")
        index = await self.repo.kv_get(PACKAGE,"card:sample-a/episode-state")
        self.assertEqual(index.value["activeEpisode"],"different")
        # Selecting a finished take consumes no provider work; the package first reserves R,
        # settles actual C=0, then credits exactly R-C to the same owner. Child ledger is separate.
        reserved, charged = row.max_reserved_credits, row.settled_credits
        self.assertGreater(reserved,0)
        self.assertEqual(charged,0)
        self.assertEqual(row.snapshot["operatorAction"]["targetOwnerId"],owner)
        parent_entries = lambda: [e for e in self.credit._entries if (e.ref_type,e.ref_id)==("package_run",rid)]
        entries = parent_entries()
        self.assertEqual([(e.kind,e.delta_units,e.user_id,e.actor_user_id,e.idempotency_key) for e in entries],[
            ("reserve",-reserved,owner,self.admin.user_id,f"pkg_reserve:{rid}"),
            ("settle",reserved-charged,owner,self.admin.user_id,f"pkg_settle:{rid}")])
        self.assertEqual((await self.credit.get_balance_summary(owner))[0],owner_balance_before-charged)
        self.assertEqual(await self.credit.get_balance_summary(self.admin.user_id),operator_wallet_before)
        all_rows_before_replay = tuple(self.credit._entries)
        replay = await self.post("/actions",body)
        self.assertEqual(replay.status_code,200,replay.text)
        self.assertEqual(replay.json(),{**receipt,"status":"completed","replayed":True})
        clash = await self.post("/actions",{**body,"takeId":"first"})
        self.assertEqual(clash.status_code,409)
        self.assertEqual(parent_entries(),entries)
        self.assertEqual(tuple(self.credit._entries),all_rows_before_replay)
        final = await self.repo.get_package_run(rid)
        self.assertEqual((final.status,final.settled_credits,final.snapshot["operatorAction"]),
                         ("completed",charged,row.snapshot["operatorAction"]))
        self.assertEqual(await self.credit.get_balance_summary(self.admin.user_id),operator_wallet_before)

    @unittest.skipUnless(os.name == "nt", "native Windows credential file")
    async def test_private_file_authenticates_only_its_own_scope_at_real_mcp(self):
        import json
        from backend.domains.packages import episode_credentials as ec
        from tests.test_episode_private_keys import R, W, private_fixture
        with private_fixture() as path, patch.dict("os.environ", {ec.MODE:"windows-private"}):
            self.assertEqual((await self.rpc("tools/list")).status_code, 403)
            path.write_text(json.dumps({"ops":W, "read":R}), encoding="ascii")
            for key, size in ((W,5), (R,3)):
                result = await self.rpc("tools/list", key=key)
                self.assertEqual(result.status_code, 200)
                self.assertEqual(len(result.json()["result"]["tools"]), size)
                self.assertNotIn(key, result.text)
            selected = await self.rpc("tools/call", {"name":"admin_list_owner_episodes","arguments":self.a}, key=R)
            self.assertEqual(selected.json()["result"]["structuredContent"]["data"]["items"][0]["episodeKey"],
                             self.fixture["key"])
            self.assertEqual((await self.rpc("tools/list", key=W, client=self.public)).status_code, 404)
            path.write_text("{}", encoding="ascii")
            self.assertEqual((await self.rpc("tools/list", key=W)).status_code, 403)

    async def test_producer_owner_isolation(self):
        a = await self.selected()
        b = await self.selected({"ownerType":"card","ownerId":"sample-b"})
        self.assertNotEqual(a["episodeRef"],b["episodeRef"])
        self.assertEqual((await self.post("/inspect",{**a,"ownerId":"sample-b"})).status_code,404)
        named = await self.selected({"ownerType":"user","ownerId":"named-owner"})
        self.assertNotEqual(a["episodeRef"],named["episodeRef"])
        self.assertEqual((await self.post("/list",{"ownerType":"user","ownerId":"no-such-user"})).status_code,404)
        self.assertEqual((await self.post("/list",{**self.a,"ownerId":"sample-wrong"})).status_code,404)
        self.assertEqual((await self.post("/list",{**self.a,"ownerId":"no-such-card"})).status_code,404)
        self.credit._codes_by_id["sample-a"] = replace(self.credit._codes_by_id["sample-a"],status="voided")
        self.assertEqual((await self.post("/inspect",a)).status_code,404)


    async def wait_outcome(self, receipt):
        task = self.svc._active_tasks.get(receipt["packageRunId"])
        if task is not None:
            await asyncio.wait_for(asyncio.shield(task), 30)
        return await self.repo.get_package_run(receipt["packageRunId"])


    async def _audio_export(self, plan, execution):
        """Boundary double only: operator tests keep real Bun/store/asset ACLs.

        Real provenance, ffprobe and PCM are exercised by ExternalMixTests and
        HostTicketTests, not inferred from this synthetic response.
        """
        self.assertEqual(execution.package_id, PACKAGE)
        tickets = self.__dict__.setdefault("_fixture_audio_tickets", {})
        phase = plan.get("phase")
        if phase == "prepare":
            ticket = uuid4().hex
            tracks = plan["tracks"]
            fingerprint = _digest(tracks) if tracks else None
            receipt = {"ticket": ticket, "packageRunId": execution.package_run_id,
                       "ownerUserId": execution.owner_user_id, "sources": tracks,
                       "dialogueFingerprint": fingerprint, "afterDurationSec": .5 * len(tracks)}
            tickets[ticket] = receipt
            return {"ticket": ticket, "audioReceipt": receipt}
        receipt = tickets[plan["ticket"]]
        self.assertEqual((receipt["packageRunId"],receipt["ownerUserId"]),
                         (execution.package_run_id,execution.owner_user_id))
        if phase == "cleanup":
            tickets.pop(plan["ticket"])
            return {"cleaned": True, "ticket": plan["ticket"]}
        self.assertEqual(phase,"mix")
        run_id = plan["clips"][0]["runId"]
        file = "/fixture/mixed-" + run_id + ".mp4"
        receipt = {**receipt, "rawAudioStreamCount": 0, "mixedAudioStreamCount": int(bool(receipt["sources"])),
                   "h3Children": plan["clips"], "durationSec": 3}
        return {"file": file, "ref": {"assetId": "fixture-mixed-"+run_id, "assetVersion": 1},
                "ticket": receipt["ticket"], "audioReceipt": receipt,
                "qc": {"probe": {"durationSec": 3, "hasAudio": bool(receipt["sources"])}}}

    async def _seed_retake(self, *, add_foreign_ref_to_old_ledger=False):
        owner_a, owner_b = "card:sample-a", "card:sample-b"
        assets = AssetService(MemoryAssetRepo(), blob_root=self.tmp / "fixture-assets")
        for owner, asset_id in ((owner_a, "frame-a"), (owner_b, "frame-b")):
            await assets.upload_asset(
                raw_bytes=b"\x89PNG\r\n\x1a\n" + asset_id.encode(), raw_filename_header="fixture.png",
                asset_id=asset_id, name=asset_id, kind="image", project="default",
                owner_user_id=owner, expected_revision=None, enforce_quota=False,
            )
        a = {"assetId":"frame-a","assetVersion":1}
        b = {"assetId":"frame-b","assetVersion":1}
        before = await self.repo.kv_get(PACKAGE,owner_a+"/"+self.shard)
        # The two completed neighbours contain old outputs the native compactor
        # would remove if the retake were allowed to replace the full episode.
        segments = {}
        for shot in ("s01","s02","s03","s04"):
            active = {"takeId":"old-"+shot,"status":"completed","packageRunId":"past-"+shot,
                      "sceneRunId":"original-video-"+shot,
                      "files":[{"url":"/fixture/original-"+shot+".mp4","kind":"video"}]}
            segments[shot] = {"segment":shot,"status":"completed","activeTakeId":active["takeId"],
                              "sceneRunId":active["sceneRunId"],"brief":"Original shot "+shot,
                              "files":active["files"],"takes":[active],
                              "outputs":[{"key":"meta","type":"text","value":"old original projection"}]}
        # Eleven real takes: the currently selected A was already dropped
        # by native ten-entry summary compaction before the new retake.
        segments["s03"]["takes"].extend(
            {"takeId":f"older-{n}","status":"completed"} for n in range(1,11)
        )
        refs = [{**a,"assetName":"approved fixture role","url":"https://invalid.example.test/old-location.png"}]
        if add_foreign_ref_to_old_ledger:
            refs.append({**b,"url":"https://invalid.example.test/foreign-location.png"})
        ep = {**before.value,"series_bible":"A quiet studio with two wooden blocks.",
              "character_assets":refs,"segments":segments,
              "mergedFile":{"url":"/fixture/original-published.mp4","kind":"video"}}
        await self.repo.kv_set(PACKAGE,owner_a+"/"+self.shard,expected_revision=before.revision,value=ep)
        summary = await self.repo.kv_get(PACKAGE,owner_a+"/episode-state")
        index_segments = {**segments, "s03":{**segments["s03"],"takes":segments["s03"]["takes"][-10:]}}
        self.assertNotIn("old-s03", [t["takeId"] for t in index_segments["s03"]["takes"]])
        self.assertEqual(index_segments["s03"]["activeTakeId"],"old-s03")
        index = {"episodes":{self.fixture["key"]:{**self.fixture,"segments":index_segments}},"activeEpisode":"different"}
        await self.repo.kv_set(PACKAGE,owner_a+"/episode-state",expected_revision=summary.revision,value=index)
        original = await self.repo.kv_get(PACKAGE,owner_a+"/"+self.shard)
        other = await self.repo.kv_get(PACKAGE,owner_b+"/"+self.shard)
        return assets, a, b, original, other

    async def test_retake_real_bun_and_asset_resolver_keep_original_segment_and_owner(self):
        assets, owned_ref, foreign_ref, before, other = await self._seed_retake()
        owner = "card:sample-a"
        actual, outbound, assemblies = [], [], []
        started, release = asyncio.Event(), asyncio.Event()

        async def scene(entry, payload, execution):
            self.assertEqual((entry["key"],execution.owner_user_id,execution.principal.user_id),("video",owner,owner))
            actual.append(payload["inputValues"])
            media = await materialize_asset_references(
                payload["inputValues"], workflow={}, reader=assets, principal=execution.principal,
                run_id=uuid4(), data_dir=self.tmp,
            )
            self.assertEqual([(a,b) for a,b,_ in media.materialized],[("frame-a",1)])
            self.assertIn(b"frame-a",media.created_paths[0].read_bytes())
            outbound.append(media.input_values)
            started.set()
            await release.wait()  # model the lost HTTP response while the original job keeps running
            return {"status":"completed","runId":"fixture-retake-video","outputs":[
                {"type":"video_list","key":"video","value":[{"url":"/fixture/new-s03.mp4","kind":"video"}]}]}

        async def export(plan, execution):
            self.assertEqual(execution.owner_user_id, owner)
            if plan["kind"] == "segment-audio":
                return await self._audio_export(plan,execution)
            if plan["kind"] == "video-keyframes":
                return {}  # optional frame QA is not an episode export
            self.assertEqual(plan["kind"], "episode-video")
            assemblies.append(plan)
            return {"url":"/fixture/assembled-"+str(len(assemblies))+".mp4"}
        self.svc._scene_runner, self.svc._export_writer = scene, export

        identity = await self.selected()
        inspected = await self.post("/inspect",identity,key=self.read_key)
        self.assertEqual(inspected.status_code,200,inspected.text)
        view = inspected.json()
        self.assertEqual(view["retakeReferences"],{"cast":[owned_ref],"location":[],"props":[]})
        self.assertNotIn("invalid.example",inspected.text)
        body = {**identity,"expectedRevision":view["revision"],"action":"produce_segment","segment":"s03",
                "requestId":"scoped-directional-retake","retake":{
                    "brief":"RetakeCueAlpha: a pale wooden block turns left once.",
                    "director_notes":"RetakeCueBeta: hold the final pose.","cast":[owned_ref],
                }}
        # The name, kind and version are untrusted until checked against this owner and episode.
        denials = [
            ({**body, "ownerId":"sample-b"}, 404),
            ({**body, "expectedRevision":view["revision"] + 1}, 409),
            ({**body, "segment":"no-such-segment"}, 404),
            ({**body, "retake":{"cast":[foreign_ref]}}, 404),
            ({**body, "retake":{"props":[owned_ref]}}, 404),
            ({**body, "retake":{"cast":[{**owned_ref,"assetVersion":2}]}}, 404),
        ]
        for invalid, status in denials:
            self.assertEqual((await self.post("/actions",invalid)).status_code,status)
        for unsafe in ({"cast":[{**owned_ref,"url":"https://invalid.example.test/smuggled"}]},
                       {"references":["https://invalid.example.test/"]},{"scene":"different"},{}):
            self.assertIn((await self.post("/actions",{**body,"retake":unsafe})).status_code,(400,422))
        self.assertEqual((await self.post("/actions",body,key=self.read_key)).status_code,403)
        self.assertFalse(self.repo._runs)

        payload = (await self.rpc("tools/call",{"name":"admin_act_on_owner_episode","arguments":body})).json()["result"]
        self.assertFalse(payload["isError"],payload)
        receipt = payload["structuredContent"]["data"]
        rid = receipt["packageRunId"]
        try:
            await asyncio.wait_for(started.wait(),8)
            self.assertEqual(len(actual),1)
            self.assertEqual(actual[0]["references"],[owned_ref])  # no legacy raw URL passed through
            self.assertIn("RetakeCueAlpha",str(actual[0]))
            self.assertIn("RetakeCueBeta",str(actual[0]))
            self.assertEqual(len(outbound),1)
            pending = await self.repo.kv_get(PACKAGE,owner+"/"+self.shard)
            self.assertEqual(pending.value["segments"]["s03"]["activeTakeId"],"old-s03")
            pending_replay = await self.post("/actions",body)
            self.assertEqual((pending_replay.status_code,pending_replay.json()["packageRunId"],
                              pending_replay.json()["replayed"]),(200,rid,True))
            clash = {**body,"retake":{**body["retake"],"brief":"A different shot and same request ID."}}
            self.assertEqual((await self.post("/actions",clash)).status_code,409)
        finally:
            release.set()
        row = await self.wait_outcome(receipt)
        self.assertEqual((row.status,row.owner_user_id),("completed",owner),row.snapshot.get("error"))
        self.assertEqual(row.snapshot["operatorAction"]["actorUserId"],self.admin.user_id)
        self.assertEqual(row.snapshot["operatorAction"]["targetOwnerId"],owner)
        self.assertGreater(row.settled_credits,0)
        self.assertEqual(len(outbound),1)
        original = await self.repo.kv_get(PACKAGE,owner+"/"+self.shard)
        self.assertEqual(await self.repo.kv_get(PACKAGE,"card:sample-b/"+self.shard),other)
        self.assertEqual(original.value["mergedFile"],before.value["mergedFile"])
        self.assertEqual(assemblies, [], "retake must not automatically export an episode")
        for shot in ("s01","s02","s04"):
            self.assertEqual(original.value["segments"][shot],before.value["segments"][shot])
        new03 = original.value["segments"]["s03"]
        self.assertEqual(new03["activeTakeId"],"old-s03")
        self.assertEqual(new03["brief"],before.value["segments"]["s03"]["brief"])
        self.assertEqual(new03["files"],before.value["segments"]["s03"]["files"])
        candidate, = [take for take in new03["takes"] if take.get("packageRunId") == rid]
        self.assertEqual(candidate["status"],"completed")
        self.assertNotEqual(candidate["takeId"],"old-s03")
        self.assertIn("RetakeCueAlpha",candidate["brief"])
        self.assertEqual([take["takeId"] for take in new03["takes"]],
                         ["old-s03",*(f"older-{n}" for n in range(1,11)),candidate["takeId"]])
        index = await self.repo.kv_get(PACKAGE,owner+"/episode-state")
        self.assertEqual(index.value["activeEpisode"],"different")
        projected = index.value["episodes"][identity["episodeKey"]]["segments"]["s03"]
        self.assertEqual(projected["activeTakeId"],"old-s03")
        self.assertEqual([take["takeId"] for take in projected["takes"]],
                         ["old-s03",*(f"older-{n}" for n in range(3,11)),candidate["takeId"]])
        for shot in ("s01","s02","s04"):
            self.assertEqual(index.value["episodes"][identity["episodeKey"]]["segments"][shot],before.value["segments"][shot])
        ledger = lambda: [e for e in self.credit._entries if e.ref_type == "package_run" and e.ref_id == rid]
        self.assertEqual([e.kind for e in ledger()],["reserve","settle"])
        self.assertEqual({e.user_id for e in ledger()},{owner})
        settled_replay = (await self.post("/actions",body)).json()
        self.assertEqual((settled_replay["packageRunId"],settled_replay["status"],settled_replay["replayed"]),(rid,"completed",True))
        self.assertEqual([e.kind for e in ledger()],["reserve","settle"])
        async def assemble(request_id):
            live = await self.repo.kv_get(PACKAGE,owner+"/"+self.shard)
            result = await self.post("/actions",{**identity,"expectedRevision":live.revision,
                                                 "action":"assemble_episode","requestId":request_id})
            self.assertEqual(result.status_code,200,result.text)
            completed = await self.wait_outcome(result.json())
            self.assertEqual(completed.status,"completed",completed.snapshot.get("error"))
            return [(clip["runId"],clip["files"][0] if isinstance(clip["files"][0],str) else clip["files"][0]["url"])
                    for clip in assemblies[-1]["segments"]]

        # The real assembly action reads the old video until the explicit selection below.
        prior_clips = await assemble("explicit-assemble-before-selection")
        self.assertEqual(prior_clips,[(f"original-video-{shot}",f"/fixture/original-{shot}.mp4")
                                      for shot in ("s01","s02","s03","s04")])
        live = await self.repo.kv_get(PACKAGE,owner+"/"+self.shard)
        selected = await self.post("/actions",{**identity,"expectedRevision":live.revision,
                                               "action":"select_take","segment":"s03","takeId":candidate["takeId"],
                                               "requestId":"explicit-retake-selection"})
        self.assertEqual(selected.status_code,200,selected.text)
        self.assertEqual((await self.wait_outcome(selected.json())).status,"completed")
        after_selection = await self.repo.kv_get(PACKAGE,owner+"/"+self.shard)
        self.assertEqual(after_selection.value["segments"]["s03"]["activeTakeId"],candidate["takeId"])
        selected_clips = await assemble("explicit-assemble-after-selection")
        expected_clips = [*prior_clips]
        expected_clips[2] = ("fixture-retake-video","/fixture/mixed-fixture-retake-video.mp4")
        self.assertEqual(candidate["audioReceipt"]["rawAudioStreamCount"],0)
        self.assertRegex(candidate["audioReceipt"]["ticket"],r"^[0-9a-f]{32}$")
        self.assertEqual(selected_clips,expected_clips)
        self.assertEqual(len(assemblies),2)

    async def test_retake_stored_foreign_pointer_cannot_bypass_real_asset_owner(self):
        assets, _, foreign_ref, before, other = await self._seed_retake(add_foreign_ref_to_old_ledger=True)
        owner = "card:sample-a"
        sent = []

        async def scene(_entry, payload, execution):
            self.assertEqual(payload["inputValues"]["references"],[foreign_ref])
            await materialize_asset_references(payload["inputValues"], workflow={}, reader=assets,
                                               principal=execution.principal, run_id=uuid4(), data_dir=self.tmp)
            sent.append(payload)
            self.fail("foreign image must never reach the provider")
        self.svc._scene_runner = scene
        self.svc._export_writer = self._audio_export
        req = {**(await self.selected()),"expectedRevision":before.revision,"action":"produce_segment",
               "segment":"s03","requestId":"retake-forged-old-pointer","retake":{"cast":[foreign_ref]}}
        credit_before = (await self.credit.get_balance_summary(owner))[0]
        result = await self.post("/actions",req)
        self.assertEqual(result.status_code,200,result.text)
        row = await self.wait_outcome(result.json())
        self.assertEqual((row.status,row.settled_credits),("failed",0))
        self.assertEqual(row.snapshot["error"]["code"],"OBJECT_NOT_FOUND")
        self.assertEqual(sent,[])
        self.assertEqual((await self.credit.get_balance_summary(owner))[0],credit_before)
        still = await self.repo.kv_get(PACKAGE,owner+"/"+self.shard)
        self.assertEqual(still.value["segments"]["s03"]["activeTakeId"],"old-s03")
        self.assertEqual(await self.repo.kv_get(PACKAGE,"card:sample-b/"+self.shard),other)

    async def test_native_generation_and_assembly_bind_only_target(self):
        other = await self.repo.kv_get(PACKAGE,"card:sample-b/"+self.shard)
        old = await self.repo.kv_get(PACKAGE,"card:sample-a/"+self.shard)
        fixture = {**old.value, "series_bible": "Synthetic set, two plain wooden blocks on a desk."}
        fixture["segments"] = {"S1": {**fixture["segments"]["S1"], "brief":"A wooden block tilts, then settles.",
            "dialogue_entries": [{"speaker": "A", "line": "The block is steady."}]}}
        await self.repo.kv_set(PACKAGE,"card:sample-a/"+self.shard,expected_revision=old.revision,value=fixture)
        scenes, exports = [], []
        async def scene(entry, payload, execution):
            scenes.append((entry["key"],execution.owner_user_id,execution.principal.user_id))
            if entry["key"] == "voice":
                self.assertEqual(payload["inputValues"]["text"],"The block is steady.")
                return {"status":"completed","runId":"synthetic-voice-run","outputs":[
                    {"type":"audio_list","key":"audio","value":["/fixture/voice.wav"]}]}
            if entry["key"] == "audio_review":
                self.assertEqual(payload["inputValues"]["video"],["/fixture/mixed-synthetic-video-run.mp4"])
                return {"status":"completed","runId":"synthetic-review-run","outputs":[
                    {"type":"json","key":"review","value":{"passed": True, "score": 90,
                        "transcript": [{"text": "The block is steady."}], "defects": []}}]}
            self.assertEqual(payload["inputValues"]["audio"],"none")
            return {"status":"completed","runId":"synthetic-video-run","outputs":[
                {"type":"video_list","key":"video","value":[{"url":"/test/clip.mp4","kind":"video"}]}]}
        async def export(plan, execution):
            exports.append((plan,execution.owner_user_id))
            if plan["kind"] == "segment-audio":
                return await self._audio_export(plan,execution)
            return {"url":"/test/assembled.mp4","mode":"simulated_export"}
        self.svc._scene_runner, self.svc._export_writer = scene, export
        base = await self.action()
        gen = {k:v for k,v in base.items() if k != "takeId"} | {"action":"produce_segment","requestId":"native-generate-once"}
        got = await self.post("/actions",gen)
        self.assertEqual(got.status_code,200,got.text)
        made = await self.wait_outcome(got.json())
        self.assertEqual(made.status,"completed",made.snapshot.get("error"))
        self.assertGreater(made.settled_credits,0)
        self.assertEqual(scenes,[("voice","card:sample-a","card:sample-a"),("video","card:sample-a","card:sample-a"),
                                 ("audio_review","card:sample-a","card:sample-a")])
        self.assertTrue((await self.post("/actions",gen)).json()["replayed"])
        self.assertEqual(len(scenes),3)
        exports_before_assembly = len(exports)  # native generation may also create a synthetic QC preview
        detail = (await self.post("/inspect",await self.selected())).json()
        asm = {k:v for k,v in gen.items() if k != "segment"} | {
            "action":"assemble_episode","expectedRevision":detail["revision"],"requestId":"native-assemble-once"}
        got = await self.post("/actions",asm)
        self.assertEqual(got.status_code,200,got.text)
        assembled = await self.wait_outcome(got.json())
        self.assertEqual(assembled.status,"completed",assembled.snapshot.get("error"))
        self.assertEqual(len(exports),exports_before_assembly + 1)
        self.assertEqual({owner for _plan,owner in exports},{"card:sample-a"})
        saved = await self.repo.kv_get(PACKAGE,"card:sample-a/"+self.shard)
        self.assertEqual(saved.value["mergedFile"],"/test/assembled.mp4")
        self.assertEqual(other,await self.repo.kv_get(PACKAGE,"card:sample-b/"+self.shard))

    async def test_native_assemble_subtitles_are_explicit_strict_and_replay_safe(self):
        owner = "card:sample-a"
        key = owner + "/" + self.shard
        other = await self.repo.kv_get(PACKAGE, "card:sample-b/" + self.shard)
        initial = await self.repo.kv_get(PACKAGE, key)
        dialogue = "这个决定由我来做"
        files = [{"url": "/fixture/original.mp4", "kind": "video"}]
        seg = {**initial.value["segments"]["S1"], "sceneRunId": "original-take",
               "dialogue_lines": [dialogue], "target_seconds": 6, "files": files}
        await self.repo.kv_set(PACKAGE, key, expected_revision=initial.revision,
                               value={**initial.value, "segments": {"S1": seg}})
        exports = []

        async def export(plan, execution):
            self.assertEqual(plan["kind"], "episode-video")
            self.assertEqual(execution.owner_user_id, owner)
            exports.append(plan)
            return {"url": f"/fixture/export-{len(exports)}.mp4"}

        self.svc._export_writer = export
        identity = await self.selected()

        async def body(request_id):
            live = await self.repo.kv_get(PACKAGE, key)
            return {**identity, "action": "assemble_episode", "expectedRevision": live.revision,
                    "requestId": request_id}

        default = await body("legacy-assemble-default")
        old_schema = {"ownerType": default["ownerType"], "ownerId": default["ownerId"],
                      "episodeKey": default["episodeKey"], "episodeRef": default["episodeRef"],
                      "action": "assemble_episode", "segment": None, "takeId": None,
                      "expectedRevision": default["expectedRevision"], "requestId": default["requestId"]}
        legacy_fingerprint = _digest(json.dumps(old_schema, ensure_ascii=False, separators=(",", ":")))
        options = await self.rpc("tools/list")
        tool = next(t for t in options.json()["result"]["tools"] if t["name"] == "admin_act_on_owner_episode")
        schema = tool["inputSchema"]
        self.assertEqual(schema["properties"]["auto_subtitles"]["type"], "boolean")
        self.assertNotIn("auto_subtitles", schema.get("required", []))
        for invalid in (None, "false", 0, 1):
            with self.subTest(invalid=invalid):
                no = await self.post("/actions", {**default, "auto_subtitles": invalid})
                self.assertIn(no.status_code, (400, 422), no.text)
        for action, extra in (("produce_segment", {}), ("select_take", {"takeId": "first"})):
            misused = {**default, "action": action, "segment": "S1", "auto_subtitles": False, **extra}
            self.assertIn((await self.post("/actions", misused)).status_code, (400, 422))
        self.assertIn((await self.post("/actions", {**default, "keep_original_audio": False})).status_code, (400, 422))
        off = {**default, "auto_subtitles": False}
        self.assertEqual((await self.post("/actions", off, key=self.read_key)).status_code, 403)
        self.assertEqual((await self.post("/actions", {**off, "ownerId": "sample-b"})).status_code, 404)
        self.assertEqual((await self.post("/actions", {**off, "expectedRevision": default["expectedRevision"] + 1})).status_code, 409)
        self.assertEqual(exports, [])
        self.assertFalse(self.repo._runs)

        first = await self.post("/actions", default)
        self.assertEqual(first.status_code, 200, first.text)
        first_row = await self.wait_outcome(first.json())
        self.assertEqual(first_row.status, "completed", first_row.snapshot.get("error"))
        self.assertEqual(first_row.snapshot["operatorAction"]["fingerprint"], legacy_fingerprint)
        self.assertTrue(any(dialogue in overlay["text"] for overlay in exports[0]["overlays"]))
        self.assertTrue((await self.post("/actions", default)).json()["replayed"])
        self.assertEqual((await self.post("/actions", off)).status_code, 409)
        self.assertEqual(len(exports), 1)

        off = {**(await body("explicit-no-subtitles")), "auto_subtitles": False}
        mcp = (await self.rpc("tools/call", {"name": "admin_act_on_owner_episode", "arguments": off})).json()["result"]
        self.assertFalse(mcp["isError"], mcp)
        off_receipt = mcp["structuredContent"]["data"]
        off_row = await self.wait_outcome(off_receipt)
        self.assertEqual(off_row.status, "completed", off_row.snapshot.get("error"))
        self.assertNotIn("overlays", exports[1])
        replay = await self.post("/actions", off)
        self.assertEqual(replay.json(), {**off_receipt, "status": "completed", "replayed": True})
        self.assertEqual((await self.post("/actions", {**off, "auto_subtitles": True})).status_code, 409)
        self.assertEqual(len(exports), 2)

        on = await self.post("/actions", {**(await body("explicit-with-subtitles")), "auto_subtitles": True})
        self.assertEqual(on.status_code, 200, on.text)
        self.assertEqual((await self.wait_outcome(on.json())).status, "completed")
        self.assertEqual(exports[2]["overlays"], exports[0]["overlays"])
        for plan in exports:
            self.assertNotIn("keepOriginalAudio", plan)
            # audioLimiter is optional in the JS export plan; default J-cut=0 must
            # not make an otherwise plain plan invent a limiter.
            self.assertEqual(plan.get("audioLimiter"), True if plan.get("overlays") else None)
            self.assertEqual(plan["segments"], exports[0]["segments"])
        self.assertEqual((await self.repo.kv_get(PACKAGE, key)).value["segments"]["S1"]["activeTakeId"], "first")
        self.assertEqual(await self.repo.kv_get(PACKAGE, "card:sample-b/" + self.shard), other)

    async def test_operator_creation_uses_native_owner_and_creates_only_new_ledgers(self):
        owner, foreign = "card:sample-a", "card:sample-b"
        index_key = owner + "/episode-state"
        before = await self.repo.kv_get(PACKAGE, index_key)
        other_before = await self.repo.kv_get(PACKAGE, foreign + "/episode-state")
        original_ep = await self.repo.kv_get(PACKAGE, owner + "/" + self.shard)
        # The native creation actions do not generate media. The usual package
        # has positive pricing; ensure even an empty wallet sees NO reserve/settle.
        await self.credit.apply_delta(user_id=owner, delta_units=-(await self.credit.get_balance_summary(owner))[0], kind="adjust",
                                      ref_type="fixture", ref_id="empty", idempotency_key="empty-owner",
                                      actor_user_id=None, note="test empty balance")
        wallet_before = await self.credit.get_balance_summary(owner)
        self.assertEqual(wallet_before[0], 0)
        entries_before = tuple(self.credit._entries)
        name = "创建专用合成剧"
        req = {**self.a, "requestId": "create-fixture-series",
               "creation": {"action": "create_series", "series": name, "series_bible": "Two wooden blocks."}}
        self.assertEqual((await self.post("/create", req, key=self.read_key)).status_code, 403)
        for unsupported in ("generate_assets", "delete_episode", "assemble_episode"):
            bad = {**req, "creation": {**req["creation"], "action": unsupported}}
            self.assertIn((await self.post("/create", bad)).status_code, (400, 422))
        bad = {**req, "creation": {**req["creation"], "character_assets": [{"url": "https://invalid.example"}]}}
        self.assertIn((await self.post("/create", bad)).status_code, (400, 422))
        self.assertFalse(self.repo._runs)
        result = (await self.rpc("tools/call", {"name": "admin_create_owner_drama", "arguments": req})).json()["result"]
        self.assertFalse(result["isError"], result)
        first = result["structuredContent"]["data"]
        done = await self.wait_outcome(first)
        self.assertEqual((done.status, done.owner_user_id, done.max_reserved_credits, done.settled_credits),
                         ("completed", owner, 0, 0), done.snapshot.get("error"))
        self.assertEqual(done.snapshot["operatorAction"]["actorUserId"], self.admin.user_id)
        self.assertEqual(await self.credit.get_balance_summary(owner), wallet_before)
        self.assertEqual(tuple(self.credit._entries), entries_before)
        key = owner + "/series_" + _store_hash(name)
        saved_series = await self.repo.kv_get(PACKAGE, key)
        self.assertEqual(saved_series.value["createdByOperatorRun"], first["packageRunId"])
        self.assertEqual(saved_series.value["series_bible"], "Two wooden blocks.")
        self.assertEqual((await self.repo.kv_get(PACKAGE, index_key)).value["activeEpisode"],
                         before.value["activeEpisode"])
        read = await self.post("/series", {**self.a, "series": name}, key=self.read_key)
        self.assertEqual(read.status_code, 200, read.text)
        series = read.json()
        self.assertEqual(series["seriesRef"], first["seriesRef"])
        self.assertEqual((await self.post("/series", {"ownerType": "card", "ownerId": "sample-b", "series": name})).status_code, 404)
        repeated = await self.post("/create", req)
        self.assertTrue(repeated.json()["replayed"])
        self.assertEqual(repeated.json()["packageRunId"], first["packageRunId"])
        self.assertEqual((await self.post("/create", {**req, "requestId": "separate-id-same-series"})).status_code, 409)
        self.assertEqual((await self.post("/create", {**req, "creation": {**req["creation"], "series_bible": "changed"}})).status_code, 409)

        # A legacy location must not be copied by this create-only entry.
        saved_series = await self.repo.kv_set(PACKAGE, key, expected_revision=saved_series.revision,
            value={**saved_series.value, "character_assets": [{"url": "https://invalid.example/old-locator"}]})
        series = (await self.post("/series", {**self.a, "series": name}, key=self.read_key)).json()

        episode = {**self.a, "requestId": "create-fixture-episode",
                   "creation": {"action": "create_episode", "series": name, "seriesRef": series["seriesRef"],
                                "expectedSeriesRevision": series["revision"], "episodeNo": "1",
                                "script": "A short synthetic scene.", "idea": "Test."}}
        stale = {**episode, "creation": {**episode["creation"], "expectedSeriesRevision": series["revision"] + 1}}
        self.assertEqual((await self.post("/create", stale)).status_code, 409)
        got = await self.post("/create", episode)
        self.assertEqual(got.status_code, 200, got.text)
        row = await self.wait_outcome(got.json())
        self.assertEqual((row.status, row.owner_user_id, row.max_reserved_credits, row.settled_credits),
                         ("completed", owner, 0, 0), row.snapshot.get("error"))
        self.assertEqual(await self.credit.get_balance_summary(owner), wallet_before)
        self.assertEqual(tuple(self.credit._entries), entries_before)
        shard = owner + "/ep_" + _store_hash(name + chr(0) + "1")
        target = await self.repo.kv_get(PACKAGE, shard)
        self.assertEqual(target.value["script"], episode["creation"]["script"])
        self.assertEqual(target.value["createdByOperatorRun"], got.json()["packageRunId"])
        self.assertEqual(target.value["segments"], {})
        self.assertFalse(target.value.get("character_assets"))
        self.assertNotIn("old-locator", str(target.value))
        self.assertEqual(await self.repo.kv_get(PACKAGE, key), saved_series)
        self.assertEqual(await self.repo.kv_get(PACKAGE, owner + "/" + self.shard), original_ep)
        self.assertEqual(await self.repo.kv_get(PACKAGE, foreign + "/episode-state"), other_before)
        index = await self.repo.kv_get(PACKAGE, index_key)
        self.assertEqual(index.value["activeEpisode"], before.value["activeEpisode"])
        self.assertEqual(index.value["episodes"][self.fixture["key"]], before.value["episodes"][self.fixture["key"]])
        self.assertIn(name + " #1", index.value["episodes"])
        detail = await self.post("/inspect", {**self.a, "episodeKey": name + " #1", "episodeRef": got.json()["targetRef"]})
        self.assertEqual(detail.status_code, 200, detail.text)
        self.assertEqual(detail.json()["segments"], [])

    async def test_operator_creation_atomic_catalog_conflict_and_replay(self):
        owner = "card:sample-a"
        name = "目录并发新剧"
        target_key = owner + "/series_" + _store_hash(name)
        index_key = owner + "/episode-state"
        initial = await self.repo.kv_get(PACKAGE, index_key)
        original = self.repo.create_private_ledger

        async def user_edit_before_commit(*args, **kwargs):
            await self.repo.kv_set(PACKAGE, index_key, expected_revision=initial.revision,
                                   value={**initial.value, "activeEpisode": "concurrent-owner-choice"})
            return await original(*args, **kwargs)

        req = {**self.a, "requestId": "create-with-catalog-race",
               "creation": {"action": "create_series", "series": name, "series_bible": "Fixture."}}
        with patch.object(self.repo, "create_private_ledger", side_effect=user_edit_before_commit) as operation:
            got = await self.post("/create", req)
            self.assertEqual(got.status_code, 200, got.text)
            row = await self.wait_outcome(got.json())
            self.assertEqual(row.status, "failed")
            self.assertEqual(row.snapshot["error"]["code"], "PACKAGE_KV_CONFLICT")
            repeated = await self.post("/create", req)
            self.assertEqual((repeated.json()["status"], repeated.json()["replayed"]), ("failed", True))
            self.assertEqual(repeated.json()["errorCode"], "PACKAGE_KV_CONFLICT")
            self.assertEqual(operation.await_count, 1)
        self.assertIsNone(await self.repo.kv_get(PACKAGE, target_key))
        current = await self.repo.kv_get(PACKAGE, index_key)
        self.assertEqual(current.value["activeEpisode"], "concurrent-owner-choice")
        self.assertEqual(current.value["episodes"], initial.value["episodes"])
        await self.repo.kv_set(PACKAGE, target_key, expected_revision=0, value={"series": name, "deleted": True})
        tombstone = await self.post("/create", {**req, "requestId": "new-id-for-tombstone"})
        self.assertEqual(tombstone.status_code, 409, tombstone.text)


    async def test_operator_creation_lost_commit_receipt_stays_single_request(self):
        owner, name = "card:sample-a", "失回执合成剧"
        key = owner + "/series_" + _store_hash(name)
        original = self.repo.create_private_ledger

        async def committed_then_lost(*args, **kwargs):
            await original(*args, **kwargs)
            raise OSError("synthetic commit acknowledgement loss")

        req = {**self.a, "requestId": "create-lost-durable-receipt",
               "creation": {"action": "create_series", "series": name, "series_bible": "Fixture."}}
        with patch.object(self.repo, "create_private_ledger", side_effect=committed_then_lost) as operation:
            got = await self.post("/create", req)
            self.assertEqual(got.status_code, 200, got.text)
            done = await self.wait_outcome(got.json())
            self.assertEqual(done.status, "completed")
            ledger = await self.repo.kv_get(PACKAGE, key)
            self.assertEqual(ledger.value["createdByOperatorRun"], got.json()["packageRunId"])
            self.assertEqual(done.snapshot["creationCommitted"], {"targetKey": key, "runId": got.json()["packageRunId"]})
            same = await self.post("/create", req)
            self.assertEqual((same.json()["status"], same.json()["replayed"]), ("completed", True))
            self.assertIsNone(same.json()["errorCode"])
            self.assertEqual(operation.await_count, 1)
        self.assertEqual((await self.post("/create", {**req, "requestId": "do-not-create-again"})).status_code, 409)
        self.assertEqual(await self.repo.kv_get(PACKAGE, key), ledger)


    async def test_create_cancelled_after_commit_and_finalize_transport_failure(self):
        owner, name = "card:sample-a", "已建档后取消"
        key = owner + "/series_" + _store_hash(name)
        req = {**self.a, "requestId": "cancel-after-create-commit",
               "creation": {"action": "create_series", "series": name, "series_bible": "Fixture."}}
        committed = self.repo.create_private_ledger

        async def commit_then_cancel(*args, **kwargs):
            await committed(*args, **kwargs)
            raise asyncio.CancelledError()

        with patch.object(self.repo, "create_private_ledger", side_effect=commit_then_cancel) as write, \
                patch.object(self.repo, "finalize_package_run", side_effect=OSError("must not finalize")) as finalize:
            got = await self.post("/create", req)
            self.assertEqual(got.status_code, 200, got.text)
            done = await self.wait_outcome(got.json())
            self.assertEqual(done.status, "completed")
            replay = await self.post("/create", req)
            self.assertEqual((replay.json()["status"], replay.json()["replayed"]), ("completed", True))
            ledger = await self.repo.kv_get(PACKAGE, key)
            self.assertEqual(ledger.value["createdByOperatorRun"], got.json()["packageRunId"])
            self.assertEqual(done.snapshot["creationCommitted"], {"targetKey": key, "runId": got.json()["packageRunId"]})
            self.assertEqual(write.await_count, 1)
            self.assertEqual(finalize.await_count, 0)

    async def test_create_ack_unknown_without_confirmed_commit_is_not_replayed(self):
        owner, name = "card:sample-a", "提交未知合成"
        key = owner + "/series_" + _store_hash(name)
        req = {**self.a, "requestId": "unknown-create-commit-fixture",
               "creation": {"action": "create_series", "series": name, "series_bible": "Fixture."}}
        with patch.object(self.repo, "create_private_ledger", side_effect=OSError("unknown commit")) as write:
            got = await self.post("/create", req)
            done = await self.wait_outcome(got.json())
            self.assertEqual((done.status, done.snapshot["error"]["code"]), ("failed", "EPISODE_OUTCOME_UNCONFIRMED"))
            replay = await self.post("/create", req)
            self.assertTrue(replay.json()["replayed"])
            self.assertEqual(replay.json()["errorCode"], "EPISODE_OUTCOME_UNCONFIRMED")
            self.assertEqual(write.await_count, 1)
        self.assertIsNone(await self.repo.kv_get(PACKAGE, key))

    async def test_create_owner_revoked_between_reauthorize_and_commit(self):
        owner, name = "card:sample-a", "提交前撤销"
        index_key, key = owner + "/episode-state", owner + "/series_" + _store_hash(name)
        before = await self.repo.kv_get(PACKAGE, index_key)
        original = self.repo.create_private_ledger
        async def revoke_before_commit(*args, **kwargs):
            self.credit._codes_by_id["sample-a"] = replace(self.credit._codes_by_id["sample-a"], status="voided")
            return await original(*args, **kwargs)
        req = {**self.a, "requestId": "create-before-revoke-fixture",
               "creation": {"action": "create_series", "series": name, "series_bible": "Fixture."}}
        with patch.object(self.repo, "create_private_ledger", side_effect=revoke_before_commit):
            got = await self.post("/create", req)
            self.assertEqual(got.status_code, 200, got.text)
            done = await self.wait_outcome(got.json())
            self.assertEqual((done.status, done.snapshot["error"]["code"]), ("failed", "EPISODE_OWNER_AUTH_CHANGED"))
        self.assertIsNone(await self.repo.kv_get(PACKAGE, key))
        self.assertEqual(await self.repo.kv_get(PACKAGE, index_key), before)
        self.assertEqual(done.max_reserved_credits, 0)

    async def test_create_same_request_observed_absent_then_commits_concurrently(self):
        owner, name = "card:sample-a", "原ID并发"
        req = {**self.a, "requestId": "racing-same-new-drama",
               "creation": {"action": "create_series", "series": name, "series_bible": "Fixture."}}
        # Both requests first read no run. Hold A before its first ledger lookup,
        # let B finish its real native transaction, then release A to observe the
        # already-created target instead of an ordinary conflict.
        paused, resume = asyncio.Event(), asyncio.Event()
        original = self.repo.kv_get
        first = True

        async def get_controlled(*args):
            nonlocal first
            if first and args == (PACKAGE, owner + "/episode-state"):
                first = False
                paused.set()
                await asyncio.wait_for(resume.wait(), 30)
            return await original(*args)

        with patch.object(self.repo, "kv_get", side_effect=get_controlled):
            task = asyncio.create_task(self.post("/create", req))
            try:
                await asyncio.wait_for(paused.wait(), 30)
                first_response = await self.post("/create", req)
                self.assertEqual(first_response.status_code, 200, first_response.text)
                self.assertEqual((await self.wait_outcome(first_response.json())).status, "completed")
            finally:
                resume.set()
            raced = await asyncio.wait_for(task, 30)
        self.assertEqual(raced.status_code, 200, raced.text)
        self.assertEqual((raced.json()["packageRunId"], raced.json()["status"], raced.json()["replayed"]),
                         (first_response.json()["packageRunId"], "completed", True))
        self.assertEqual(len(self.repo._runs), 1)
        changed = await self.post("/create", {**req, "creation": {**req["creation"], "series_bible": "different"}})
        self.assertEqual(changed.status_code, 409)
        self.assertEqual(changed.json()["code"], "OPERATOR_REQUEST_CONFLICT")
        another = await self.post("/create", {**req, "requestId": "racing-different-new-id"})
        self.assertEqual(another.status_code, 409)
        self.assertEqual(another.json()["code"], "DRAMA_ALREADY_EXISTS")

    async def test_provider_reply_without_persisted_action_is_not_success(self):
        body = await self.action()
        async def no_record(*_args, **_kwargs):
            return {"result":{"outputs":{"action":"select_take"}}}
        with patch.object(self.svc._worker, "invoke", side_effect=no_record) as invoked:
            got = await self.post("/actions",body)
            self.assertEqual(got.status_code,200,got.text)
            row = await self.wait_outcome(got.json())
            self.assertEqual(row.status,"failed")
            self.assertEqual(row.snapshot["error"]["code"],"EPISODE_OUTCOME_UNCONFIRMED")
            repeat = await self.post("/actions",body)
            self.assertTrue(repeat.json()["replayed"])
            self.assertEqual(repeat.json()["status"],"failed")
            self.assertEqual(invoked.await_count,1)

    async def test_provider_movie_with_mismatched_saved_ledger_is_not_success(self):
        owner = "card:sample-a"
        identity = await self.selected()
        detail = await self.post("/inspect", identity)
        self.assertEqual(detail.status_code, 200, detail.text)
        body = {**identity, "action": "assemble_episode",
                "expectedRevision": detail.json()["revision"],
                "requestId": "assemble-stale-ledger-movie"}
        async def saved_other_then_movie(_method, _payload, *, timeout_seconds, callbacks=None):
            row = await self.repo.kv_get(PACKAGE, owner + "/" + self.shard)
            await callbacks.store_set(self.shard, {**row.value, "mergedFile": "/fixture/saved.mp4"},
                                      {"expectedRevision": row.revision})
            return {"result": {"outputs": {"file": "/fixture/returned.mp4"},
                               "mergedFile": "/fixture/returned.mp4",
                               "action": "select_take"}}
        with patch.object(self.svc._worker, "invoke", side_effect=saved_other_then_movie) as invoked:
            got = await self.post("/actions", body)
            self.assertEqual(got.status_code, 200, got.text)
            row = await self.wait_outcome(got.json())
            self.assertEqual(row.status, "failed")
            self.assertEqual(row.snapshot["error"]["code"], "EPISODE_OUTCOME_UNCONFIRMED")
            replay = await self.post("/actions", body)
            self.assertTrue(replay.json()["replayed"])
            self.assertEqual(replay.json()["status"], "failed")
            self.assertEqual(invoked.await_count, 1)
        saved = await self.repo.kv_get(PACKAGE, owner + "/" + self.shard)
        self.assertEqual(saved.value["mergedFile"], "/fixture/saved.mp4")

    async def test_provider_movie_with_conflicting_save_is_not_success(self):
        owner = "card:sample-a"
        identity = await self.selected()
        detail = await self.post("/inspect", identity)
        self.assertEqual(detail.status_code, 200, detail.text)
        body = {**identity, "action": "assemble_episode",
                "expectedRevision": detail.json()["revision"],
                "requestId": "assemble-conflict-movie"}
        async def conflict_then_movie(_method, _payload, *, timeout_seconds, callbacks=None):
            try:
                await callbacks.store_set(self.shard, {"key": self.fixture["key"], "mergedFile": "/fixture/new.mp4"},
                                          {"expectedRevision": 0})
            except ApiError:
                pass
            return {"result": {"outputs": {"file": "/fixture/returned.mp4"}}}
        with patch.object(self.svc._worker, "invoke", side_effect=conflict_then_movie):
            got = await self.post("/actions", body)
            self.assertEqual(got.status_code, 200, got.text)
            row = await self.wait_outcome(got.json())
            self.assertEqual(row.status, "failed")
            self.assertEqual(row.snapshot["error"]["code"], "EPISODE_OUTCOME_UNCONFIRMED")
        saved = await self.repo.kv_get(PACKAGE, owner + "/" + self.shard)
        self.assertNotIn("mergedFile", saved.value)

    async def test_forged_actor_and_balance_are_not_accepted(self):
        body = await self.action()
        for field,val in (("actorUserId","another"),("targetOwnerId","card:sample-b"),("billable",False)):
            resp = await self.post("/actions",{**body,field:val})
            self.assertIn(resp.status_code,(400,422))
        balance, _, _ = await self.credit.get_balance_summary("card:sample-a")
        await self.credit.apply_delta(user_id="card:sample-a", delta_units=-balance, kind="adjustment",
            ref_type="fixture",ref_id="drain",idempotency_key="empty-test-wallet",actor_user_id=None,note="test")
        billed = {k:v for k,v in body.items() if k != "takeId"} | {"action":"produce_segment"}
        self.assertEqual((await self.credit.get_balance_summary("card:sample-a"))[0],0)
        got = await self.post("/actions",billed)
        self.assertEqual(got.status_code,402,got.text)
        self.assertFalse(self.repo._runs)

    async def test_denials_happen_before_writes(self):
        body = await self.action()
        self.assertEqual((await self.post("/actions",{**body,"expectedRevision":99})).status_code,409)
        self.assertEqual((await self.post("/actions",{**body,"takeId":"no-such"})).status_code,404)
        bad = await self.post("/actions",{**body,"storeKey":"not-a-target"})
        self.assertIn(bad.status_code,(400,422))
        wrong_segment = await self.post("/actions",{**body,"segment":"not-present"})
        self.assertEqual(wrong_segment.status_code,404)
        self.assertFalse(self.repo._runs)

    async def test_no_public_or_ordinary_operator_even_with_a_key(self):
        body = await self.action()
        pub = await self.public.post(BASE+"/actions",json=body,headers={"X-Zane-Episode-Key":self.write_key})
        self.assertEqual(pub.status_code,404)
        self.assertEqual((await self.rpc("tools/list",client=self.public)).status_code,404)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app,client=("192.0.2.7",1234)),base_url="http://localhost") as remote:
            self.assertEqual((await self.rpc("tools/list",client=remote)).status_code,403)
            self.assertEqual((await remote.post(BASE+"/actions",json=body,headers={"X-Zane-Episode-Key":self.write_key})).status_code,403)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app),base_url="http://not-loopback.invalid") as host:
            self.assertEqual((await self.rpc("tools/list",client=host)).status_code,403)
        self.actor = Principal("named-owner","name","user",True,package_ids=(PACKAGE,))
        self.assertEqual((await self.rpc("tools/list")).status_code,403)
        self.assertEqual((await self.post("/actions",body)).status_code,403)
        self.assertFalse(self.repo._runs)

    async def test_read_and_write_scopes_are_not_interchangeable(self):
        body = await self.action()
        self.assertEqual((await self.rpc("tools/list",key="")).status_code,403)
        for key,n in ((self.read_key,3),(self.write_key,5)):
            result=(await self.rpc("tools/list",key=key)).json()["result"]
            self.assertEqual(len(result["tools"]),n)
        for path in ("/mcp","/mcp/packages/drama_studio"):
            names={i["name"] for i in (await self.rpc("tools/list",path=path)).json()["result"]["tools"]}
            self.assertNotIn("admin_act_on_owner_episode",names)
            self.assertNotIn("admin_create_owner_drama",names)
        payload=(await self.rpc("tools/call",{"name":"admin_act_on_owner_episode","arguments":body},key=self.read_key)).json()["result"]
        self.assertTrue(payload["isError"])
        self.assertEqual((await self.post("/actions",body,key=self.read_key)).status_code,403)
        self.assertFalse(self.repo._runs)

    async def test_pending_duplicate_has_one_reservation_and_one_background_action(self):
        req = await self.action()
        original = self.svc._worker.invoke
        started, resume = asyncio.Event(), asyncio.Event()
        count = 0
        async def latch(*args,**kwargs):
            nonlocal count
            count += 1
            started.set()
            await resume.wait()
            return await original(*args,**kwargs)
        with patch.object(self.svc._worker,"invoke",side_effect=latch):
            one,two = await asyncio.gather(self.post("/actions",req),self.post("/actions",req))
            self.assertEqual((one.status_code,two.status_code),(200,200))
            self.assertEqual(one.json()["packageRunId"],two.json()["packageRunId"])
            self.assertEqual(sorted([one.json()["replayed"],two.json()["replayed"]]),[False,True])
            await asyncio.wait_for(started.wait(),5)
            resume.set()
            row = await self.wait_outcome(one.json())
            self.assertEqual(row.status,"completed",row.snapshot.get("error"))
        self.assertEqual(count,1)
        reserves = [e for e in self.credit._entries if e.ref_id == one.json()["packageRunId"] and e.kind == "reserve"]
        self.assertEqual(len(reserves),1)

    async def test_revoking_during_real_child_workflow_lookup_creates_no_child_or_child_charge(self):
        from backend.domains.packages.runtime import PackageRuntime
        from backend.domains.runs.service import RunService
        from backend.engine.queue import MemoryRunStore
        queue = MemoryRunStore(credit_repo=self.credit)
        runs = RunService(queue)
        bridge = PackageRuntime(None,runs,None,self.repo,data_dir=self.tmp)
        begin, proceed = asyncio.Event(), asyncio.Event()
        async def lookup(_entry):
            begin.set(); await proceed.wait()
            return 1, "fixture-publication", {"steps":[{"id":"synthetic","unitCredits":25}]}
        old = await self.repo.kv_get(PACKAGE,"card:sample-a/"+self.shard)
        ep = {**old.value,"series_bible":"Quiet desk with two clean wooden blocks."}
        ep["segments"] = {"S1":{**ep["segments"]["S1"],"brief":"A wooden block lands upright."}}
        await self.repo.kv_set(PACKAGE,"card:sample-a/"+self.shard,expected_revision=old.revision,value=ep)
        with patch.object(bridge,"_workflow",side_effect=lookup):
            self.svc._scene_runner = bridge.run_scene
            self.svc._export_writer = self._audio_export
            req = await self.action()
            req = {k:v for k,v in req.items() if k!="takeId"} | {"action":"produce_segment"}
            got = await self.post("/actions",req)
            self.assertEqual(got.status_code,200,got.text)
            await asyncio.wait_for(begin.wait(),10)
            self.credit._codes_by_id["sample-a"] = replace(self.credit._codes_by_id["sample-a"],status="voided")
            proceed.set()
            parent = await self.wait_outcome(got.json())
        self.assertEqual((parent.status,parent.settled_credits),("failed",0))
        self.assertFalse(queue._runs)
        self.assertFalse([e for e in self.credit._entries if e.ref_type=="run"])

    async def test_child_queue_rechecks_after_waiting_for_lock_but_does_not_cancel_accepted_child(self):
        from uuid import uuid4
        from backend.core.errors import ApiError
        from backend.core.security import EpisodeChildAdmission
        from backend.domains.runs.models import SubmitRunRequest
        from backend.domains.runs.service import RunService
        from backend.engine.queue import MemoryRunStore
        queue = MemoryRunStore(credit_repo=self.credit)
        service = RunService(queue)
        owner, pid = "card:sample-a","synthetic-op-parent"
        checked = asyncio.Event()
        async def current():
            checked.set()
            record = await self.auth.resolve_operator_subject(owner)
            if record is None:
                raise ApiError(403,"EPISODE_OWNER_AUTH_CHANGED","test")
            return record
        accept = EpisodeChildAdmission(owner,pid,"synthetic-episode-ref",self.admin.user_id,current,PACKAGE)
        principal = await self.auth.resolve_operator_subject(owner)
        async def submit(rid):
            return await service.submit_run(SubmitRunRequest(runId=str(rid),sceneId="video",
                workflow={"steps":[{"id":"synthetic","unitCredits":25}]}),owner_user_id=owner,
                principal=principal,enforce_user_cap=True,package_run_id=pid,episode_admission=accept)
        established = uuid4()
        self.assertEqual((await submit(established)).status,"queued")
        checked.clear()
        second = uuid4()
        async with queue._lock:
            attempt = asyncio.create_task(submit(second))
            await asyncio.wait_for(checked.wait(),5)
            self.credit._codes_by_id["sample-a"] = replace(self.credit._codes_by_id["sample-a"],package_id="other")
        with self.assertRaises(ApiError) as fail:
            await attempt
        self.assertEqual(fail.exception.code,"EPISODE_OWNER_AUTH_CHANGED")
        self.assertIsNone(await queue.get_run(second))
        self.assertEqual((await queue.get_run(established)).status,"queued")
        charges=[e for e in self.credit._entries if e.ref_type=="run" and e.kind=="reserve"]
        self.assertEqual([e.ref_id for e in charges],[str(established)])

    async def test_pg_child_insert_and_reservation_guard_authoritative_scope_in_same_transaction(self):
        from contextlib import asynccontextmanager
        from unittest.mock import AsyncMock
        from uuid import uuid4
        from backend.core.errors import ApiError
        from backend.core.security import EpisodeChildAdmission
        from backend.engine.queue import PostgresRunStore
        async def no_nested_db():
            raise AssertionError("No out-of-transaction auth lookup inside a live PG transaction")
        owner,pid,episode = "card:sample-a","synthetic-op-parent","synthetic-episode-ref"
        gate = EpisodeChildAdmission(owner,pid,episode,self.admin.user_id,no_nested_db,PACKAGE)
        for answers, denied in (([None,None],"EPISODE_OWNER_AUTH_CHANGED"),([None,(1,),None],"EPISODE_SCOPE_REQUIRED")):
            cursor = AsyncMock()
            cursor.fetchone.side_effect = answers
            class DB:
                @asynccontextmanager
                async def write_tx(self):
                    yield cursor
            pg = PostgresRunStore(DB())
            with self.assertRaises(ApiError) as stopped:
                await pg.submit_run(run_id=uuid4(),project_key="default",scene_id="video",scene_version=1,
                    owner_user_id=owner,package_run_id=pid,resumed_from_run_id=None,rerun_from_run_id=None,
                    step_count=1,max_reserved_credits=25,submission={},snapshot={},episode_admission=gate)
            self.assertEqual(stopped.exception.code,denied)
            sql = " ".join(c.args[0] for c in cursor.execute.await_args_list)
            self.assertIn("FOR SHARE OF c,b",sql)
            self.assertNotIn("code_plain",sql)
            self.assertNotIn("INSERT INTO",sql)
            self.assertNotIn("UPDATE credit_accounts",sql)
            if denied=="EPISODE_SCOPE_REQUIRED":
                self.assertIn("snapshot_jsonb->'operatorAction'->>'episodeRef'",sql)
                self.assertEqual(cursor.execute.await_args.args[1],(pid,PACKAGE,owner,owner,episode,self.admin.user_id))

    async def test_postgres_transaction_rechecks_card_before_any_insert(self):
        from contextlib import asynccontextmanager
        from unittest.mock import AsyncMock
        from backend.core.errors import ApiError
        from backend.domains.packages.repo import PostgresPackageRepo
        cursor = AsyncMock()
        cursor.fetchone.return_value = None  # synthetic revoked/rebound beneficiary
        class DB:
            @asynccontextmanager
            async def write_tx(self):
                yield cursor
        pg = PostgresPackageRepo(DB())
        with self.assertRaises(ApiError) as denial:
            await pg.create_package_run(package_run_id="synthetic-op",package_id=PACKAGE,owner_user_id="card:sample-a",
                billable=True,max_reserved_credits=25,snapshot={"operatorAction":{"actorUserId":self.admin.user_id}})
        self.assertEqual(denial.exception.code,"EPISODE_OWNER_AUTH_CHANGED")
        sql, params = cursor.execute.await_args.args
        self.assertEqual(cursor.execute.await_count,1)
        self.assertIn("FOR SHARE",sql)
        self.assertNotIn("code_plain",sql)
        self.assertEqual(params,("sample-a",PACKAGE))

    async def test_revoked_between_admission_and_reservation_creates_no_job(self):
        req = await self.action()
        start = self.repo.create_package_run
        async def revoke_then_reserve(**kwargs):
            self.credit._codes_by_id["sample-a"] = replace(self.credit._codes_by_id["sample-a"],status="voided")
            return await start(**kwargs)
        with patch.object(self.repo,"create_package_run",side_effect=revoke_then_reserve):
            got = await self.post("/actions",req)
        self.assertEqual(got.status_code,403,got.text)
        self.assertFalse(self.repo._runs)
        self.assertFalse([e for e in self.credit._entries if e.kind=="reserve"])

    async def test_revoked_after_reservation_before_worker_side_effects(self):
        base = await self.action()
        req = {k:v for k,v in base.items() if k!="takeId"} | {"action":"produce_segment"}
        started, resume = asyncio.Event(), asyncio.Event()
        original = self.svc._worker.invoke
        async def latch(*args,**kwargs):
            started.set()
            await resume.wait()
            return await original(*args,**kwargs)
        initial = await self.repo.kv_get(PACKAGE,"card:sample-a/"+self.shard)
        calls = []
        async def provider(*args):
            calls.append(1)
            self.fail("A revoked grant cannot reach a media provider")
        self.svc._scene_runner = provider
        with patch.object(self.svc._worker,"invoke",side_effect=latch):
            admitted = await self.post("/actions",req)
            self.assertEqual(admitted.status_code,200,admitted.text)
            await asyncio.wait_for(started.wait(),5)
            self.credit._codes_by_id["sample-a"] = replace(self.credit._codes_by_id["sample-a"],package_id="other")
            resume.set()
            failed = await self.wait_outcome(admitted.json())
        self.assertEqual((failed.status,failed.settled_credits),("failed",0))
        self.assertFalse(calls)
        self.assertEqual(initial,await self.repo.kv_get(PACKAGE,"card:sample-a/"+self.shard))
        entries = [e for e in self.credit._entries if e.ref_id==failed.package_run_id]
        self.assertEqual(sum(e.delta_units for e in entries),0)

    async def test_tab_reload_and_target_switch_retain_ambiguous_receipt(self):
        import shutil
        import subprocess
        bun = shutil.which("bun")
        self.assertIsNotNone(bun)
        source = """
          import assert from 'node:assert/strict';
          import {EpisodeReceipt} from './scene-packages/drama_studio/admin-ui/episode-receipt.mjs';
          const tab = new Map();
          const storage = {getItem:k=>tab.get(k)??null,setItem:(k,v)=>tab.set(k,v),removeItem:k=>tab.delete(k)};
          const data={ownerType:'card',ownerId:'not-a-secret-test-id',episodeKey:'episode-one',episodeRef:'opaque',
                      action:'produce_segment',segment:'S1',expectedRevision:8};
          const first = await new EpisodeReceipt(storage).bind(data);
          const reloaded = new EpisodeReceipt(storage);
          await assert.rejects(reloaded.bind({...data,ownerId:'other'}));
          assert.equal(reloaded.read().id,first.id);
          assert(!JSON.stringify([...tab.values()]).includes(data.ownerId));
          const repeat = await reloaded.bind({...data,expectedRevision:14});
          assert.equal(repeat.id,first.id); assert.equal(repeat.revision,8); assert.equal(repeat.replay,true);
          reloaded.finish(repeat.id); assert.equal(reloaded.read(),null);
          const next = await reloaded.bind({...data,ownerId:'other'});
          assert.notEqual(next.id,first.id);
        """
        proc = await asyncio.to_thread(subprocess.run,[bun,"-e",source],cwd=ROOT,capture_output=True,text=True,timeout=15)
        self.assertEqual(proc.returncode,0,proc.stderr)

    async def test_default_disabled_and_same_key_fail_closed(self):
        for env in ({"ZANE_DRAMA_ADMIN_READ_KEY":"","ZANE_DRAMA_ADMIN_OPS_KEY":""},
                    {"ZANE_DRAMA_ADMIN_READ_KEY":self.write_key,"ZANE_DRAMA_ADMIN_OPS_KEY":self.write_key}):
            with patch.dict("os.environ",env):
                self.assertEqual((await self.rpc("tools/list")).status_code,403)
                self.assertEqual((await self.post("/list",self.a)).status_code,403)
        self.assertFalse(self.repo._runs)

    async def test_deleted_or_missing_scope_does_not_create(self):
        args=await self.action()
        await self.repo.kv_set(PACKAGE,"card:sample-a/"+self.shard,expected_revision=1,
                               value={**self.fixture,"deleted":True})
        self.assertEqual((await self.post("/actions",args)).status_code,404)
        self.assertFalse(self.repo._runs)


class CallerDeclaredPackageIdTests(unittest.IsolatedAsyncioTestCase):
    """Admission checks follow the caller-declared package_id, never a built-in package name."""

    def _admission(self, owner: str, subject_package_ids: tuple[str, ...], package_id: str | None = None, *, omit_package_id: bool = False):
        from backend.core.security import EpisodeChildAdmission
        async def current():
            return Principal(owner, "synthetic", "user", True, package_ids=subject_package_ids)
        if omit_package_id:
            return EpisodeChildAdmission(owner, "parent-run", "ep-ref", "actor-admin", current)  # type: ignore[call-arg]
        assert package_id is not None
        return EpisodeChildAdmission(owner, "parent-run", "ep-ref", "actor-admin", current, package_id)

    async def test_admission_requires_explicit_package_id_argument(self):
        from backend.core.security import EpisodeChildAdmission
        async def current():
            return Principal("u1", "u1", "user", True, package_ids=("drama_studio",))
        with self.assertRaises(TypeError):
            self._admission("u1", ("drama_studio",), omit_package_id=True)

    async def test_verify_accepts_matching_declared_package_and_rejects_drama_only_owner(self):
        ok_adm = self._admission("owner-1", ("demo_pack",), package_id="demo_pack")
        await ok_adm.verify("owner-1", "parent-run")

        mismatch = self._admission("owner-1", ("drama_studio",), package_id="demo_pack")
        with self.assertRaises(ApiError) as ctx:
            await mismatch.verify("owner-1", "parent-run")
        self.assertEqual((ctx.exception.status_code, ctx.exception.code, ctx.exception.message),
                         (403, "EPISODE_OWNER_AUTH_CHANGED", "分集归属者的授权已失效"))

    async def _submit_memory(self, owner_id: str, card_code_id: str | None, card_pkg: str | None,
                             declared_pkg: str, subject_pkgs: tuple[str, ...]):
        from uuid import uuid4
        from backend.domains.credits.repo import MemoryCreditRepo, StoredBatch
        from backend.domains.runs.models import SubmitRunRequest
        from backend.domains.runs.service import RunService
        from backend.engine.queue import MemoryRunStore

        credit = MemoryCreditRepo()
        if card_code_id is not None and card_pkg is not None:
            batch = StoredBatch("b-" + card_code_id, "synthetic", 1000, 1, card_pkg, None, None, "2000-01-01T00:00:00Z")
            await credit.create_batch(batch, [(card_code_id, "hash-" + card_code_id, "PLAIN")])
        queue = MemoryRunStore(credit_repo=credit)
        service = RunService(queue)
        adm = self._admission(owner_id, subject_pkgs, package_id=declared_pkg)
        owner_principal = Principal(owner_id, owner_id, "user", True, package_ids=subject_pkgs)
        return await service.submit_run(
            SubmitRunRequest(runId=str(uuid4()), sceneId="video",
                             workflow={"steps": [{"id": "s1", "unitCredits": 0}]}),
            owner_user_id=owner_id, enforce_user_cap=False, principal=owner_principal,
            package_run_id="parent-run", episode_admission=adm,
        )

    async def test_memory_submit_uses_declared_package_for_card_binding(self):
        # Card owner bound to demo_pack, declared demo_pack -> admitted even without drama_studio.
        ok = await self._submit_memory("card:demo-code", "demo-code", "demo_pack", "demo_pack", ("demo_pack",))
        self.assertEqual(ok.status, "queued")

        # Card owner bound to drama_studio only, declared demo_pack -> still 403 EPISODE_OWNER_AUTH_CHANGED.
        with self.assertRaises(ApiError) as ctx:
            await self._submit_memory("card:demo-code", "demo-code", "drama_studio", "demo_pack", ("drama_studio",))
        self.assertEqual((ctx.exception.status_code, ctx.exception.code, ctx.exception.message),
                         (403, "EPISODE_OWNER_AUTH_CHANGED", "分集归属者的授权已失效"))

    def _pg_cursor(self, *, admitted: bool):
        from contextlib import asynccontextmanager
        from unittest.mock import AsyncMock
        cursor = AsyncMock()
        # Answers: run-exists(None), redeem-card row, parent-run row, [insert returning...],
        # event seq (0,), run subscriptions (empty fetchall).
        now_iso = "2026-01-01T00:00:00+00:00"
        run_row = (
            "00000000-0000-0000-0000-000000000001", "default", "video", 1, "card:demo-code", "parent-run",
            None, None, "queued", None, None, None, 1, 0, 0, 0, 1, "{}", "{}", now_iso, now_iso,
        )
        cursor.fetchone.side_effect = (
            [None, (1,), (1,), run_row, (0,)] if admitted else [None, (1,)]
        )
        cursor.fetchall.return_value = []
        class DB:
            @asynccontextmanager
            async def write_tx(self):
                yield cursor
        return cursor, DB()

    async def test_pg_submit_binds_declared_package_in_sql_params(self):
        from uuid import uuid4
        from backend.engine.queue import PostgresRunStore

        # demo_pack declared + DB rows admit -> commits; SQL params carry demo_pack, not a literal.
        cursor, db = self._pg_cursor(admitted=True)
        gate = self._admission("card:demo-code", ("demo_pack",), package_id="demo_pack")
        row = await PostgresRunStore(db).submit_run(
            run_id=uuid4(), project_key="default", scene_id="video", scene_version=1,
            owner_user_id="card:demo-code", package_run_id="parent-run", resumed_from_run_id=None,
            rerun_from_run_id=None, step_count=1, max_reserved_credits=0, submission={}, snapshot={},
            episode_admission=gate,
        )
        self.assertEqual(row.status, "queued")
        sql_calls = [(c.args[0], c.args[1]) for c in cursor.execute.await_args_list]
        card_q = next(s for s in sql_calls if "FOR SHARE OF c,b" in s[0])
        self.assertIn("b.package_id = %s", card_q[0])
        self.assertNotIn("drama_studio", card_q[0])
        self.assertIn("demo_pack", card_q[1])
        parent_q = next(s for s in sql_calls if "code_package_runs" in s[0] and "FOR SHARE" in s[0])
        self.assertIn("package_id = %s", parent_q[0])
        self.assertNotIn("drama_studio", parent_q[0])
        self.assertEqual(parent_q[1][1], "demo_pack")

        # DB refuses demo_pack card binding -> 403 EPISODE_OWNER_AUTH_CHANGED even when drama_studio would pass.
        cursor2, db2 = self._pg_cursor(admitted=False)
        cursor2.fetchone.side_effect = [None, None]
        with self.assertRaises(ApiError) as ctx:
            await PostgresRunStore(db2).submit_run(
                run_id=uuid4(), project_key="default", scene_id="video", scene_version=1,
                owner_user_id="card:demo-code", package_run_id="parent-run", resumed_from_run_id=None,
                rerun_from_run_id=None, step_count=1, max_reserved_credits=0, submission={}, snapshot={},
                episode_admission=self._admission("card:demo-code", ("demo_pack",), package_id="demo_pack"),
            )
        self.assertEqual((ctx.exception.status_code, ctx.exception.code), (403, "EPISODE_OWNER_AUTH_CHANGED"))
