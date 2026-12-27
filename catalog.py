"""仅提取干员筛选所需的公开字段；不同职业形态保留独立 ID。"""

from dataclasses import dataclass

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


def parse(raw, *, patch=False):
    if patch and isinstance(raw, dict):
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
        entries[key] = Entry(
            name if isinstance(name, str) and name else key, rarity + 1, profession
        )
    if not entries:
        raise ValueError("没有可用的干员目录条目")
    return entries
