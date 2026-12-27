"""公开资料加载：所有网络与时间均由测试控制。"""

import asyncio
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import ModuleType
from unittest.mock import patch

import httpx

package = ModuleType("_resources_plugin")
package.__path__ = [str(Path(__file__).resolve().parents[1])]
sys.modules[package.__name__] = package
from _resources_plugin import data_source as ds


class ResourceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cache = self.root / "cache"
        self.ef = self.cache / "ef.json"
        self.clock = 100
        self.calls = []
        self.responses = {}
        self.enterContext(
            patch.multiple(
                ds,
                CACHE_DIR=self.cache,
                EF_POOL_CACHE_FILE=self.ef,
                PLUGIN_DIR=self.root,
                monotonic=lambda: self.clock,
                github_sources=lambda xs: xs[-1:],
            )
        )
        self.client = httpx.AsyncClient
        client = self.client
        self.enterContext(
            patch.object(
                httpx,
                "AsyncClient",
                side_effect=lambda **kw: client(transport=httpx.MockTransport(self.get), **kw),
            )
        )
        self.rules = ds.GITHUB_GACHA_TABLE_URLS[-1]
        self.details = ds.PRTS_GACHA_TABLE_URL
        self.end = ds.EF_GACHA_POOL_TABLE_URLS[-1]

    async def get(self, request):
        url = str(request.url)
        self.calls.append(url)
        await asyncio.sleep(0)
        if url not in self.responses:
            raise httpx.ConnectError("offline")
        return httpx.Response(200, json=self.responses[url])

    async def test_branch_names_paging_conflicts_and_restart(self):
        base = self.rules.rsplit("/", 1)[0]
        entry = {
            "name": "甲",
            "rarity": 5,
            "profession": "WARRIOR",
            "position": "MELEE",
            "subProfessionId": "Lord",
        }
        self.responses[base + "/character_table.json"] = {"char_1": entry, "char_2": entry}
        catalog = ds.OperatorCatalog()
        entries = await catalog.load()
        self.assertEqual(entries["char_1"].position, "近战位")
        self.assertEqual(entries["char_1"].branch, "lord")
        self.assertEqual(len(self.calls), 2)
        offsets = []

        async def respond(req):
            if req.url.host != "prts.wiki":
                return await self.get(req)
            self.assertEqual(
                req.url.params["join_on"], "chara._pageName=chara_extra_info._pageName"
            )
            self.assertIn("chara_extra_info.race=race", req.url.params["fields"])
            offset = int(req.url.params["offset"])
            offsets.append(offset)
            rows = (
                [{"title": {"char_id": f"char_other{i}", "branch": "其他"}} for i in range(500)]
                if not offset
                else [
                    {
                        "title": {
                            "char_id": "char_1",
                            "branch": "领主",
                            "gender": "女性",
                            "race": "菲林／萨卡兹、菲林",
                        }
                    }
                ]
            )
            return httpx.Response(200, json={"cargoquery": rows})

        with patch.object(
            ds, "_client", side_effect=lambda: self.client(transport=httpx.MockTransport(respond))
        ):
            result = await catalog.load(branches=True)
        self.assertEqual(offsets, [0, 500])
        self.assertEqual(result["char_2"].branch_name, "领主")
        self.assertEqual(result["char_1"].gender, "女")
        self.assertEqual(result["char_1"].races, {"菲林", "萨卡兹"})
        self.assertFalse(result["char_2"].gender or result["char_2"].races)
        path = catalog.branches.path
        previous = path.read_bytes()
        bad = [{"char_id": "char_1", "branch": "领主"}, {"char_id": "char_2", "branch": "其他"}]
        with patch.object(catalog.branches, "_download", return_value=ds.json.dumps(bad).encode()):
            await catalog.load(force=True)
        self.assertIn("沿用缓存", catalog.branches.status)
        self.assertEqual(path.read_bytes(), previous)
        self.responses.clear()
        self.assertEqual(await ds.OperatorCatalog().load(branches=True), result)
        legacy = catalog.branches._decode(ds.json.dumps(bad[:1]).encode())
        self.assertEqual(legacy, ({"lord": "领主"}, {}))
        with self.assertRaises(TypeError):
            catalog.branches._decode(ds.json.dumps([dict(bad[0], race=[])]).encode())

    async def test_handbook_missing_fields_and_form_fallback(self):
        base = self.rules.rsplit("/", 1)[0]
        url = base + "/handbook_info_table.json"
        entry = {"name": "甲", "rarity": 4, "profession": "CASTER", "subProfessionId": "caster"}
        self.responses[base + "/character_table.json"] = {"char_1": entry}
        self.responses[base + "/char_patch_table.json"] = {
            "infos": {"char_1": {"tmplIds": ["char_2"]}},
            "patchChars": {"char_2": entry},
        }
        self.responses[url] = {
            "handbookDict": {
                "char_1": {
                    "charID": "char_1",
                    "storyTextAudio": [
                        {"stories": [{"storyText": "【性别】男\r\n【代号】甲"}]},
                        {"stories": [{"storyText": "【种族】萨卡兹／菲林\n【性别】女"}]},
                    ],
                }
            }
        }
        rows = [
            {"char_id": "char_1", "gender": "女", "race": "不公开", "branch": "术师"},
            {"char_id": "char_2", "gender": "女", "branch": "术师"},
        ]
        catalog = ds.OperatorCatalog()
        with patch.object(catalog.branches, "_download", return_value=ds.json.dumps(rows).encode()):
            await catalog.load(branches=True)
            await catalog.load(gender=True)
            self.assertNotIn(url, self.calls)
            entries = await catalog.load(race=True)
            self.assertEqual(entries["char_1"].races, {"未公开"})
            self.assertEqual(entries["char_2"].races, {"萨卡兹", "菲林"})
            self.assertEqual(entries["char_2"].gender, "女")
            self.assertEqual(self.calls.count(url), 1)
        previous = catalog.handbook.path.read_bytes()
        self.responses[url] = {"handbookDict": {"char_1": {"charID": "char_9"}}}
        await catalog.load(force=True)
        self.assertIn("沿用缓存", catalog.handbook.status)
        self.assertEqual(catalog.handbook.path.read_bytes(), previous)
        self.responses.clear()
        self.assertEqual(await ds.OperatorCatalog().load(race=True), entries)
        with patch.object(ds, "CACHE_DIR", self.root / "without-prts"):
            isolated = ds.OperatorCatalog()
            isolated.snapshots = catalog.snapshots.copy()
            self.responses[url] = ds.json.loads(previous)
            fallback = await isolated.load(gender=True, race=True)
            self.assertIsNone(isolated.metadata)
            self.assertEqual(fallback["char_2"].gender, "男")
            self.assertEqual(fallback["char_1"].races, {"萨卡兹", "菲林"})

    async def test_release_order_no_profile_and_alternate_forms(self):
        base = self.rules.rsplit("/", 1)[0]
        entry = {"rarity": 5, "profession": "WARRIOR", "displayNumber": "A"}
        self.responses[base + "/character_table.json"] = {
            "char_1": entry,
            "char_2": dict(entry, displayNumber="B"),
        }
        self.responses[base + "/char_patch_table.json"] = {
            "infos": {"char_2": {"tmplIds": ["char_3"]}},
            "patchChars": {"char_3": dict(entry, displayNumber=None), "char_4": entry},
        }
        url = base + "/handbook_info_table.json"
        self.responses[url] = {
            "handbookDict": {
                "char_2": {},
                "char_1": {"storyTextAudio": [{"stories": [{"storyText": "【性别】男"}]}]},
            }
        }
        catalog = ds.OperatorCatalog()
        entries = await catalog.load(release=True)
        self.assertEqual([e.release for e in entries.values()], [1, 0, 0, 1])
        self.assertEqual(len(self.calls), 3)
        self.responses.clear()
        self.assertEqual(await ds.OperatorCatalog().load(release=True), entries)

    async def test_power_table_and_legacy_ids(self):
        base = self.rules.rsplit("/", 1)[0]
        entry = {"rarity": 5, "profession": "WARRIOR", "nationId": "old"}
        self.responses[base + "/character_table.json"] = {
            "char_1": dict(entry, mainPower={"nationId": "a", "groupId": "b", "teamId": "c"}),
            "char_2": entry,
        }
        url = base + "/handbook_team_table.json"
        self.responses[url] = {"a": {"powerName": "炎"}, "b": {"powerName": "罗德岛"}}
        catalog = ds.OperatorCatalog()
        raw = await catalog.load()
        self.assertNotIn(url, self.calls)
        self.assertEqual(raw["char_1"].power_ids, ("a", "b", "c"))
        self.assertEqual(raw["char_2"].power_ids, ("old",))
        result = await catalog.load(factions=True)
        self.assertEqual(result["char_1"].power_names, ("炎", "罗德岛", ""))
        self.assertEqual(self.calls.count(url), 1)
        self.assertFalse(any("prts" in call or "handbook_info" in call for call in self.calls))
        self.responses[url] = {"a": {"powerName": []}}
        self.assertEqual(await ds.OperatorCatalog().load(factions=True), result)

    async def test_operator_catalog_cache_and_forms(self):
        updater = ds.ResourceUpdater(ds.GachaTableData())
        base = self.rules.rsplit("/", 1)[0]
        main = base + "/character_table.json"
        patch_url = base + "/char_patch_table.json"
        entry = {"name": "阿米娅", "rarity": 4, "profession": "CASTER"}
        self.responses[main] = {
            "char_002": entry,
            "token_1": entry,
            "char_hidden": {**entry, "isNotObtainable": True},
            "char_bad": {**entry, "rarity": True},
        }
        self.responses[patch_url] = {
            "patchChars": {"char_1001": {**entry, "profession": "WARRIOR", "isNotObtainable": True}}
        }
        report = await updater.update("box")
        self.assertEqual(report.count("已更新并缓存"), 2)
        entries = await updater.catalog.load()
        self.assertEqual(self.calls[:2], [main, patch_url])
        self.assertTrue(self.calls[2].startswith("https://prts.wiki/api.php?"))
        self.assertEqual(
            self.calls[3:], [base + "/handbook_info_table.json", base + "/handbook_team_table.json"]
        )
        self.assertEqual(set(entries), {"char_002", "char_1001"})
        self.assertEqual(entries["char_002"].profession, "术师")
        self.assertEqual(entries["char_1001"].profession, "近卫")
        self.assertEqual(entries["char_002"].stars, 5)
        self.responses[main] = {"char_bad": None}
        del self.responses[patch_url]
        self.assertEqual((await updater.update("box")).count("沿用缓存"), 2)
        self.assertEqual(await ds.OperatorCatalog().load(), entries)

    async def test_identical_cache_skips_write_but_not_order_change(self):
        url = self.rules.rsplit("/", 1)[0] + "/handbook_info_table.json"
        records = {
            "char_a": {"storyTextAudio": [{"stories": [{"storyText": "【性别】女"}]}]},
            "char_b": {"extra": "x" * 70000},
        }
        self.responses[url] = {"handbookDict": records}
        source = ds.OperatorCatalog().handbook
        async with self.client(transport=httpx.MockTransport(self.get)) as client:
            await source.refresh(client, [url], {})
            cold = ds.OperatorCatalog().handbook
            with patch.object(ds, "_publish", side_effect=AssertionError("重复写盘")):
                cached = await cold.refresh(client, [url], {})
                self.assertEqual(list(cached), ["char_a", "char_b"])
                self.assertIn("缓存无变化", cold.status)
                self.assertEqual(self.calls, [url, url])
            original = source.path.read_bytes()
            source.path.write_bytes(original + b"!")
            source.due = 0
            await source.refresh(client, [url], cached)
            self.assertEqual(source.path.read_bytes(), original)
            self.responses[url] = {"handbookDict": dict(reversed(records.items()))}
            source.due = 0
            await source.refresh(client, [url], cached)
            self.assertEqual(list(source._decode(source.path.read_bytes())), ["char_b", "char_a"])

    async def test_ef_equivalent_cache_and_repair(self):
        table = ds.EfGachaPoolTableData()
        self.cache.mkdir()
        self.responses[self.end] = {"p": {"pool_name": "甲"}}
        self.ef.write_text(ds.json.dumps(self.responses[self.end], indent=4), encoding="utf-8")
        with patch.object(ds, "_publish", side_effect=AssertionError("重复写盘")):
            self.assertTrue(await table.load(force=True))
            self.assertIn("缓存无变化", table.report()[0])
        for broken in (b"{", b'{"p":{}}', None):
            if broken is None:
                self.ef.unlink()
            else:
                self.ef.write_bytes(broken)
            self.assertTrue(await table.load(force=True))
            self.assertIn("已更新并缓存", table.report()[0])
            self.assertEqual(ds.json.loads(self.ef.read_bytes()), self.responses[self.end])

    async def test_cancel_waits_for_cache_publication(self):
        updater = ds.ResourceUpdater(ds.GachaTableData())
        self.responses[self.rules] = {"gachaPoolClient": [{"gachaPoolId": "a", "gachaRuleType": 0}]}
        loop = asyncio.get_running_loop()
        entered, resume = asyncio.Event(), threading.Event()
        publish = ds._publish

        def pause_write(path, content):
            loop.call_soon_threadsafe(entered.set)
            if resume.wait(3):
                publish(path, content)

        with patch.object(ds, "_publish", pause_write):
            task = asyncio.create_task(updater.update("ak"))
            try:
                await asyncio.wait_for(entered.wait(), 2)
                task.cancel()
                await asyncio.sleep(0)
                self.assertTrue(updater.lock.locked())
                self.assertFalse(task.done())
            finally:
                resume.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertTrue((self.cache / "ark_rules.json").exists())
        self.assertFalse(updater.lock.locked())

    async def test_daily_refresh_holds_lock_through_catalog(self):
        updater = ds.ResourceUpdater(ds.GachaTableData())
        updater.tables["ef"] = ds.EfGachaPoolTableData()
        entered, resume = asyncio.Event(), asyncio.Event()

        async def wait_catalog(*, force):
            self.assertTrue(force)
            entered.set()
            await resume.wait()

        updater.catalog.load = wait_catalog
        daily = asyncio.create_task(updater.update("all", include_catalog=True))
        await asyncio.wait_for(entered.wait(), 2)
        self.assertEqual(self.calls, [self.rules, self.details, self.end])
        self.assertIn("正在更新", await updater.update("ak"))
        resume.set()
        self.assertIn("干员主表", await daily)
        self.assertFalse(updater.lock.locked())

    async def test_manual_update_scope_and_concurrency(self):
        ark = ds.GachaTableData()
        ef = ds.EfGachaPoolTableData()
        with patch.object(ds, "ef_gacha_pool_data", ef):
            updater = ds.ResourceUpdater(ark)
        self.assertIn("用法", await updater.update("img"))
        self.assertFalse(self.calls)
        self.responses[self.end] = {"p": {"pool_name": "new"}}
        self.responses[self.rules] = {"gachaPoolClient": [{"gachaPoolId": "a", "gachaRuleType": 0}]}
        report, duplicate = await asyncio.gather(updater.update(""), updater.update("ak"))
        self.assertIn("正在更新", duplicate)
        self.assertEqual(self.calls, [self.rules, self.details, self.end])
        self.assertIn("方舟分类：已更新并缓存（1 池）", report)
        self.assertIn("UP 详情：更新失败，暂无可用资料", report)
        self.assertIn("终末地卡池：已更新并缓存", report)
        self.responses.clear()
        self.calls.clear()
        self.assertIn("沿用缓存", await updater.update("AK"))
        self.assertEqual(self.calls, [self.rules, self.details])
        self.responses[self.end] = {"q": {"pool_name": "next"}}
        with patch.object(Path, "replace", side_effect=OSError("private_marker")):
            report = await updater.update("ef")
        self.assertIn("仅内存可用", report)
        self.assertNotIn("private_marker", report)
        self.assertEqual(ef.get_pool("q").pool_name, "next")

    async def test_invalid_proxy_reads_cache_without_direct_request(self):
        self.cache.mkdir()
        self.ef.write_text('{"p":{"pool_name":"cached"}}', encoding="utf-8")
        source = ds.EfGachaPoolTableData()
        with patch.object(httpx, "AsyncClient", side_effect=httpx.InvalidURL("sensitive")) as init:
            with self.assertLogs(ds.logger, level="WARNING") as logs:
                self.assertTrue(await source.load())
            self.assertNotIn("sensitive", str(logs.output))
            init.assert_called_once()
        self.assertEqual(source.get_pool("p").pool_name, "cached")
        self.assertEqual(self.calls, [])

    async def test_independent_retry_and_restart(self):
        source = ds.GachaTableData()
        self.responses[self.rules] = {"gachaPoolClient": [{"gachaPoolId": "a", "gachaRuleType": 0}]}
        self.assertTrue(all(await asyncio.gather(*(source.load() for _ in range(5)))))
        self.assertEqual(self.calls, [self.rules, self.details])
        self.assertEqual(source.gacha_details, [])
        self.responses[self.details] = {
            "gachaPoolClient": [
                {"gachaPoolId": "a", "gachaPoolDetail": {"detailInfo": {"upCharInfo": {}}}}
            ]
        }
        self.clock += 59
        await source.load()
        self.assertEqual(len(self.calls), 2)
        self.clock += 1
        await source.load()
        self.assertEqual(self.calls, [self.rules, self.details, self.details])
        self.assertEqual(source.gacha_details[0]["gachaPoolId"], "a")
        self.clock += 86400
        self.responses[self.rules]["gachaPoolClient"].append(None)
        self.responses[self.details] = {"gachaPoolClient": []}
        await source.load()
        self.assertEqual(len(self.calls), 5)
        self.responses.clear()
        restarted = ds.GachaTableData()
        self.assertTrue(await restarted.load())
        self.assertEqual(restarted.gacha_table, source.gacha_table)
        self.assertEqual(restarted.gacha_details, source.gacha_details)
        self.assertTrue(restarted.gacha_table and restarted.gacha_details)

    async def test_ef_legacy_recovery_and_bad_refresh(self):
        legacy = self.root / ".cache" / self.ef.name
        legacy.parent.mkdir()
        legacy.write_text('{"p":{"pool_name":"old"}}', encoding="utf-8")
        source = ds.EfGachaPoolTableData()
        await asyncio.gather(source.load(), source.load())
        self.assertEqual(self.calls, [self.end])
        self.assertEqual(source.get_pool("p").pool_name, "old")
        self.responses[self.end] = {"p": {"pool_name": "new"}}
        self.clock += 60
        await source.load()
        original = self.ef.read_bytes()
        self.assertEqual(source.get_pool("p").pool_name, "new")
        self.responses[self.end] = {"p": {"pool_name": "partial"}, "bad": {}}
        self.assertTrue(await source.load(force=True))
        self.assertEqual(source.get_pool("p").pool_name, "new")
        self.assertEqual(self.ef.read_bytes(), original)
        self.responses.clear()
        restarted = ds.EfGachaPoolTableData()
        await restarted.load()
        self.assertEqual(restarted.get_pool("p").pool_name, "new")

    async def test_no_cache_then_recover_and_failed_replace(self):
        source = ds.EfGachaPoolTableData()
        self.assertFalse(await source.load())
        self.assertFalse(self.ef.exists())
        self.clock += 60
        self.responses[self.end] = {"p": {"pool_name": "valid"}}
        self.assertTrue(await source.load())
        previous = self.ef.read_bytes()
        self.responses[self.end] = {"p": {"pool_name": "latest"}}
        with patch.object(Path, "replace", side_effect=OSError("read only")):
            await source.load(force=True)
        self.assertEqual(source.get_pool("p").pool_name, "latest")
        self.assertEqual(self.ef.read_bytes(), previous)
        self.assertEqual(list(self.cache.iterdir()), [self.ef])
