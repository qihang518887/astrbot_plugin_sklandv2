"""离线验证真实分页、角色身份与 SQLite 事务，不加载 AstrBot 插件入口。"""

import asyncio
import logging
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import ModuleType
from unittest.mock import AsyncMock, patch

import httpx

package = ModuleType("_sync_plugin")
package.__path__ = [str(Path(__file__).resolve().parents[1])]
sys.modules[package.__name__] = package
from _sync_plugin.exception import ClientConfigError, RequestException
from _sync_plugin.gacha_sync import EF_POOLS, GachaSync
from _sync_plugin.skland_api import Credential, SklandAPI, UserBinding


def pull(pos):
    return {"gachaTs": "123000", "pos": pos, "charId": "char", "poolId": "pool", "rarity": 4}


def page(*items, more=False):
    return {"code": 0, "data": {"list": list(items), "hasMore": more}}


class SyncTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.api = SklandAPI(max_retries=1)
        self.addAsyncCleanup(self.api.close)
        self.sync = GachaSync(self.api, Path(temp.name))
        self.ark = UserBinding("arknights", "方舟", "博士", "官服", "1", 1, "1")
        self.ef = UserBinding(
            "endfield",
            "终末地",
            "管理员",
            "国服",
            "1",
            3,
            "1",
            [{"roleId": "7", "serverId": "1"}, {"roleId": "8", "serverId": "2"}],
        )

    async def test_strict_binding_and_attendance_codes(self):
        from _sync_plugin.accounts import sign_report

        cred = Credential("fake", "fake")
        self.api.get_device_id = AsyncMock(return_value="fake")
        for code in (False, True, 0.0, "0", None):
            with self.subTest(code=repr(code)):
                self.api._request = AsyncMock(return_value={
                    "code": code, "status": code, "message": "已签到",
                    "data": {"list": [], "scanCode": "dummy"},
                })
                with self.assertRaises(RequestException):
                    await self.api.get_binding_list(cred)
                self.assertIsNone(await self.api.get_scan_status("dummy"))
                results, _ = await self.api.do_full_sign_in(
                    "fake", cred=cred, bindings=[self.ark, self.ef]
                )
                self.assertEqual(sign_report(results)["state"], "失败")

    async def test_mixed_sign_messages(self):
        from _sync_plugin.accounts import sign_report

        self.api.get_device_id = AsyncMock(return_value="fake")
        for message in ("尚未签到过", "签到过于频繁，请稍后再试", "未签到", None, 123, [1], {"a": 1}):
            self.api._request = AsyncMock(side_effect=[
                {"code": 1, "message": message}, {"code": 0}, {"code": 1, "message": "今日已签到"},
            ])
            results, _ = await self.api.do_full_sign_in(
                "fake", cred=Credential("fake", "fake"), bindings=[self.ark, self.ef]
            )
            report = sign_report(results)
            self.assertEqual(report["state"], "部分成功")
            self.assertEqual([row["ok"] for row in report["roles"].values()], [False, True, True])
        for message in ("请勿重复签到！", "您今天已经签到过了", "Already checked in today."):
            self.assertEqual(sign_report([replace(results[0], error=message)])["state"], "已签到")

    async def test_missing_identity_skips_only_invalid_role(self):
        from _sync_plugin.accounts import sign_report

        cred = Credential("fake", "fake")
        self.api.get_device_id = AsyncMock(return_value="fake")
        self.api._request = AsyncMock(return_value={"code": 0})
        for value in (None, "", "  ", False, 0):
            self.assertFalse((await self.api.sign_arknights(cred, replace(self.ark, uid=value))).success)
            self.assertFalse(any(r.success for r in await self.api.sign_endfield(cred, replace(self.ef, uid=value))))
        self.api._request.assert_not_awaited()
        self.api.get_device_id.assert_not_awaited()
        roles = [{}, {"roleId": "7"}, self.ef.roles[0], {"serverId": "1"}]
        results = await self.api.sign_endfield(cred, replace(self.ef, roles=roles))
        self.api._request.assert_awaited_once()
        self.assertEqual([r.success for r in results], [False, False, True, False])
        self.assertEqual(len(sign_report(results)["roles"]), 4)

    async def test_nullable_binding_and_awards(self):
        from _sync_plugin.accounts import sign_report

        self.api.get_device_id = AsyncMock(return_value="fake")
        cred = Credential("fake", "fake")
        for data in (
            None, {}, {"list": None}, {"list": [None]},
            {"list": [{"appCode": "arknights", "bindingList": [None]}]},
            {"list": [{"appCode": "endfield", "bindingList": [{"roles": [None]}]}]},
        ):
            self.api._request = AsyncMock(return_value={"code": 0, "data": data})
            with self.assertRaises(RequestException):
                await self.api.get_binding_list(cred)
        self.api._request = AsyncMock(return_value=page())
        self.assertEqual(await self.api.get_binding_list(cred), [])
        for data in (
            None, {"awards": None, "awardIds": None}, {"awards": [None], "awardIds": [None]},
            {"awards": [{"resource": None}], "awardIds": [{"id": "1"}], "resourceInfoMap": None},
        ):
            self.api._request = AsyncMock(return_value={"code": 0, "data": data})
            ark = await self.api.sign_arknights(cred, self.ark)
            ef = await self.api.sign_endfield(cred, self.ef)
            for result in [ark, *ef]:
                self.assertTrue(result.success)
                self.assertEqual(result.awards, [])
                report = sign_report([result])
                self.assertEqual(report["state"], "成功")
                self.assertIn("奖励详情暂不可用", report["roles"][result.role_key]["text"])
            self.assertEqual(self.api._request.await_count, 3)

        data = {
            "awards": [None, {"resource": {"name": "材料"}, "count": 2}],
            "awardIds": [None, {"id": "a"}],
            "resourceInfoMap": {"a": {"name": "道具", "count": 3}},
        }
        self.api._request = AsyncMock(return_value={"code": 0, "data": data})
        self.assertEqual((await self.api.sign_arknights(cred, self.ark)).awards, ["材料x2"])
        self.assertEqual((await self.api.sign_endfield(cred, self.ef))[0].awards, ["道具x3"])

    async def test_merge_idempotent_isolated_and_durable(self):
        batches = [(self.ark, [pull(i) for i in range(202)] + [pull(1)])]
        await self.sync.merge("one", batches)
        other = replace(self.ark, uid="2")
        [(b, records), (_, empty)] = await GachaSync(self.api, self.sync.path.parent).merge(
            "one", [(self.ark, [pull(202)]), (other, [])]
        )
        self.assertEqual(b, self.ark)
        self.assertEqual([record["pos"] for record in records], list(range(202, -1, -1)))
        self.assertEqual(empty, [])
        self.assertEqual(await self.sync.merge("two", [(self.ark, [])]), [(self.ark, [])])

    async def test_rollback_on_invalid_second_batch(self):
        await self.sync.merge("one", [(self.ark, [pull(0)])])
        with self.assertRaises(RequestException):
            await self.sync.merge("one", [(self.ark, [pull(1)]), (self.ef, [{}])])
        self.assertEqual(await self.sync.merge("one", [(self.ark, [])]), [(self.ark, [pull(0)])])

    async def test_ef_version_backfill_and_role_isolation(self):
        a = replace(self.ef, roles=[self.ef.roles[0]])
        b = replace(a, roles=[dict(a.roles[0], roleId="9")])
        draw = dict(pull(1), seqId="3", _item_type="char", _pool_type="Rerun")
        await self.sync.merge("one", [(a, [draw])])
        updated = dict(draw, poolVersion=2)
        await self.sync.merge("one", [(a, [updated])])
        result = await self.sync.merge("one", [(a, [draw]), (b, [])])
        self.assertEqual(result, [(a, [updated]), (b, [])])

    async def test_ef_backfill_only_changes_missing_version(self):
        role = replace(self.ef, roles=[self.ef.roles[0]])
        draw = dict(pull(0), seqId="9", _item_type="char", _pool_type="Rerun", isFree=True)
        weapon = dict(draw, _item_type="weapon", weaponId="wp", isFree=False)
        await self.sync.merge("one", [(role, [draw, weapon])])
        incoming = dict(draw, poolVersion=3, isFree=False, rarity=1, poolName="新版池名")
        with self.assertRaises(RequestException):
            await self.sync.merge("one", [(role, [incoming]), (role, [{}])])
        conflicts = [
            dict(incoming, poolId="other"),
            dict(incoming, charId="other"),
            dict(weapon, poolVersion=4, weaponId="other"),
        ]
        [(_, history)] = await self.sync.merge("one", [(role, conflicts)])
        self.assertCountEqual(history, [draw, weapon])
        batch = [incoming, dict(incoming, poolVersion=5), dict(weapon, poolVersion=0, isNew=True)]
        await self.sync.merge("one", [(role, batch)])
        [(_, history)] = await self.sync.cached_endfield("one", [role])
        self.assertCountEqual(history, [dict(draw, poolVersion=3), dict(weapon, poolVersion=0)])

    async def test_ark_all_categories_and_repeated_cursor(self):
        self.api.get_grant_code = self.api.get_role_token = self.api.get_ak_cookie = AsyncMock(
            return_value="x"
        )
        self.api._request = AsyncMock(
            side_effect=[
                {"code": 0, "data": [{"id": i} for i in range(4)]},
                page(pull(5), more=True),
                page(pull(4)),
                page(pull(3)),
                page(pull(2)),
                page(pull(1)),
            ]
        )
        [(binding, records)] = await self.sync.fetch("x", "arknights", bindings=[self.ef, self.ark])
        self.assertEqual(binding, self.ark)
        self.assertEqual(len(records), 5)
        self.assertEqual(self.api._request.await_args_list[2].kwargs["params"]["pos"], 5)
        self.api._request = AsyncMock(side_effect=[page(pull(0), more=True)] * 2)
        with self.assertRaises(RequestException):
            await self.api.get_all_gacha_records("1", "x", "x", "x", "1")

    async def test_ef_shared_limit_and_stable_order(self):
        self.api.get_grant_code = self.api.get_role_token = AsyncMock(return_value="x")
        full, release = asyncio.Event(), asyncio.Event()
        active = peak = 0
        finished = []

        async def fetch(token, server, pool):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            if active == 3:
                full.set()
            await release.wait()
            if pool == "Standard":
                await asyncio.sleep(0)
            finished.append(pool)
            active -= 1
            return [{"pool": pool, "server": server}]

        self.api.get_all_ef_gacha_records = fetch
        requests = [
            asyncio.create_task(self.sync.fetch("x", bindings=[replace(self.ef, roles=[role])]))
            for role in self.ef.roles
        ]
        try:
            await asyncio.wait_for(full.wait(), 2)
        finally:
            release.set()
            results = await asyncio.wait_for(asyncio.gather(*requests), 2)
        self.assertEqual(peak, 3)
        self.assertNotEqual(finished[0], "Standard")
        for server, [(binding, rows)] in zip(("1", "2"), results):
            self.assertEqual(binding.channel_master_id, server)
            self.assertEqual(rows, [{"pool": pool, "server": server} for pool in EF_POOLS])

    async def test_ef_failure_and_parent_cancel_drain_siblings(self):
        self.api.get_grant_code = self.api.get_role_token = AsyncMock(return_value="x")

        async def check(cancel):
            full = asyncio.Event()
            started, stopped = [], []

            async def fetch(token, server, pool):
                started.append(pool)
                try:
                    if len(started) == 3:
                        full.set()
                        if not cancel:
                            raise RequestException("offline")
                    await asyncio.Event().wait()
                finally:
                    stopped.append(pool)

            self.api.get_all_ef_gacha_records = fetch
            task = asyncio.create_task(self.sync.fetch("x", bindings=[self.ef]))
            await asyncio.wait_for(full.wait(), 2)
            if cancel:
                task.cancel()
            with self.assertRaises(asyncio.CancelledError if cancel else RequestException):
                await asyncio.wait_for(task, 2)
            self.assertEqual(started, list(EF_POOLS[:3]))
            self.assertCountEqual(stopped, started)
            self.assertFalse(self.sync.path.exists())

        await check(cancel=False)
        await check(cancel=True)

    async def test_ef_gift_only_page_and_six_categories_per_server(self):
        self.api.get_grant_code = self.api.get_role_token = AsyncMock(return_value="x")
        draw = dict(pull(0), seqId="5", kind="draw", isFree=False)
        gift = {"seqId": "7", "kind": "gift_weapon"}
        weapon = dict(draw, weaponId="wp", poolId="weapon")
        self.api._request = AsyncMock(
            side_effect=[
                page(gift, more=True),
                page(draw),
                page(),
                page(),
                page(),
                page(),
                page(weapon),
                *[page() for _ in range(6)],
            ]
        )
        batches = await self.sync.fetch("x", bindings=[self.ef])
        self.assertEqual(self.api._request.await_args_list[1].kwargs["params"]["seq_id"], "7")
        [(_, first), (_, second)] = await self.sync.merge("one", batches)
        self.assertEqual({r["_pool_type"] for r in first}, {"Standard", "Weapon"})
        self.assertEqual(second, [])

    async def test_ef_raw_cursor_and_legacy_weapon(self):
        legacy = dict(pull(0), seqId="30", weaponId="wp", poolVersion="2")
        gift = dict(legacy, kind="gift_weapon_box", seqId="21")
        self.api._request = AsyncMock(
            side_effect=[
                page(legacy, gift, more=True),
                page({"kind": "gift_weapon", "seqId": "14"}, more=True),
                page(dict(legacy, seqId=3, kind="draw")),
            ]
        )
        rows = await self.api.get_all_ef_gacha_records("x", "1", "Weapon")
        self.assertEqual(
            [c.kwargs["params"].get("seq_id") for c in self.api._request.await_args_list],
            [None, "21", "14"],
        )
        self.assertEqual([r["seqId"] for r in rows], ["30", 3])
        self.assertEqual([r["isFree"] for r in rows], [False, False])
        self.assertEqual(rows[0]["poolVersion"], 2)
        self.api._request = AsyncMock(
            side_effect=[
                page(legacy, more=True),
                page(dict(pull(0), kind="draw", seqId="4", isFree=True)),
            ]
        )
        rows = await self.api.get_all_ef_gacha_records("x", "1", "Joint")
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["isFree"])
        self.assertEqual(self.api._request.await_args.kwargs["params"]["seq_id"], "30")

    async def test_ef_replayed_last_page_and_same_second_retry(self):
        draw = dict(pull(0), kind="draw", seqId="80", isFree=False)
        older = dict(draw, seqId="72")
        for repeated in (draw, dict(draw, seqId="081"), {"kind": "gift_weapon", "seqId": 80}):
            self.api._request = AsyncMock(side_effect=[page(draw, more=True), page(repeated)])
            with self.assertRaisesRegex(RequestException, "分页游标异常"):
                await self.api.get_all_ef_gacha_records("x", "1", "Standard")
        self.api._request = AsyncMock(side_effect=[page(draw, more=True), page(draw, older)])
        rows = await self.api.get_all_ef_gacha_records("x", "1", "Standard")
        for _ in range(2):
            [(_, history)] = await self.sync.merge("one", [(self.ef, rows)])
            self.assertEqual([item["seqId"] for item in history], ["80", "72"])
        self.api._request = AsyncMock(side_effect=[page(draw, more=True), page()])
        rows = await self.api.get_all_ef_gacha_records("x", "1", "Standard")
        self.assertEqual(len(rows), 1)

    async def test_ef_bad_draw_aborts_before_merge(self):
        draw = dict(pull(1), kind="draw", seqId="8", isFree=False)
        for changes in (
            {"isFree": None},
            {"isFree": "false"},
            {"seqId": 2**63},
            {"gachaTs": "-2"},
            {"poolVersion": []},
            {"rarity": True},
            {"poolId": " "},
            {"charId": {}},
            {"isNew": []},
            {"charName": []},
        ):
            self.api._request = AsyncMock(
                side_effect=[page(draw, more=True), page(dict(draw, **changes))]
            )
            with self.assertRaises(RequestException):
                await self.api.get_all_ef_gacha_records("x", "1", "Rerun")
        self.assertFalse(self.sync.path.exists())

    async def test_ef_failures_do_not_publish_partial_results(self):
        for last in (
            page({"seqId": 8}, more=True),
            page({}, more=True),
            {"code": 1},
            {"code": 0, "data": None},
        ):
            self.api._request = AsyncMock(side_effect=[page({"seqId": 8}, more=True), last])
            with self.assertRaises(RequestException):
                await self.api.get_all_ef_gacha_records("x", "1", "Special")

    async def test_garrison_signed_request(self):
        self.api.get_device_id = AsyncMock(return_value="device")
        self.api._request = AsyncMock(return_value={"code": 0, "data": {}})
        cred = Credential("stub", "test")
        await self.api.get_garrison_resources(cred)
        await self.api.get_garrison(cred, "55", "a&b")
        base = "https://zonai.skland.com/api/ms/game/arknights/garrison/"
        calls = self.api._request.await_args_list
        self.assertEqual(
            [c.args[1] for c in calls], [base + "resource", base + "info?uid=55&activityId=a%26b"]
        )
        for call in calls:
            headers = {k.lower() for k in call.kwargs["headers"]}
            self.assertIn("sign", headers)
            self.assertNotIn("x-transformed", headers)

    async def test_war_echoes_signed_request(self):
        self.api.get_device_id = AsyncMock(return_value="device")
        self.api._request = AsyncMock(
            side_effect=[
                {"code": 0, "data": {"warEchoes": {"seasons": []}}},
                {"code": 0, "data": {"warEchoes": {"seasons": "sensitive"}}},
                {"code": 0, "data": {}},
            ]
        )

        async def fetch(season=None):
            return await self.api.get_war_echoes(
                Credential("secret", "credential"),
                user_id="22",
                role_id="33",
                server_id="44",
                season_id=season,
            )

        self.assertEqual((await fetch()).seasons, [])
        url = "https://zonai.skland.com/api/v1/game/endfield/card/war-echoes?roleId=33&serverId=44&userId=22"
        self.assertEqual(self.api._request.await_args.args[1], url)
        self.assertIn("sign", self.api._request.await_args.kwargs["headers"])
        for _ in range(2):
            with self.assertRaises(RequestException) as err:
                await fetch("19")
            self.assertNotIn("sensitive", str(err.exception))
            self.assertEqual(self.api._request.await_args.args[1], url + "&seasonId=19")

    async def test_rogue_identity_and_error_response(self):
        self.api.get_device_id = AsyncMock(return_value="device")
        self.api._request = AsyncMock(
            side_effect=[{"code": 0, "data": {"history": {}}}, {"code": 0, "data": None}]
        )
        cred = Credential("secret_token", "secret_cred")
        await self.api.get_rogue_data(cred, "55", "rogue_6", user_id="101")
        args, kwargs = self.api._request.await_args
        self.assertEqual(
            args[1],
            "https://zonai.skland.com/api/v1/game/arknights/rogue?uid=55&targetUserId=101&topicId=rogue_6",
        )
        self.assertIn("sign", kwargs["headers"])
        with self.assertRaises(RequestException):
            await self.api.get_rogue_data(cred, "55", "", user_id="101")

    async def test_light_avatar_signed_request(self):
        self.api.get_device_id = AsyncMock(return_value="device")
        self.api._request = AsyncMock(
            side_effect=[
                {"code": 0, "data": {"gameAvatar": {"url": " https://web.hycdn.cn/test "}}},
                {"code": 0, "data": {"gameAvatar": None}},
                {"code": 0, "data": {"uid": "other"}},
                {"code": 1, "data": {}},
            ]
        )
        cred = Credential("token", "credential")
        self.assertEqual(await self.api.get_ark_avatar(cred, "55"), "https://web.hycdn.cn/test")
        args, kwargs = self.api._request.await_args
        self.assertEqual(
            args, ("GET", "https://zonai.skland.com/api/v1/game/assist/user-info?uid=55")
        )
        self.assertIn("sign", kwargs["headers"])
        self.assertNotIn("x-transformed", kwargs["headers"])
        self.assertEqual(await self.api.get_ark_avatar(cred, "55"), "")
        for _ in range(2):
            with self.assertRaises(RequestException):
                await self.api.get_ark_avatar(cred, "55")

    async def test_signed_account_lookup_requires_valid_identity(self):
        self.api.get_device_id = AsyncMock(return_value="device")
        self.api._request = AsyncMock(
            side_effect=[
                {"code": 0, "data": {"teenager": {"userId": 123}}},
                {"code": 1, "data": {"teenager": {"userId": 123}}},
                {"code": 0, "data": None},
                {"code": 0, "data": {"teenager": {"userId": " "}}},
            ]
        )
        cred = Credential("token", "credential")
        self.assertEqual(await self.api.get_account_id(cred), "123")
        args, kwargs = self.api._request.await_args
        self.assertEqual(args, ("GET", "https://zonai.skland.com/api/v1/user/teenager"))
        self.assertIn("sign", kwargs["headers"])
        for _ in range(3):
            with self.assertRaises(RequestException):
                await self.api.get_account_id(cred)

    async def test_closed_client_never_reopens(self):
        await self.api.close()
        with patch("_sync_plugin.skland_api._new_client") as factory:
            with self.assertRaises(RequestException):
                await self.api._request("GET", "https://example.invalid/")
            with self.assertRaises(RequestException):
                await self.api.get_ak_cookie("dummy")
            factory.assert_not_called()

    async def test_client_setup_failure_and_recovery(self):
        for error in (httpx.InvalidURL, ValueError, OSError, ImportError):
            with patch.object(httpx, "AsyncClient", side_effect=error("private_marker")) as init:
                for method, args in [(self.api.get_scan, ()), (self.api.get_ak_cookie, ("dummy",))]:
                    with self.assertRaises(ClientConfigError) as caught:
                        await method(*args)
                    self.assertNotIn("private_marker", str(caught.exception))
                    self.assertTrue(caught.exception.__suppress_context__)
                self.assertEqual(init.call_count, 2)
                for call in init.call_args_list:
                    self.assertTrue(call.kwargs.get("trust_env", True))
                self.assertIsNone(self.api._client)
                self.assertNotIn(self.api._log_filter, logging.getLogger("httpx").filters)

        def respond(request):
            return httpx.Response(200, json={"status": 0, "data": {"scanId": "ready"}})

        client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
        with patch.object(httpx, "AsyncClient", return_value=client) as init:
            self.assertEqual(await self.api.get_scan(), "ready")
            self.assertEqual(await self.api.get_scan(), "ready")
            init.assert_called_once()

    async def test_malformed_authorization_payloads(self):
        self.api.get_device_id = AsyncMock(return_value="device")
        for data in (None, [], {"scanCode": 123, "token": {}, "code": " ", "scanId": False}):
            self.api._request = AsyncMock(return_value={"data": data, "status": 0, "code": 0})
            for method, args in [
                (self.api.get_scan, ()),
                (self.api.get_scan_status, ("id",)),
                (self.api.get_token_by_scan_code, ("code",)),
                (self.api.get_authorization, ("token",)),
                (self.api.get_credential, ("code",)),
                (self.api.get_grant_code, ("token", 1)),
                (self.api.get_role_token, ("55", "grant")),
            ]:
                with self.assertRaises(RequestException):
                    await method(*args)
        self.api._request = AsyncMock(return_value={"status": 0, "data": {}})
        self.assertIsNone(await self.api.get_scan_status("id"))
        self.api._request.return_value = {"status": 0, "data": {"roleToken": "alternate"}}
        self.assertEqual(await self.api.get_role_token("55", "grant"), "alternate")

    async def test_private_urls_and_error_messages_not_logged(self):
        def respond(request):
            return httpx.Response(200, json={"code": 1, "message": "private_marker"})

        client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
        with (
            patch.object(httpx, "AsyncClient", return_value=client),
            self.assertLogs("httpx", logging.INFO) as logs,
        ):
            with self.assertRaises(RequestException) as error:
                await self.api.get_all_ef_gacha_records("private_marker", "1", "Standard")
            await client.get("https://example.org/public")
        self.assertNotIn("private_marker", str(error.exception) + str(logs.output))
        self.assertIn("public", str(logs.output))

    async def test_network_failure_is_sanitized(self):
        def fail(request):
            raise httpx.ReadTimeout(str(request.url))

        client = httpx.AsyncClient(transport=httpx.MockTransport(fail))
        with (
            patch.object(httpx, "AsyncClient", return_value=client),
            self.assertRaises(RequestException) as error,
        ):
            await self.api.get_all_ef_gacha_records("private_marker", "1", "Weapon")
        self.assertNotIn("private_marker", str(error.exception))

    async def test_reuse_auth_and_preserve_per_role_results(self):
        self.api.get_device_id = AsyncMock(return_value="x")
        self.api._request = AsyncMock(side_effect=[RequestException(), {"code": 0}, {"code": 1}])
        results, _ = await self.api.do_full_sign_in(
            "x", cred=Credential("x", "x"), bindings=[self.ark, self.ef]
        )
        self.assertEqual([r.success for r in results], [False, True, False])
        self.assertEqual(
            [r.role_key for r in results], ["arknights:1:1:1", "endfield:1:1:7", "endfield:1:2:8"]
        )
