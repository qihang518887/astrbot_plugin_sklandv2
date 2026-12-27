"""离线调用真实命令；只替换 AstrBot 宿主、KV 与外部请求。"""

import asyncio
import copy
import importlib
import logging
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch


class Host:
    def __init__(self, context):
        self.context = context
        self.db = {}

    async def get_kv_data(self, key, default):
        return copy.deepcopy(self.db.get(key, default))

    async def put_kv_data(self, key, value):
        self.db[key] = copy.deepcopy(value)


def event(platform="p", group=""):
    kind = "GroupMessage" if group else "FriendMessage"
    return NS(
        get_platform_id=lambda: platform,
        get_sender_id=lambda: "42",
        get_sender_name=lambda: "平台用户",
        is_private_chat=lambda: not group,
        get_group_id=lambda: group,
        unified_msg_origin=f"{platform}:{kind}:{group or 42}",
        plain_result=str,
        chain_result=lambda x: x[0],
        is_admin=lambda: True,
    )


async def replies(stream):
    return [item async for item in stream]


class Commands(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(__file__).resolve().parents[1]
        modules = {
            k: ModuleType(k)
            for k in (
                "astrbot",
                "astrbot.api",
                "astrbot.api.star",
                "astrbot.api.event",
                "astrbot.api.message_components",
            )
        }
        api = modules["astrbot.api"]
        api.logger, api.AstrBotConfig = logging.getLogger("mockbot"), dict
        api.message_components = modules["astrbot.api.message_components"]
        api.message_components.Image = NS(fromBytes=lambda data: data)
        modules["astrbot"].api = api
        star = modules["astrbot.api.star"]
        star.Star, star.Context = Host, object
        star.register = lambda *args: lambda c: c
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        star.StarTools = NS(get_data_dir=lambda name: Path(cls.temp.name))
        ev = modules["astrbot.api.event"]
        ev.AstrMessageEvent = object
        ev.filter = NS(command=lambda cmd: lambda f: f)
        ev.MessageChain = lambda: NS(message=str)
        cls.enterClassContext(patch.dict(sys.modules, modules))
        cls.enterClassContext(patch.object(sys, "path", [str(root.parent), *sys.path]))
        cls.main = importlib.import_module(root.name + ".main")
        cls.api = importlib.import_module(root.name + ".skland_api")
        cls.views = importlib.import_module(root.name + ".gacha_view")

    async def asyncSetUp(self):
        self.bot = self.main.SklandPluginV2(
            NS(send_message=AsyncMock()), {"auto_sign_delay": 0, "auto_download_assets": False}
        )
        self.addAsyncCleanup(self.bot.terminate)
        self.bot.db["sklandv2_users"] = {
            "42": {
                "token": "fake",
                "umo": "p:FriendMessage:42",
                "last_username": "平台用户",
                "last_sign": {"arknights": "2000-01-01"},
            }
        }
        self.bot.api.get_authorization = AsyncMock(return_value="auth")
        self.bot.api.get_credential = AsyncMock(return_value=object())
        self.bot.api.get_binding_list = AsyncMock(return_value=[])
        self.bot.api.do_full_sign_in = AsyncMock(return_value=([], ""))

    async def test_private_and_capacity_checks_before_scan(self):
        self.bot.config["max_users"] = 1
        self.bot.api.get_scan = AsyncMock()
        for launch in (self.bot.skland_qrcode, self.bot.skland_login):
            self.assertIn("私聊", (await replies(launch(event(group="g"))))[0])
            self.assertIn("限制", (await replies(launch(event("q"))))[0])
        self.bot.api.get_scan.assert_not_awaited()

    async def test_scan_and_token_share_binding_rules(self):
        self.bot.api.get_scan = AsyncMock(return_value="example")
        self.bot.api.get_scan_status = AsyncMock(return_value="authorized")
        self.bot.api.get_token_by_scan_code = AsyncMock(return_value="simulated")
        with patch.object(asyncio, "sleep", AsyncMock()):
            result = await replies(self.bot.skland_qrcode(event("q")))
        self.assertTrue(result[1].startswith(b"\x89PNG"))
        self.assertIn("绑定成功", result[-1])
        user = await self.bot.accounts.require(self.main.owner_of(event("q")))
        self.assertEqual(user["umo"], "q:FriendMessage:42")
        self.assertEqual(user["sign"]["state"], "无角色")

    async def test_limit_rechecked_at_commit(self):
        self.bot.config["max_users"] = 2
        a, b = event("a"), event("b")
        accounts = self.bot.accounts
        expected_a, expected_b = await asyncio.gather(accounts.prepare(a), accounts.prepare(b))
        await accounts.bind(a, "fake", expected_a)
        with self.assertRaises(self.main.BindingError):
            await accounts.bind(b, "fake", expected_b)
        self.assertEqual(len(await accounts.active()), 2)

    async def test_scheduler_start_stop(self):
        await self.bot.initialize()
        self.assertIsNotNone(self.bot.scheduler.get_job("sklandv2_auto_sign"))
        await self.bot.terminate()
        await asyncio.sleep(0)
        self.assertFalse(self.bot.scheduler.running)

    async def test_legacy_and_cross_platform_read_only(self):
        self.bot.db["sklandv2_users"]["99"] = {"token": "other", "umo": "p:GroupMessage:1"}
        self.bot.db["sklandv2_groups"] = {"g": {"umo": "p:GroupMessage:g", "name": "g"}}
        before = copy.deepcopy(self.bot.db)
        for msg, word in [(event(), "暂无"), (event("q"), "登录"), (event(group="g"), "共 1 人")]:
            self.assertIn(word, (await replies(self.bot.skland_status(msg)))[0])
        self.bot.api.do_full_sign_in.assert_not_awaited()
        self.assertEqual(self.bot.db, before)

    async def test_sign_race_logout_and_rebind(self):
        async def change(*args, **kwargs):
            await replies(self.bot.skland_logout(event()))
            await self.bot.accounts.bind(event(), "new", None)
            return [], ""

        self.bot.api.do_full_sign_in.side_effect = change
        await self.bot._auto_sign_all_users()
        user = await self.bot.accounts.require(self.main.owner_of(event()))
        self.assertEqual(user["token"], "new")
        self.assertNotIn("sign", user)

    async def test_failed_and_partial_sign_notifications(self):
        await replies(self.bot.skland_group(event(group="1")))
        await replies(self.bot.skland_group(event("q", "1")))
        failed = self.api.SignInResult(False, "明日方舟", "A", "", error="失败", role_key="a")
        done = self.api.SignInResult(False, "明日方舟", "B", "", error="今日已签到", role_key="b")
        for rows, expected in [
            ([failed], "失败 1"),
            ([done, failed], "部分成功 1"),
            ([done], "已签到 1"),
            ([], "无角色 1"),
        ]:
            self.bot.api.do_full_sign_in.return_value = rows, ""
            await self.bot._auto_sign_all_users()
            send = self.bot.context.send_message
            send.assert_awaited_once()
            self.assertIn(expected, send.await_args.args[1])
            self.assertEqual(send.await_args.args[0], "p:GroupMessage:1")
            send.reset_mock()

    async def test_sign_failure_does_not_undo_login(self):
        self.bot.api.do_full_sign_in.side_effect = RuntimeError("sensitive")
        msg = (await replies(self.bot.skland_login(event("q"), "dummy")))[0]
        self.assertIn("绑定成功", msg)
        self.assertIn("签到失败", msg)
        self.assertNotIn("sensitive", msg)
        self.assertEqual(len(await self.bot.accounts.active()), 2)

    def test_independent_pools_do_not_affect_special_pity(self):
        rows = [{"_pool_type": kind, "rarity": 6} for kind in ("Joint", "Rerun", "Special")]
        chart, extra = self.bot.view.split_ef_records(rows)
        self.assertEqual(chart, rows[2:])
        self.assertEqual(extra, ["联合寻访：1 抽，六星 1 次", "重构寻访：1 抽，六星 1 次"])

    async def test_import_failure_never_merges(self):
        self.bot.history.fetch = AsyncMock(side_effect=self.main.RequestException("error"))
        self.bot.history.merge = AsyncMock()
        text = (await replies(self.bot.skland_import(event())))[-1]
        self.assertIn("失败", text)
        self.bot.history.merge.assert_not_awaited()

    async def test_unload_cancels_import(self):
        self.bot.api.get_binding_list.return_value = [NS(nickname="N")]
        entered = asyncio.Event()

        async def pending(*args, **kwargs):
            entered.set()
            await asyncio.Event().wait()

        self.bot.history.fetch = pending
        await replies(self.bot.skland_login(event(), "dummy"))
        await asyncio.wait_for(entered.wait(), 2)
        await self.bot.terminate()
        self.assertFalse(self.bot._tasks)
        self.bot.context.send_message.assert_not_awaited()

    @unittest.skipUnless(os.getenv("SKLAND_SCREENSHOT_TEST"), "需已安装 Chromium")
    async def test_analysis_real_png(self):
        self.bot.view.table.load = AsyncMock()
        self.bot.api.get_ark_card = AsyncMock(return_value=None)
        self.bot.api.get_ef_gacha_content = AsyncMock(return_value=None)
        with patch.object(self.views.ef_gacha_pool_data, "load", AsyncMock()):
            for game, cmd in [
                ("arknights", self.bot.skland_arkgacha),
                ("endfield", self.bot.skland_endgacha),
            ]:
                binding = self.api.UserBinding(
                    game, game, "测试", "官服", "1", 1, "1", [{"roleId": "2", "serverId": "1"}]
                )
                row = {
                    "gachaTs": "1700000000000",
                    "pos": 1,
                    "seqId": 1,
                    "charId": "test",
                    "charName": "测试",
                    "poolId": "special_1",
                    "poolName": "测试池",
                    "rarity": 6,
                    "isNew": False,
                    "_pool_type": "Special",
                }
                self.bot.history.fetch = AsyncMock(return_value=[(binding, [row])])
                await replies(self.bot.skland_import(event()))
                self.bot.history.fetch.return_value = [(binding, [])]
                image = (await replies(cmd(event())))[-1]
                self.assertIsInstance(image, bytes, str(image)[:80])
                self.assertEqual(image[:4], b"\x89PNG")
                self.assertGreater(len(image), 5000)
