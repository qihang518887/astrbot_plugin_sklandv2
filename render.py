"""
Playwright渲染模块 - 将HTML渲染为图片
"""

import asyncio
import logging
from pathlib import Path
from urllib.parse import unquote, urlsplit

from . import config

logger = logging.getLogger("skland_render")

try:
    from playwright.async_api import async_playwright
    PLAYWRIGHT_AVAILABLE = True
except ImportError:
    PLAYWRIGHT_AVAILABLE = False
    logger.warning("Playwright not installed, image rendering disabled")

TEMPLATE_DIR = config.TEMPLATES_DIR
PAGE_URL = "https://skland.invalid/"


async def _serve_resource(route, html: str):
    """给模板和字体一个同源地址，不开启文件访问或监听本地端口。"""
    request = route.request
    if request.url == PAGE_URL:
        return await route.fulfill(content_type="text/html; charset=utf-8", body=html)
    if request.url.startswith(PAGE_URL):
        path = unquote(urlsplit(request.url).path).lstrip("/")
        root = config.CACHE_DIR if path.startswith("avatar/") else TEMPLATE_DIR
        asset = (root / path).resolve()
        if (asset.is_relative_to(root.resolve()) and asset.is_file()
                and asset.suffix.lower() in {".otf", ".png", ".svg"}):
            return await route.fulfill(path=asset)
    elif (config.auto_download_assets and request.resource_type == "image"
          and request.url.startswith("https://")):
        return await route.continue_()
    await route.abort()


class Renderer:
    """Playwright渲染器"""

    def __init__(self):
        self._playwright = None
        self._browser = None
        self._lock = asyncio.Lock()

    async def _ensure_browser(self):
        if not PLAYWRIGHT_AVAILABLE:
            return False
        if self._browser is not None and self._browser.is_connected():
            return True
        if self._playwright is None:
            self._playwright = await async_playwright().start()
        self._browser = await self._playwright.chromium.launch(headless=True)
        return True

    async def close(self):
        async with self._lock:
            browser, self._browser = self._browser, None
            driver, self._playwright = self._playwright, None
            try:
                if browser:
                    await browser.close()
            finally:
                if driver:
                    await driver.stop()

    async def render_html(self, html_content: str, viewport: dict | None = None) -> bytes | None:
        # 串行截图，避免大图同时挤占内存或卸载时关闭正在使用的浏览器。
        async with self._lock:
            try:
                if not await self._ensure_browser():
                    return None
                page = await self._browser.new_page(
                    viewport=viewport or {"width": 1200, "height": 1},
                    device_scale_factor=1.5,
                )
                try:
                    await page.route("**/*", lambda route: _serve_resource(route, html_content))
                    await page.goto(PAGE_URL, wait_until="load")
                    await page.evaluate("""async () => {
                        await document.fonts.ready;
                        await Promise.all(Array.from(document.images, img =>
                            img.decode().catch(() => { img.style.visibility = 'hidden'; })));
                    }""")
                    return await page.screenshot(type="png", full_page=True)
                finally:
                    await page.close()
            except Exception as e:  # noqa: BLE001 - 浏览器驱动异常统一降级为文本
                logger.warning("抽卡截图失败: %s", type(e).__name__)
                return None

    async def render_template(self, template_name: str, context: dict, filters: dict | None = None,
                              viewport: dict | None = None) -> bytes | None:
        """渲染Jinja2模板为图片，支持自定义过滤器"""
        try:
            from jinja2 import Environment, FileSystemLoader
            env = Environment(loader=FileSystemLoader(str(TEMPLATE_DIR)), autoescape=True)
            if filters:
                env.filters.update(filters)
            template = env.get_template(template_name)
            html_content = template.render(**context)
            return await self.render_html(html_content, viewport)
        except Exception as e:  # noqa: BLE001 - 模板与过滤器失败不应影响已入库数据
            logger.error("抽卡模板生成失败: %s", type(e).__name__)
            return None


async def render_gacha_history(
    record,
    character,
    status,
    gacha_data = None,
    start_index: int = 0,
    end_index: int | None = None,
    cache_dir: Path | None = None,
) -> bytes | None:
    """使用nonebot样式渲染抽卡历史记录"""
    from .filters import charId_to_avatarUrl, format_timestamp_md

    ctx = {
        "record": record,
        "character": character,
        "status": status,
        "start_index": start_index,
        "end_index": end_index,
    }
    flt = {
        "charId_to_avatarUrl": charId_to_avatarUrl,
        "format_timestamp_md": format_timestamp_md,
    }
    return await renderer.render_template(
        "gacha.html.jinja2",
        ctx,
        filters=flt,
        viewport={"width": 720, "height": 1},
    )


async def render_ef_gacha_history(
    record,
    character,
    avatar_url: str = "",
    start_index: int | None = None,
    end_index: int | None = None,
) -> bytes | None:
    """使用nonebot样式渲染终末地抽卡历史记录"""
    from .filters import ef_charId_to_avatarUrl, format_timestamp_md

    ctx = {
        "record": record,
        "character": character,
        "avatar_url": avatar_url,
        "start_index": start_index,
        "end_index": end_index,
    }
    flt = {
        "format_timestamp_md": format_timestamp_md,
        "ef_charId_to_avatarUrl": ef_charId_to_avatarUrl,
    }
    return await renderer.render_template(
        "ef_gacha.html.jinja2",
        ctx,
        filters=flt,
        viewport={"width": 800, "height": 1},
    )


renderer = Renderer()
