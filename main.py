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

from . import channel, garrison, rogue, roster, war
from .accounts import (
    GROUPS,
    Accounts,
    BindingError,
    identity,
    owner_of,
    status_text,
    summary,
)
from .card_cache import ArkCardCache
from .cards import endfield_options, label, load_card
from .config import configure_resources
from .data_source import ResourceUpdater
from .exception import (
    ClientConfigError,
    LoginException,
    RequestException,
    UnauthorizedException,
)
from .gacha_range import pool_options
from .gacha_sync import GachaSync
from .gacha_view import GachaView
from .render import renderer
from .roles import (
    character_key,
    characters,
    resolve_role,
    select_role,
    selector,
    sign_target,
)
from .skland_api import SklandAPI

PLUGIN_NAME = "astrbot_plugin_sklandv2"
ACCOUNT_ERRORS = (BindingError, LoginException, UnauthorizedException, RequestException)
SYNC_ERRORS = (*ACCOUNT_ERRORS, sqlite3.Error, OSError)
HELP = """🎮 森空岛 V2
/sklandqrcode · 私聊扫码绑定（推荐）
/sklandlogin <token> · 私聊绑定
/sklandaccounts [编号] · 私聊查看或切换账号
/sklandlogout [编号] · 私聊确认解绑
/sklandsign [账号编号或角色码] · 手动签到
/sklandstatus [账号编号或角色码] · 只读今日记录，群内仅汇总
/sklandcard [编号] · 查看角色，私聊显示角色码
/sklandarkcard [角色码] · 方舟博士档案
/sklandendcard [全部/页2/展示页2] [角色码] · 终末地管理员档案
/sklandrogue [主题] [生涯/最近/收藏/页2/编号/收藏1] [角色码] · 集成战略
/sklandbox [筛选条件] [页码] [角色码] · 方舟干员，如 六星,标签:输出+生存 或 未持有,实装
可组合：精2、潜3-6、近战位、分支:领主、女、种族:萨卡兹、势力:罗德岛、名:阿米娅（逗号分隔）
/sklandgarrison [最近/页2/编号/收藏/收藏1] [角色码] · 卫戍协议，私聊可用全部/收藏全部（最多5页）
/sklandchannel [页2/编号/赞/赞页2/赞1] [角色码] · 罗德岛动态（私聊）
/sklandefwar [赛季] [轮换] [角色码] · 战争回响，-1 查上一赛季
/sklanddefault 角色码 · 设置默认；用 ak 或 ef 清除
/sklandarkgacha [角色码] [池2-7] [页码] · 明日方舟抽卡分析
/sklandendgacha [角色码] [池2-7] [页码] · 终末地七类抽卡分析
/sklandimport · 手动同步抽卡历史
/sklandgroup · 切换本群签到汇总订阅
/sklandusers · 用户统计（管理员）
/sklandresources [all|ak|ef|box] · 刷新卡池或干员目录（管理员）
绑定后自动签到并同步抽卡，请勿在群内发送令牌。"""


def failure(action, exc):
    if isinstance(exc, BindingError):
        return str(exc)
    logger.warning(f"{action}失败：{type(exc).__name__}")
    if isinstance(exc, ClientConfigError):
        return f"{action}失败，请管理员检查 AstrBot 运行环境的代理和证书配置后重试"
    if isinstance(exc, (LoginException, UnauthorizedException)):
        return f"{action}失败，请私聊使用 /sklandqrcode 重新登录"
    if isinstance(exc, RequestException):
        return f"{action}失败，接口未返回完整数据，请稍后重试"
    return f"{action}失败，请稍后重试或联系管理员"


