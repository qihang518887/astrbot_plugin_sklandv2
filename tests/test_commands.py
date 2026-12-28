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
        data_dir = Path(self.enterContext(tempfile.TemporaryDirectory(dir=self.temp.name)))
        self.enterContext(patch.object(self.main.StarTools, "get_data_dir", return_value=data_dir))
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
        self.bot.api.get_account_id = AsyncMock(return_value="101")
        self.bot.api.get_binding_list = AsyncMock(return_value=[])
        self.bot.api.get_ark_avatar = AsyncMock(return_value="")
        self.bot.api.do_full_sign_in = AsyncMock(return_value=([], ""))

    async def test_resources_permission_before_update(self):
        guest = event(group="group")
        guest.is_admin = lambda: False
        update = self.bot.resources.update = AsyncMock(return_value="已更新")
        self.assertEqual(await replies(self.bot.skland_resources(guest)), ["仅管理员可用"])
        update.assert_not_awaited()
        self.assertEqual(await replies(self.bot.skland_resources(event(), "ef")), ["已更新"])
        update.assert_awaited_once_with("ef")
        self.bot.api.get_authorization.assert_not_awaited()

    async def test_private_and_capacity_checks_before_scan(self):
        self.bot.config["max_users"] = 1
        self.bot.api.get_scan = AsyncMock()
        for launch in (self.bot.skland_qrcode, self.bot.skland_login):
            self.assertIn("私聊", (await replies(launch(event(group="g"))))[0])
            self.assertIn("限制", (await replies(launch(event("q"))))[0])
        self.bot.api.get_scan.assert_not_awaited()

    async def test_login_proxy_error_is_private_and_preserves_bindings(self):
        api = self.bot.api
        del api.get_authorization
        api.get_device_id = AsyncMock(return_value="device")
        before = copy.deepcopy(self.bot.db)
        with (
            patch.object(
                self.api.httpx,
                "AsyncClient",
                side_effect=self.api.httpx.InvalidURL("private_proxy"),
            ),
            patch.object(self.main.logger, "warning") as logs,
        ):
            for command in (
                self.bot.skland_qrcode(event("q")),
                self.bot.skland_login(event("q"), "private_token"),
            ):
                result = await replies(command)
                self.assertEqual(len(result), 1)
                self.assertIn("代理和证书", result[0])
                self.assertNotIn("private_", result[0])
            self.assertNotIn("private_", str(logs.call_args_list))
        self.assertEqual(before, self.bot.db)
        api.get_credential.assert_not_awaited()
        api.do_full_sign_in.assert_not_awaited()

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

    async def add_second(self):
        self.bot.config["max_users"] = 1
        self.bot.api.get_account_id.side_effect = ["202", "101"]
        text = (await replies(self.bot.skland_login(event(), "second")))[0]
        self.assertIn("当前账号 2", text)
        self.bot.api.get_account_id.side_effect = None
        return self.main.owner_of(event())

    async def test_account_refresh_switch_and_confirm(self):
        owner = await self.add_second()
        accounts = self.bot.accounts
        await replies(self.bot.skland_login(event(), "refreshed"))
        self.assertEqual((await accounts.require(owner))["token"], "refreshed")
        self.assertEqual((await accounts.require(owner, slot="2"))["token"], "second")
        self.assertEqual(len((await accounts.profile(owner))["accounts"]), 2)
        for e in (event(group="g"), event("other")):
            await replies(self.bot.skland_accounts(e, "2"))
            await replies(self.bot.skland_logout(e, "1", "确认"))
        self.assertEqual((await accounts.require(owner))["slot"], "1")
        await replies(self.bot.skland_accounts(event(), "2"))
        self.assertIn("多个", (await replies(self.bot.skland_logout(event())))[0])
        self.assertIn("确认", (await replies(self.bot.skland_logout(event(), "2")))[0])
        self.assertEqual((await accounts.require(owner))["slot"], "2")
        await replies(self.bot.skland_logout(event(), "2", "确认"))
        self.assertEqual((await accounts.require(owner))["slot"], "1")

    async def test_unverified_legacy_is_not_overwritten(self):
        self.bot.api.get_account_id.side_effect = ["202", self.main.LoginException("expired")]
        await replies(self.bot.skland_login(event(), "second"))
        listing = (await replies(self.bot.skland_accounts(event())))[0]
        self.assertIn("身份未核实", listing)
        self.assertNotIn("second", listing)
        self.assertEqual(
            (await self.bot.accounts.require(self.main.owner_of(event()), slot="1"))["token"],
            "fake",
        )

    async def test_defaults_and_temporary_roles(self):
        owner = await self.add_second()
        roles = [
            {"serverId": str(i), "roleId": str(i + 10), "nickname": f"role{i}"} for i in (1, 2)
        ]
        ak = self.api.UserBinding("arknights", "方舟", "N", "官服", "55", 1, "1")
        ef = self.api.UserBinding("endfield", "终末地", "E", "官服", "66", 2, "1", roles)
        self.bot.api.get_binding_list.return_value = [ak, ef]
        a, b, temp = "1:arknights:55:1:55", "2:endfield:66:2:12", "1:endfield:66:1:11"
        self.assertIn(b, (await replies(self.bot.skland_card(event())))[0])
        self.assertNotIn(b, (await replies(self.bot.skland_card(event(group="g"))))[0])
        for code in (a, b):
            self.assertIn("已设置", (await replies(self.bot.skland_default(event(), code)))[0])
        roles.reverse()
        self.bot.history.fetch = fetch = AsyncMock(return_value=[])
        await replies(self.bot.skland_arkgacha(event()))
        self.assertEqual(fetch.await_args.args[0], "fake")
        self.assertEqual(fetch.await_args.kwargs["bindings"], [ak])
        for choice, token, role in [(temp, "fake", "11"), ("", "second", "12")]:
            await replies(self.bot.skland_endgacha(event(), choice))
            self.assertEqual(fetch.await_args.args[0], token)
            (selected,) = fetch.await_args.kwargs["bindings"]
            self.assertEqual([r["roleId"] for r in selected.roles], [role])
        fetch.reset_mock()
        roles.pop(0)
        for choice in ("", a):
            self.assertIn(
                "角色不存在", (await replies(self.bot.skland_endgacha(event(), choice)))[-1]
            )
        fetch.assert_not_awaited()
        await replies(self.bot.skland_logout(event(), "2", "确认"))
        self.assertEqual((await self.bot.accounts.profile(owner))["defaults"], {"arknights": a})
        await replies(self.bot.skland_default(event(), "ak"))
        self.assertFalse((await self.bot.accounts.profile(owner))["defaults"])

    async def test_schedule_accounts_independently(self):
        owner = await self.add_second()
        sign = self.bot.api.do_full_sign_in
        sign.reset_mock()
        sign.side_effect = [self.main.LoginException("expired"), ([], "")]
        await replies(self.bot.skland_group(event(group="g")))
        await self.bot._auto_sign_all_users()
        self.assertEqual([c.args[0] for c in sign.await_args_list], ["fake", "second"])
        self.assertIn("共 2 个账号", self.bot.context.send_message.await_args.args[1])
        self.assertEqual((await self.bot.accounts.require(owner))["sign"]["state"], "无角色")

    async def test_concurrent_account_writes(self):
        owner = await self.add_second()
        accounts = self.bot.accounts
        stale = await accounts.prepare(event())
        await asyncio.gather(*(replies(self.bot.skland_sign(event(), n)) for n in ("1", "2")))
        self.assertTrue(
            all("sign" in u for u in (await accounts.profile(owner))["accounts"].values())
        )
        await accounts.logout(owner, "1", "确认")
        with self.assertRaises(self.main.BindingError):
            await accounts.bind(event(), "late", stale)
        self.assertEqual(list((await accounts.profile(owner))["accounts"]), ["2"])

    def card_fixtures(self):
        api = self.bot.api
        ak = self.api.UserBinding("arknights", "方舟", "博士", "官服", "55", 1, "1")
        ef = self.api.UserBinding(
            "endfield",
            "终末地",
            "管理员",
            "国服",
            "66",
            2,
            "1",
            [{"roleId": "11", "serverId": "1"}, {"roleId": "12", "serverId": "2"}],
        )
        api.get_binding_list.return_value = [ak, ef]
        api.get_ark_card = AsyncMock(
            return_value={
                "status": {"uid": "55", "level": 120, "ap": {"current": 0, "max": 135}},
                "building": {"tiredChars": []},
                "assistChars": [{"charId": "a", "level": 80}],
                "charInfoMap": {"a": {"name": "测试干员"}},
            }
        )
        api.get_endfield_card = AsyncMock(
            return_value={
                "base": {"roleId": "12", "level": 40, "worldLevel": 3},
                "dailyMission": {"dailyActivation": 60, "maxDailyActivation": 100},
                "chars": [
                    {
                        "charData": {"name": "测试角色"},
                        "weapon": {"weaponData": {"name": "测试武器"}},
                    }
                ],
            }
        )

    def war_fixture(self):
        self.card_fixtures()
        model = importlib.import_module(self.views.__package__ + ".schemas.endfield.war_echoes")
        group = {
            "name": "第一关",
            "star": 3,
            "plusTask": True,
            "normalDungeon": {"isPass": True, "name": "低难度"},
            "hardDungeon": {"isPass": True, "name": "中难度"},
            "cruelDungeon": {
                "isPass": True,
                "name": "高难度",
                "firstPassTs": "1700000000000",
                "recommendLevel": 80,
                "additionalChallengeTarget": "限时完成",
                "bestRecord": {
                    "passTs": "83.5",
                    "chars": [
                        {
                            "charId": "chr_a",
                            "level": 80,
                            "potentialLevel": 0,
                            "evolvePhase": 3,
                            "property": {"value": "灼热"},
                        },
                        {"charId": "chr_b", "level": 70},
                        {"level": 60},
                    ],
                },
            },
        }
        week = {
            "id": "7",
            "name": "第七轮",
            "stars": 9,
            "allPlusTasks": True,
            "startTs": "100",
            "endTs": "500",
            "dungeonGroups": [
                group,
                {"name": "第二关"},
                {"name": "第三关", "star": 0, "normalDungeon": {"isPass": False}},
            ],
        }
        data = model.WarEchoes.model_validate(
            {
                "seasons": [
                    {
                        "id": "45",
                        "name": "新赛季",
                        "startTs": "501",
                        "endTs": "4102444800",
                        "weeks": [{"id": "8", "name": "新轮换"}],
                    },
                    {
                        "id": "19",
                        "name": "旧赛季",
                        "startTs": "100",
                        "endTs": "500",
                        "stars": 7,
                        "weeks": [week],
                    },
                ],
                "achieves": [
                    {"star": 3, "firstPassTs": "1"},
                    {"star": 2, "firstPassTs": "2"},
                    {"star": 1, "firstPassTs": "0"},
                ],
            }
        )
        self.bot.api.get_war_echoes = AsyncMock(return_value=data)
        return data

    def test_nullable_war_and_display(self):
        model = importlib.import_module(self.views.__package__ + ".schemas.endfield.war_echoes")
        empty = model.WarEchoes.model_validate({"seasons": None, "achieves": None})
        with self.assertRaisesRegex(ValueError, "暂无"):
            empty.select_season()
        data = model.WarEchoes.model_validate({"seasons": [
            {"id": "1", "weeks": None},
            {"id": "2", "weeks": [{"id": "3", "dungeonGroups": None, "stars": 0}]},
        ]})
        with self.assertRaisesRegex(ValueError, "暂无轮换"):
            data.seasons[0].select_week()
        week = data.seasons[1].select_week()
        self.assertEqual(week.dungeonGroups, [])
        self.assertEqual(week.rating, "未评级")
        cards = importlib.import_module(self.views.__package__ + ".cards")
        profile = {"config": {"charIds": None}, "chars": [{"charData": {"name": "不应展示"}}]}
        title, lines = cards.endfield_team(profile, False, 1)
        self.assertIn("展示干员", title)
        self.assertIn("暂无匹配", lines[0])

    async def test_efwar_unknown_ratings_and_zero_stars(self):
        season = self.war_fixture().seasons[0]
        week = season.weeks[0]
        with patch.object(
            self.main.renderer, "render_html", AsyncMock(return_value=None)
        ) as render:
            for stars, rating, value in ((None, "—", "—"), (0, "未评级", "0"), (9, "S 或 S+", "9")):
                if stars is not None:
                    season.stars = week.stars = stars
                cmd = self.bot.skland_efwar(event(), "45", "8", "1:endfield:66:2:12")
                text = (await replies(cmd))[0]
                self.assertIn(f"赛季评级：{rating}", text)
                self.assertIn(f"轮换评级：{rating}", text)
                self.assertIn(f"轮换星数：{value}", text)
                self.assertIn(rating, render.await_args.args[0])
        for model in (type(season), type(week)):
            self.assertEqual(model(stars=None, allPlusTasks=True).rating, "—")
            for stars, rating in enumerate(("未评级", "D", "D", "C", "C", "B", "B", "A", "A", "S")):
                self.assertEqual(model(stars=stars, allPlusTasks=False).rating, rating)
            self.assertEqual(model(stars=9, allPlusTasks=True).rating, "S+")

    async def test_efwar_difficulty_progress(self):
        data = self.war_fixture()
        group = data.seasons[1].weeks[0].dungeonGroups[0]
        group.normalDungeon.firstPassTs = "1700000060"
        group.hardDungeon.isPass = False
        group.hardDungeon.firstPassTs = "1700000120"
        group.hardDungeon.additionalChallengeTarget = "保持满血"
        other = data.seasons[1].weeks[0].dungeonGroups[2]
        other.hardDungeon.recommendLevel = 65
        with patch.object(
            self.main.renderer, "render_html", AsyncMock(return_value=None)
        ) as render:
            cmd = self.bot.skland_efwar(event(), "19", "7", "1:endfield:66:2:12")
            text = (await replies(cmd))[0]
        for output in (text, render.await_args.args[0]):
            self.assertIn("普通 · 首通 2023-11-15 06:14", output)
            self.assertIn("困难 · 尚未通关", output)
            self.assertNotIn("06:15", output)
            self.assertIn("困难附加目标：保持满血", output)
            self.assertIn("残酷 · 首通 2023-11-15 06:13 · 推荐等级 80", output)
            self.assertIn("残酷附加目标：限时完成", output)
            self.assertIn("困难 · 通关状态未知 · 推荐等级 65", output)
            missing = output.split("第二关")[1].split("第三关")[0]
            self.assertIn("暂无通关记录", missing)
            self.assertNotIn("尚未通关", missing)
            self.assertNotIn("0 星", missing)
            self.assertIn("0 星", output)

    async def test_efwar_historical_team_uses_only_loaded_names(self):
        self.war_fixture()
        model = importlib.import_module(self.views.__package__ + ".schemas.endfield.gacha.base")
        pools = {
            name: model.EfGachaContentPool.model_validate(
                {
                    "pool_gacha_type": "char",
                    "all": [
                        {"id": "chr_a", "name": "甲", "rarity": 6},
                        {"id": "chr_b", "name": name, "rarity": 5},
                    ]
                }
            )
            for name in ("乙", "异名")
        }
        pools["weapon"] = model.EfGachaContentPool.model_validate(
            {"pool_gacha_type": "weapon", "all": [{"id": "chr_a", "name": "剑", "rarity": 6}]}
        )
        table = self.views.ef_gacha_pool_data
        with (
            patch.object(table, "pool_table", pools),
            patch.object(table, "load", AsyncMock()) as load,
            patch.object(self.main.renderer, "render_html", AsyncMock(return_value=None)) as render,
        ):
            cmd = self.bot.skland_efwar(event(), "19", "7", "1:endfield:66:2:12")
            text = (await replies(cmd))[0]
            for output in (text, render.await_args.args[0]):
                self.assertIn("甲 · 等级 80 · 精英 3 · 潜能 0 · 灼热", output)
                self.assertIn("chr_b · 等级 70", output)
                self.assertIn("队员3 · 等级 60", output)
                self.assertNotIn("异名", output)
                self.assertEqual(output.count("潜能"), 1)
            load.assert_not_awaited()
            self.bot.api.get_endfield_card.assert_not_awaited()
            self.bot.api.get_war_echoes.assert_awaited_once()

    async def test_efwar_relative_season_and_identity(self):
        await self.add_second()
        self.war_fixture()
        self.bot.config["show_player_name"] = False
        api = self.bot.api.get_war_echoes
        with patch.object(self.main.renderer, "render_html", AsyncMock(return_value=None)):
            result = (
                await replies(self.bot.skland_efwar(event(), "-1", "7", "1:endfield:66:2:12"))
            )[0]
            for word in [
                "旧赛季",
                "第七轮",
                "轮换评级：S+",
                "赛季评级：A",
                "金荣勋：1",
                "银荣勋：2",
                "铜荣勋：2",
                "高难度",
                "1分23秒",
                "最佳通关队伍",
                "chr_a · 等级 80",
                "尚未通关",
                "平台用户",
            ]:
                self.assertIn(word, result)
            for word in ["管理员", "低难度", "中难度", "Lv."]:
                self.assertNotIn(word, result)
            self.assertEqual([c.kwargs["season_id"] for c in api.await_args_list], [None, "19"])
            self.assertEqual(
                api.await_args.kwargs,
                {"user_id": "101", "role_id": "12", "server_id": "2", "season_id": "19"},
            )
            api.reset_mock()
            text = (
                await replies(self.bot.skland_efwar(event(), "45", "当前", "2:endfield:66:1:11"))
            )[0]
            self.assertIn("本轮暂无关卡记录", text)
            self.assertEqual(api.await_args.kwargs["season_id"], 45)
            self.assertEqual(api.await_args.kwargs["user_id"], "202")
            api.assert_awaited_once()

    async def test_efwar_period_labels(self):
        data = self.war_fixture()
        season = data.seasons[1]
        season.startTs, season.endTs = "1700000000000", "1700003600000"
        week = season.weeks[0]
        week.startTs, week.endTs = "1700000000", "1700000600"
        season.weeks.insert(
            0,
            week.model_copy(
                update={
                    "id": "9",
                    "startTs": "1700001800000",
                    "endTs": "1700003600000",
                }
            ),
        )
        data.seasons[0].endTs = "1699999999"
        war = importlib.import_module(self.views.__package__ + ".war")
        with (
            patch.object(war, "time", return_value=1700000601) as clock,
            patch.object(self.main.renderer, "render_html", AsyncMock(return_value=None)) as render,
        ):
            cmd = self.bot.skland_efwar(event(), "", "", "1:endfield:66:2:12")
            text = (await replies(cmd))[0]
            clock.assert_called_once()
            for output in (text, render.await_args.args[0]):
                self.assertIn("赛季进行中：2023-11-15 06:13 至 2023-11-15 07:13", output)
                self.assertIn("轮换已结束：2023-11-15 06:13 至 2023-11-15 06:23", output)
            for stamp, expected in (
                (1700000000, "进行中"),
                (1700000600, "进行中"),
                (1699999999, "未开始"),
            ):
                self.assertIn("轮换" + expected, war._period_line("轮换", week, stamp))
            self.assertEqual(season.select_week(now=1700001800).id, "9")
            for end in ("", "NaN", "1699999999"):
                week.endTs = end
                self.assertEqual(war._period_line("轮换", week, 1700000000), "轮换时间待确认")

    async def test_efwar_gap_relative_selection_and_wrong_detail(self):
        data = self.war_fixture()
        active, old = data.seasons
        active.endTs = "600"
        future = active.model_copy(update={"id": "90", "startTs": "800", "endTs": "900"})
        data.seasons.insert(0, future)
        week = old.weeks[0]
        old.weeks.insert(0, week.model_copy(update={"id": "12", "startTs": "800", "endTs": "900"}))
        self.assertIs(old.select_week(now=510), week)
        self.assertIs(data.select_season(now=50), old)
        self.assertIs(data.select_season(now=700), active)
        self.assertIs(data.select_season(now=800), future)
        self.assertIs(data.select_season(-1, now=700), old)
        self.assertIs(data.select_season(now=999), future)
        undated = future.model_copy(update={"id": "91", "startTs": "", "endTs": ""})
        data.seasons.append(undated)
        self.assertIs(data.select_season(91, now=50), undated)
        self.assertIs(data.select_season(now=50), old)
        with self.assertRaisesRegex(ValueError, "最多可回溯 1"):
            data.select_season(-2, now=700)
        api = self.bot.api.get_war_echoes
        api.side_effect = [data, data.model_copy(update={"seasons": [active]})]
        with (
            patch(self.views.__package__ + ".war.time", return_value=700),
            patch.object(self.main.renderer, "render_html", AsyncMock()) as render,
        ):
            result = await replies(self.bot.skland_efwar(event(), "-1", "", "1:endfield:66:2:12"))
            self.assertIn("未找到战争回响赛季 19", result[0])
            self.assertEqual([c.kwargs["season_id"] for c in api.await_args_list], [None, "19"])
            render.assert_not_awaited()

    async def test_efwar_ambiguous_periods_require_explicit_id(self):
        data = self.war_fixture()
        active, old = data.seasons
        duplicate = old.model_copy(update={"id": "81"})
        api = self.bot.api.get_war_echoes
        with (
            patch(self.views.__package__ + ".war.time", return_value=600),
            patch.object(self.main.renderer, "render_html", AsyncMock()) as render,
        ):
            for seasons in ([active, old, duplicate], [duplicate, old, active]):
                data.seasons = seasons
                self.assertIs(data.select_season(now=600), active)
                self.assertIs(data.select_season(19), old)
                api.reset_mock()
                result = await replies(
                    self.bot.skland_efwar(event(), "-1", "", "1:endfield:66:2:12")
                )
                self.assertIn("请指定赛季 ID：19、81", result[0])
                api.assert_awaited_once()
            render.assert_not_awaited()
        data.seasons = [old, active, active.model_copy(update={"id": "82"})]
        with self.assertRaisesRegex(ValueError, "请指定赛季 ID"):
            data.select_season(-2, now=600)
        week = old.weeks[0]
        week.startTs = ""
        self.assertIs(old.select_week(), week)
        old.weeks.append(week.model_copy(update={"id": "18", "startTs": "NaN"}))
        with self.assertRaisesRegex(ValueError, "请指定轮换 ID"):
            old.select_week()
        self.assertIs(old.select_week(7), week)
        old.weeks.pop()
        week.id = " "
        with self.assertRaisesRegex(ValueError, "轮换 ID 缺失"):
            old.select_week()

    async def test_efwar_ambiguous_ids(self):
        data = self.war_fixture()
        old = data.seasons[1]
        old.weeks.append(old.weeks[0].model_copy())
        with self.assertRaisesRegex(ValueError, "轮换 ID 重复"):
            old.select_week(7)
        data.seasons.append(old.model_copy())
        with self.assertRaisesRegex(ValueError, "赛季 ID 重复"):
            data.select_season(-1, now=600)
        data.seasons.pop()
        old.id = "-1"
        await replies(self.bot.skland_efwar(event(), "-1", "", "1:endfield:66:2:12"))
        self.bot.api.get_war_echoes.assert_awaited_once()

    async def test_efwar_unbind_before_second_request(self):
        data = self.war_fixture()

        async def remove(*args, **kwargs):
            await replies(self.bot.skland_logout(event(), "1", "确认"))
            return data

        self.bot.api.get_war_echoes.side_effect = remove
        result = await replies(self.bot.skland_efwar(event(), "-1", "7", "1:endfield:66:2:12"))
        self.assertIn("登录", result[0])
        self.bot.api.get_war_echoes.assert_awaited_once()

    async def test_efwar_validation_and_ranges(self):
        data = self.war_fixture()

        async def ask(s, w):
            return (await replies(self.bot.skland_efwar(event(), s, w, "1:endfield:66:2:12")))[0]

        for s, w in [("0", ""), ("-", ""), ("abc", ""), ("当前", "-1")]:
            self.assertIn("正整数", await ask(s, w))
        self.bot.api.get_war_echoes.assert_not_awaited()
        self.assertIn("最多可回溯 1", await ask("-2", ""))
        self.bot.api.get_war_echoes.assert_awaited_once()
        self.assertIn("可选赛季", await ask("99", ""))
        self.assertIn("可选轮换", await ask("19", "8"))
        data.seasons[0].weeks.clear()
        self.assertIn("暂无轮换", await ask("", ""))
        data.seasons.clear()
        self.assertIn("暂无战争回响赛季", await ask("", ""))

    @unittest.skipUnless(os.getenv("SKLAND_SCREENSHOT_TEST"), "需已安装 Chromium")
    async def test_efwar_png(self):
        self.war_fixture()
        image = (await replies(self.bot.skland_efwar(event(), "19", "7", "1:endfield:66:2:12")))[0]
        self.assertEqual(image[:4], b"\x89PNG")

    async def test_channel_private_role_and_pagination(self):
        self.card_fixtures()
        api = self.bot.api
        httpx = self.api.httpx
        api.get_grant_code = AsyncMock(return_value="grant")
        api.get_role_token = AsyncMock(return_value="role")
        before = copy.deepcopy(self.bot.db)
        command = self.bot.skland_channel
        self.assertIn("私聊", (await replies(command(event(group="g"))))[0])
        self.assertIn("参数示例", (await replies(command(event(), "页0")))[0])
        self.assertIn("20 页", (await replies(command(event(), "161")))[0])
        api.get_authorization.assert_not_awaited()
        await replies(command(event(), "页1", "1:arknights:99:1:99"))
        api.get_grant_code.assert_not_awaited()
        calls = []

        def respond(req):
            calls.append(req)
            if req.method == "POST":
                self.assertTrue(req.url.path.endswith("/auth/token"))
                self.assertNotIn("authorization", req.headers)
                data = {"accessToken": "test_bearer"}
            else:
                self.assertEqual(req.headers["authorization"], "Bearer test_bearer")
                self.assertEqual(req.url.params["category"], "favorites")
                self.assertEqual(req.url.params["limit"], "8")
                first = "cursor" not in req.url.params
                data = {
                    "posts": [
                        {
                            "author": {"name": "通讯员"},
                            "content": "第一条" if first else "第二条",
                            "likedBy": [{"name": "private_marker"}],
                        }
                    ],
                    "hasMore": first,
                    "nextCursor": "opaque",
                }
            return httpx.Response(200, json={"code": 0, "data": data})

        client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
        with (
            patch.object(httpx, "AsyncClient", return_value=client),
            patch.object(self.main.channel.ChannelCard, "image", AsyncMock(return_value=None)),
        ):
            text = (await replies(command(event(), "赞2", "1:arknights:55:1:55")))[0]
        self.assertIn("#2", text)
        self.assertIn("第二条", text)
        self.assertNotIn("第一条", text)
        self.assertNotIn("private_marker", text)
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[-1].url.params["cursor"], "opaque")
        self.assertTrue(client.is_closed)
        api.get_role_token.assert_awaited_once_with("55", "grant")
        self.assertEqual(before, self.bot.db)

    async def test_channel_bad_responses(self):
        ch = self.main.channel
        httpx = self.api.httpx
        api = self.bot.api
        api.get_grant_code = AsyncMock(return_value="grant")
        api.get_role_token = AsyncMock(return_value="role")
        query = ch.Query.parse("页3")
        for response, error in [
            ({"code": 1001}, ch.LoginException),
            ({"code": 0, "data": {"posts": [], "hasMore": True}}, ch.RequestException),
            (
                {"code": 0, "data": {"posts": [], "hasMore": True, "nextCursor": "repeat"}},
                ch.RequestException,
            ),
            ({"code": 0, "data": {"posts": [], "hasMore": False}}, ch.BindingError),
            ({"code": 0, "data": {"posts": None, "hasMore": False}}, ch.BindingError),
            ({"code": 0, "data": {"posts": None, "hasMore": True}}, ch.RequestException),
            ({"code": 0, "data": {"posts": [], "hasMore": "false"}}, ch.RequestException),
        ]:

            def respond(req, payload=response):
                if req.method == "POST":
                    return httpx.Response(200, json={"code": 0, "data": {"accessToken": "bearer"}})
                return httpx.Response(200, json=payload)

            client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
            with patch.object(httpx, "AsyncClient", return_value=client), self.assertRaises(error):
                await query.load(api, "dummy", "55")

    @unittest.skipUnless(os.getenv("SKLAND_SCREENSHOT_TEST"), "需已安装 Chromium")
    async def test_channel_png(self):
        ch = self.main.channel
        card = ch.Query.parse("").card(
            ([(1, ch.Post(title="值班记录", content="<测试>" * 60))], True)
        )
        self.assertIn("下一页", card.text())
        self.assertEqual((await card.image())[:4], b"\x89PNG")

    def garrison_fixture(self):
        self.card_fixtures()
        api = self.bot.api
        api.get_garrison_resources = AsyncMock(
            return_value={
                "resources": [
                    {
                        "versionInfo": {"activityId": "act", "versionId": v},
                        "bandInfo": {"x": {"name": v + "策略"}},
                    }
                    for v in ("新", "旧")
                ]
            }
        )
        record = {
            "id": "a",
            "activityId": "act",
            "versionId": "旧",
            "bandId": "x",
            "mode": "测试",
            "gameStartTs": 10,
            "gameEndTs": 70,
            "completeState": 1,
            "trophyBefore": 10,
            "trophyAfter": 9,
            "acBossInfo": [{"isHidden": True, "isKilled": True}, {"isHidden": True}],
            "chessSquad": [{"chessInfo": {"charName": "队员"}}],
        }
        history = {
            "records": [dict(record, id=str(i)) for i in range(5)],
            "favourRecords": [dict(record, versionId="未知")],
        }
        api.get_garrison = AsyncMock(
            return_value={"history": history, "career": {"totalTrophyCnt": 0}}
        )
        return history

    async def test_garrison_nullable_history(self):
        await self.add_second()
        history = self.garrison_fixture()
        data = self.bot.api.get_garrison.return_value

        async def ask(action):
            return (await replies(self.bot.skland_garrison(event(), action, "1:arknights:55:1:55")))[0]

        with patch.object(self.main.renderer, "render_html", AsyncMock(return_value=None)):
            self.assertIn("本期已归档：5", await ask("最近"))
            data["history"] = None
            text = await ask("最近")
            for value in ("生涯奖杯：0", "本期已归档：5", "暂无最近"):
                self.assertIn(value, text)
            del data["history"]
            self.assertIn("暂无收藏", await ask("收藏"))
            data["history"] = dict(history, favourRecords=[None])
            self.assertIn("旧策略", await ask("最近"))
            self.assertIn("失败", await ask("收藏"))
            data["history"] = dict(history, records=[None])
            self.assertIn("队员", await ask("收藏1"))
            data["history"] = []
            self.assertIn("失败", await ask("最近"))

    async def test_garrison_batch_pages(self):
        history = self.garrison_fixture()
        api = self.bot.api
        for action in ("全部", "收藏全部"):
            denied = await replies(self.bot.skland_garrison(event(group="g"), action))
            self.assertIn("私聊", denied[0])
        api.get_garrison_resources.assert_not_awaited()
        with patch.object(self.main.renderer, "render_html", AsyncMock(return_value=None)):
            pages = await replies(self.bot.skland_garrison(event(), "全部", "1:arknights:55:1:55"))
            api.get_garrison_resources.assert_awaited_once()
            api.get_garrison.assert_awaited_once()
            self.assertEqual(len(pages), 2)
            self.assertIn("最近 1/2", pages[0])
            self.assertIn("本期偏好", pages[0])
            self.assertNotIn("#5", pages[0])
            self.assertIn("最近 2/2", pages[1])
            self.assertIn("#5", pages[1])
            self.assertNotIn("本期偏好", pages[1])
            history["favourRecords"] = [
                dict(history["favourRecords"][0], id=f"f{i}") for i in range(21)
            ]
            pages = await replies(self.bot.skland_garrison(event(), "收藏全部"))
            self.assertEqual(len(pages), 5)
            self.assertIn("收藏 5/6", pages[-1])
            self.assertIn("#20", pages[-1])
            self.assertNotIn("#21", pages[-1])
            self.assertIn("/sklandgarrison 收藏页6", pages[-1])
            self.assertIn("本期已归档：5", pages[-1])
            history["favourRecords"] = []
            pages = await replies(self.bot.skland_garrison(event(), "收藏全部"))
            self.assertEqual(len(pages), 1)
            self.assertIn("暂无收藏战绩", pages[0])

    async def test_garrison_batch_stops_after_unbind(self):
        self.garrison_fixture()
        with patch.object(
            self.main.renderer, "render_html", AsyncMock(return_value=None)
        ) as render:
            stream = self.bot.skland_garrison(event(), "全部")
            self.assertIn("最近 1/2", await anext(stream))
            await replies(self.bot.skland_logout(event(), "1", "确认"))
            rest = await replies(stream)
            self.assertEqual(len(rest), 1)
            self.assertIn("登录", rest[0])
            render.assert_awaited_once()

    async def test_garrison_view_and_archive(self):
        await self.add_second()
        h = self.garrison_fixture()
        self.bot.config["show_player_name"] = False

        async def ask(action):
            return (
                await replies(self.bot.skland_garrison(event(), action, "1:arknights:55:1:55"))
            )[0]

        with patch.object(self.main.renderer, "render_html", AsyncMock(return_value=None)):
            text = await ask("页2")
            self.bot.api.get_garrison.assert_awaited_once_with(
                self.bot.api.get_credential.return_value, "55", "act"
            )
            self.bot.api.get_authorization.assert_awaited_with("fake")
            for word in (
                "#5",
                "旧策略",
                "本期已归档：5",
                "归档用时：00:05:00",
                "领袖/其中隐秘：5/5",
                "生涯奖杯：0",
                "平台用户",
            ):
                self.assertIn(word, text)
            for word in ("#4", "新策略", "博士"):
                self.assertNotIn(word, text)
            text = await ask("收藏1")
            self.assertIn("策略 x", text)
            self.assertIn("队员", text)
            self.assertIn("-1", text)
            self.assertIn("范围", await ask("收藏2"))
            self.assertIn("共 2 页", await ask("页3"))
            h["records"] = [dict(h["records"][0], gameEndTs=1)]
            text = await ask("1")
            self.assertIn("本期已归档：5", text)
            self.assertIn("归档用时：—", text)
            h["favourRecords"] = []
            self.assertIn("暂无收藏", await ask("收藏"))
            h["records"] = [None]
            self.assertIn("失败", await ask("最近"))
            self.bot.api.get_garrison.reset_mock()
            self.bot.api.get_garrison_resources.return_value = {"resources": []}
            self.assertIn("失败", await ask("最近"))
            self.bot.api.get_garrison.assert_not_awaited()

    def test_garrison_archive_scope(self):
        g = self.main.garrison
        path = self.bot.history.path.with_name("scope.sqlite3")
        record = g.Match(id="same", activityId="a", gameStartTs=10, gameEndTs=30)
        totals, rows = g.archive(path, "u", "r", "a", [record, record], overview=True)
        self.assertEqual(totals, (1, 20, 0, 0))
        self.assertEqual(len(rows), 1)
        for scope in [("u", "r", "b"), ("other", "r", "a"), ("u", "other", "a")]:
            self.assertEqual(
                g.archive(path, *scope, [], overview=True), ((0, None, None, None), [])
            )
        self.assertEqual(
            g.archive(path, "u", "r", "b", [record], overview=True), ((0, None, None, None), [])
        )

    def test_garrison_legacy_upgrade(self):
        import sqlite3
        from contextlib import closing

        g = self.main.garrison
        path = self.bot.history.path.with_name("legacy-garrison.sqlite3")
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("""CREATE TABLE matches(owner TEXT, role TEXT, activity TEXT, match_id TEXT,
                seconds INTEGER,bosses INTEGER,hidden INTEGER,PRIMARY KEY(owner,role,activity,match_id)) WITHOUT ROWID""")
            db.execute("INSERT INTO matches VALUES ('u','r','a','old',10,2,1)")

        def merge(*records):
            return g.archive(path, "u", "r", "a", records, overview=True)

        self.assertEqual(merge(), ((1, 10, 2, 1), []))
        recent = g.Match(id="new", gameStartTs=1, gameEndTs=21, bandId="x", completeState=1)
        totals, rows = merge(recent, recent)
        self.assertEqual(totals, (2, 30, 2, 1))
        self.assertEqual(len(rows), 1)
        self.assertIn("100.0%", g.preferences(rows, "a", {})[0][1][0])
        old = g.Match(id="old", bandId="x", completeState=0)
        _, rows = merge(old)
        self.assertEqual(len(rows), 2)
        self.assertIn("50.0%", g.preferences(rows, "a", {})[0][1][0])
        old.completeState = 1
        _, rows = merge(old)
        self.assertIn("2 局 · 2 胜", g.preferences(rows, "a", {})[0][1][0])

    async def test_garrison_preferences(self):
        history = self.garrison_fixture()
        first = history["records"][0]
        first["completeState"] = 0
        first["bondInfo"] = [
            {"bondId": "zero", "activate": 1, "layer": 0},
            {"bondId": "dup", "activate": 1, "layer": 3},
            {"bondId": "dup", "activate": 1, "layer": 1},
            {"bondId": "inactive", "activate": 0, "layer": 6},
        ]
        history["records"][1]["bondInfo"] = [{"bondId": "dup", "activate": 1, "layer": 2}]
        history["favourRecords"][0]["bandId"] = "favorite"
        with patch.object(self.main.renderer, "render_html", AsyncMock(return_value=None)):
            for action in ("最近", "收藏"):
                text = (await replies(self.bot.skland_garrison(event(), action)))[0]
                for word in (
                    "已采集 5/5",
                    "旧策略 · 5 局 · 4 胜 · 胜率 80.0%",
                    "dup · 2 局 · 最高 3 层",
                    "zero · 1 局 · 最高 0 层",
                ):
                    self.assertIn(word, text)
                self.assertNotIn("inactive", text)
                self.assertNotIn("favorite · 1 局", text)
            self.assertNotIn(
                "常用策略", (await replies(self.bot.skland_garrison(event(), "页2")))[0]
            )

    @unittest.skipUnless(os.getenv("SKLAND_SCREENSHOT_TEST"), "需已安装 Chromium")
    async def test_garrison_png(self):
        self.garrison_fixture()
        for action in ("最近", "收藏1"):
            image = (await replies(self.bot.skland_garrison(event(), action)))[0]
            self.assertEqual(image[:4], b"\x89PNG")

    def roster_fixture(self):
        self.card_fixtures()
        data = self.bot.api.get_ark_card.return_value
        data["chars"] = [
            {
                "charId": f"char_{i:02}",
                "level": 50,
                "evolvePhase": i % 3,
                "potentialRank": i % 6,
                "gainTime": i,
                "favorPercent": 0,
                "skills": [{"specializeLevel": 3 if i == 2 else 0}],
            }
            for i in range(17)
        ]
        data["charInfoMap"] = {f"char_{i:02}": {"name": f"干员{i:02}"} for i in range(16)}
        return data

    async def test_unowned_candidates_and_incomplete_records(self):
        from importlib import import_module

        parse = import_module(self.main.__package__ + ".catalog").parse
        data = self.roster_fixture()
        data["status"]["charCnt"] = 2
        data["chars"] = [{"charId": "char_owned"}, {"charId": "char_form"}]
        item = {"name": "持有者", "rarity": 5, "profession": "WARRIOR", "isNotObtainable": False}
        entries = parse(
            {
                "char_owned": item,
                "char_base": {**item, "name": "本体"},
                "char_new": {**item, "name": "候选甲"},
                "char_unknown": {k: v for k, v in item.items() if k != "isNotObtainable"},
                "char_hidden": {**item, "isNotObtainable": True},
                **{
                    f"char_extra{i:02}": {**item, "rarity": 4, "name": f"候选{i:02}"}
                    for i in range(16)
                },
            }
        )
        entries.update(
            parse(
                {
                    "infos": {"char_base": {"tmplIds": ["char_form", "char_other"]}},
                    "patchChars": {"char_form": item, "char_other": item},
                },
                patch=True,
            )
        )
        self.bot.resources.catalog.load = AsyncMock(return_value=entries)

        async def ask(term="未持有", page="1"):
            return (await replies(self.bot.skland_box(event(), term, page)))[0]

        for conflict in ("获取", "满潜", "精2", "练度"):
            self.assertIn("不能", await ask("未持有," + conflict))
        self.bot.api.get_ark_card.assert_not_awaited()
        with patch.object(self.main.renderer, "render_html", AsyncMock(return_value=None)):
            text = await ask("未持有,六星,近卫")
            self.assertIn("符合：1", text)
            self.assertIn("候选甲", text)
            self.assertNotIn("本体", text)
            self.assertNotIn("持有者", text)
            self.assertNotIn("潜能", text)
            self.assertIn("#17 候选15", await ask(page="2"))
            self.assertIn("没有符合", await ask("未持有,医疗"))
            for count in (None, True, 1, 3):
                data["status"]["charCnt"] = count
                self.assertIn("无法可靠判断", await ask())
            data["status"]["charCnt"] = 2
            for key in ("char_owned", "char_absent", " ", None):
                data["chars"][1]["charId"] = key
                self.assertIn("无法可靠判断", await ask())

    async def test_gender_race_and_unknown_filters(self):
        data = self.roster_fixture()
        data["chars"] = data["chars"][:4]
        module = importlib.import_module(self.main.__package__ + ".catalog")
        entries = {
            f"char_{i:02}": module.Entry(
                "甲",
                6,
                "近卫",
                branch="lord",
                gender=module.gender(sex),
                races=module.races(race),
                obtainable=True,
                base_id=f"char_{i:02}",
            )
            for i, (sex, race) in enumerate(
                [
                    ("female", "萨卡兹/菲林"),
                    ("男", "不明"),
                    ("女士", "不公开"),
                    ("", ""),
                    ("女", "萨卡兹"),
                ]
            )
        }
        data["status"]["charCnt"] = 4
        catalog = self.bot.resources.catalog
        catalog.load = AsyncMock(return_value=entries)

        async def ask(term):
            return (await replies(self.bot.skland_box(event(), term)))[0]

        with patch.object(
            self.main.renderer, "render_html", AsyncMock(return_value=None)
        ) as capture:
            text = await ask("六星,女,种族：菲林,种族:黎博利")
            catalog.load.assert_awaited_once_with(
                branches=False, gender=True, race=True, factions=False, release=False
            )
            for value in (text, capture.await_args.args[0]):
                self.assertIn("干员00", value)
                self.assertIn("萨卡兹", value)
                self.assertNotIn("干员01", value)
            self.assertIn("资料不足，未参与筛选：1", text)
            self.assertIn("干员01", await ask("男性,未知"))
            self.assertIn("干员02", await ask("女性,不公开"))
            self.assertIn("无法判断", await ask("其他"))
            self.assertIn("当前档案未列出", await ask("未持有,女,种族:萨卡兹"))
            self.assertIn("筛选示例", await ask("种族:"))

    async def test_tag_groups_forms_unknown_and_unowned(self):
        data = self.roster_fixture()
        data["chars"] = data["chars"][:6]
        data["status"]["charCnt"] = 6
        module = importlib.import_module(self.main.__package__ + ".catalog")
        item = {
            "name": "甲",
            "rarity": 5,
            "profession": "WARRIOR",
            "position": "MELEE",
            "isNotObtainable": False,
        }
        entries = module.parse(
            {
                f"char_{i:02}": dict(item, tagList=tags)
                for i, tags in enumerate(
                    [["输出", "生存 ", "输出"], ["输出"], None, [], "输出", ["生存"], ["治疗"]]
                )
            }
        )
        entries.update(
            module.parse(
                {
                    "infos": {"char_00": {"tmplIds": ["char_05"]}},
                    "patchChars": {"char_05": dict(item, tagList=["治疗"], position="RANGED")},
                },
                patch=True,
            )
        )
        catalog = self.bot.resources.catalog
        catalog.load = AsyncMock(return_value=entries)

        async def ask(term):
            return (await replies(self.bot.skland_box(event(), term)))[0]

        with patch.object(
            self.main.renderer, "render_html", AsyncMock(return_value=None)
        ) as capture:
            text = await ask("近战,标签：输出+生存,标签:治疗")
            self.assertFalse(any(catalog.load.await_args.kwargs.values()))
            for content in (text, capture.await_args.args[0]):
                self.assertIn("干员00", content)
                self.assertIn("生存/输出", content)
                self.assertNotIn("干员01", content)
                self.assertNotIn("干员05", content)
            self.assertIn("资料不足，未参与筛选：2", text)
            text = await ask("标签:输出,标签:治疗")
            self.assertIn("干员01", text)
            self.assertIn("干员05", text)
            self.assertIn("当前档案未列出", await ask("未持有,标签:治疗"))
            self.assertIn("标签示例", await ask("标签:输出++治疗"))

    async def test_release_order_owned_missing_and_unknown(self):
        data = self.roster_fixture()
        data["status"]["charCnt"] = len(data["chars"])
        module = importlib.import_module(self.main.__package__ + ".catalog")
        catalog = self.bot.resources.catalog
        entries = {
            f"char_{i:02}": module.Entry(
                f"候选{i}", 6, "近卫", base_id=f"char_{i:02}", obtainable=True, release=i - 1
            )
            for i in range(19)
        }
        catalog.load = AsyncMock(return_value=entries)

        async def ask(term, page="1"):
            return (await replies(self.bot.skland_box(event(), term, page)))[0]

        with patch.object(
            self.main.renderer, "render_html", AsyncMock(return_value=None)
        ) as capture:
            text = await ask("实装")
            self.assertTrue(catalog.load.await_args.kwargs["release"])
            for rendered in (text, capture.await_args.args[0]):
                self.assertIn("#1 候选16", rendered)
            self.assertIn("实装顺序未知", await ask("实装", "2"))
            self.assertIn("实装顺序不可用", await ask("名:干员00,实装"))
            self.assertIn("#1 候选18", await ask("未持有,实装"))
            self.assertIn("#1 候选17", await ask("未持有"))
            del entries["char_01"]
            self.assertIn("#17 干员01", await ask("实装", "2"))
            self.assertIn("筛选示例", await ask("实装,获取"))

    async def test_faction_filter_by_name_and_code(self):
        data = self.roster_fixture()
        data["chars"] = data["chars"][:3]
        data["status"]["charCnt"] = 3
        module = importlib.import_module(self.main.__package__ + ".catalog")
        catalog = self.bot.resources.catalog
        catalog.load = AsyncMock(
            return_value={
                f"char_{i:02}": module.Entry(
                    "甲",
                    6,
                    "近卫",
                    obtainable=True,
                    base_id=f"char_{i:02}",
                    power_ids=ids,
                    power_names=names,
                )
                for i, (ids, names) in enumerate(
                    [
                        (("a", "b", "c"), ("炎", "罗德岛", "作战组")),
                        (("d",), ("龙门",)),
                        (("x",), ("",)),
                        (("b",), ("罗德岛",)),
                    ]
                )
            }
        )

        async def ask(term):
            return (await replies(self.bot.skland_box(event(), term)))[0]

        with patch.object(
            self.main.renderer, "render_html", AsyncMock(return_value=None)
        ) as capture:
            text = await ask("六星,势力:作战组,势力：龙门")
            self.assertTrue(catalog.load.await_args.kwargs["factions"])
            for content in (text, capture.await_args.args[0]):
                self.assertIn("炎/罗德岛/作战组", content)
                self.assertIn("干员01", content)
                self.assertNotIn("干员02", content)
            self.assertIn("资料不足，未参与筛选：1", text)
            self.assertIn("干员02", await ask("势力:X"))
            self.assertFalse(catalog.load.await_args.kwargs["factions"])
            self.assertIn("当前档案未列出", await ask("未持有,势力:罗德岛"))
            self.assertIn("筛选示例", await ask("势力:"))

    async def test_position_and_branch_filters(self):
        data = self.roster_fixture()
        data["chars"] = data["chars"][:4]
        catalog = self.bot.resources.catalog
        catalog.load = AsyncMock(
            return_value={
                "char_00": NS(
                    name="甲",
                    stars=6,
                    profession="近卫",
                    position="近战位",
                    branch="lord",
                    branch_name="领主",
                ),
                "char_01": NS(
                    name="乙",
                    stars=6,
                    profession="术师",
                    position="远程位",
                    branch="caster",
                    branch_name="",
                ),
                "char_02": NS(
                    name="丙",
                    stars=5,
                    profession="近卫",
                    position="",
                    branch="lord",
                    branch_name="领主",
                ),
                "char_03": NS(
                    name="丁",
                    stars=6,
                    profession="近卫",
                    position="近战位",
                    branch="",
                    branch_name="",
                ),
            }
        )

        async def ask(term):
            return (await replies(self.bot.skland_box(event(), term)))[0]

        with patch.object(self.main.renderer, "render_html", AsyncMock(return_value=None)):
            text = await ask("六星,近战,分支:领主")
            catalog.load.assert_awaited_with(
                branches=True, gender=False, race=False, factions=False, release=False
            )
            self.assertIn("干员00 · 6★ 近卫 · 近战位 · 领主", text)
            self.assertIn("资料不足，未参与筛选：1", text)
            self.assertNotIn("干员01", text)
            text = await ask("远程位,分支：CASTER")
            catalog.load.assert_awaited_with(
                branches=False, gender=False, race=False, factions=False, release=False
            )
            self.assertIn("干员01", text)
            self.assertNotIn("资料不足", text)
            self.assertIn("无法判断", await ask("远程,分支:领主"))
            self.assertIn("筛选示例", await ask("分支:"))

    async def test_roster_catalog_filter(self):
        self.roster_fixture()
        parse = self.main.roster.Query.parse
        for term, expected in [
            ("六星", {6}),
            ("6★", {6}),
            ("四-6星", {4, 5, 6}),
            ("1星,五星", {1, 5}),
        ]:
            self.assertEqual(parse(term, "1").stars, expected)
        for term in ("六-四星", "六五星", "7星", "0★", "6"):
            with self.assertRaises(self.main.BindingError):
                parse(term, "1")
        catalog = self.bot.resources.catalog
        catalog.load = AsyncMock(return_value={})

        async def ask(term):
            return (await replies(self.bot.skland_box(event(), term)))[0]

        with patch.object(self.main.renderer, "render_html", AsyncMock(return_value=None)):
            self.assertIn("干员02", await ask("精2"))
            catalog.load.assert_not_awaited()
            self.assertIn("目录不可用", await ask("六星"))
            catalog.load.return_value = {
                "char_02": NS(name="A", stars=6, profession="近卫"),
                "char_05": NS(name="B", stars=5, profession="先锋"),
                "char_08": NS(name="C", stars=6, profession="医疗"),
                "char_16": NS(name="补充名称", stars=5, profession="近卫"),
            }
            text = await ask("五-六星,近卫,先锋,精2")
            self.assertIn("干员02 · 6★ 近卫", text)
            self.assertIn("干员05 · 5★ 先锋", text)
            self.assertNotIn("干员08", text)
            self.assertNotIn("补充名称", text)
            self.assertIn("资料不足，未参与筛选：2", text)
            self.assertIn("无法判断", await ask("一星"))
            self.assertIn("补充名称", await ask("近卫,名:补充"))

    async def test_roster_potential_ranges(self):
        self.roster_fixture()

        async def ask(query):
            return (await replies(self.bot.skland_box(event(), query, "1", "1:arknights:55:1:55")))[
                0
            ]

        for invalid in ("潜6-3", "潜能0-5", "潜3-7", "潜2-", "潜3-4-5"):
            self.assertIn("潜3-6", await ask(invalid))
        self.assertIn("未持有不能", await ask("未持有,潜3-6"))
        self.bot.api.get_ark_card.assert_not_awaited()
        with patch.object(
            self.main.renderer, "render_html", AsyncMock(return_value=None)
        ) as render:
            result = await ask("潜能3-5，潜5-6,满潜,获取")
            self.assertIn("符合：11", result)
            for output in (result, render.await_args.args[0]):
                self.assertIn("char_16", output)
                self.assertIn("干员02", output)
                self.assertIn("干员05", output)
                self.assertNotIn("干员01", output)
            self.assertEqual(await ask("精2,潜3-6"), await ask("精2,潜3,潜4,潜5,满潜"))
            self.assertEqual(await ask("潜能1-1"), await ask("潜1"))

    async def test_roster_query(self):
        await self.add_second()
        data = self.roster_fixture()
        self.bot.config["show_player_name"] = False

        async def ask(query="", page="1"):
            return (
                await replies(self.bot.skland_box(event(), query, page, "1:arknights:55:1:55"))
            )[0]

        for query, page in [
            ("精3", "1"),
            ("潜0", "1"),
            ("名:", "1"),
            ("练度,获取", "1"),
            ("全部", "0"),
        ]:
            self.assertNotIn("持有", await ask(query, page))
        self.bot.api.get_ark_card.assert_not_awaited()
        with patch.object(self.main.renderer, "render_html", AsyncMock(return_value=None)):
            text = await ask()
            self.bot.api.get_ark_card.assert_awaited_once_with(
                self.bot.api.get_credential.return_value, "55"
            )
            self.bot.api.get_authorization.assert_awaited_with("fake")
            self.assertIn("#1 干员02", text)
            self.assertIn("信赖 0%", text)
            self.assertIn("平台用户", text)
            self.assertNotIn("博士", text)
            self.assertIn("#1 char_16", await ask("获取"))
            self.assertIn("#17 干员00", await ask("获取", "2"))
            self.assertIn("共 2 页", await ask("全部", "3"))
            text = await ask("精1，精2,潜1,满潜,获取")
            self.assertIn("符合：2", text)
            self.assertIn("#1 干员11", text)
            self.assertIn("#2 干员05", text)
            self.assertIn("潜能 6", text)
            self.assertIn("潜能 1", await ask("名:干员00"))
            self.assertIn("没有符合", await ask("名:不存在"))
            data["status"]["uid"] = "99"
            self.assertIn("失败", await ask())
            data["status"]["uid"] = "55"
            data["chars"] = [None]
            self.assertIn("失败", await ask())
            data["chars"] = []
            self.assertIn("暂无", await ask())

    @unittest.skipUnless(os.getenv("SKLAND_SCREENSHOT_TEST"), "需已安装 Chromium")
    async def test_roster_png(self):
        self.roster_fixture()
        image = (await replies(self.bot.skland_box(event())))[0]
        self.assertEqual(image[:4], b"\x89PNG")

    def rogue_fixture(self):
        self.card_fixtures()
        record = {
            "score": 0,
            "success": 0,
            "modeGrade": 5,
            "mode": "挑战",
            "endTs": "1700000000",
            "band": {"name": "分队"},
            "lastStage": "关卡",
            "lastChars": [{"name": "干员甲"}],
            "gainRelicList": ["item1"],
        }
        data = {
            "history": {
                "records": [dict(record, score=i) for i in range(6)],
                "favourRecords": [dict(record, success=1, score=888)],
            },
            "itemInfo": {"item1": {"name": "测试收藏品"}},
            "gameUserInfo": {"name": "private", "level": 100},
        }
        self.bot.api.get_rogue_data = AsyncMock(return_value=data)
        return data

    def test_nullable_rogue_history(self):
        rogue = self.main.rogue
        query = rogue.Query.parse("", "最近")
        for history in (None, {}, {"records": None}):
            data = {"history": history, "career": {"clearInfo": {"endings": ["结局甲"]}}}
            with self.assertRaisesRegex(rogue.BindingError, "暂无最近"):
                rogue.report(data, query, "QA", "QA")
            career = rogue.report(data, rogue.Query.parse("", "生涯"), "QA", "QA")
            self.assertIn("结局甲", career.text())
        with self.assertRaises(rogue.RequestException):
            rogue.report({"history": {"records": {}}}, query, "QA", "QA")

    async def test_rogue_topics_paging_and_favorites(self):
        await self.add_second()
        data = self.rogue_fixture()
        self.bot.config["show_player_name"] = False

        async def ask(topic, action):
            return (
                await replies(self.bot.skland_rogue(event(), topic, action, "1:arknights:55:1:55"))
            )[0]

        with patch.object(self.main.renderer, "render_html", AsyncMock(return_value=None)):
            for n, topic in enumerate(["傀影", "水月", "萨米", "萨卡兹", "界园", "黑流树海"], 1):
                text = await ask(topic, "页2")
                self.assertIn("#6", text)
                self.assertNotIn("#5", text)
                self.assertNotIn("private", text)
                self.assertNotIn("博士", text)
                self.bot.api.get_rogue_data.assert_awaited_with(
                    self.bot.api.get_credential.return_value, "55", f"rogue_{n}", user_id="101"
                )
            self.assertIn("0 分", await ask("当前", "1"))
            text = await ask("当前", "收藏1")
            for word in ("胜利", "888 分", "干员甲", "测试收藏品"):
                self.assertIn(word, text)
            self.assertIn("范围", await ask("当前", "收藏2"))
            self.assertIn("共 2 页", await ask("当前", "页3"))
            data["history"]["favourRecords"] = []
            self.assertIn("暂无收藏", await ask("当前", "收藏"))
            data["history"]["records"][0] = None
            self.assertIn("最近战绩 #1 数据异常", await ask("当前", "1"))
            data["topics"] = [{"id": "rogue_2", "isSelected": True}]
            self.assertIn("所选主题", await ask("界园", "最近"))
        self.bot.api.get_rogue_data.reset_mock()
        for action in ("0", "-1", "页", "收藏0", "收藏页0"):
            self.assertIn("参数示例", await ask("当前", action))
        self.bot.api.get_rogue_data.assert_not_awaited()

    async def test_rogue_lineup_snapshots(self):
        history = self.rogue_fixture()["history"]
        history["records"][0].update(
            initChars=[{"name": "甲", "evolvePhase": 0, "level": 1, "type": "THIRD"}],
            lastChars=[{"name": "甲", "evolvePhase": 2, "level": 90, "upgradePhase": 1}],
            troopChars=[
                None,
                {"id": "char_x", "name": " ", "level": 50},
                {"name": "乙", "evolvePhase": False, "level": True, "upgradePhase": "0"},
            ],
            tagList=[{"name": "标签", "level": 10}],
        )
        history["chars"] = [{"name": "丙", "evolvePhase": 1, "level": 40}]
        with patch.object(
            self.main.renderer, "render_html", AsyncMock(return_value=None)
        ) as render:
            for topic in ("傀影", "水月", "萨米", "萨卡兹", "界园", "黑流树海"):
                text = (await replies(self.bot.skland_rogue(event(), topic, "1")))[0]
                for result in (text, render.await_args.args[0]):
                    self.assertIn("甲（精0 Lv.1）", result)
                    self.assertIn("甲（精2 Lv.90 已进阶）", result)
                    self.assertIn("char_x（Lv.50）、乙", result)
                    self.assertNotIn("乙（", result)
                    self.assertNotIn("标签（", result)
                    self.assertNotIn("助战", result)
            career = (await replies(self.bot.skland_rogue(event(), "当前", "生涯")))[0]
            self.assertIn("丙（精1 Lv.40）", career)
            self.assertNotIn("已进阶", career)

    async def test_rogue_recap_and_stage(self):
        record = self.rogue_fixture()["history"]["favourRecords"][0]
        record.update(
            modeGrade=0,
            endingText='[{"content":"穿过","color":"#eeeeee"},'
            'null,{"content":42},{"content":"迷雾"}]',
        )

        async def ask(action):
            return (await replies(self.bot.skland_rogue(event(), "当前", action)))[0]

        with patch.object(
            self.main.renderer, "render_html", AsyncMock(return_value=None)
        ) as render:
            listing = await ask("收藏")
            self.assertIn("最后关卡：关卡", listing)
            self.assertNotIn("content", listing)
            detail = await ask("收藏1")
            for result in (detail, render.await_args.args[0]):
                self.assertIn("胜利 · 挑战 · 0", result)
                self.assertIn("最后关卡：关卡", result)
                self.assertIn("穿过迷雾", result)
                self.assertNotIn("#eeeeee", result)
            record.pop("modeGrade")
            record.pop("success")
            record["endingText"] = '[{"content":"' + "长" * 90 + '终章"}]'
            self.assertIn("终章", await ask("收藏1"))
            record["endingText"] = '[{"content":'
            text = await ask("收藏1")
            self.assertIn("未知 · 挑战 · 888 分", text)
            self.assertNotIn("历程回顾", text)
            record.update(endingText="旧版回顾", lastStage="")
            self.assertIn("旧版回顾", await ask("收藏"))

    async def test_rogue_preserves_slots_across_pages_and_lists(self):
        history = self.rogue_fixture()["history"]
        history["favourRecords"] = [
            None, {}, "bad", *history["records"][:2], *history["favourRecords"]
        ]
        history["records"][0] = None
        with patch.object(self.main.renderer, "render_html", AsyncMock(return_value=None)):
            for topic in ("傀影", "水月", "萨米", "萨卡兹", "界园", "黑流树海"):
                async def ask(action, topic=topic):
                    return (await replies(self.bot.skland_rogue(event(), topic, action)))[0]

                first = await ask("收藏")
                for i in (1, 2, 3):
                    self.assertIn(f"#{i} · 数据异常", first)
                self.assertIn("#4 · 分队", first)
                self.assertIn("收藏战绩 #2 数据异常", await ask("收藏2"))
                for action in ("收藏页2", "收藏6"):
                    text = await ask(action)
                    self.assertIn("#6", text)
                    self.assertIn("888 分", text)
                self.assertIn("5 分", await ask("6"))
                self.assertIn("范围：1–6", await ask("收藏7"))

    async def test_rogue_topic_items_and_action_times(self):
        data = self.rogue_fixture()
        data["itemInfo"]["t1"] = {"name": "测试道具"}
        record = data["history"]["favourRecords"][0]
        record.update(
            startTs="1699996400000",
            cntRecruitUpgrade=0,
            totemList=[None, {}, {"id": "t1", "count": 2}, {"id": "t2", "count": 0}],
        )
        with patch.object(self.main.renderer, "render_html", AsyncMock(return_value=None)):
            for topic, heading in zip(
                ("傀影", "水月", "萨米", "萨卡兹", "界园", "黑流树海"),
                ("剧目", "符号认知", "密文板", "思绪", "通宝", "零件"),
                strict=True,
            ):
                text = (await replies(self.bot.skland_rogue(event(), topic, "收藏1")))[0]
                self.assertIn(heading, text)
                self.assertIn("测试道具 ×2、t2 ×0", text)
                self.assertIn("招募干员次数：0", text)
                self.assertIn("开始：2023-11-15 05:13 · 结束：2023-11-15 06:13", text)
            data["topics"] = [{"id": "rogue_5", "isSelected": True}]
            text = (await replies(self.bot.skland_rogue(event(), "当前", "收藏1")))[0]
            self.assertIn("通宝", text)
            text = (await replies(self.bot.skland_rogue(event(), "当前", "1")))[0]
            self.assertIn("开始：—", text)
            self.assertIn("招募干员次数：—", text)
            self.assertNotIn("通宝", text)

    async def test_rogue_medals_and_topic_tags(self):
        history = self.rogue_fixture()["history"]
        history["records"][0]["tagList"] = [{"name": "本局限定"}]
        history["tagList"] = [None, {}, {"name": "   "}, {"name": 1}]
        history["medal"] = {"current": False, "count": -1}

        async def ask(action="生涯"):
            return (await replies(self.bot.skland_rogue(event(), "当前", action)))[0]

        with patch.object(self.main.renderer, "render_html", AsyncMock(return_value=None)) as render:
            self.assertIn("暂无生涯数据", await ask())
            history["tagList"].extend([{"name": "探索"}, {"name": "远行"}])
            text = await ask()
            self.assertIn("主题标签：探索、远行", text)
            self.assertNotIn("本局限定", text)
            self.assertNotIn("蚀刻章", text)
            detail = await ask("1")
            self.assertIn("行动标签：本局限定", detail)
            self.assertNotIn("探索", detail)
            history.clear()
            for medal, expected in [
                ({"current": 0, "count": 12}, "0 / 12"),
                ({"current": 3}, "3 / —"),
                ({"count": 0}, "— / 0"),
            ]:
                history["medal"] = medal
                self.assertIn("蚀刻章：" + expected, await ask())
                self.assertIn(expected, render.await_args.args[0])

    async def test_rogue_career_independent_of_recent_records(self):
        data = self.rogue_fixture()
        data["topics"] = [{"id": "rogue_5", "isSelected": True}]
        with patch.object(self.main.renderer, "render_html", AsyncMock(return_value=None)):

            async def ask(topic):
                return (await replies(self.bot.skland_rogue(event(), topic, "生涯")))[0]

            self.assertIn("暂无生涯数据", await ask("当前"))
            data["history"] = {
                "mode": "挑战",
                "modeGrade": 0,
                "bpLevel": 32,
                "score": 0,
                "chars": [{"name": "甲"}, {"name": "乙"}],
                "records": [],
            }
            data["career"] = {
                "clearInfo": {
                    "difficulty": "普通",
                    "grade": 2,
                    "endings": ["结局甲", None, "ending_2"],
                }
            }
            text = await ask("当前")
            for value in (
                "界园 · 生涯",
                "最高达成难度：挑战 · 0",
                "等级：32",
                "得分：0",
                "常用干员：甲、乙",
                "通关难度：普通 · 2",
                "通关结局：结局甲、ending_2",
            ):
                self.assertIn(value, text)
            self.assertNotIn("战绩条数", text)
            self.assertIn("所选主题", await ask("萨米"))
            data.pop("history")
            self.assertIn("通关结局", await ask("界园"))

    @unittest.skipUnless(os.getenv("SKLAND_SCREENSHOT_TEST"), "需已安装 Chromium")
    async def test_rogue_png(self):
        history = self.rogue_fixture()["history"]
        history.update(mode="挑战", modeGrade=12, score=0, chars=[{"name": "甲"}])
        history.update(medal={"current": 6, "count": 12}, tagList=[{"name": "探索"}])
        history["records"][1] = None
        history["favourRecords"][0].update(
            startTs="1699996400",
            cntRecruitUpgrade=4,
            totemList=[{"id": "t1", "count": 2}],
            endingText='[{"content":"历程回顾测试"}]',
            lastChars=[
                {"name": f"干员{i}", "evolvePhase": 2, "level": 90, "upgradePhase": 1}
                for i in range(12)
            ],
        )
        for action in ("最近", "收藏1", "生涯"):
            image = (await replies(self.bot.skland_rogue(event(), "水月", action)))[0]
            self.assertEqual(image[:4], b"\x89PNG")

    async def test_card_cache_commands_and_account_changes(self):
        owner = await self.add_second()
        self.roster_fixture()
        bot = self.bot
        request = bot.api.get_ark_card
        with patch.object(self.main.renderer, "render_html", AsyncMock(return_value=None)):
            text = (await replies(bot.skland_arkcard(event())))[0]
            self.assertIn("0 / 135", text)
            self.assertIn("干员02", (await replies(bot.skland_box(event())))[0])
            self.assertEqual(request.await_count, 1)
            self.assertEqual(len(bot.card_cache.values), 1)
            await replies(bot.skland_arkcard(event(), "1:arknights:55:1:55"))
            self.assertEqual(request.await_count, 2)
            bot.api.get_account_id.return_value = "202"
            await bot.accounts.bind(event(), "new_token", await bot.accounts.prepare(event()))
            self.assertFalse(bot.card_cache.values)
            await replies(bot.skland_box(event()))
            self.assertEqual(request.await_count, 3)
            await bot.accounts.logout(owner, "2", "确认")
            self.assertFalse(bot.card_cache.values)

    async def test_card_cache_expiry_isolation_and_invalid_results(self):
        from importlib import import_module

        module = import_module(self.main.__package__ + ".card_cache")
        data = self.roster_fixture()
        cache = self.main.ArkCardCache(self.bot.api, ttl=10, capacity=2)
        self.addAsyncCleanup(cache.close)
        user = {"slot": "1", "account_id": "101", "bound_at": "a"}
        role = self.bot.api.get_binding_list.return_value[0]
        request = self.bot.api.get_ark_card

        async def get(owner="a", binding=role):
            return await cache.get(owner, user, object(), binding)

        with patch.object(module, "monotonic", return_value=100) as clock:
            await get()
            await get("b")
            clock.return_value = 109
            await get()
            self.assertEqual(request.await_count, 2)
            await get("c")
            self.assertEqual([key[0] for key in cache.values], ["a", "c"])
            clock.return_value = 110
            await get()
            self.assertEqual(request.await_count, 4)
            other = copy.copy(role)
            other.channel_master_id = "other"
            await get(binding=other)
            self.assertEqual(request.await_count, 5)
            cache.invalidate("a", "1")
            for bad in (None, {}, dict(data, status={"uid": "wrong"}), dict(data, chars=[{}])):
                request.return_value = bad
                await get()
                self.assertFalse(cache.values)
            request.return_value = data
            cache.ttl = 0
            await get()
            self.assertFalse(cache.values)

    async def test_card_cache_waiter_cancellation_and_invalidation_race(self):
        data = self.roster_fixture()
        cache = self.bot.card_cache
        user = {"slot": "1", "account_id": "101", "bound_at": "a"}
        role = self.bot.api.get_binding_list.return_value[0]
        started, finish = asyncio.Event(), asyncio.Event()

        async def fetch(*args):
            started.set()
            await finish.wait()
            return data

        request = self.bot.api.get_ark_card
        request.side_effect = fetch

        def launch():
            return asyncio.create_task(cache.get("p", user, object(), role))

        first = launch()
        second = launch()
        await asyncio.wait_for(started.wait(), 2)
        first.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await first
        self.assertEqual(request.await_count, 1)
        cache.invalidate("p", "1")
        updated = dict(data, status={"uid": "55", "level": 1})
        request.side_effect = None
        request.return_value = updated
        self.assertIs(await launch(), updated)
        finish.set()
        self.assertIs(await second, data)
        self.assertIs(await launch(), updated)
        self.assertEqual(request.await_count, 2)
        cache.invalidate("p", "1")
        request.side_effect = self.main.RequestException("offline")
        with self.assertRaises(self.main.RequestException):
            await launch()
        self.assertFalse(cache.pending or cache.values)
        started.clear()
        finish.clear()
        request.side_effect = fetch
        waiter = launch()
        await asyncio.wait_for(started.wait(), 2)
        await cache.close()
        with self.assertRaises(asyncio.CancelledError):
            await waiter
        self.assertFalse(cache.tasks or cache.pending or cache.values)

    async def test_profile_identity_and_fallback(self):
        await self.add_second()
        self.card_fixtures()
        self.bot.config["show_player_name"] = False
        api = self.bot.api
        self.assertIn("多个角色", (await replies(self.bot.skland_endcard(event())))[0])
        api.get_endfield_card.assert_not_awaited()
        await replies(self.bot.skland_default(event(), "1:endfield:66:2:12"))
        with patch.object(self.main.renderer, "render_html", AsyncMock(return_value=None)):
            text = (await replies(self.bot.skland_endcard(event())))[0]
            self.assertIn("测试武器", text)
            self.assertNotIn("管理员", text)
            api.get_endfield_card.assert_awaited_once_with(
                api.get_credential.return_value, "12", "2", "101"
            )
            text = (await replies(self.bot.skland_arkcard(event())))[0]
            self.assertIn("0 / 135", text)
            self.assertIn("测试干员", text)
            self.assertNotIn("博士", text)
            api.get_ark_card.return_value = {"status": {"uid": "wrong", "name": "private"}}
            text = (await replies(self.bot.skland_arkcard(event())))[0]
            self.assertIn("失败", text)
            self.assertNotIn("private", text)

    def equip_endfield_operator(self, char):
        char["charData"]["skills"] = [
            {"id": "a", "name": "战技"},
            {"id": "b", "name": "终结技"},
            {"id": "c", "name": "未知等级"},
        ]
        char.update(
            potentialLevel=0,
            evolvePhase=3,
            userSkills={"b": {"level": 9}, "a": {"level": 0}, "extra": {"level": 100}},
            bodyEquip={"equipData": {"name": "护甲甲"}},
            armEquip={"equipId": "arm_1"},
            firstAccessory=None,
            secondAccessory={"equipData": {"name": "配件乙"}},
        )
        char["weapon"].update(level=80, refineLevel=0, breakthroughLevel=3)

    async def test_endfield_showcase_and_all_pages(self):
        self.card_fixtures()
        role = "1:endfield:66:2:12"
        request = self.bot.api.get_endfield_card
        data = request.return_value
        data["chars"] = [
            {
                "charData": {"id": str(i), "name": f"成员{i:02}"},
                "level": i,
                "weapon": {"weaponData": {"name": f"武器{i:02}"}},
            }
            for i in range(1, 11)
        ]
        data["config"] = {"charIds": ["10", "unknown", "1", "10"]}
        self.equip_endfield_operator(data["chars"][9])

        async def ask(*args):
            return (await replies(self.bot.skland_endcard(event(), *args)))[0]

        for invalid in ("页0", "展示页-1", "全部页x"):
            self.assertIn("参数示例", await ask(invalid, role))
        request.assert_not_awaited()
        with patch.object(
            self.main.renderer, "render_html", AsyncMock(return_value=None)
        ) as capture:
            text = await ask(role)
            for result in (text, capture.await_args.args[0]):
                self.assertLess(result.index("成员10"), result.index("成员01"))
                self.assertEqual(result.count("成员10"), 1)
                self.assertNotIn("成员02", result)
                self.assertIn("精英 3 · 潜能 0", result)
                self.assertIn("武器10 · 等级 80 · 精炼 0 · 突破 3", result)
                self.assertIn("护甲 护甲甲 · 护手 arm_1 · 配件2 配件乙", result)
                self.assertNotIn("配件1", result)
                self.assertIn("战技 Lv.0 · 终结技 Lv.9", result)
                self.assertNotIn("未知等级", result)
                self.assertNotIn("Lv.100", result)
            self.assertIn('class="loadout"', capture.await_args.args[0])
            data["config"]["charIds"] = []
            self.assertNotIn("成员01", await ask(role))
            first = await ask(role, "全部")
            self.assertIn("成员08", first)
            self.assertNotIn("成员09", first)
            self.assertNotIn("配件乙", first)
            second = await ask("页2", role)
            for result in (second, capture.await_args.args[0]):
                self.assertIn("第 2/2 页", result)
                self.assertIn("成员09", result)
                self.assertIn("武器10", result)
                self.assertIn("配件乙", result)
                self.assertNotIn("成员08", result)
            self.assertIn("共 2 页", await ask("页3", role))
            data["config"]["charIds"] = [str(i) for i in range(10, 0, -1)]
            self.assertIn("成员01", await ask("展示页2", role))
            self.assertIn("多个角色", await ask())

    async def test_profile_stamina_recovery(self):
        self.card_fixtures()
        api = self.bot.api
        ark = api.get_ark_card.return_value
        ap = ark["status"]["ap"]
        ap["completeRecoveryTime"] = 1700000000
        ef = api.get_endfield_card.return_value
        ef["currentTs"] = "1699996400000"
        ef["dungeon"] = {"curStamina": "0", "maxStamina": "240", "maxTs": "1700000000000"}
        cards = importlib.import_module(self.views.__package__ + ".cards")
        with (
            patch.object(cards, "time", return_value=1699996400),
            patch.object(self.main.renderer, "render_html", AsyncMock(return_value=None)) as render,
        ):
            for command in (
                self.bot.skland_arkcard(event()),
                self.bot.skland_endcard(event(), "1:endfield:66:2:12"),
            ):
                text = (await replies(command))[0]
                for output in (text, render.await_args.args[0]):
                    self.assertIn("理智预计回满 2023-11-15 06:13", output)
            ef["currentTs"] = "1700000000"
            self.assertIn("预计回满时间已过", cards.endfield(ef, "", "").text())
            ef["dungeon"]["curStamina"] = "240"
            self.assertIn("理智已满", cards.endfield(ef, "", "").text())
        with patch.object(cards, "time", return_value=1700000001):
            self.assertIn("预计回满时间已过", cards.ark(ark, "", "").text())
        for invalid in (None, -1, 0, "bad", 10**40):
            ap["completeRecoveryTime"] = invalid
            self.assertIn("理智回满时间 —", cards.ark(ark, "", "").text())
        ap["current"] = 150
        text = cards.ark(ark, "", "").text()
        self.assertIn("理智已溢出", text)
        self.assertIn("150 / 135", text)
        api.get_ark_card.assert_awaited_once()
        api.get_endfield_card.assert_awaited_once()

    def endfield_domain_fixture(self):
        self.bot.api.get_endfield_card.return_value["spaceShip"] = {
            "rooms": [{"level": 9}, {"type": 1, "level": 7}, {"type": 0, "level": 0}]
        }
        self.bot.api.get_endfield_card.return_value["domain"] = [
            {
                "domainId": "domain_1",
                "level": 5,
                "moneyMgr": {"count": "0", "total": "100000"},
                "collections": [
                    {"puzzleCount": 0, "trchestCount": 4},
                    {"puzzleCount": 2, "trchestCount": 3},
                ],
                "settlements": [
                    {"name": "据点甲", "level": 2, "remainMoney": "0", "moneyMax": "500"},
                    {"id": "site_b", "level": 0, "remainMoney": "41"},
                ],
            },
            {
                "domainId": "domain_2",
                "level": 0,
                "collections": [{"puzzleCount": 5, "trchestCount": 8}],
            },
        ]

    async def test_endcard_control_center_and_collection_totals(self):
        self.card_fixtures()
        self.endfield_domain_fixture()
        request = self.bot.api.get_endfield_card
        data = request.return_value
        with patch.object(
            self.main.renderer, "render_html", AsyncMock(return_value=None)
        ) as render:
            text = (await replies(self.bot.skland_endcard(event(), "1:endfield:66:2:12")))[0]
        request.assert_awaited_once()
        for result in (text, render.await_args.args[0]):
            self.assertIn("帝江号总控中枢 · Lv.0", result)
            self.assertIn("醚质 7 · 储藏箱 15", result)
        cards = importlib.import_module(self.views.__package__ + ".cards")
        data["spaceShip"]["rooms"].pop()
        data["domain"][1]["collections"][0].pop("puzzleCount")
        text = cards.endfield(data, "", "").text()
        self.assertNotIn("总控中枢", text)
        self.assertIn("醚质 — · 储藏箱 15", text)
        data["domain"] = [{"collections": []}]
        self.assertIn("醚质 0 · 储藏箱 0", cards.endfield(data, "", "").text())

    async def test_endcard_domain_progress(self):
        self.card_fixtures()
        self.endfield_domain_fixture()
        request = self.bot.api.get_endfield_card
        data = request.return_value
        data["domain"].extend({"domainId": f"domain_{i}"} for i in range(3, 10))
        data["domain"].append({"domainId": "domain_10", "name": "新地区"})
        data["weeklyMission"] = {"score": 0, "total": 80}
        data["chars"] *= 9
        with patch.object(
            self.main.renderer, "render_html", AsyncMock(return_value=None)
        ) as render:
            result = await replies(self.bot.skland_endcard(event(), "页2", "1:endfield:66:2:12"))
        request.assert_awaited_once()
        for output in (result[0], render.await_args.args[0]):
            for value in (
                "探索等级 3",
                "醚质 — · 储藏箱 —",
                "60 / 100",
                "0 / 80",
                "四号谷地",
                "调度券 0 / 100000",
                "据点甲 · Lv.2 · 余额 0 / 500",
                "site_b · Lv.0 · 余额 41 / —",
                "武陵",
                "domain_9",
                "新地区",
                "第 2/2 页",
            ):
                self.assertIn(value, output)
            self.assertEqual(output.count("据点甲"), 1)
            self.assertNotIn("domain_10", output)

    async def test_unbind_during_card_render(self):
        self.card_fixtures()

        async def unbind(*args, **kwargs):
            await replies(self.bot.skland_logout(event(), "1", "确认"))
            return b"stale"

        with patch.object(self.main.renderer, "render_template", unbind):
            self.assertIn("登录", (await replies(self.bot.skland_arkcard(event())))[0])

    def ark_facility_fixture(self):
        self.card_fixtures()
        data = self.bot.api.get_ark_card.return_value
        data["recruit"] = [
            {"state": 1, "finishTs": -1},
            {"state": 0, "finishTs": 1700000000000},
            {"state": 0, "finishTs": "1699996400"},
        ]
        data["manufactureFormulaInfoMap"] = {"a": {"weight": 3}, "b": {"weight": 2}}
        data["status"]["furnitureCnt"] = 87
        data["building"].update(
            furniture={"total": 0},
            labor={"value": 0, "maxValue": 200, "remainSecs": 0},
            dormitories=[
                {"chars": [{"ap": 8640000}, {"ap": 8639999, "lastApAddTime": 1}]},
                {"chars": [{"ap": 0}]},
            ],
            manufactures=[
                {"capacity": 10, "formulaId": "a", "complete": 0},
                {"capacity": 9, "formulaId": "b", "complete": 2},
            ],
            tradings=[
                {"stock": [], "stockLimit": 6, "completeWorkTime": 4102444800},
                {"stock": [{}, {}], "stockLimit": 8},
            ],
            meeting={"clue": {"sharing": False, "board": ["1", "5", "6"]}},
            hire={"refreshCount": 0, "completeWorkTime": 1699996400},
            training={"trainee": {"charId": "a", "targetSkill": 0}, "remainSecs": 90061},
        )
        return data

    async def test_ark_card_dorm_drones_and_furniture(self):
        data = self.ark_facility_fixture()
        with patch.object(self.main.renderer, "render_html", AsyncMock(return_value=None)):
            text = (await replies(self.bot.skland_arkcard(event())))[0]
        self.assertIn("家具：0", text)
        self.assertIn("无人机 0 / 200", text)
        self.assertIn("宿舍满心情 1 / 3", text)
        self.bot.api.get_ark_card.assert_awaited_once()
        cards = importlib.import_module(self.views.__package__ + ".cards")
        building = data["building"]
        building.pop("furniture")
        building["labor"].pop("value")
        building["dormitories"][1]["chars"][0].pop("ap")
        text = cards.ark(data, "", "").text()
        self.assertIn("家具：87", text)
        self.assertIn("无人机 — / 200", text)
        self.assertIn("宿舍满心情 — / 3", text)
        building["dormitories"][1].pop("chars")
        self.assertIn("宿舍满心情 — / —", cards.ark(data, "", "").text())
        building["dormitories"] = [{"chars": []}]
        self.assertIn("宿舍满心情 0 / 0", cards.ark(data, "", "").text())

    async def test_ark_card_stock_and_clues(self):
        data = self.ark_facility_fixture()
        with patch.object(self.main.renderer, "render_html", AsyncMock(return_value=None)):
            text = (await replies(self.bot.skland_arkcard(event())))[0]
        self.assertIn("制造站已完成 2 / 7", text)
        self.assertIn("贸易站现有订单 2 / 14", text)
        self.assertIn("会客厅线索 3 / 7", text)
        self.bot.api.get_ark_card.assert_awaited_once()
        cards = importlib.import_module(self.views.__package__ + ".cards")
        building = data["building"]
        data["manufactureFormulaInfoMap"]["b"]["weight"] = 0
        building["tradings"][0].pop("stock")
        clue = building["meeting"]["clue"]
        clue.update(sharing=True, shareCompleteTime="1700000000")
        text = cards.ark(data, "", "").text()
        self.assertIn("制造站已完成 2 / —", text)
        self.assertIn("贸易站现有订单 — / 14", text)
        self.assertIn("会客厅交流中 · 结束 2023-11-15 06:13", text)
        self.assertNotIn("会客厅线索", text)
        data.pop("manufactureFormulaInfoMap")
        building["manufactures"][1] = None
        clue.update(sharing=False, board=[])
        text = cards.ark(data, "", "").text()
        self.assertIn("制造站已完成 — / —", text)
        self.assertIn("会客厅线索 0 / 7", text)

    async def test_ark_card_recruit_and_training(self):
        data = self.ark_facility_fixture()
        with patch.object(self.main.renderer, "render_html", AsyncMock(return_value=None)):
            text = (await replies(self.bot.skland_arkcard(event())))[0]
        self.assertIn("公招完成 1 / 3", text)
        self.assertIn("公招最晚结束时间（已知） 2023-11-15 06:13", text)
        self.assertIn("公招标签刷新 0 / 3 · 下次恢复 2023-11-15 05:13", text)
        self.assertIn("训练室 测试干员 · 1 技能 · 快照剩余 25:01:01", text)
        self.bot.api.get_ark_card.assert_awaited_once()
        cards = importlib.import_module(self.views.__package__ + ".cards")
        data["recruit"] = [{"state": 1, "finishTs": -1}]
        data["building"]["hire"]["refreshCount"] = 3
        data["building"]["training"] = {"trainee": None}
        text = cards.ark(data, "", "").text()
        self.assertIn("公招完成 1 / 1", text)
        self.assertNotIn("最晚结束", text)
        self.assertNotIn("下次恢复", text)
        self.assertIn("训练室 空闲", text)
        data["recruit"].append(None)
        data["building"]["training"] = {"level": 3}
        text = cards.ark(data, "", "").text()
        self.assertIn("公招完成 — / 2", text)
        self.assertIn("训练室 —", text)

    @unittest.skipUnless(os.getenv("SKLAND_SCREENSHOT_TEST"), "需已安装 Chromium")
    async def test_profile_png(self):
        self.ark_facility_fixture()
        self.endfield_domain_fixture()
        self.equip_endfield_operator(self.bot.api.get_endfield_card.return_value["chars"][0])
        self.bot.api.get_ark_card.return_value["status"]["ap"]["completeRecoveryTime"] = 4102444800
        self.bot.api.get_endfield_card.return_value["dungeon"] = {
            "curStamina": "240", "maxStamina": "240",
        }
        for cmd in (
            self.bot.skland_arkcard(event()),
            self.bot.skland_endcard(event(), "1:endfield:66:2:12"),
        ):
            image = (await replies(cmd))[0]
            self.assertIsInstance(image, bytes, str(image)[:80])
            self.assertEqual(image[:4], b"\x89PNG")
            self.assertEqual(int.from_bytes(image[16:20], "big"), 1080)

    async def test_scheduler_start_stop(self):
        await self.bot.initialize()
        self.assertIsNone(self.bot.scheduler.get_job("sklandv2_daily_resources"))
        self.assertIsNotNone(self.bot.scheduler.get_job("sklandv2_auto_sign"))
        await self.bot.terminate()
        await asyncio.sleep(0)
        self.assertFalse(self.bot.scheduler.running)

    async def test_daily_resources_without_sign(self):
        self.bot.config.update(auto_sign_enabled=False, auto_update_resources=True)
        await self.bot.initialize()
        job = self.bot.scheduler.get_job("sklandv2_daily_resources")
        self.assertIsNone(self.bot.scheduler.get_job("sklandv2_auto_sign"))
        self.assertEqual((job.next_run_time.hour, job.next_run_time.minute), (9, 0))
        self.assertEqual(job.max_instances, 1)
        self.assertTrue(job.coalesce)
        update = self.bot.resources.update = AsyncMock(return_value="更新失败，沿用缓存")
        with patch.object(self.main.logger, "warning") as warn:
            await job.func()
            warn.assert_called_once()
        self.bot.config["auto_update_resources"] = False
        await job.func()
        update.assert_awaited_once_with("all", include_catalog=True)
        self.assertFalse(self.bot._tasks)
        await self.bot.terminate()

    async def test_legacy_and_cross_platform_read_only(self):
        self.bot.db["sklandv2_users"]["99"] = {"token": "other", "umo": "p:GroupMessage:1"}
        self.bot.db["sklandv2_groups"] = {"g": {"umo": "p:GroupMessage:g", "name": "g"}}
        before = copy.deepcopy(self.bot.db)
        for msg, word in [
            (event(), "暂无"),
            (event("q"), "登录"),
            (event(group="g"), "共 1 个账号"),
        ]:
            self.assertIn(word, (await replies(self.bot.skland_status(msg)))[0])
        self.bot.api.do_full_sign_in.assert_not_awaited()
        self.assertEqual(self.bot.db, before)

    async def test_single_role_sign_and_local_status(self):
        await self.add_second()
        self.card_fixtures()
        api = self.bot.api
        api.do_full_sign_in = self.api.SklandAPI.do_full_sign_in.__get__(api)
        api.get_device_id = AsyncMock(return_value="device")
        api.get_credential.return_value = self.api.Credential("stub", "cred")
        api._request = AsyncMock(return_value={"code": 0, "data": {}})
        code = "1:endfield:66:2:12"
        text = (await replies(self.bot.skland_sign(event(), code)))[0]
        self.assertIn("终末地", text)
        self.assertNotIn("明日方舟", text)
        api._request.assert_awaited_once()
        self.assertEqual(api._request.await_args.kwargs["headers"]["sk-game-role"], "3_12_2")
        self.assertEqual(api.get_authorization.await_args.args[0], "fake")
        api.get_binding_list.reset_mock()
        before = copy.deepcopy(self.bot.db)
        for query, word in [
            ("1", "部分记录"),
            (code, "成功"),
            ("1:endfield:66:1:11", "暂无"),
            ("2:endfield:66:2:12", "暂无"),
            ("1:arknights:55:1:55", "暂无"),
        ]:
            self.assertIn(word, (await replies(self.bot.skland_status(event(), query)))[0])
        self.assertEqual(before, self.bot.db)
        api.get_binding_list.assert_not_awaited()
        await replies(self.bot.skland_group(event(group="g")))
        text = (await replies(self.bot.skland_status(event(group="g"), code)))[0]
        self.assertIn("部分记录 1", text)
        self.assertNotIn("终末地", text)
        for bad in ("1:", "1:endfield:66:2:11", ":endfield:66:2:12", "1:unknown:66:2:12"):
            await replies(self.bot.skland_sign(event(), bad))
        api._request.assert_awaited_once()

    async def test_parallel_signs_merge_current_day_only(self):
        self.card_fixtures()
        api = self.bot.api
        entered = asyncio.Event()

        async def sign(token, *, cred, bindings):
            (selected,) = bindings
            key = self.main.character_key(selected)
            if selected.app_code == "arknights":
                await entered.wait()
            else:
                entered.set()
            return [
                self.api.SignInResult(True, selected.game_name, selected.nickname, "", role_key=key)
            ], ""

        api.do_full_sign_in.side_effect = sign
        codes = ["1:arknights:55:1:55", "1:endfield:66:1:11", "1:endfield:66:2:12"]
        await asyncio.wait_for(
            asyncio.gather(*(replies(self.bot.skland_sign(event(), c)) for c in codes)), 2
        )
        owner = self.main.owner_of(event())
        report = (await self.bot.accounts.require(owner))["sign"]
        self.assertEqual(report["state"], "成功")
        self.assertEqual(set(report["roles"]), {c.partition(":")[2] for c in codes})
        self.bot.db["sklandv2_users"][owner]["accounts"]["1"]["sign"]["date"] = "2000-01-01"
        await replies(self.bot.skland_sign(event(), codes[0]))
        report = (await self.bot.accounts.require(owner))["sign"]
        self.assertEqual(list(report["roles"]), ["arknights:55:1:55"])
        self.assertEqual(report["state"], "部分记录")

    async def test_sign_race_logout_and_rebind(self):
        async def change(*args, **kwargs):
            await replies(self.bot.skland_logout(event(), "1", "确认"))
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

    def ef_view(self, records):
        model = importlib.import_module(self.views.__package__ + ".schemas.endfield.gacha.view")
        grouped = self.bot.view._group_ef_records(records)
        return model.EfGachaView.from_record(grouped, nickname="N", role_id="1", server_name="test")

    async def test_ef_rerun_free_up_does_not_consume_paid_guarantee(self):
        model = importlib.import_module(self.views.__package__ + ".schemas.endfield.gacha.view")
        pages = importlib.import_module(self.views.__package__ + ".ef_pages")

        def project(count, paid_up=False, known=True):
            rows = []
            for seq in range(count + 1, 0, -1):
                free = seq == 30
                up = free or (paid_up and seq == 32)
                rows.append(
                    {
                        "_pool_type": "Rerun",
                        "poolId": "rerun_chr_a",
                        "seqId": seq,
                        "poolVersion": 1 if seq < 30 else 2,
                        "gachaTs": 1700000000000,
                        "isFree": free,
                        "rarity": 6 if up else 4,
                        "charId": "up" if up else "other",
                        "charName": "目标" if up else "其他",
                    }
                )
            grouped = self.bot.view._group_ef_records(rows)
            if known:
                grouped.rerun_pools[0].up_six_chars = ["up"]
            return model.EfGachaView.from_record(
                grouped, nickname="N", role_id="1", server_name="test"
            )

        with patch.object(
            self.main.renderer, "render_html", AsyncMock(return_value=None)
        ) as render:
            view = project(30)
            cat = view.categories[0]
            self.assertEqual((cat.paid_pulls, cat.free_pulls, cat.pity_count), (30, 1, 30))
            self.assertIsNone(cat.average)
            _, text = await pages.render_page(view, 1)
            for output in (text, render.await_args.args[0]):
                self.assertIn("免费 1 抽 目标 UP", output)
                self.assertIn("首次付费 UP 保证还差 90 抽", output)
                self.assertIn("已解锁 1 次免费十连", output)
            view = project(34, paid_up=True)
            self.assertEqual(view.categories[0].average, 31)
            self.assertEqual(view.categories[0].pity_count, 3)
            _, text = await pages.render_page(view, 1)
            self.assertIn("目标 UP [31]", text)
            self.assertIn("已付费抽到 UP", text)
            self.assertIn(
                "已达保证门槛，未见付费 UP 记录", (await pages.render_page(project(120), 1))[1]
            )
            self.assertIn(
                "首次付费 UP 进度未知", (await pages.render_page(project(30, known=False), 1))[1]
            )

    def test_seven_categories_and_periods(self):
        records = []
        for n, (kind, pid) in enumerate(
            [
                ("Special", "special_x"),
                ("Joint", "joint_x"),
                ("Rerun", "rerun_chr_a"),
                ("Weapon", "wepon_1"),
                ("Weapon", "rerun_wpn_a"),
                ("Standard", "standard"),
                ("Beginner", "beginner"),
            ]
        ):
            records.append(
                {
                    "_pool_type": kind,
                    "poolId": pid,
                    "rarity": 4,
                    "seqId": n,
                    "gachaTs": 1700000000000,
                    "charId": "c",
                    "weaponId": "w",
                    "_item_type": "weapon" if kind == "Weapon" else "char",
                }
            )
        records.append(dict(records[0], seqId=8, isFree=True, rarity=6))
        records.append(dict(records[2], seqId=9, poolVersion=2, rarity=6))
        cats = {c.key: c for c in self.ef_view(records).categories}
        self.assertEqual(
            list(cats),
            ["special", "rerun", "weapon", "rerun_weapon", "joint", "standard", "beginner"],
        )
        self.assertEqual(cats["special"].pity_count, 1)
        self.assertEqual(cats["special"].free_pulls, 1)
        self.assertIsNone(cats["special"].average)
        self.assertEqual(cats["joint"].pity_count, 1)
        periods = cats["rerun"].pools[0].periods
        self.assertEqual([p.pool_version for p in periods], [2, None])
        self.assertEqual(periods[0].events[0].six_stars[0].pity_count, 2)
        self.assertIsNone(cats["rerun_weapon"].pools[0].rerun_progress.paid_count)

    @staticmethod
    def weapon_batch(start, size=10, version=1, step=1):
        return [
            {
                "_pool_type": "Weapon",
                "_item_type": "weapon",
                "poolId": "rerun_wpn_a",
                "gachaTs": 1700000000000,
                "seqId": start + i * step,
                "poolVersion": version,
                "weaponId": "w",
                "rarity": 4,
            }
            for i in range(size)
        ]

    async def test_ordinary_weapon_streak_uses_complete_claims(self):
        pages = importlib.import_module(self.views.__package__ + ".ef_pages")
        rows = [dict(r, poolId="weapon_a") for r in self.weapon_batch(1, 20, step=3)]
        rows.append(dict(rows[0], seqId=60, isFree=True, rarity=6))
        for index, expected in ((None, 2), (0, 1), (9, 1), (10, 0), (19, 0)):
            batch = [dict(row) for row in rows]
            if index is not None:
                batch[index]["rarity"] = 6
            view = self.ef_view(batch[::-1])
            series = view.categories[0].pools[0]
            self.assertEqual(series.periods[0].pity_count, expected)
            self.assertIsNone(series.periods[0].pity_limit)
            self.assertIsNone(series.six_star_limit)
        old = [dict(rows[0], seqId=0, gachaTs=1699999999000)]
        with patch.object(pages.renderer, "render_template", AsyncMock(return_value=None)) as render:
            _, text = await pages.render_page(self.ef_view(old + rows), 1)
            self.assertIn("连续未出六星 — 次付费申领", text)
            self.assertNotIn("/80", text)
            rows[1]["rarity"] = 6
            _, text = await pages.render_page(self.ef_view(old + rows), 1)
            self.assertIn("连续未出六星 1 次付费申领", text)
            self.assertIn("连续未出六星 1 次付费申领", render.await_args.args[1]["groups"][0][1])
            self.assertIn("消耗 —", text)
            _, text = await pages.render_page(self.ef_view(self.weapon_batch(1)), 1)
            self.assertIn("已垫 1/4 次申领", text)

    def test_ordinary_weapon_quota_counts_draws_not_sequence_runs(self):
        for step in (1, 3):
            rows = [dict(r, poolId="weapon_a") for r in self.weapon_batch(1, 20, step=step)]
            rows.append(dict(rows[0], seqId=100, isFree=True))
            view = self.ef_view(rows)
            self.assertEqual(view.record.weapon_arsenal_quota_consumed, 3960)
            self.assertEqual(view.record.arsenal_quota_net, -3960)
            self.assertEqual(view.record.weapon_total_pulls, 21)
        self.assertEqual(self.ef_view(rows[-1:]).record.weapon_arsenal_quota_consumed, 0)
        first = rows[:5]
        for change in ({"poolId": "weapon_b"}, {"gachaTs": 1700000001000}):
            partial = first + [dict(r, **change) for r in rows[5:10]]
            view = self.ef_view(partial + self.weapon_batch(200))
            self.assertIsNone(view.record.weapon_arsenal_quota_consumed)
            self.assertIsNone(view.record.arsenal_quota_net)
        mixed = first + [dict(r, poolVersion=None) for r in rows[5:10]]
        self.assertEqual(self.ef_view(mixed).record.weapon_arsenal_quota_consumed, 1980)

    def test_rerun_claim_cost_and_cross_period_rewards(self):
        for step in (1, 3):
            records = self.weapon_batch(1, 20, step=step)
            records.append(dict(records[-1], seqId=100, rarity=6, isFree=True))
            view = self.ef_view(records)
            series = view.categories[0].pools[0]
            self.assertEqual(series.periods[0].pity_count, 2)
            self.assertEqual(series.rerun_progress.paid_count, 2)
            self.assertEqual(view.record.weapon_arsenal_quota_consumed, 3960)
            self.assertEqual(view.record.arsenal_quota_net, -3960)
        for count, reward in ((10, "UP武器"), (18, "补充武库箱")):
            records = self.weapon_batch(1, (count - 2) * 10) + self.weapon_batch(200, 20, 2)
            for row in records:
                if row["seqId"] % 30 == 1 and row["poolVersion"] == 1:
                    row["rarity"] = 6
            view = self.ef_view(records)
            series = view.categories[0].pools[0]
            self.assertEqual(series.periods[0].pity_count, 2)
            self.assertEqual(series.rerun_progress.next_reward_name, reward)
            self.assertEqual(series.rerun_progress.reward_remaining, 8)
            self.assertEqual(view.record.weapon_arsenal_quota_consumed, 1980 * count)

    async def test_partial_weapon_cost_is_unknown_even_with_other_pools(self):
        pages = importlib.import_module(self.views.__package__ + ".ef_pages")
        ordinary = [dict(r, poolId="weapon_a") for r in self.weapon_batch(100)]
        current = self.weapon_batch(20, version=2)
        for version, pity in ((None, None), (1, 1)):
            view = self.ef_view(self.weapon_batch(1, 5, version) + current + ordinary)
            series = next(c for c in view.categories if c.key == "rerun_weapon").pools[0]
            self.assertEqual(series.periods[0].pity_count, pity)
            self.assertIsNone(series.rerun_progress.reward_remaining)
            self.assertIsNone(view.record.weapon_arsenal_quota_consumed)
            self.assertIsNone(view.record.arsenal_quota_net)
            with patch.object(
                pages.renderer, "render_template", AsyncMock(return_value=None)
            ) as render:
                _, text = await pages.render_page(view, 1)
                self.assertIn("获得 0 · 消耗 — · 净值 —", text)
                self.assertIn("消耗 — · 净值 —", render.await_args.args[1]["overview"][-1][1])
        self.assertEqual(self.ef_view(ordinary).record.weapon_arsenal_quota_consumed, 1980)

    async def test_ef_range_per_category_and_series(self):
        self.card_fixtures()
        bot = self.bot
        role = "1:endfield:66:1:11"
        binding = next(self.main.characters(bot.api.get_binding_list.return_value[1:]))
        records = []
        for kind, stem in [
            ("Special", "special"),
            ("Rerun", "rerun_chr"),
            ("Weapon", "wepon"),
            ("Weapon", "rerun_wpn"),
            ("Joint", "joint"),
            ("Standard", "standard"),
            ("Beginner", "beginner"),
        ]:
            for n in (1, 2, 3):
                for version in [1, 2] if stem == "rerun_chr" and n == 2 else [1]:
                    records.append(
                        {
                            "_pool_type": kind,
                            "_item_type": "weapon" if kind == "Weapon" else "char",
                            "poolId": f"{stem}_{n}",
                            "poolName": f"系列{stem}号{n}",
                            "charId": "c",
                            "weaponId": "w",
                            "rarity": 4,
                            "seqId": len(records),
                            "poolVersion": version,
                            "gachaTs": 1700000000000 - n * 1000,
                        }
                    )
        bot.history.fetch = AsyncMock(return_value=[(binding, records)])
        bot.api.get_ef_gacha_content = AsyncMock(return_value=None)

        async def ask(*args):
            return (await replies(bot.skland_endgacha(event(), role, *args)))[-1]

        self.assertIn("卡池范围", await ask("池2-1"))
        bot.history.fetch.assert_not_awaited()
        with (
            patch.object(self.views.ef_gacha_pool_data, "load", AsyncMock()),
            patch.object(
                self.main.renderer, "render_html", AsyncMock(return_value=None)
            ) as capture,
        ):
            first = await ask("池2-2")
            self.assertIn("/sklandendgacha 池2-2 2", first)
            self.assertIn("限定寻访：3 抽", first)
            self.assertIn("重构寻访：4 抽", first)
            self.assertIn("垫 4/80", first)
            texts = [first]
            count = int(first.splitlines()[0].rsplit("/", 1)[1])
            for page in range(2, count + 1):
                texts.append(await ask("池2-2", str(page)))
            for result in (
                "\n".join(texts),
                "\n".join(call.args[0] for call in capture.await_args_list),
            ):
                self.assertNotIn("号1", result)
                self.assertNotIn("号3", result)
                for row in records:
                    if row["poolName"].endswith("号2"):
                        self.assertIn(row["poolName"], result)
                self.assertIn("第 1 期", result)
                self.assertIn("第 2 期", result)
            self.assertIn("没有卡池", await ask("池4-"))
            self.assertEqual(capture.await_count, count)

    async def test_ef_up_metadata_fallback(self):
        model = importlib.import_module(self.views.__package__ + ".schemas.endfield.gacha.base")
        table = self.views.ef_gacha_pool_data
        content = self.bot.api.get_ef_gacha_content = AsyncMock()
        item = {"id": "c", "name": "甲", "rarity": 6}
        incomplete = model.EfGachaContentPool(up6_name="甲", all=[dict(item, id=" ")])
        row = {
            "_pool_type": "Special",
            "poolId": "special_x",
            "charId": "c",
            "charName": "甲",
            "seqId": 1,
            "gachaTs": 1700000000000,
            "rarity": 6,
            "isFree": False,
        }

        async def resolve(*, cached=False):
            grouped = self.bot.view._group_ef_records([row])
            await self.bot.view._apply_ef_pool_info(grouped, "1", local_only=cached)
            return grouped.special_pools[0].up_six_chars

        with patch.object(table, "pool_table", {"special_x": incomplete}):
            self.assertEqual(await resolve(cached=True), [])
            content.assert_not_awaited()
            content.return_value = {"pool": {"up6_name": "甲", "all": [item]}}
            self.assertEqual(await resolve(), ["c"])
            content.assert_awaited_once_with("special_x", "1")
            table.pool_table["special_x"] = model.EfGachaContentPool(up6_name="甲", all=[item])
            self.assertEqual(await resolve(), ["c"])
            content.assert_awaited_once()
        with patch.object(table, "pool_table", {}):
            for broken in (
                [1],
                {"pool": [1]},
                {"pool": {"up6_name": "甲", "all": [dict(item, id={})]}},
            ):
                content.return_value = broken
                self.assertEqual(await resolve(), [])
            self.card_fixtures()
            first, _ = self.main.characters(self.bot.api.get_binding_list.return_value[1:])
            self.bot.history.fetch = AsyncMock(return_value=[(first, [row])])
            content.return_value = {"pool": [1]}
            with (
                patch.object(table, "load", AsyncMock()),
                patch.object(self.main.renderer, "render_html", AsyncMock(return_value=None)) as render,
            ):
                cmd = self.bot.skland_endgacha(event(), "1:endfield:66:1:11")
                text = (await replies(cmd))[-1]
                for output in (text, render.await_args.args[0]):
                    self.assertIn("6★ 1（歪 —） · UP平均 —", output)
                    self.assertIn("甲", output)

    def test_ef_page_boundary_keeps_progress_and_first_event(self):
        pages = importlib.import_module(self.views.__package__ + ".ef_pages")

        def records(kind, pool, count):
            return [
                {
                    "_pool_type": kind,
                    "poolId": pool,
                    "poolVersion": 2,
                    "charId": "x",
                    "charName": f"{kind}{i:02d}",
                    "rarity": 6,
                    "seqId": i,
                    "gachaTs": 1700000000000 + i * 1000,
                }
                for i in range(count, 0, -1)
            ]

        for before, count in ((8, 2), (7, 25), (6, 25), (5, 2)):
            rows = records("Special", "special_x", before) + records("Rerun", "rerun_chr_x", count)
            chunks = pages.pages(self.ef_view(rows))
            self.assertEqual(len(chunks[0]), 1)
            head, _, lines = chunks[1][0]
            self.assertIn("第 2 期", head)
            self.assertNotIn("续", head)
            self.assertIn("系列累计付费", lines[0])
            self.assertIn("首次付费 UP", lines[1])
            self.assertIn("免费十连", lines[2])
            self.assertIn(f"Rerun{count:02d}", lines[3])
            self.assertEqual(len(chunks), 2 if count == 2 else 3)
            if count > 2:
                self.assertIn("第 2 期 · 续", chunks[2][0][0])
            events = [
                line for chunk in chunks for _, _, part in chunk for line in part if "Rerun" in line
            ]
            self.assertEqual(len(events), count)
            for index, line in enumerate(events):
                self.assertIn(f"Rerun{count - index:02d}", line)

    async def test_ef_pages(self):
        pages = importlib.import_module(self.views.__package__ + ".ef_pages")
        records = [
            {
                "_pool_type": "Rerun",
                "poolId": "rerun_chr_x",
                "charId": "x",
                "charName": f"角色{i:02d}",
                "gachaTs": 1700000000000 + i * 1000,
                "seqId": i,
                "rarity": 6,
            }
            for i in range(42)
        ]
        view = self.ef_view(records)
        chunks = pages.pages(view)
        self.assertGreater(len(chunks), 1)
        with patch.object(self.main.renderer, "render_html", AsyncMock(return_value=None)):
            texts = [(await pages.render_page(view, n + 1))[1] for n in range(len(chunks))]
            self.assertIn("期次未知", texts[0])
            self.assertIn("有效页码", (await pages.render_page(view, 99))[1])
            for i in range(42):
                self.assertEqual("".join(texts).count(f"角色{i:02d}"), 1)
        if os.getenv("SKLAND_SCREENSHOT_TEST"):
            records[0]["poolName"] = "重构寻访长系列名称" * 5
            records[15]["charName"] = "测试长名称" * 12
            image, fallback = await pages.render_page(self.ef_view(records), 2)
            self.assertFalse(fallback)
            self.assertTrue(image.startswith(b"\x89PNG"))
        self.assertIn("正整数", (await replies(self.bot.skland_endgacha(event(), "0")))[0])

    async def test_import_failure_never_merges(self):
        self.bot.history.fetch = AsyncMock(side_effect=self.main.RequestException("error"))
        self.bot.history.merge = AsyncMock()
        text = (await replies(self.bot.skland_import(event())))[-1]
        self.assertIn("失败", text)
        self.bot.history.merge.assert_not_awaited()

    async def test_ef_missing_free_flag_preserves_history(self):
        self.card_fixtures()
        api = self.bot.api
        owner = self.main.owner_of(event())
        first, _ = self.main.characters(api.get_binding_list.return_value[1:])
        row = {
            "gachaTs": "1700000000000",
            "seqId": "1",
            "poolId": "special_x",
            "charId": "c",
            "rarity": 6,
            "_pool_type": "Special",
            "isFree": True,
        }
        await self.bot.history.merge(owner, [(first, [row])])
        before = self.bot.history.path.read_bytes()
        api.get_grant_code = api.get_role_token = AsyncMock(return_value="dummy")
        broken = dict(row, kind="draw", seqId="2")
        del broken["isFree"]
        api._request = AsyncMock(
            return_value={"code": 0, "data": {"list": [broken], "hasMore": False}}
        )
        user = await self.bot.accounts.require(owner)
        _, batches, cached = await self.bot._sync(owner, user, "endfield", "1:endfield:66:1:11")
        self.assertTrue(cached)
        self.assertEqual(batches, [(first, [row])])
        self.assertEqual(before, self.bot.history.path.read_bytes())

    async def test_ef_invalid_status_cached_continuation(self):
        self.card_fixtures()
        api = self.bot.api
        history = self.bot.history
        owner = self.main.owner_of(event())
        first, second = self.main.characters(api.get_binding_list.return_value[1:])
        rows = [
            {
                "_pool_type": "Rerun",
                "poolId": "rerun_chr_x",
                "charId": "x",
                "charName": f"本地{i:02}",
                "gachaTs": 1700000000000 + i * 1000,
                "seqId": i,
                "rarity": 6,
                "isFree": False,
            }
            for i in range(42)
        ]
        await history.merge(owner, [(first, rows), (second, [dict(rows[0], charName="其他服")])])
        before = history.path.read_bytes()
        api.get_grant_code = api.get_role_token = AsyncMock(return_value="dummy")
        api._request = AsyncMock(
            return_value={"code": False, "data": {"list": [], "hasMore": False}}
        )
        with (
            patch.object(self.views.ef_gacha_pool_data, "load", AsyncMock()) as load,
            patch.object(self.main.renderer, "render_html", AsyncMock(return_value=None)) as render,
        ):
            for page in ("1", "2", "99"):
                cmd = self.bot.skland_endgacha(event(), "1:endfield:66:1:11", page)
                text = (await replies(cmd))[-1]
                self.assertIn("未更新", text)
                self.assertIn(first.channel_name, text)
                self.assertNotIn("其他服", text)
                if page != "99":
                    self.assertIn("未更新", render.await_args.args[0])
                    self.assertIn("本地", text)
                else:
                    self.assertIn("有效页码", text)
            load.assert_not_awaited()
        self.assertEqual(before, history.path.read_bytes())

    async def test_ef_cached_only_for_verified_role(self):
        self.card_fixtures()
        api = self.bot.api
        history = self.bot.history
        owner = self.main.owner_of(event())
        first, second = self.main.characters(api.get_binding_list.return_value[1:])
        row = {
            "gachaTs": "1700000000000",
            "seqId": 1,
            "charId": "c",
            "charName": "本地角色",
            "poolId": "special_x",
            "rarity": 6,
            "_pool_type": "Special",
        }
        await history.merge(owner, [(first, [row]), (second, [dict(row, charName="其他服")])])
        await history.merge("other", [(first, [dict(row, charName="其他人")])])
        original = history.path.read_bytes()
        history.fetch = AsyncMock(side_effect=self.main.RequestException("sensitive-url"))
        api.get_ef_gacha_content = AsyncMock()

        async def ask(page=""):
            return (await replies(self.bot.skland_endgacha(event(), "1:endfield:66:1:11", page)))[
                -1
            ]

        with (
            patch.object(self.views.ef_gacha_pool_data, "load", AsyncMock()) as load,
            patch.object(
                self.main.renderer, "render_html", AsyncMock(return_value=None)
            ) as capture,
        ):
            text = await ask()
            self.assertIn("未更新", text)
            self.assertIn("未更新", capture.await_args.args[0])
            self.assertIn("本地角色", text)
            for word in ("其他服", "其他人", "sensitive-url"):
                self.assertNotIn(word, text)
            self.assertIn("未更新", await ask("99"))
            self.assertIn("本地角色", await ask("池-1"))
            empty = await ask("池2-")
            self.assertIn("未更新", empty)
            self.assertIn("没有卡池", empty)
            self.assertIn("失败", (await replies(self.bot.skland_import(event())))[-1])
            load.assert_not_awaited()
            api.get_ef_gacha_content.assert_not_awaited()
        self.assertEqual(original, history.path.read_bytes())
        with patch.object(history, "cached_endfield", AsyncMock()) as read:
            api.get_binding_list.return_value = []
            self.assertIn("角色不存在", await ask())
            api.get_binding_list.side_effect = self.main.RequestException("sensitive-url")
            self.assertIn("失败", await ask())
            read.assert_not_awaited()

    async def test_ef_no_cache_or_unbound(self):
        self.card_fixtures()
        history = self.bot.history
        history.path = history.path.with_name("absent.sqlite3")
        history.fetch = AsyncMock(side_effect=self.main.RequestException("offline"))
        text = (await replies(self.bot.skland_endgacha(event())))[-1]
        self.assertIn("失败", text)
        self.assertFalse(history.path.exists())

        async def remove(*args, **kwargs):
            await replies(self.bot.skland_logout(event(), "1", "确认"))
            raise self.main.RequestException("offline")

        history.fetch.side_effect = remove
        with patch.object(history, "cached_endfield", AsyncMock()) as read:
            self.assertIn("登录", (await replies(self.bot.skland_endgacha(event())))[-1])
            read.assert_not_awaited()

    async def test_unload_stops_manual_and_queued_imports(self):
        bot = self.bot
        bot._sync_slots = asyncio.Semaphore(1)
        entered = asyncio.Event()

        async def pending(*args, **kwargs):
            entered.set()
            await asyncio.Event().wait()

        bot.history.fetch = AsyncMock(side_effect=pending)
        bot.history.merge = AsyncMock()
        first = asyncio.create_task(replies(bot.skland_import(event())))
        await asyncio.wait_for(entered.wait(), 2)
        second = asyncio.create_task(replies(bot.skland_import(event())))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        self.assertEqual(len(bot._tasks), 2)
        await asyncio.wait_for(bot.terminate(), 2)
        for result in (await first, await second, await replies(bot.skland_import(event()))):
            self.assertIn("重载", result[-1])
        self.assertEqual(bot.history.fetch.await_count, 1)
        bot.history.merge.assert_not_awaited()
        self.assertFalse(bot._tasks)

    async def test_unload_waits_for_merge_under_binding_lock(self):
        bot = self.bot
        started, finish = asyncio.Event(), asyncio.Event()

        async def merge(*args):
            started.set()
            await finish.wait()
            return []

        bot.history.fetch = AsyncMock(return_value=[])
        bot.history.merge = merge
        command = asyncio.create_task(replies(bot.skland_import(event())))
        await asyncio.wait_for(started.wait(), 2)
        close = asyncio.create_task(bot.terminate())
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        self.assertTrue(bot.accounts.lock.locked())
        self.assertFalse(close.done())
        finish.set()
        await asyncio.wait_for(close, 2)
        self.assertIn("重载", (await command)[-1])
        self.assertFalse(bot.accounts.lock.locked())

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

    async def test_gacha_uses_cached_avatar_or_light_lookup(self):
        owner = await self.add_second()
        bot = self.bot
        data = self.roster_fixture()
        binding = bot.api.get_binding_list.return_value[0]
        user = await bot.accounts.require(owner)
        url = "https://web.hycdn.cn/arknights/test.png"
        data["status"]["avatar"] = {"url": url}
        bot.view.table.load = AsyncMock()
        row = {"poolId": "test", "charId": "c", "rarity": 5, "pos": 1, "gachaTs": "1700000000000"}
        bot.history.fetch = AsyncMock(return_value=[(binding, [row])])
        with patch.object(
            self.views, "render_gacha_history", AsyncMock(return_value=b"png")
        ) as render:
            bot.api.get_ark_avatar.return_value = url
            await replies(bot.skland_arkgacha(event()))
            bot.api.get_ark_card.assert_not_awaited()
            bot.api.get_ark_avatar.assert_awaited_once_with(
                bot.api.get_credential.return_value, "55"
            )
            self.assertEqual(render.await_args.args[2], {"avatar": {"url": url}, "level": None})
            await bot.card_cache.get(owner, user, object(), binding)
            self.assertIsNone(bot.card_cache.peek("another", user, binding))
            await replies(bot.skland_arkgacha(event()))
            self.assertEqual(render.await_args.args[2]["level"], 120)
            self.assertEqual(bot.api.get_ark_avatar.await_count, 1)
            bot.card_cache.invalidate(owner, user["slot"])
            bot.api.get_ark_avatar.return_value = "https://web.hycdn.cn@invalid.example/path"
            await replies(bot.skland_arkgacha(event()))
            self.assertIsNone(render.await_args.args[2])
            bot.api.get_ark_avatar.side_effect = TimeoutError()
            self.assertEqual((await replies(bot.skland_arkgacha(event())))[-1], b"png")
            self.assertIsNone(render.await_args.args[2])
            self.assertEqual(bot.api.get_ark_card.await_count, 1)

    async def test_ark_unknown_metadata(self):
        self.card_fixtures()
        binding = self.bot.api.get_binding_list.return_value[0]
        table = self.bot.view.table
        table.load = AsyncMock()
        rows = [
            {
                "poolId": "pool",
                "poolName": "测试池",
                "charId": "c",
                "charName": "测试",
                "rarity": 5,
                "pos": 1,
                "gachaTs": "1700000000000",
            }
        ]
        info = {"availCharInfo": {"perAvailList": [{"rarityRank": 5, "charIdList": ["c"]}]}}
        table.gacha_details = [{"gachaPoolId": "pool", "gachaPoolDetail": {"detailInfo": info}}]
        with patch.object(
            self.main.renderer, "render_html", AsyncMock(return_value=None)
        ) as capture:
            _, text = await self.bot.view.render(binding, rows, None, "博士")
            html = capture.await_args.args[0]
            for rendered in (html, text):
                self.assertIn("未分类 1 抽", rendered)
                self.assertIn("六星 UP 未知", rendered)
            self.assertIn("UP率 —", text)
            self.assertIn("资料不足", html)
            self.assertNotIn("限定已垫", html)
            self.assertNotIn('font-[Akrobat]">歪</span>', html)
            self.assertNotIn("None", html)

        async def group():
            with patch.object(
                self.views, "render_gacha_history", AsyncMock(return_value=b"png")
            ) as render:
                await self.bot.view.render(binding, rows, None, "博士")
                return render.await_args.args[0]

        for rule in (None, 999):
            table.gacha_table = [{"gachaPoolId": "pool", "gachaRuleType": rule}]
            result = await group()
            self.assertEqual(
                (result.total_pulls, result.total_six, result.norm_total_pulls), (1, 1, 0)
            )
            self.assertIsNone(result.up_rate)
        table.gacha_table[0]["gachaRuleType"] = 0
        result = await group()
        self.assertEqual(result.norm_total_pulls, 1)
        self.assertIsNone(result.norm_six_spook)
        self.assertIsNone(result.gacha_title.total_score)
        info["upCharInfo"] = {"perCharList": [{"rarityRank": 5, "charIdList": ["c"]}]}
        self.assertEqual((await group()).up_rate, 100.0)
        rows.append(dict(rows[0], charId="other", pos=2))
        result = await group()
        self.assertEqual((result.norm_six_spook, result.up_rate), (1, 50.0))
        rows[0]["rarity"] = 4
        self.assertEqual((await group()).up_rate, 0.0)
        rows[1]["rarity"] = 4
        self.assertIsNone((await group()).up_rate)

    async def test_ark_pool_range_preserves_totals(self):
        self.card_fixtures()
        bot = self.bot
        binding = bot.api.get_binding_list.return_value[0]
        role = "1:arknights:55:1:55"
        bot.view.table.load = AsyncMock()
        bot.view.table.gacha_table = [
            {"gachaPoolId": str(i), "openTime": 100 - i, "gachaRuleType": 4} for i in range(1, 10)
        ]
        rows = [
            {
                "poolId": str(i),
                "poolName": f"范围池{i}",
                "charId": "c",
                "charName": "甲",
                "rarity": 5,
                "pos": 1,
                "gachaTs": str(1700000000000 + i * 1000),
            }
            for i in range(1, 10)
        ]
        bot.history.fetch = AsyncMock(return_value=[(binding, rows)])

        async def ask(*args):
            return (await replies(bot.skland_arkgacha(event(), *args)))[-1]

        for span in ("池0-3", "池8-3", "池-", "池a-2", "池1-9999999"):
            self.assertIn("卡池范围", await ask(span))
        self.assertIn("正整数", await ask("池1-3", "0"))
        self.assertIn("页码应放在", await ask("2", "池2-7"))
        bot.history.fetch.assert_not_awaited()
        with patch.object(
            self.main.renderer, "render_html", AsyncMock(return_value=None)
        ) as capture:
            self.assertIn("共 9 个卡池", await ask("池10-"))
            self.assertIn("共 2 页", await ask("池2-7", "3"))
            bot.api.get_ark_avatar.assert_not_awaited()
            capture.assert_not_awaited()
            first = await ask("池2-7")
            self.assertIn("卡池 2–6 / 9", first)
            self.assertNotIn("范围池1", first)
            second = await ask(role, "池2-7", "2")
            self.assertIn("累计 9 抽 · 六星 9", second)
            self.assertIn("#7 范围池7", second)
            for text in (second, capture.await_args.args[0]):
                self.assertIn("第 2/2 页 · 卡池 7–7 / 9", text)
                self.assertIn("范围池7", text)
                self.assertNotIn("范围池6", text)
                self.assertNotIn("范围池8", text)
            for span, expected in (
                ("池-3", "1–3"),
                ("池8-", "8–9"),
                ("池9-99", "9–9"),
                ("池4-4", "4–4"),
            ):
                self.assertIn(f"卡池 {expected} / 9", await ask(span))

    async def test_ark_pool_pages(self):
        self.card_fixtures()
        binding = self.bot.api.get_binding_list.return_value[0]
        table = self.bot.view.table
        table.load = AsyncMock()
        table.gacha_table = [
            {"gachaPoolId": str(i), "openTime": 100 - i, "gachaRuleType": 4} for i in range(6)
        ]
        records = [
            {
                "poolId": str(i),
                "poolName": f"测试池{i}",
                "charId": "c",
                "charName": "测试",
                "rarity": 5,
                "pos": 1,
                "gachaTs": str(1700000000000 + i * 1000),
            }
            for i in range(6)
        ]
        self.bot.history.fetch = AsyncMock(return_value=[(binding, records)])
        self.bot.api.get_ark_avatar.side_effect = self.main.RequestException("offline")

        async def ask(*args):
            return (await replies(self.bot.skland_arkgacha(event(), *args)))[-1]

        for args in [("0",), ("1:arknights:55:1:55", "-1"), ("9999999",)]:
            self.assertIn("正整数", await ask(*args))
        self.bot.history.fetch.assert_not_awaited()
        with patch.object(
            self.main.renderer, "render_html", AsyncMock(return_value=None)
        ) as capture:
            first = await ask()
            self.assertIn("累计 6 抽 · 六星 6", first)
            self.assertIn("#5 测试池4", first)
            self.assertNotIn("测试池5", first)
            second = await ask("1:arknights:55:1:55", "2")
            html = capture.await_args.args[0]
            for text in (html, second):
                self.assertIn("第 2/2 页", text)
                self.assertIn("测试池5", text)
                self.assertNotIn("测试池4", text)
            self.assertEqual(html.count("6★平均"), 3)
            self.assertNotIn("UP平均", html)
            self.assertIn("累计 6 抽 · 六星 6", second)
            self.assertIn("共 2 页", await ask("3"))
            self.assertEqual(capture.await_count, 2)
            self.bot.api.get_ark_card.assert_not_awaited()
            self.assertEqual(self.bot.api.get_ark_avatar.await_count, 2)
        with patch.object(
            self.views, "render_gacha_history", AsyncMock(return_value=b"png")
        ) as render:
            await ask("2")
            self.assertEqual(render.await_args.args[0].doub_six_avg, 1.0)
            self.assertEqual(render.await_args.kwargs, {"start_index": 5, "end_index": 6})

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
