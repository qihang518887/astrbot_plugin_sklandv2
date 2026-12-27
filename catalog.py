"""仅提取干员筛选所需的公开字段；不同职业形态保留独立 ID。"""

import re
from dataclasses import dataclass

POSITIONS = {"MELEE": "近战位", "RANGED": "远程位"}

PROFESSIONS = {
    "PIONEER": "先锋",
    "WARRIOR": "近卫",
    "TANK": "重装",
    "SNIPER": "狙击",
    "CASTER": "术师",
    "MEDIC": "医疗",
    "SUPPORT": "辅助",
    "SPECIAL": "特种",
}


@dataclass(frozen=True)
class Entry:
    name: str
    stars: int
    profession: str
    position: str = ""
    branch: str = ""
    branch_name: str = ""
    obtainable: bool = False
    base_id: str = ""
    gender: str = ""
    races: frozenset[str] = frozenset()
    power_ids: tuple[str, ...] = ()
    power_names: tuple[str, ...] = ()
    release: int = -1
    aliases: tuple[tuple[str, str], ...] = ()
    tags: frozenset[str] | None = None


def release_order(entries, profiles):
    order = {key: index for index, key in enumerate(profiles)}
    bases = {}
    for key, entry in entries.items():
        if key != entry.base_id or key not in order:
            continue
        for alias in entry.aliases:
            if bases.setdefault(alias, key) != key:
                bases[alias] = None
    for key, entry in entries.items():
        if key == entry.base_id:
            continue
        base = entry.base_id or next((bases[a] for a in entry.aliases if bases.get(a)), None)
        if base in order:
            order[key] = order[base]
    return order


def power_names(raw):
    if not isinstance(raw, dict):
        raise TypeError("阵营表格式异常")
    names = {}
    for key, item in raw.items():
        if not isinstance(item, dict):
            raise TypeError("阵营条目格式异常")
        name = item.get("powerName")
        if name is not None and not isinstance(name, str):
            raise TypeError("阵营名称格式异常")
        if name and name.strip():
            names[key] = name.strip()
    if not names:
        raise ValueError("阵营表没有可用名称")
    return names


def gender(value):
    text = value.strip().casefold()
    if text in ("男", "男性", "male"):
        return "男"
    if text in ("女", "女性", "女士", "female"):
        return "女"
    return "其他" if text else ""


def races(value):
    result = set()
    for item in re.split("[/／、]", value):
        race = item.strip()
        if "不公开" in race:
            race = "未公开"
        elif race == "不明" or race.startswith("未知"):
            race = "未知"
        if race:
            result.add(race)
    return frozenset(result)


def handbook(raw):
    records = raw.get("handbookDict") if isinstance(raw, dict) else None
    if not isinstance(records, dict):
        raise TypeError("干员档案格式异常")
    profiles = {}
    for key, record in records.items():
        if not key.startswith("char_"):
            continue
        if not isinstance(record, dict) or record.get("charID", key) != key:
            raise ValueError("干员档案标识异常")
        fields = {}
        for section in record.get("storyTextAudio") or ():
            if not isinstance(section, dict):
                raise TypeError("档案章节格式异常")
            for story in section.get("stories") or ():
                if not isinstance(story, dict):
                    raise TypeError("档案条目格式异常")
                for field, value in re.findall(
                    r"【(性别|种族)】([^\r\n【]+)", story.get("storyText") or ""
                ):
                    if value.strip():
                        fields.setdefault(field, value.strip())
            if len(fields) == 2:
                break
        # 没有性别、种族标签的条目仍参与实装顺序。
        profiles[key] = (gender(fields.get("性别", "")), races(fields.get("种族", "")))
    if not any(sex or groups for sex, groups in profiles.values()):
        raise ValueError("没有可用的干员档案")
    return profiles


def parse(raw, *, patch=False):
    bases = {}
    if patch and isinstance(raw, dict):
        infos = raw.get("infos", {})
        if not isinstance(infos, dict):
            raise TypeError("职业形态映射格式异常")
        for base, info in infos.items():
            ids = info.get("tmplIds", []) if isinstance(info, dict) else None
            if not isinstance(ids, list):
                raise TypeError("职业形态列表格式异常")
            for key in ids:
                if not isinstance(key, str) or bases.setdefault(key, base) != base:
                    raise ValueError("职业形态映射异常")
        raw = raw.get("patchChars")
    if not isinstance(raw, dict):
        raise TypeError("干员目录格式错误")
    entries = {}
    for key, item in raw.items():
        if not key.startswith("char_"):
            continue
        if not isinstance(item, dict):
            raise TypeError("干员条目格式错误")
        if not patch and item.get("isNotObtainable"):
            continue
        rarity = item.get("rarity")
        profession = PROFESSIONS.get(item.get("profession"))
        if type(rarity) is not int or rarity not in range(6) or not profession:
            continue
        name = item.get("name")
        branch = item.get("subProfessionId")
        position = item.get("position")
        raw_tags = item.get("tagList")
        tags = None
        if isinstance(raw_tags, list) and all(isinstance(t, str) and t.strip() for t in raw_tags):
            tags = frozenset(t.strip() for t in raw_tags)
        power = item.get("mainPower") or item
        ids = []
        if isinstance(power, dict):
            for field in ("nationId", "groupId", "teamId"):
                value = power.get(field)
                if isinstance(value, str) and value.strip():
                    ids.append(value.strip())
        entries[key] = Entry(
            name if isinstance(name, str) and name else key,
            rarity + 1,
            profession,
            POSITIONS.get(position, "") if isinstance(position, str) else "",
            branch.strip().casefold() if isinstance(branch, str) else "",
            obtainable=not patch and item.get("isNotObtainable") is False,
            base_id=bases.get(key, "") if patch else key,
            power_ids=tuple(dict.fromkeys(ids)),
            tags=tags,
            aliases=tuple(
                (field, value)
                for field in ("potentialItemId", "displayNumber")
                if isinstance(value := item.get(field), str) and value
            ),
        )
    if not entries:
        raise ValueError("没有可用的干员目录条目")
    return entries


def metadata(rows, entries):
    """分支名按职业共享，性别与种族只按干员 ID 关联。"""
    if not isinstance(rows, list):
        raise TypeError("分支列表格式异常")
    names = {}
    profiles = {}
    seen = set()
    for row in rows:
        data = row.get("title", row) if isinstance(row, dict) else None
        if not isinstance(data, dict):
            raise TypeError("分支条目格式异常")
        key = data.get("char_id")
        if not isinstance(key, str) or not key.strip() or key.strip() in seen:
            raise ValueError("分支条目缺少标识或重复")
        key = key.strip()
        seen.add(key)
        entry = entries.get(key)
        sex, race = data.get("gender"), data.get("race")
        if any(v is not None and not isinstance(v, str) for v in (sex, race)):
            raise TypeError("干员资料格式异常")
        if sex or race:
            profiles[key] = (gender(sex or ""), races(race or ""))
        name = data.get("branch")
        if not entry or not entry.branch or not isinstance(name, str) or not name.strip():
            continue
        name = name.strip()
        if names.setdefault(entry.branch, name) != name:
            raise ValueError("分支名称冲突")
    if not names:
        raise ValueError("没有匹配的分支名称")
    return names, profiles
