"""离线测试：不加载 AstrBot、不启动浏览器，不访问在线图片。"""

import asyncio
import sys
import types
import unittest
from datetime import datetime
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

package = types.ModuleType("_skland_render_test")
package.__path__ = [str(Path(__file__).resolve().parents[1])]
sys.modules[package.__name__] = package
from _skland_render_test import config, filters, render


class RenderTest(unittest.IsolatedAsyncioTestCase):
    def test_date_and_proxy(self):
        stamp = int(datetime(2025, 5, 21, 12).timestamp())
        for value in (stamp, str(stamp * 1000)):
            self.assertEqual(filters.format_timestamp_md(value), "05-21")
        self.assertEqual(filters.format_timestamp_md(0), "--")
        self.addCleanup(config.configure_resources, {})
        sources = ["https://mirror.invalid/file", "https://raw.githubusercontent.com/file"]
        config.configure_resources({"github_proxy_url": "https://proxy.invalid/"})
        self.assertEqual(
            config.github_sources(sources), ["https://proxy.invalid/" + sources[-1], *sources]
        )
        config.configure_resources({"github_proxy_url": "auto"})
        self.assertEqual(config.github_sources(sources), sources)

    async def test_resources(self):
        for path in ("fonts/Bender.otf", "images/gacha/laurel_left.svg"):
            route = AsyncMock()
            route.request.url = render.PAGE_URL + path
            await render._serve_resource(route, "")
            route.fulfill.assert_awaited_once_with(path=config.TEMPLATES_DIR / path)
        with patch.object(config, "auto_download_assets", False):
            for path in ("https://example.org/image.png", render.PAGE_URL + "../config.py"):
                route = AsyncMock()
                route.request.url = path
                route.request.resource_type = "image"
                await render._serve_resource(route, "")
                route.abort.assert_awaited_once()

    async def test_concurrent_render_and_failure_cleanup(self):
        renderer = render.Renderer()
        page = AsyncMock()
        page.screenshot.side_effect = [RuntimeError("test"), b"png"]
        browser = Mock(new_page=AsyncMock(return_value=page), close=AsyncMock())
        driver = AsyncMock()
        driver.chromium.launch.return_value = browser
        manager = Mock(start=AsyncMock(return_value=driver))
        with (
            patch.object(render, "PLAYWRIGHT_AVAILABLE", True),
            patch.object(render, "async_playwright", return_value=manager, create=True),
        ):
            with self.assertLogs(render.logger, level="WARNING"):
                images = await asyncio.gather(renderer.render_html("a"), renderer.render_html("b"))
            await renderer.close()
            await renderer.close()
        self.assertEqual(images, [None, b"png"])
        driver.chromium.launch.assert_awaited_once()
        self.assertEqual(page.close.await_count, 2)
        browser.close.assert_awaited_once()
        driver.stop.assert_awaited_once()

    @unittest.skipUnless(find_spec("jinja2") and find_spec("pydantic"), "需要 Jinja2 和 Pydantic")
    async def test_real_templates(self):
        from _skland_render_test.schemas.arknights.gacha.pool import GachaPool
        from _skland_render_test.schemas.arknights.gacha.statistics import (
            GroupedGachaRecord,
        )
        from _skland_render_test.schemas.endfield.gacha.pool import EfGachaPoolInfo
        from _skland_render_test.schemas.endfield.gacha.statistics import (
            EfGroupedGachaRecord,
        )

        character = {"nickname": "<demo>", "channel_master_id": "1", "role_id": "test"}
        stamp = int(datetime(2025, 5, 21, 12).timestamp())
        ark = GroupedGachaRecord(
            pools=[
                GachaPool(
                    gachaPoolId="standard",
                    gachaPoolName="pool",
                    gachaRuleType=0,
                    openTime=stamp,
                    endTime=stamp,
                    up_five_chars=[],
                    up_six_chars=[],
                    records=[
                        {
                            "gacha_ts": stamp,
                            "pulls": [
                                {
                                    "pool_name": "pool",
                                    "char_id": "a",
                                    "char_name": "A",
                                    "rarity": 5,
                                    "is_new": True,
                                    "pos": 0,
                                }
                            ],
                        }
                    ],
                )
            ]
        )
        ef = EfGroupedGachaRecord(
            standard_pools=[
                EfGachaPoolInfo(
                    pool_id="standard",
                    pool_name="pool",
                    records=[
                        {
                            "gacha_ts": stamp,
                            "pulls": [
                                {
                                    "pool_name": "pool",
                                    "item_id": "a",
                                    "item_name": "A",
                                    "rarity": 6,
                                    "is_new": True,
                                    "seq_id": 1,
                                }
                            ],
                        }
                    ],
                )
            ]
        )
        with patch.object(render.renderer, "render_html", return_value=b"png") as capture:
            self.assertEqual(await render.render_gacha_history(ark, character, None), b"png")
            self.assertEqual(await render.render_ef_gacha_history(ef, character), b"png")
        for call in capture.await_args_list:
            self.assertIn("&lt;demo&gt;", call.args[0])
            self.assertIn("05-21", call.args[0])
