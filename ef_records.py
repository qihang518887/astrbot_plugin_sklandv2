"""终末地网络记录校验；不对旧版已归档的本地数据追溯改写。"""

from .exception import RequestException


def sequence(value):
    text = str(value)
    if not text.isascii() or not text.isdecimal() or len(text) > 19 or int(text) >= 2**63:
        raise RequestException("终末地抽卡序号或时间无效")
    return text


def draws(items, pool):
    weapon = pool == "Weapon"
    kind = "weapon" if weapon else "char"
    for item in items:
        # 仅旧武器记录允许省略 kind。赠礼没有常规物品字段，不套用抽取校验。
        if item.get("kind", "draw" if weapon else None) != "draw":
            continue
        sequence(item.get("seqId"))
        sequence(item.get("gachaTs"))
        for key in ("poolId", kind + "Id"):
            if not isinstance(item.get(key), str) or not item[key].strip():
                raise RequestException("终末地抽卡标识异常")
        for key in ("poolName", kind + "Name"):
            if not isinstance(item.get(key, ""), str):
                raise RequestException("终末地抽卡名称异常")
        if type(item.get("rarity")) is not int or not 1 <= item["rarity"] <= 6:
            raise RequestException("终末地抽卡星级异常")
        if not isinstance(item.get("isNew", False), bool):
            raise RequestException("终末地抽卡新增标记异常")
        free = False if weapon else item.get("isFree")
        if not isinstance(free, bool):
            raise RequestException("终末地角色抽卡免费标记缺失或异常")
        record = dict(item, _item_type=kind, _pool_type=pool, isFree=free)
        if item.get("poolVersion") is not None:
            record["poolVersion"] = int(sequence(item["poolVersion"]))
        yield record
