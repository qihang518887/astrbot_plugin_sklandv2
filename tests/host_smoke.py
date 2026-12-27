"""Run in a fresh interpreter with AstrBot on PYTHONPATH. Never use a live bot's data."""

import asyncio
import os
import shutil
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock


async def smoke(root: Path):
    import astrbot
    from astrbot.core import db_helper
    from astrbot.core.platform.astr_message_event import AstrMessageEvent
    from astrbot.core.platform.astrbot_message import AstrBotMessage, MessageMember
    from astrbot.core.platform.message_type import MessageType
    from astrbot.core.platform.platform_metadata import PlatformMetadata
    from astrbot.core.star.star_manager import (
        AstrBotConfig,
        Context,
        PipInstaller,
        PluginManager,
        star_handlers_registry,
    )

    source = Path(__file__).resolve().parents[1]
    name = source.name
    print("AstrBot", astrbot.__version__, name)
    target = root / "data" / "plugins" / name
    target.mkdir(parents=True)
    for file in [
        *source.glob("*.py"),
        source / "metadata.yaml",
        source / "_conf_schema.json",
        source / "requirements.txt",
    ]:
        shutil.copyfile(file, target / file.name)
    for folder in ("schemas", "templates"):
        shutil.copytree(
            source / folder, target / folder, ignore=shutil.ignore_patterns("__pycache__")
        )
    (root / "data" / "config").mkdir(exist_ok=True)
    await db_helper.initialize()
    try:
        config = AstrBotConfig()
        meta = PlatformMetadata("test", "local only", "test-instance")
        adapter = SimpleNamespace(meta=lambda: meta, send_by_session=AsyncMock())
        platforms = SimpleNamespace(platform_insts=[adapter])
        ctx = Context(
            event_queue=asyncio.Queue(),
            config=config,
            db=db_helper,
            provider_manager=None,
            platform_manager=platforms,
            conversation_manager=None,
            message_history_manager=None,
            persona_manager=None,
            astrbot_config_mgr=SimpleNamespace(get_conf=lambda umo: config),
            knowledge_base_manager=None,
            cron_manager=None,
        )
        installer = PipInstaller("")
        installer.install = AsyncMock(
            side_effect=AssertionError("Dependency installation disabled")
        )
        manager = PluginManager(ctx, config, installer)
        assert Path(manager.plugin_store_path).resolve() == target.parent
        ok, err = await manager.load(specified_dir_name=name, specified_reserved=False)
        assert ok, err
        plugin = ctx.get_registered_star(name)
        bot = plugin.star_cls
        assert bot.scheduler.running and bot.config["max_users"] == 0
        assert not bot.config["auto_update_resources"]

        async def command(text, group=""):
            msg = AstrBotMessage()
            msg.type = MessageType.GROUP_MESSAGE if group else MessageType.FRIEND_MESSAGE
            msg.sender = MessageMember("42", "test")
            msg.group_id = group
            msg.message = []
            event = AstrMessageEvent(text, msg, meta, group or "42")
            event.is_at_or_wake_command = True
            handlers = star_handlers_registry.get_handlers_by_module_name(plugin.module_path)
            assert len(handlers) == 22, len(handlers)
            hits = [h for h in handlers if all(f.filter(event, config) for f in h.event_filters)]
            assert len(hits) == 1, (text, len(hits))
            params = event.get_extra("parsed_params", {})
            return [reply.chain[0].text async for reply in hits[0].handler(event, **params)]

        assert "/sklandstatus" in (await command("skland"))[0]
        assert "仅管理员" in (await command("sklandresources ak"))[0]
        assert "私聊" in (await command("sklandchannel 赞", "77"))[0]
        assert "登录" in (await command("sklandchannel 赞页2 1:arknights:55:1:55"))[0]
        assert "私聊" in (await command("sklandlogin dummy", "77"))[0]
        assert "订阅" in (await command("sklandgroup", "77"))[0]
        assert "暂无" in (await command("sklandstatus", "77"))[0]
        assert "私聊" in (await command("sklandaccounts 1", "77"))[0]
        assert "私聊" in (await command("sklanddefault ak", "77"))[0]
        assert "登录" in (await command("sklandarkcard"))[0]
        assert "登录" in (await command("sklandendcard 2:endfield:1:2:3"))[0]
        assert "正整数" in (await command("sklandendgacha 2:endfield:1:2:3 0"))[0]
        assert "正整数" in (await command("sklandarkgacha 0"))[0]
        assert "登录" in (await command("sklandarkgacha 1:arknights:55:1:55 2"))[0]
        assert "登录" in (await command("sklandrogue 界园 收藏1 1:arknights:55:1:55"))[0]
        assert "登录" in (await command("sklandrogue 当前 生涯"))[0]
        assert "可选主题" in (await command("sklandrogue 未知"))[0]
        assert "登录" in (await command("sklandbox 精2,满潜 1 1:arknights:55:1:55"))[0]
        assert "登录" in (await command("sklandbox 五-六星,近卫,先锋 1"))[0]
        assert "登录" in (await command("sklandbox 近战位,分支:领主 1"))[0]
        assert "登录" in (await command("sklandbox 女,种族:萨卡兹 1"))[0]
        assert "登录" in (await command("sklandbox 未持有,势力:罗德岛 1"))[0]
        assert "登录" in (await command("sklandbox 未持有,实装 1"))[0]
        assert "登录" in (await command("sklandbox 近战位,标签:输出+生存 1"))[0]
        assert "标签示例" in (await command("sklandbox 标签:输出+"))[0]
        assert "筛选示例" in (await command("sklandbox 种族:"))[0]
        assert "登录" in (await command("sklandbox 未持有,六星 1"))[0]
        assert "不能" in (await command("sklandbox 未持有,精2"))[0]
        assert "从低到高" in (await command("sklandbox 六-四星"))[0]
        assert "仅管理员" in (await command("sklandresources box"))[0]
        assert "参数示例" in (await command("sklandendcard 页0"))[0]
        assert "卡池范围" in (await command("sklandarkgacha 池7-2"))[0]
        assert "卡池范围" in (await command("sklandendgacha 池0-2"))[0]
        assert "登录" in (await command("sklandendgacha 1:endfield:66:2:12 池2-4 2"))[0]
        assert "登录" in (await command("sklandarkgacha 1:arknights:55:1:55 池2-7 2"))[0]
        assert "登录" in (await command("sklandendcard 页2 1:endfield:66:2:12"))[0]
        assert "筛选示例" in (await command("sklandbox 潜7"))[0]
        assert "登录" in (await command("sklandgarrison 收藏1 1:arknights:55:1:55"))[0]
        assert "登录" in (await command("sklandgarrison 收藏全部 1:arknights:55:1:55"))[0]
        assert "参数示例" in (await command("sklandgarrison 页0"))[0]
        assert "登录" in (await command("sklandefwar -1 当前 1:endfield:66:2:12"))[0]
        assert "登录" in (await command("sklandsign 1:endfield:66:2:12"))[0]
        assert "格式" in (await command("sklandsign 1:"))[0]
        assert "正整数" in (await command("sklandefwar 当前 -2"))[0]
        bot.api.get_authorization = AsyncMock(return_value="auth")
        bot.api.get_credential = AsyncMock(return_value=object())
        bot.api.get_binding_list = AsyncMock(return_value=[])
        bot.api.get_account_id = AsyncMock(side_effect=["101", "102"])
        bot.api.do_full_sign_in = AsyncMock(return_value=([], ""))
        assert "账号 1" in (await command("sklandlogin dummy1"))[0]
        assert "账号 2" in (await command("sklandlogin dummy2"))[0]
        assert "★ 1" in (await command("sklandaccounts 1"))[0]
        assert "暂无" in (await command("sklandstatus 1:endfield:66:2:12"))[0]
        binding = SimpleNamespace(
            app_code="arknights", game_name="方舟", role_key=lambda role: "arknights:55:1:55"
        )
        bot.api.get_binding_list.return_value = [binding]
        assert "已设置" in (await command("sklanddefault 2:arknights:55:1:55"))[0]
        assert "确认" in (await command("sklandlogout 2"))[0]
        entered, stopped = asyncio.Event(), asyncio.Event()

        async def pending_fetch(*args, **kwargs):
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

        bot.history.fetch = pending_fetch
        importing = asyncio.create_task(command("sklandimport"))
        await asyncio.wait_for(entered.wait(), 3)
        bot.config["auto_update_resources"] = True
        bot.config.save_config()
        ok, err = await manager.reload(name)
        assert ok, err
        assert stopped.is_set()
        assert "重载" in (await asyncio.wait_for(importing, 3))[-1]
        assert not bot._tasks and bot.api._closed
        await asyncio.sleep(0)
        assert not bot.scheduler.running
        plugin = ctx.get_registered_star(name)
        assert plugin.star_cls is not bot and plugin.star_cls.scheduler.running
        assert "★ 1" in (await command("sklandaccounts"))[0]
        assert "2:arknights:55:1:55" in (await command("sklandaccounts"))[0]
        assert "已解绑" in (await command("sklandlogout 2 确认"))[0]
        assert "2:arknights:55:1:55" not in (await command("sklandaccounts"))[0]
        assert "不存在" in (await command("sklandstatus 2"))[0]
        assert "取消" in (await command("sklandgroup", "77"))[0]
        from unittest.mock import patch

        with patch.object(astrbot.logger, "warning") as warning:
            await plugin.star_cls._notify("test-instance:FriendMessage:42", "ok")
            warning.assert_not_called()
        adapter.send_by_session.assert_awaited_once()
        session, chain = adapter.send_by_session.await_args.args
        assert session.session_id == "42" and chain.chain[0].text == "ok"
        current = plugin.star_cls
        job = current.scheduler.get_job("sklandv2_daily_resources")
        assert job is not None
        entered.clear()
        stopped.clear()
        current.resources.update = pending_fetch
        daily = asyncio.create_task(job.func())
        await asyncio.wait_for(entered.wait(), 3)
        await manager._terminate_plugin(plugin)
        await asyncio.wait_for(daily, 3)
        assert stopped.is_set() and not current._tasks
        await asyncio.sleep(0)
        assert not plugin.star_cls.scheduler.running
        installer.install.assert_not_called()
        print("PASS: load, commands, KV, reload, notification, shutdown")
    finally:
        await db_helper.engine.dispose()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="skland-host-") as tmp:
        os.environ["ASTRBOT_ROOT"] = tmp
        os.environ["ASTRBOT_RELOAD"] = "0"
        sys.path.insert(0, tmp)
        asyncio.run(smoke(Path(tmp)))
