"""仅提取干员筛选所需的公开字段；不同职业形态保留独立 ID。"""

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
        entries[key] = Entry(
            name if isinstance(name, str) and name else key,
            rarity + 1,
            profession,
            POSITIONS.get(position, "") if isinstance(position, str) else "",
            branch.strip().casefold() if isinstance(branch, str) else "",
            obtainable=not patch and item.get("isNotObtainable") is False,
            base_id=bases.get(key, "") if patch else key,
        )
    if not entries:
        raise ValueError("没有可用的干员目录条目")
    return entries


def branch_names(rows, entries):
    """按干员 ID 关联分支；同一分支的不同中文名不能混入快照。"""
    if not isinstance(rows, list):
        raise TypeError("分支列表格式异常")
    names = {}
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
        name = data.get("branch")
        if not entry or not entry.branch or not isinstance(name, str) or not name.strip():
            continue
        name = name.strip()
        if names.setdefault(entry.branch, name) != name:
            raise ValueError("分支名称冲突")
    if not names:
        raise ValueError("没有匹配的分支名称")
    return names
