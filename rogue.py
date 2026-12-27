"""集成战略：按接口原顺序独立编号，不在收藏和最近战绩之间回退。"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from .accounts import BindingError
from .cards import Card, label, obj, rows
from .exception import RequestException

TOPICS = {
    name: f"rogue_{i}"
    for i, name in enumerate(("傀影", "水月", "萨米", "萨卡兹", "界园", "黑流树海"), 1)
}
TOPIC_ITEMS = {
    "rogue_1": "剧目",
    "rogue_2": "符号认知",
    "rogue_3": "密文板",
    "rogue_4": "思绪",
    "rogue_5": "通宝",
    "rogue_6": "零件",
}
PAGE_SIZE = 5


@dataclass(frozen=True)
class Query:
    topic: str
    favorites: bool
    detail: bool
    number: int
    career: bool = False

    @classmethod
    def parse(cls, topic, action):
        if topic not in ("", "当前") and topic not in TOPICS:
            raise BindingError("可选主题：当前、" + "、".join(TOPICS))
        if action == "生涯":
            return cls(TOPICS.get(topic, ""), False, False, 1, career=True)
        favorites = action.startswith("收藏")
        value = action.removeprefix("收藏" if favorites else "最近")
        detail = bool(value) and not value.startswith("页")
        number = value.removeprefix("页") if value else "1"
        if not number.isdecimal() or len(number) > 5 or int(number) < 1:
            raise BindingError("战绩参数示例：生涯、最近、页2、3、收藏、收藏页2、收藏3")
        return cls(TOPICS.get(topic, ""), favorites, detail, int(number))


def _time(value):
    try:
        stamp = int(value)
        if stamp <= 0:
            return "—"
        if stamp > 10**11:
            stamp //= 1000
        return datetime.fromtimestamp(stamp, timezone(timedelta(hours=8))).strftime(
            "%Y-%m-%d %H:%M"
        )
    except (TypeError, ValueError, OverflowError, OSError):
        return "—"


def _heading(record):
    result = {"1": "胜利", "0": "失败"}.get(str(record.get("success")), "未知")
    mode = label(record.get("mode")) + label(record.get("modeGrade"))
    return f"{result} · {mode} · {label(record.get('score'))} 分"


def _lineup(record, key):
    return "、".join(label(c.get("name")) for c in rows(record.get(key)))


def _detail(record, items, topic_id):
    stats = [
        (name, label(record.get(key)))
        for name, key in (
            ("通过层数", "cntCrossedZone"),
            ("抵达节点", "cntArrivedNode"),
            ("收藏品", "cntGainRelicItem"),
            ("普通战斗", "cntBattleNormal"),
            ("紧急作战", "cntBattleElite"),
            ("领袖战斗", "cntBattleBoss"),
        )
    ]
    sections = [
        (
            "行动记录",
            [
                _heading(record),
                f"开始：{_time(record.get('startTs'))} · 结束：{_time(record.get('endTs'))}",
                f"招募干员次数：{label(record.get('cntRecruitUpgrade'))}",
                label(obj(record.get("band")).get("name")),
                label(record.get("endingText") or record.get("lastStage")),
            ],
        )
    ]
    for title, key in [
        ("开局干员", "initChars"),
        ("最终阵容", "lastChars"),
        ("招募干员", "troopChars"),
    ]:
        names = _lineup(record, key)
        if names:
            sections.append((title, [names]))
    relics = record.get("gainRelicList")
    if isinstance(relics, list) and relics:
        names = [label(obj(items.get(str(k))).get("name") or k) for k in relics]
        sections.append(("收藏品", ["、".join(names)]))
    totems = []
    for entry in rows(record.get("totemList")):
        key = entry.get("id")
        if not key:
            continue
        name = label(obj(items.get(str(key))).get("name") or key)
        totems.append(f"{name} ×{label(entry.get('count'))}")
    if totems:
        sections.append((TOPIC_ITEMS.get(topic_id, "主题道具"), ["、".join(totems)]))
    tags = _lineup(record, "tagList")
    if tags:
        sections.append(("行动标签", [tags]))
    return stats, sections


def _career(history, career):
    def difficulty(source, mode, grade):
        parts = [label(source.get(key)) for key in (mode, grade)]
        return " · ".join(part for part in parts if part != "—") or "—"

    stats = [
        ("最高达成难度", difficulty(history, "mode", "modeGrade")),
        ("等级", label(history.get("bpLevel"))),
        ("得分", label(history.get("score"))),
    ]
    sections = []
    chars = _lineup(history, "chars")
    if chars:
        sections.append(("常用干员", [chars]))
    clear = obj(career.get("clearInfo"))
    mode = difficulty(clear, "difficulty", "grade")
    if mode != "—":
        sections.append(("通关难度", [mode]))
    endings = clear.get("endings")
    if isinstance(endings, list):
        names = [label(e) for e in endings if isinstance(e, str) and e.strip()]
        if names:
            sections.append(("通关结局", ["、".join(names)]))
    if not sections and all(value == "—" for _, value in stats):
        raise BindingError("当前所选主题暂无生涯数据")
    return stats, sections


def report(data, query, name, server):
    selected = next((t for t in rows(data.get("topics")) if t.get("isSelected")), {})
    topic_id = selected.get("id") or query.topic
    if query.topic and topic_id != query.topic:
        raise BindingError("接口未返回所选主题，请稍后重试")
    title = next(
        (k for k, v in TOPICS.items() if v == topic_id), label(selected.get("name") or "当前主题")
    )
    history = obj(data.get("history"))
    level = label(obj(data.get("gameUserInfo")).get("level"))
    if query.career:
        stats, sections = _career(history, obj(data.get("career")))
        return Card(f"集成战略 / {title} · 生涯", name, server, level, stats, sections)
    kind = "收藏" if query.favorites else "最近"
    records = history.get("favourRecords" if query.favorites else "records")
    if not isinstance(records, list):
        raise RequestException("战绩列表异常")
    if not records:
        raise BindingError(f"{title} · 暂无{kind}战绩")
    n = query.number
    if query.detail:
        if n > len(records):
            raise BindingError(f"{kind}战绩编号范围：1–{len(records)}")
        record = obj(records[n - 1])
        if not record:
            raise BindingError(f"查询失败：{kind}战绩 #{n} 数据异常，请尝试其他编号")
        stats, sections = _detail(record, obj(data.get("itemInfo")), topic_id)
        suffix = f"{kind} #{n}"
    else:
        pages = (len(records) + PAGE_SIZE - 1) // PAGE_SIZE
        if n > pages:
            raise BindingError(f"{kind}战绩共 {pages} 页")
        suffix = f"{kind} {n}/{pages}"
        start = (n - 1) * PAGE_SIZE
        stats = [
            ("战绩条数", str(len(records))),
            ("等级", label(history.get("bpLevel"))),
            ("积分", label(history.get("score"))),
        ]
        sections = []
        for i, r in enumerate(records[start : start + PAGE_SIZE], start + 1):
            if not obj(r):
                sections.append((f"#{i} · 数据异常", ["本局详情暂不可用"]))
                continue
            sections.append(
                (
                    f"#{i} · {label(obj(r.get('band')).get('name'))}",
                    [
                        _heading(r),
                        _time(r.get("endTs")),
                        label(r.get("endingText") or r.get("lastStage")),
                    ],
                )
            )
    return Card(
        f"集成战略 / {title} · {suffix}",
        name,
        server,
        level,
        stats,
        sections,
    )
