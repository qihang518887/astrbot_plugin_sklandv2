"""图片和文字使用同一份展示数据，不将原响应交给模板。"""

from dataclasses import dataclass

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


def ark(data, name, server):
    status = data["status"]
    routine = obj(data.get("routine"))
    building = obj(data.get("building"))
    stats = [
        ("理智", ratio(status, "ap", total="max")),
        ("日常任务", ratio(routine, "daily")),
        ("周常任务", ratio(routine, "weekly")),
        ("干员", label(status.get("charCnt"))),
        ("时装", label(status.get("skinCnt"))),
        ("家具", label(status.get("furnitureCnt"))),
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
    if isinstance(data.get("recruit"), list):
        facilities.append(f"公招完成 {sum(r.get('state') == 1 for r in rows(data['recruit']))}")
    support = []
    for char in rows(data.get("assistChars"))[:3]:
        info = obj(obj(data.get("charInfoMap")).get(str(char.get("charId"))))
        support.append(
            f"{label(info.get('name') or char.get('charId'))}　精英 {label(char.get('evolvePhase'))} · Lv.{label(char.get('level'))}"
        )
    sections = [
        (
            "作战进度",
            [
                "主线 " + label(status.get("mainStageProgress")),
                "剿灭奖励 " + ratio(obj(data.get("campaign")), "reward"),
            ],
        ),
        ("基建与招募", facilities),
        ("助战干员", support),
    ]
    return Card("明日方舟", name, server, label(status.get("level")), stats, sections)


def endfield(data, name, server):
    base = data["base"]
    stats = [
        ("理智", ratio(data, "dungeon", "curStamina", "maxStamina")),
        ("每日活跃", ratio(data, "dailyMission", "dailyActivation", "maxDailyActivation")),
        ("每周任务", ratio(data, "weeklyMission", "score")),
        ("干员", label(base.get("charNum"))),
        ("武器", label(base.get("weaponNum"))),
        ("成就", label(obj(data.get("achieve")).get("count"))),
    ]
    progress = [
        "主线 " + label(obj(base.get("mainMission")).get("description")),
        "世界等级 " + label(base.get("worldLevel")),
        "通行证 " + ratio(data, "bpSystem", "curLevel", "maxLevel"),
    ]
    domains = [
        f"{label(d.get('name'))} · Lv.{label(d.get('level'))}" for d in rows(data.get("domain"))[:8]
    ]
    team = []
    for char in rows(data.get("chars"))[:8]:
        weapon = obj(obj(char.get("weapon")).get("weaponData"))
        team.append(
            f"{label(obj(char.get('charData')).get('name'))}　Lv.{label(char.get('level'))} · {label(weapon.get('name'))}"
        )
    return Card(
        "明日方舟：终末地",
        name,
        server,
        label(base.get("level")),
        stats,
        [("探索进度", progress), ("地区发展", domains), ("干员与武器 · 前 8 位", team)],
        True,
    )


async def load_card(api, user, cred, binding, show_name, *, owner, cache):
    name = label(binding.nickname if show_name else user.get("last_username"))
    server = label(binding.channel_name)
    if binding.app_code == "arknights":
        data = obj(await cache.get(owner, user, cred, binding))
        key, field, expected, project = "status", "uid", binding.uid, ark
    else:
        role = binding.roles[0]
        uid = user.get("account_id") or await api.get_account_id(cred)
        data = obj(
            await api.get_endfield_card(cred, str(role["roleId"]), str(role["serverId"]), uid)
        )
        key, field, expected, project = "base", "roleId", role["roleId"], endfield
    base = obj(data.get(key))
    if not base or (base.get(field) and str(base[field]) != str(expected)):
        raise RequestException("角色档案为空或身份不匹配")
    return project(data, name, server)
