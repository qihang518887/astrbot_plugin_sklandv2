"""森空岛 V2：AstrBot 命令、通知与插件生命周期。"""

import asyncio
import random
import sqlite3
from collections import defaultdict
from datetime import date
from io import BytesIO

import astrbot.api.message_components as Comp
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.star import Context, Star, StarTools, register

from .accounts import (
    GROUPS,
    Accounts,
    BindingError,
    identity,
    owner_of,
    status_text,
    summary,
)
from .config import configure_resources
from .exception import LoginException, RequestException, UnauthorizedException
from .gacha_sync import GachaSync
from .gacha_view import GachaView
from .render import renderer
from .skland_api import SklandAPI

PLUGIN_NAME = "astrbot_plugin_sklandv2"
ACCOUNT_ERRORS = (BindingError, LoginException, UnauthorizedException, RequestException)
SYNC_ERRORS = (*ACCOUNT_ERRORS, sqlite3.Error, OSError)
HELP = """🎮 森空岛 V2
/sklandqrcode · 私聊扫码绑定（推荐）
/sklandlogin <token> · 私聊绑定
/sklandlogout · 私聊解绑
/sklandsign · 手动签到
/sklandstatus · 查看今日签到记录
/sklandcard · 查看绑定角色
/sklandarkgacha · 明日方舟抽卡分析
/sklandendgacha · 终末地抽卡分析
/sklandimport · 手动同步抽卡历史
/sklandgroup · 切换本群签到汇总订阅
/sklandusers · 用户统计（管理员）
绑定后自动签到并同步抽卡，请勿在群内发送令牌。"""


def failure(action, exc):
    if isinstance(exc, BindingError):
        return str(exc)
    logger.warning(f"{action}失败：{type(exc).__name__}")
    if isinstance(exc, (LoginException, UnauthorizedException)):
        return f"{action}失败，请私聊使用 /sklandqrcode 重新登录"
    if isinstance(exc, RequestException):
        return f"{action}失败，接口未返回完整数据，请稍后重试"
    return f"{action}失败，请稍后重试或联系管理员"