@register(PLUGIN_NAME, "AstrBot", "森空岛助手（明日方舟/终末地）", "2.49.0")
class SklandPluginV2(Star):
    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.config = config
        configure_resources(config)
        self.api = SklandAPI(max_retries=3)
        self.card_cache = ArkCardCache(
            self.api, max(0, config.get("ark_card_cache_ttl", 120)),
            max(0, config.get("ark_card_cache_max_entries", 64)),
        )
        self.accounts = Accounts(self, self.api, config, invalidate_cards=self.card_cache.invalidate)
        self.history = GachaSync(self.api, StarTools.get_data_dir(PLUGIN_NAME))
        self.view = GachaView(self.api)
        self.resources = ResourceUpdater(self.view.table)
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
        if self.config.get("auto_update_resources", False):
            self.scheduler.add_job(
                self._daily_resources,
                "cron",
                hour=9,
                minute=0,
                id="sklandv2_daily_resources",
                replace_existing=True,
                max_instances=1,
                coalesce=True,
                misfire_grace_time=3600,
            )
        if self.scheduler.get_jobs() and not self.scheduler.running:
            self.scheduler.start()

    async def _daily_resources(self):
        if self._closing or not self.config.get("auto_update_resources", False):
            return
        report = await self._refresh_resources("all", daily=True)
        log = logger.warning if "失败" in report else logger.info
        log("每日公开资料刷新：" + report.replace("\n", "；"))

    async def _refresh_resources(self, game, *, daily=False):
        if self._closing:
            return "插件正在重载，请稍后再试"
        update = (
            self.resources.update(game, include_catalog=True)
            if daily else self.resources.update(game)
        )
        task = asyncio.create_task(update)
        self._tasks.add(task)
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            if not task.done() and not task.cancelling():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            if self._closing and not asyncio.current_task().cancelling():
                return "插件正在重载，已停止刷新"
            raise
        finally:
            self._tasks.discard(task)

    async def terminate(self):
        self._closing = True
        if self.scheduler.running:
            self.scheduler.shutdown(wait=False)
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await self.card_cache.close()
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
            profiles = await self.accounts.active()
            jobs = (
                (owner, user) for owner, p in profiles.items() for user in p["accounts"].values()
            )
            for owner, user in jobs:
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
        yield event.plain_result(f"✅ 绑定成功，当前账号 {user['slot']}\n{text}")

    @filter.command("sklandaccounts")
    async def skland_accounts(self, event: AstrMessageEvent, slot: str = ""):
        if not event.is_private_chat() or event.get_group_id():
            yield event.plain_result("请在私聊中管理账号")
            return
        try:
            owner = owner_of(event)
            if slot:
                await self.accounts.choose(owner, await self.accounts.require(owner, slot=slot))
            profile = await self.accounts.profile(owner)
            lines = ["森空岛账号（★ 当前）"]
            for key, user in profile["accounts"].items():
                name = user.get("nickname") if self.config.get("show_player_name", True) else None
                mark = "★" if key == profile["current"] else "·"
                note = "（旧绑定，身份未核实）" if not user.get("account_id") else ""
                lines.append(f"{mark} {key} {name or user.get('last_username', '')}{note}")
            lines.extend(f"默认：{code}" for code in profile["defaults"].values())
            lines.append("/sklandaccounts 编号 切换；/sklandcard 编号 查看角色码")
            yield event.plain_result("\n".join(lines))
        except BindingError as exc:
            yield event.plain_result(str(exc))

    @filter.command("sklanddefault")
    async def skland_default(self, event: AstrMessageEvent, choice: str = ""):
        if not event.is_private_chat() or event.get_group_id():
            yield event.plain_result("请在私聊中设置默认角色")
            return
        try:
            owner = owner_of(event)
            if choice in ("ak", "ef"):
                game = {"ak": "arknights", "ef": "endfield"}[choice]
                await self.accounts.choose(owner, await self.accounts.require(owner), game=game)
                text = "已清除该游戏默认角色，恢复分析当前账号的全部对应角色"
            elif ":" in choice:
                user = await self.accounts.require(owner, slot=choice.split(":", 1)[0])
                _, bindings = await self.accounts.authenticate(user["token"])
                role = select_role(user["slot"], bindings, choice)
                await self.accounts.choose(owner, user, game=role.app_code, choice=choice)
                text = f"已设置 {role.game_name} 默认角色：{choice}"
            else:
                text = "从 /sklandcard 复制角色码，发送 /sklanddefault 角色码；发送 /sklanddefault ak 或 ef 清除对应默认值"
        except ACCOUNT_ERRORS as exc:
            text = failure("设置默认角色", exc)
        yield event.plain_result(text)

    @filter.command("sklandlogout")
    async def skland_logout(self, event: AstrMessageEvent, slot: str = "", confirm: str = ""):
        if not event.is_private_chat() or event.get_group_id():
            yield event.plain_result("请在私聊中解绑")
            return
        try:
            text = await self.accounts.logout(owner_of(event), slot, confirm)
        except BindingError as exc:
            text = str(exc)
        yield event.plain_result(text)

    @filter.command("sklandsign")
    async def skland_sign(self, event: AstrMessageEvent, slot: str = ""):
        try:
            owner = owner_of(event)
            number, key = sign_target(slot)
            user = await self.accounts.require(owner, slot=number)
            if key:
                cred, bindings = await self.accounts.authenticate(user["token"])
                selected = select_role(number, bindings, slot)
                scope = {character_key(role) for role in characters(bindings)}
                user = await self.accounts.sign(
                    owner, user, cred=cred, bindings=[selected], scope=scope
                )
            else:
                user = await self.accounts.sign(owner, user)
            text = status_text(user, self.config.get("show_player_name", True), key)
        except ACCOUNT_ERRORS as exc:
            text = failure("签到", exc)
        yield event.plain_result(text)

    @filter.command("sklandstatus")
    async def skland_status(self, event: AstrMessageEvent, slot: str = ""):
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
                    for p in (await self.accounts.active()).values()
                    if p["platform"] == platform
                    for u in p["accounts"].values()
                ]
                text = summary(
                    r["state"] if r.get("date") == today else "暂无记录" for r in reports
                )
            else:
                number, key = sign_target(slot)
                user = await self.accounts.require(owner_of(event), slot=number)
                text = status_text(user, self.config.get("show_player_name", True), key)
        except BindingError as exc:
            text = failure("查询状态", exc)
        yield event.plain_result(text)

    @filter.command("sklandcard")
    async def skland_card(self, event: AstrMessageEvent, slot: str = ""):
        try:
            owner = owner_of(event)
            profile = await self.accounts.profile(owner)
            user = self.accounts.pick(profile, slot)
            _, bindings = await self.accounts.authenticate(user["token"])
            await self.accounts.require(owner, user)
            lines = ["📋 绑定的角色" if bindings else "没有找到绑定角色"]
            for binding in characters(bindings):
                name = (
                    binding.nickname
                    if self.config.get("show_player_name", True)
                    else user["last_username"]
                )
                lines.append(
                    f"{binding.game_name} · {name}\nUID: {binding.uid} · {binding.channel_name}"
                )
                if event.is_private_chat() and not event.get_group_id():
                    code = selector(user["slot"], binding)
                    mark = "★ 默认" if code in profile["defaults"].values() else "角色码"
                    lines.append(f"{mark}：{code}")
            yield event.plain_result("\n".join(lines))
        except ACCOUNT_ERRORS as exc:
            yield event.plain_result(failure("查询角色", exc))

    @filter.command("sklandarkcard")
    async def skland_arkcard(self, event: AstrMessageEvent, choice: str = ""):
        yield await self._profile(event, "arknights", choice)

    @filter.command("sklandendcard")
    async def skland_endcard(self, event: AstrMessageEvent, choice: str = "", view: str = ""):
        yield await self._profile(event, "endfield", choice, view)

    async def _profile(self, event, game, choice, view=""):
        try:
            show_all, page = False, 1
            if game == "endfield":
                choice, show_all, page = endfield_options(choice, view)
            owner = owner_of(event)
            user, cred, role = await resolve_role(self.accounts, owner, game, choice)
            card = await load_card(
                self.api, user, cred, role, self.config.get("show_player_name", True),
                owner=owner, cache=self.card_cache, show_all=show_all, page=page,
            )
            return await self._card_result(event, owner, user, card)
        except ACCOUNT_ERRORS as exc:
            return event.plain_result(failure("查询角色档案", exc))

    async def _card_result(self, event, owner, user, card):
        image = await card.image()
        await self.accounts.require(owner, user)
        if image:
            return event.chain_result([Comp.Image.fromBytes(image)])
        return event.plain_result(card.text())

    @filter.command("sklandchannel")
    async def skland_channel(self, event: AstrMessageEvent, action: str = "", choice: str = ""):
        if not event.is_private_chat() or event.get_group_id():
            yield event.plain_result("请私聊查询本人罗德岛动态频道")
            return
        try:
            query = channel.Query.parse(action)
            owner = owner_of(event)
            user, _, role = await resolve_role(self.accounts, owner, "arknights", choice)
            result = await query.load(self.api, user["token"], role.uid)
            yield await self._card_result(event, owner, user, query.card(result))
        except SYNC_ERRORS as exc:
            yield event.plain_result(failure("查询罗德岛动态", exc))

    @filter.command("sklandgarrison")
    async def skland_garrison(self, event: AstrMessageEvent, action: str = "", choice: str = ""):
        try:
            batch = action in ("全部", "收藏全部")
            if batch and (not event.is_private_chat() or event.get_group_id()):
                raise BindingError("请私聊批量查看卫戍协议，群内可用 /sklandgarrison 页2 逐页查询")
            query = rogue.Query.parse("", action.removesuffix("全部") if batch else action)
            owner = owner_of(event)
            user, cred, role = await resolve_role(self.accounts, owner, "arknights", choice)
            name = (
                role.nickname
                if self.config.get("show_player_name", True)
                else user.get("last_username")
            )
            path = StarTools.get_data_dir(PLUGIN_NAME) / "garrison.sqlite3"
            cards = await garrison.load(
                self.accounts, path, owner, user, cred, role, query, name, batch=batch
            )
            for index, card in enumerate(cards):
                if index:
                    await self.accounts.require(owner, user)
                yield await self._card_result(event, owner, user, card)
        except SYNC_ERRORS as exc:
            yield event.plain_result(failure("查询卫戍协议", exc))

    @filter.command("sklandbox")
    async def skland_box(
        self, event: AstrMessageEvent, filters: str = "", page: str = "1", choice: str = ""
    ):
        try:
            query = roster.Query.parse(filters, page)
            owner = owner_of(event)
            user, cred, role = await resolve_role(self.accounts, owner, "arknights", choice)
            data = await self.card_cache.get(owner, user, cred, role)
            catalog = None
            if query.needs_catalog and data:
                catalog = await self.resources.catalog.load(
                    branches=query.needs_branch_name, gender=bool(query.genders),
                    race=bool(query.races), factions=query.needs_faction_name,
                    release=query.order == "实装",
                )
            name = (
                role.nickname
                if self.config.get("show_player_name", True)
                else user.get("last_username")
            )
            card = query.report(data, role, name, catalog)
            yield await self._card_result(event, owner, user, card)
        except ACCOUNT_ERRORS as exc:
            yield event.plain_result(failure("查询方舟干员", exc))

    @filter.command("sklandrogue")
    async def skland_rogue(
        self, event: AstrMessageEvent, topic: str = "", action: str = "", choice: str = ""
    ):
        try:
            query = rogue.Query.parse(topic, action)
            owner = owner_of(event)
            user, cred, role = await resolve_role(self.accounts, owner, "arknights", choice)
            uid = user.get("account_id") or await self.api.get_account_id(cred)
            data = await self.api.get_rogue_data(cred, role.uid, query.topic, user_id=uid)
            name = (
                role.nickname
                if self.config.get("show_player_name", True)
                else user.get("last_username")
            )
            card = rogue.report(data, query, label(name), label(role.channel_name))
            yield await self._card_result(event, owner, user, card)
        except ACCOUNT_ERRORS as exc:
            yield event.plain_result(failure("查询集成战略", exc))

    @filter.command("sklandefwar")
    async def skland_efwar(
        self, event: AstrMessageEvent, season: str = "", week: str = "", choice: str = ""
    ):
        try:
            season_id = war.number(season, relative=True)
            week_id = war.number(week)
            owner = owner_of(event)
            user, cred, role = await resolve_role(self.accounts, owner, "endfield", choice)
            card = await war.load(
                self.accounts,
                owner,
                user,
                cred,
                role,
                season_id,
                week_id,
                self.config.get("show_player_name", True),
            )
            yield await self._card_result(event, owner, user, card)
        except ACCOUNT_ERRORS as exc:
            yield event.plain_result(failure("查询战争回响", exc))

    async def _sync(self, owner, user, game=None, choice=""):
        if self._closing:
            raise BindingError("插件正在重载，请稍后重新同步")
        # 自动导入自身已受管；手动命令只取消插件创建的子任务，不取消宿主事件。
        if asyncio.current_task() in self._tasks:
            return await self._run_sync(owner, user, game, choice)
        task = asyncio.create_task(self._run_sync(owner, user, game, choice))
        self._tasks.add(task)
        try:
            return await task
        except asyncio.CancelledError:
            if self._closing and not asyncio.current_task().cancelling():
                raise BindingError("插件正在重载，请稍后重新同步") from None
            raise
        finally:
            self._tasks.discard(task)

    async def _run_sync(self, owner, user, game, choice):
        async with self._sync_slots:
            await self.accounts.require(owner, user)
            cred, bindings = await self.accounts.authenticate(user["token"])
            if choice:
                bindings = [select_role(user["slot"], bindings, choice, game)]
            try:
                batches = await self.history.fetch(
                    user["token"], game, cred=cred, bindings=bindings
                )
            except (RequestException, LoginException, UnauthorizedException) as exc:
                # 仅在本次已成功读取绑定后回退。登录、选角和数据库错误不能被缓存掩盖。
                if game != "endfield":
                    raise
                await self.accounts.require(owner, user)
                cached = await self.history.cached_endfield(owner, bindings)
                if not any(records for _, records in cached):
                    raise
                logger.warning("终末地抽卡未更新，使用本地历史：%s", type(exc).__name__)
                return cred, cached, True
            async with self.accounts.lock:
                await self.accounts.require(owner, user)
                # SQLite 在线程中执行，取消等待不会停止事务。收尾前不能释放绑定锁。
                merge = asyncio.create_task(self.history.merge(owner, batches))
                try:
                    records = await asyncio.shield(merge)
                except asyncio.CancelledError:
                    await asyncio.gather(merge, return_exceptions=True)
                    raise
                return cred, records, False

    async def _import_text(self, owner, user):
        _, batches, _ = await self._sync(owner, user)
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
    async def skland_import(self, event: AstrMessageEvent, slot: str = ""):
        try:
            owner = owner_of(event)
            user = await self.accounts.require(owner, slot=slot)
            yield event.plain_result("正在同步抽卡历史…")
            yield event.plain_result(await self._import_text(owner, user))
        except SYNC_ERRORS as exc:
            yield event.plain_result(failure("同步", exc))

    @filter.command("sklandarkgacha")
    async def skland_arkgacha(
        self, event: AstrMessageEvent, choice: str = "", page: str = "", extra: str = ""
    ):
        async for reply in self._analysis(event, "arknights", choice, page, extra):
            yield reply

    @filter.command("sklandendgacha")
    async def skland_endgacha(
        self, event: AstrMessageEvent, choice: str = "", page: str = "", extra: str = ""
    ):
        async for reply in self._analysis(event, "endfield", choice, page, extra):
            yield reply

    async def _analysis(self, event, game, choice, page, extra):
        try:
            choice, page, pools = pool_options(choice, page, extra)
        except BindingError as exc:
            yield event.plain_result(str(exc))
            return
        if choice.isdecimal() and not page:
            choice, page = "", choice
        if page and (not page.isdecimal() or len(page) > 6 or int(page) < 1):
            yield event.plain_result("页码应为正整数")
            return
        page = int(page or 1)
        try:
            owner = owner_of(event)
            profile = await self.accounts.profile(owner)
            choice = choice or profile["defaults"].get(game, "")
            user = self.accounts.pick(profile, choice.split(":", 1)[0])
            yield event.plain_result("正在同步并分析抽卡历史…")
            cred, batches, cached = await self._sync(owner, user, game, choice)
            if not batches:
                yield event.plain_result("未绑定该游戏角色")
                return
            for binding, records in batches:
                name = (
                    binding.nickname
                    if self.config.get("show_player_name", True)
                    else user["last_username"]
                )
                image = None
                fallback = ""
                if records:
                    try:
                        ark_card = self.card_cache.peek(owner, user, binding) if game == "arknights" else None
                        image, fallback = await self.view.render(
                            binding, records, cred, name, page, cached=cached,
                            ark_card=ark_card, pools=pools,
                        )
                    except (ValueError, KeyError, OSError, RequestException) as exc:
                        logger.warning(f"抽卡图片生成失败：{type(exc).__name__}")
                await self.accounts.require(owner, user)
                if image:
                    yield event.chain_result([Comp.Image.fromBytes(image)])
                elif fallback:
                    yield event.plain_result(fallback)
                else:
                    detail = (
                        f"图片生成失败，本地历史共 {len(records)} 抽" if records else "暂无抽卡记录"
                    )
                    if cached:
                        detail = "未更新 · " + (detail if records else "本角色暂无本地历史")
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

    @filter.command("sklandresources")
    async def skland_resources(self, event: AstrMessageEvent, game: str = ""):
        if not event.is_admin():
            yield event.plain_result("仅管理员可用")
            return
        yield event.plain_result(await self._refresh_resources(game))

    @filter.command("sklandusers")
    async def skland_users(self, event: AstrMessageEvent):
        if not event.is_admin():
            yield event.plain_result("仅管理员可用")
            return
        users = await self.accounts.active()
        limit = self.config.get("max_users", 0)
        total = sum(len(p["accounts"]) for p in users.values())
        lines = [f"森空岛已绑定 {len(users)} 人，{total} 个账号"]
        if limit > 0:
            lines.append(f"最大限制 {limit}，剩余名额 {max(0, limit - len(users))}")
        if event.is_private_chat() and total <= 20:
            for user in (u for p in users.values() for u in p["accounts"].values()):
                name = user.get("nickname") if self.config.get("show_player_name", True) else None
                last = user.get("sign", {}).get("date") or max(
                    user.get("last_sign", {}).values(), default="暂无记录"
                )
                lines.append(f"{name or user.get('last_username', '未知')} · 最近签到尝试：{last}")
        yield event.plain_result("\n".join(lines))
