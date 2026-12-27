"""终末地战争回响：查询指定赛季，展示所选轮换各组的最高通关难度。"""

from time import time

from .accounts import BindingError
from .cards import Card, beijing_time, label
from .data_source import ef_gacha_pool_data
from .exception import RequestException
from .schemas.endfield.war_echoes import WarEchoesView, period_bounds


def number(value, *, relative=False):
    if value in ("", "当前"):
        return None
    digits = value.removeprefix("-") if relative else value
    if len(digits) > 12 or not digits.isdecimal() or int(digits) == 0:
        raise BindingError("赛季、轮换请填正整数 ID 或「当前」；赛季可用 -1 表示上一赛季")
    return int(value)


def duration(value):
    try:
        seconds = int(float(value))
    except (TypeError, ValueError, OverflowError):
        return "—"
    return f"{seconds // 60}分{seconds % 60:02d}秒" if seconds > 0 else "—"


def _operator_names():
    # 仅借用已经加载的公开资料，不为历史战绩触发资源下载。
    names = {}
    for pool in ef_gacha_pool_data.pool_table.values():
        if pool.pool_gacha_type != "char":
            continue
        for item in pool.all:
            if item.id and item.name.strip():
                name = item.name.strip()
                if names.setdefault(item.id, name) != name:
                    names[item.id] = None
    return names


def _member(char, index, names):
    identity = label(names.get(char.charId) or char.charId or f"队员{index}")
    parts = [identity]
    for key, title in (("level", "等级"), ("evolvePhase", "精英"), ("potentialLevel", "潜能")):
        if key in char.model_fields_set:
            parts.append(f"{title} {getattr(char, key)}")
    if char.property.value:
        parts.append(label(char.property.value))
    return " · ".join(parts)


def _difficulty_progress(title, dungeon):
    parts = [title]
    if "isPass" in dungeon.model_fields_set:
        first = beijing_time(dungeon.firstPassTs) if dungeon.isPass else "—"
        if not dungeon.isPass:
            parts.append("尚未通关")
        elif first != "—":
            parts.append("首通 " + first)
        else:
            parts.append("已通关")
    else:
        parts.append("通关状态未知")
    if dungeon.recommendLevel > 0:
        parts.append(f"推荐等级 {dungeon.recommendLevel}")
    yield " · ".join(parts)
    if dungeon.additionalChallengeTarget.strip():
        yield f"{title}附加目标：{label(dungeon.additionalChallengeTarget)}"


def _period_line(kind, item, now):
    start, end = period_bounds(item)
    begin, finish = beijing_time(start), beijing_time(end)
    if start > end or "—" in (begin, finish):
        return f"{kind}时间待确认"
    state = "未开始" if now < start else "已结束" if now > end else "进行中"
    return f"{kind}{state}：{begin} 至 {finish}"


def report(view: WarEchoesView, *, now=None):
    if now is None:
        now = time()
    season, week, honor = view.season, view.week, view.honor
    stats = [
        ("赛季评级", season.rating),
        ("轮换评级", week.rating),
        ("轮换星数", label(week.stars)),
        ("金荣勋", str(honor.gold)),
        ("银荣勋", str(honor.silver)),
        ("铜荣勋", str(honor.bronze)),
    ]
    sections = [
        (
            "赛季与轮换",
            [
                f"{label(season.id)} · {label(season.name)}",
                _period_line("赛季", season, now),
                f"{label(week.id)} · {label(week.name)}",
                _period_line("轮换", week, now),
            ],
        )
    ]
    names = None
    for group in week.dungeonGroups:
        dungeon = group.selected_dungeon
        lines = [f"{group.star} 星"] if "star" in group.model_fields_set else []
        if group.plusTask:
            lines.append("本组额外目标达成")
        stages = (
            ("普通", group.normalDungeon),
            ("困难", group.hardDungeon),
            ("残酷", group.cruelDungeon),
        )
        for title, stage in stages:
            if stage.model_fields_set:
                lines.extend(_difficulty_progress(title, stage))
        if not any(stage.model_fields_set for _, stage in stages):
            lines.append("暂无通关记录")
        if dungeon:
            difficulty = next(title for title, stage in stages if stage is dungeon)
            lines.append(f"最高通关：{difficulty} · {label(dungeon.name or group.name)}")
            if dungeon.bestRecord:
                best = dungeon.bestRecord
                lines.append("最佳用时：" + duration(best.passTs))
                if best.chars:
                    if names is None:
                        names = _operator_names()
                    lines.append("最佳通关队伍：")
                    lines.extend(_member(c, i, names) for i, c in enumerate(best.chars, 1))
            if dungeon.enemies:
                lines.append("敌人：" + "、".join(label(e.name or e.id) for e in dungeon.enemies))
        sections.append((label(group.name), lines))
    if not week.dungeonGroups:
        sections.append(("关卡", ["本轮暂无关卡记录"]))
    sections.append(
        ("可选轮换", ["、".join(f"{label(w.id)}:{label(w.name)}" for w in season.weeks)])
    )
    return Card("终末地 / 战争回响", view.nickname, view.server_name, "", stats, sections, True)


async def load(accounts, owner, user, cred, binding, season, week, show_name):
    api = accounts.api
    uid = user.get("account_id") or await api.get_account_id(cred)
    role_id = str(binding.roles[0]["roleId"])

    async def fetch(season_id):
        await accounts.require(owner, user)
        return await api.get_war_echoes(
            cred,
            user_id=uid,
            role_id=role_id,
            server_id=str(binding.channel_master_id),
            season_id=season_id,
        )

    relative = season is not None and season < 0
    data = await fetch(None if relative else season)
    now = time()
    if relative:
        try:
            season = data.select_season(season, now=now).id
        except ValueError as exc:
            raise BindingError(str(exc)) from exc
        if not season or len(season) > 12 or not season.isdecimal() or not int(season):
            raise RequestException("回溯赛季 ID 缺失或无效")
        data = await fetch(season)
    try:
        view = WarEchoesView.from_data(
            data,
            now=now,
            season_id=season,
            week_id=week,
            nickname=label(binding.nickname if show_name else user.get("last_username")),
            role_id=role_id,
            server_name=label(binding.channel_name),
        )
    except ValueError as exc:
        raise BindingError(str(exc)) from exc
    return report(view, now=now)
