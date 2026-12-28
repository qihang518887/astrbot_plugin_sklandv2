"""图片和文字使用同一份展示数据，不将原响应交给模板。"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from time import time

from .accounts import BindingError
from .exception import RequestException
from .render import renderer


def obj(value):
    return value if isinstance(value, dict) else {}


def rows(value):
    return [r for r in value if isinstance(r, dict)] if isinstance(value, list) else []


def label(value):
    if not isinstance(value, (str, int, float)):
        return "—"
    return " ".join(str(value).split())[:80] or "—"


def ratio(data, key, current="current", total="total"):
    group = obj(data.get(key))
    return f"{label(group.get(current))} / {label(group.get(total))}"


@dataclass
class Card:
    title: str
    name: str
    server: str
    level: str
    stats: list[tuple[str, str]]
    sections: list[tuple[str, list[str]]]
    endfield: bool = False

    def text(self):
        level = f" · Lv.{self.level}" if self.level else ""
        lines = [f"{self.title} · {self.name}{level} · {self.server}"]
        lines.extend(f"{key}：{value}" for key, value in self.stats)
        lines.extend(f"{key}：{'；'.join(values)}" for key, values in self.sections if values)
        return "\n".join(lines)

    async def image(self):
        return await renderer.render_template(
            "profile.html.jinja2", {"card": self}, viewport={"width": 720, "height": 1}
        )


def _timestamp(value):
    try:
        stamp = int(value)
    except (TypeError, ValueError, OverflowError):
        return 0
    return stamp // 1000 if stamp > 10**11 else max(stamp, 0)


def beijing_time(value):
    stamp = _timestamp(value)
    if not stamp:
        return "—"
    try:
        return datetime.fromtimestamp(stamp, timezone(timedelta(hours=8))).strftime(
            "%Y-%m-%d %H:%M"
        )
    except (TypeError, ValueError, OverflowError, OSError):
        return "—"


def _recovery(current, limit, finish, snapshot=None):
    unknown = "理智回满时间 —"
    try:
        current, limit = int(str(current)), int(str(limit))
    except ValueError:
        return unknown
    if current < 0 or limit <= 0:
        return unknown
    if current >= limit:
        return "理智已满" if current == limit else "理智已溢出"
    deadline = beijing_time(finish)
    if deadline == "—":
        return unknown
    if _timestamp(finish) <= max(time(), _timestamp(snapshot)):
        return "预计回满时间已过 · 以游戏内为准"
    return "理智预计回满 " + deadline


def _known_total(values):
    # 任一项缺值时不把部分合计当作总数。
    if all(type(value) is int and value >= 0 for value in values):
        return sum(values)
    return "—"


def _stock_summary(stations, formulas=None):
    current, limits = [], []
    for raw in stations:
        station = obj(raw)
        if formulas is None:
            stock = station.get("stock")
            current.append(len(stock) if isinstance(stock, list) else None)
            limits.append(station.get("stockLimit"))
        else:
            current.append(station.get("complete"))
            capacity = station.get("capacity")
            weight = obj(formulas.get(str(station.get("formulaId")))).get("weight")
            if type(capacity) is int and type(weight) is int and weight > 0:
                limits.append(capacity // weight)
            else:
                limits.append(None)
    return f"{_known_total(current)} / {_known_total(limits)}"


def _dorm_rest(dorms):
    occupants = [obj(dorm).get("chars") for dorm in dorms]
    if not all(isinstance(group, list) for group in occupants):
        return "— / —"
    moods = [obj(char).get("ap") for group in occupants for char in group]
    full_mood = 8_640_000
    if not all(type(ap) is int and 0 <= ap <= full_mood for ap in moods):
        return f"— / {len(moods)}"
    return f"{moods.count(full_mood)} / {len(moods)}"


def _ark_facilities(data, building, chars):
    lines = []
    if obj(building.get("labor")):
        lines.append("无人机 " + ratio(building, "labor", "value", "maxValue"))
    dorms = building.get("dormitories")
    if isinstance(dorms, list) and dorms:
        lines.append("宿舍满心情 " + _dorm_rest(dorms))
    factories = building.get("manufactures")
    if isinstance(factories, list) and factories:
        formulas = obj(data.get("manufactureFormulaInfoMap"))
        lines.append("制造站已完成 " + _stock_summary(factories, formulas))
    trades = building.get("tradings")
    if isinstance(trades, list) and trades:
        lines.append("贸易站现有订单 " + _stock_summary(trades))
    clue = obj(obj(building.get("meeting")).get("clue"))
    if clue.get("sharing") is True:
        lines.append("会客厅交流中 · 结束 " + beijing_time(clue.get("shareCompleteTime")))
    elif clue:
        board = clue.get("board")
        count = len(board) if isinstance(board, list) else "—"
        lines.append(f"会客厅线索 {count} / 7")
    slots = data.get("recruit")
    if isinstance(slots, list) and slots:
        states = [obj(slot).get("state") for slot in slots]
        finished = sum(str(state) == "1" for state in states)
        count = finished if all(str(s).isdecimal() for s in states) else "—"
        lines.append(f"公招完成 {count} / {len(slots)}")
        times = [beijing_time(slot.get("finishTs")) for slot in rows(slots)]
        latest = max((stamp for stamp in times if stamp != "—"), default=None)
        if latest and finished != len(slots):
            lines.append(f"公招最晚结束时间（已知） {latest}")
    hire = obj(building.get("hire"))
    if hire:
        count = label(hire.get("refreshCount"))
        refresh = f"公招标签刷新 {count} / 3"
        if count in ("0", "1", "2"):
            refresh += " · 下次恢复 " + beijing_time(hire.get("completeWorkTime"))
        lines.append(refresh)
    training = obj(building.get("training"))
    if training:
        trainee = obj(training.get("trainee"))
        skill = str(trainee.get("targetSkill"))
        state = "—"
        if ("trainee" in training and training["trainee"] is None) or skill == "-1":
            state = "空闲"
        elif skill in ("0", "1", "2"):
            cid = trainee.get("charId")
            name = label(obj(chars.get(str(cid))).get("name") or cid)
            state = f"{name} · {int(skill) + 1} 技能"
            seconds = training.get("remainSecs")
            if type(seconds) is int and seconds >= 0:
                hours, remainder = divmod(seconds, 3600)
                state += f" · 快照剩余 {hours}:{remainder // 60:02d}:{remainder % 60:02d}"
        lines.append(f"训练室 {state}")
    return lines


def ark(data, name, server):
    status = data["status"]
    ap = obj(status.get("ap"))
    routine = obj(data.get("routine"))
    building = obj(data.get("building"))
    furniture = label(obj(building.get("furniture")).get("total"))
    stats = [
        ("理智", ratio(status, "ap", total="max")),
        ("日常任务", ratio(routine, "daily")),
        ("周常任务", ratio(routine, "weekly")),
        ("干员", label(status.get("charCnt"))),
        ("时装", label(status.get("skinCnt"))),
        ("家具", furniture if furniture != "—" else label(status.get("furnitureCnt"))),
    ]
    facilities = []
    for key, title in [
        ("tiredChars", "疲劳干员"),
        ("manufactures", "制造站"),
        ("tradings", "贸易站"),
        ("dormitories", "宿舍"),
    ]:
        if isinstance(building.get(key), list):
            facilities.append(f"{title} {len(building[key])}")
    chars = obj(data.get("charInfoMap"))
    facilities.extend(_ark_facilities(data, building, chars))
    support = []
    for char in rows(data.get("assistChars"))[:3]:
        info = obj(chars.get(str(char.get("charId"))))
        support.append(
            f"{label(info.get('name') or char.get('charId'))}　精英 {label(char.get('evolvePhase'))} · Lv.{label(char.get('level'))}"
        )
    sections = [
        (
            "作战进度",
            [
                _recovery(ap.get("current"), ap.get("max"), ap.get("completeRecoveryTime")),
                "主线 " + label(status.get("mainStageProgress")),
                "剿灭奖励 " + ratio(obj(data.get("campaign")), "reward"),
            ],
        ),
        ("基建与招募快照", facilities),
        ("助战干员", support),
    ]
    return Card("明日方舟", name, server, label(status.get("level")), stats, sections)


def endfield_options(choice, view):
    if choice.startswith(("全部", "页", "展示")):
        choice, view = view, choice
    if choice.startswith(("全部", "页", "展示")):
        raise BindingError("请只指定一种干员展示方式")
    if view in ("", "展示", "全部"):
        return choice, view == "全部", 1
    for prefix in ("页", "展示页", "全部页"):
        if view.startswith(prefix):
            number = view[len(prefix) :]
            if 1 <= len(number) <= 4 and number.isdecimal() and int(number) > 0:
                return choice, prefix != "展示页", int(number)
    raise BindingError("参数示例：/sklandendcard 全部 或 /sklandendcard 页2 [角色码]")


def _operator_lines(char):
    info = obj(char.get("charData"))
    weapon = obj(char.get("weapon"))
    weapon_data = obj(weapon.get("weaponData"))
    heading = [f"{label(info.get('name'))}　Lv.{label(char.get('level'))}"]
    for key, title in (("evolvePhase", "精英"), ("potentialLevel", "潜能")):
        if char.get(key) is not None:
            heading.append(f"{title} {label(char[key])}")
    lines = [" · ".join(heading)]
    if weapon:
        parts = ["武器 " + label(weapon_data.get("name") or weapon_data.get("id"))]
        for key, title in (
            ("level", "等级"),
            ("refineLevel", "精炼"),
            ("breakthroughLevel", "突破"),
        ):
            if weapon.get(key) is not None:
                parts.append(f"{title} {label(weapon[key])}")
        lines.append(" · ".join(parts))

    gear = []
    for key, title in (
        ("bodyEquip", "护甲"),
        ("armEquip", "护手"),
        ("firstAccessory", "配件1"),
        ("secondAccessory", "配件2"),
    ):
        slot = obj(char.get(key))
        item = obj(slot.get("equipData"))
        name = label(item.get("name") or item.get("id") or slot.get("equipId"))
        if name != "—":
            gear.append(f"{title} {name}")
    if gear:
        lines.append(" · ".join(gear))

    levels = obj(char.get("userSkills"))
    skills = []
    for skill in rows(info.get("skills")):
        sid = skill.get("id")
        level = obj(levels.get(sid)).get("level") if isinstance(sid, str) and sid else None
        if level is not None and skill.get("name"):
            skills.append(f"{label(skill['name'])} Lv.{label(level)}")
    if skills:
        lines.append("技能 " + " · ".join(skills))
    return "\n".join(lines)


def endfield_team(data, show_all, page):
    chars = rows(data.get("chars"))
    config = obj(data.get("config"))
    title = "全部干员" if show_all else "干员"
    if not show_all and "charIds" in config:
        ids = config["charIds"]
        if ids is None:
            ids = []
        if not isinstance(ids, list) or not all(isinstance(cid, str) for cid in ids):
            raise RequestException("干员展示设置异常")
        by_id = {
            obj(char.get("charData")).get("id"): char
            for char in chars
            if isinstance(obj(char.get("charData")).get("id"), str)
        }
        chars = [by_id[cid] for cid in dict.fromkeys(ids) if cid and cid in by_id]
        title = "展示干员"
    pages = max(1, (len(chars) + 7) // 8)
    if page > pages:
        raise BindingError(f"{title}共 {pages} 页，请指定有效页码")
    start = (page - 1) * 8
    team = [_operator_lines(char) for char in chars[start : start + 8]]
    if not team:
        team.append(
            "暂无匹配的展示干员，可用 /sklandendcard 全部"
            if title == "展示干员"
            else "暂无干员资料"
        )
    return f"{title}与武器 · 第 {page}/{pages} 页", team


def _endfield_exploration(data):
    rooms = rows(obj(data.get("spaceShip")).get("rooms"))
    center = next((room for room in rooms if str(room.get("type")) == "0"), None)
    if center is not None:
        yield "帝江号总控中枢 · Lv." + label(center.get("level"))

    domains = data.get("domain")
    if not isinstance(domains, list) or not domains:
        return
    collections = [obj(domain).get("collections") for domain in domains]
    if not any(isinstance(group, list) for group in collections):
        return
    if not all(isinstance(group, list) for group in collections):
        yield "醚质 — · 储藏箱 —"
        return
    entries = [obj(entry) for group in collections for entry in group]
    puzzles = _known_total([entry.get("puzzleCount") for entry in entries])
    chests = _known_total([entry.get("trchestCount") for entry in entries])
    yield f"醚质 {puzzles} · 储藏箱 {chests}"


def _endfield_domains(data):
    names = {"domain_1": "四号谷地", "domain_2": "武陵"}
    for domain in rows(data.get("domain")):
        key = label(domain.get("domainId"))
        name = label(domain.get("name"))
        title = names.get(key, key) if name == "—" else name
        lines = [f"地区发展 · Lv.{label(domain.get('level'))}"]
        if obj(domain.get("moneyMgr")):
            lines.append("调度券 " + ratio(domain, "moneyMgr", "count"))
        for site in rows(domain.get("settlements")):
            site_name = label(site.get("name") or site.get("id"))
            line = f"{site_name} · Lv.{label(site.get('level'))}"
            if "remainMoney" in site or "moneyMax" in site:
                line += f" · 余额 {label(site.get('remainMoney'))} / {label(site.get('moneyMax'))}"
            lines.append(line)
        yield title, lines


def endfield(data, name, server, show_all=False, page=1):
    base = data["base"]
    stamina = obj(data.get("dungeon"))
    stats = [
        ("理智", ratio(data, "dungeon", "curStamina", "maxStamina")),
        ("每日活跃", ratio(data, "dailyMission", "dailyActivation", "maxDailyActivation")),
        ("每周任务", ratio(data, "weeklyMission", "score")),
        ("干员", label(base.get("charNum"))),
        ("武器", label(base.get("weaponNum"))),
        ("成就", label(obj(data.get("achieve")).get("count"))),
    ]
    progress = [
        _recovery(
            stamina.get("curStamina"),
            stamina.get("maxStamina"),
            stamina.get("maxTs"),
            data.get("currentTs"),
        ),
        "主线 " + label(obj(base.get("mainMission")).get("description")),
        "探索等级 " + label(base.get("worldLevel")),
        "通行证 " + ratio(data, "bpSystem", "curLevel", "maxLevel"),
        *_endfield_exploration(data),
    ]
    return Card(
        "明日方舟：终末地",
        name,
        server,
        label(base.get("level")),
        stats,
        [("探索进度", progress), *_endfield_domains(data), endfield_team(data, show_all, page)],
        True,
    )


async def load_card(api, user, cred, binding, show_name, *, owner, cache, show_all=False, page=1):
    name = label(binding.nickname if show_name else user.get("last_username"))
    server = label(binding.channel_name)
    if binding.app_code == "arknights":
        data = obj(await cache.get(owner, user, cred, binding))
        key, field, expected = "status", "uid", binding.uid
    else:
        role = binding.roles[0]
        uid = user.get("account_id") or await api.get_account_id(cred)
        data = obj(
            await api.get_endfield_card(cred, str(role["roleId"]), str(role["serverId"]), uid)
        )
        key, field, expected = "base", "roleId", role["roleId"]
    base = obj(data.get(key))
    if not base or (base.get(field) and str(base[field]) != str(expected)):
        raise RequestException("角色档案为空或身份不匹配")
    if binding.app_code == "arknights":
        return ark(data, name, server)
    return endfield(data, name, server, show_all, page)