@register(PLUGIN_NAME, "AstrBot", "森空岛V2插件(明日方舟/终末地)", "2.1.0")
class SklandPluginV2(Star):
    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.config = config
        configure_resources(config)
        self.api = SklandAPI(max_retries=3)
        self.accounts = Accounts(self, self.api, config)
        self.history = GachaSync(self.api, StarTools.get_data_dir(PLUGIN_NAME))
        self.view = GachaView(self.api)
        self.scheduler = AsyncIOScheduler()
        self._tasks = set()
        self._sync_slots = asyncio.Semaphore(3)
        self._closing = False

    async def initialize(self):
        if self.config.get("auto_sign_enabled", True):
            self.scheduler.add_job(
                self._auto_sign_all_users,
                "cron",
                hour=max(0, min(23, self.config.get("auto_sign_hour", 1))),
                id="sklandv2_auto_sign",
                replace_existing=True,
                misfire_grace_time=3600,
            )
            self.scheduler.start()

    async def terminate(self):
        self._closing = True
        if self.scheduler.running:
            self.scheduler.shutdown(wait=False)
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        try:
            await renderer.close()
        finally:
            await self.api.close()

    async def _notify(self, umo, text):
        try:
            await self.context.send_message(umo, MessageChain().message(text))
        except Exception as exc:  # noqa: BLE001 - 各平台适配器的发送异常不同，不能阻断其他通知
            logger.warning(f"通知发送失败：{type(exc).__name__}")

    async def _auto_sign_all_users(self):
        if self._closing or not self.config.get("auto_sign_enabled", True):
            return
        task = asyncio.current_task()
        self._tasks.add(task)
        try:
            states = defaultdict(list)
            delay = self.config.get("auto_sign_delay", 10)
            for owner, user in (await self.accounts.active()).items():
                if delay > 0:
                    await asyncio.sleep(random.uniform(0, delay))
                try:
                    updated = await self.accounts.sign(owner, user)
                    state = updated["sign"]["state"]
                except BindingError:
                    continue  # 等待期间已解绑或换绑
                except Exception as exc:  # noqa: BLE001 - 隔离单个账号，不输出响应内容
                    logger.warning(f"自动签到失败：{type(exc).__name__}")
                    state = "失败"
                states[user["platform"]].append(state)
            for group in (await self.accounts.active(GROUPS)).values():
                results = states.get(group["platform"])
                if results:
                    await self._notify(group["umo"], summary(results))
        finally:
            self._tasks.discard(task)

    @filter.command("skland")
    async def skland(self, event: AstrMessageEvent):
        yield event.plain_result(HELP)

    @filter.command("sklandlogin")
    async def skland_login(self, event: AstrMessageEvent, token: str = ""):
        async for reply in self._login(event, token.strip()):
            yield reply

    @filter.command("sklandqrcode")
    async def skland_qrcode(self, event: AstrMessageEvent):
        async for reply in self._login(event, None):
            yield reply

    async def _login(self, event, token):
        try:
            expected = await self.accounts.prepare(event)
            owner = owner_of(event)
            if token == "":
                yield event.plain_result(
                    "请私聊使用 /sklandqrcode，或从 https://web-api.hypergryph.com/account/info/hg 获取 content 后发送 /sklandlogin <token>"
                )
                return
            if token is None:
                import qrcode

                scan_id = await self.api.get_scan()
                image = BytesIO()
                qrcode.make(f"hypergryph://scan_login?scanId={scan_id}").save(image, format="PNG")
                yield event.plain_result(
                    "请本人用森空岛 APP 扫码登录，二维码两分钟内有效，请勿转发"
                )
                yield event.chain_result([Comp.Image.fromBytes(image.getvalue())])
                for _ in range(60):
                    await asyncio.sleep(2)
                    if self._closing:
                        return
                    code = await self.api.get_scan_status(scan_id)
                    if code:
                        token = await self.api.get_token_by_scan_code(code)
                        break
                else:
                    yield event.plain_result("二维码已超时，请重新获取")
                    return
            user, cred, bindings = await self.accounts.bind(event, token, expected)
        except (*ACCOUNT_ERRORS, ImportError, OSError, ValueError, KeyError) as exc:
            yield event.plain_result(failure("登录", exc))
            return
        try:
            updated = await self.accounts.sign(owner, user, cred=cred, bindings=bindings)
            text = status_text(updated, self.config.get("show_player_name", True))
        except BindingError as exc:
            yield event.plain_result(str(exc))
            return
        except Exception as exc:  # noqa: BLE001 - 已保存绑定，后续异常不能误报为登录失败
            text = failure("签到", exc)
        if bindings and not self._closing:
            task = asyncio.create_task(self._auto_import(owner, user))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
            text += "\n正在同步抽卡历史…"
        yield event.plain_result(f"✅ 绑定成功\n{text}")

    @filter.command("sklandlogout")
    async def skland_logout(self, event: AstrMessageEvent):
        if not event.is_private_chat() or event.get_group_id():
            yield event.plain_result("请在私聊中解绑")
            return
        removed = await self.accounts.logout(owner_of(event))
        yield event.plain_result("已解绑，抽卡历史保留" if removed else "尚未绑定")

    @filter.command("sklandsign")
    async def skland_sign(self, event: AstrMessageEvent):
        try:
            user = await self.accounts.sign(owner_of(event))
            text = status_text(user, self.config.get("show_player_name", True))
        except ACCOUNT_ERRORS as exc:
            text = failure("签到", exc)
        yield event.plain_result(text)

    @filter.command("sklandstatus")
    async def skland_status(self, event: AstrMessageEvent):
        try:
            if event.get_group_id():
                platform = str(event.get_platform_id())
                group = identity(platform, event.get_group_id())
                if group not in await self.accounts.active(GROUPS):
                    yield event.plain_result("本群未订阅签到汇总，请私聊查看个人状态")
                    return
                today = date.today().isoformat()
                reports = [
                    u.get("sign", {})
                    for u in (await self.accounts.active()).values()
                    if u["platform"] == platform
                ]
                text = summary(
                    r["state"] if r.get("date") == today else "暂无记录" for r in reports
                )
            else:
                user = await self.accounts.require(owner_of(event))
                text = status_text(user, self.config.get("show_player_name", True))
        except BindingError as exc:
            text = failure("查询状态", exc)
        yield event.plain_result(text)

    @filter.command("sklandcard")
    async def skland_card(self, event: AstrMessageEvent):
        try:
            owner = owner_of(event)
            user = await self.accounts.require(owner)
            _, bindings = await self.accounts.authenticate(user["token"])
            await self.accounts.require(owner, user)
            lines = ["📋 绑定的角色" if bindings else "没有找到绑定角色"]
            for binding in bindings:
                name = (
                    binding.nickname
                    if self.config.get("show_player_name", True)
                    else user["last_username"]
                )
                lines.append(
                    f"{binding.game_name} · {name}\nUID: {binding.uid} · {binding.channel_name}"
                )
            yield event.plain_result("\n".join(lines))
        except ACCOUNT_ERRORS as exc:
            yield event.plain_result(failure("查询角色", exc))

    async def _sync(self, owner, user, game=None):
        async with self._sync_slots:
            await self.accounts.require(owner, user)
            cred, bindings = await self.accounts.authenticate(user["token"])
            batches = await self.history.fetch(user["token"], game, cred=cred, bindings=bindings)
            async with self.accounts.lock:
                await self.accounts.require(owner, user)
                return cred, await self.history.merge(owner, batches)

    async def _import_text(self, owner, user):
        _, batches = await self._sync(owner, user)
        if not batches:
            return "未找到可同步的角色"
        lines = [f"{b.game_name} · {b.channel_name}：{len(records)} 条" for b, records in batches]
        return "📥 同步完成，本地去重后历史：\n" + "\n".join(lines)

    async def _auto_import(self, owner, user):
        try:
            text = await self._import_text(owner, user)
        except BindingError:
            return
        except Exception as exc:  # noqa: BLE001 - 后台任务没有命令异常处理器
            text = failure("自动同步", exc)
        try:
            await self.accounts.require(owner, user)
            await self._notify(user["umo"], text)
        except BindingError as exc:
            logger.warning(f"已跳过同步通知：{type(exc).__name__}")

    @filter.command("sklandimport")
    async def skland_import(self, event: AstrMessageEvent):
        try:
            owner = owner_of(event)
            user = await self.accounts.require(owner)
            yield event.plain_result("正在同步抽卡历史…")
            yield event.plain_result(await self._import_text(owner, user))
        except SYNC_ERRORS as exc:
            yield event.plain_result(failure("同步", exc))

    @filter.command("sklandarkgacha")
    async def skland_arkgacha(self, event: AstrMessageEvent):
        async for reply in self._analysis(event, "arknights"):
            yield reply

    @filter.command("sklandendgacha")
    async def skland_endgacha(self, event: AstrMessageEvent):
        async for reply in self._analysis(event, "endfield"):
            yield reply

    async def _analysis(self, event, game):
        try:
            owner = owner_of(event)
            user = await self.accounts.require(owner)
            yield event.plain_result("正在同步并分析抽卡历史…")
            cred, batches = await self._sync(owner, user, game)
            if not batches:
                yield event.plain_result("未绑定该游戏角色")
                return
            for binding, records in batches:
                name = (
                    binding.nickname
                    if self.config.get("show_player_name", True)
                    else user["last_username"]
                )
                if game == "endfield":
                    records, extra = self.view.split_ef_records(records)
                    if extra:
                        await self.accounts.require(owner, user)
                        yield event.plain_result(
                            f"{name} · 独立统计（不计入图表）\n" + "\n".join(extra)
                        )
                        if not records:
                            continue
                image = None
                if records:
                    try:
                        image = await self.view.render(binding, records, cred, name)
                    except (ValueError, KeyError, OSError, RequestException) as exc:
                        logger.warning(f"抽卡图片生成失败：{type(exc).__name__}")
                await self.accounts.require(owner, user)
                if image:
                    yield event.chain_result([Comp.Image.fromBytes(image)])
                else:
                    detail = (
                        f"图片生成失败，本地历史共 {len(records)} 抽" if records else "暂无抽卡记录"
                    )
                    yield event.plain_result(f"{name} · {binding.channel_name}：{detail}")
        except SYNC_ERRORS as exc:
            yield event.plain_result(failure("抽卡分析", exc))

    @filter.command("sklandgroup")
    async def skland_group(self, event: AstrMessageEvent):
        if not event.get_group_id():
            yield event.plain_result("请在群内使用此命令")
            return
        enabled = await self.accounts.toggle_group(event)
        yield event.plain_result("已订阅本平台每日签到汇总" if enabled else "已取消本群签到通知")

    @filter.command("sklandusers")
    async def skland_users(self, event: AstrMessageEvent):
        if not event.is_admin():
            yield event.plain_result("仅管理员可用")
            return
        users = await self.accounts.active()
        limit = self.config.get("max_users", 0)
        lines = [f"森空岛已绑定 {len(users)} 人"]
        if limit > 0:
            lines.append(f"最大限制 {limit}，剩余名额 {max(0, limit - len(users))}")
        if event.is_private_chat() and len(users) <= 20:
            for user in users.values():
                name = user.get("nickname") if self.config.get("show_player_name", True) else None
                last = user.get("sign", {}).get("date") or max(
                    user.get("last_sign", {}).values(), default="暂无记录"
                )
                lines.append(f"{name or user.get('last_username', '未知')} · 最近签到尝试：{last}")
        yield event.plain_result("\n".join(lines))
