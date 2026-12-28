"""卫戍协议：按版本解析实时战绩，归档只保留普通对局的累计指标。"""

import asyncio
import json
import sqlite3
from collections import Counter
from contextlib import closing

from pydantic import BaseModel, Field, ValidationError

from .accounts import BindingError
from .cards import Card, label, obj
from .exception import RequestException

MAX_BATCH_PAGES = 5


class Boss(BaseModel):
    isKilled: bool = False
    isHidden: bool = False


class Bond(BaseModel):
    bondId: str = ""
    layer: int = 0
    activate: int = 0


class Match(BaseModel):
    id: str = Field(pattern=r"\S")
    activityId: str = ""
    versionId: str = ""
    mode: str = ""
    bandId: str = ""
    completeState: int = 0
    passRound: int = 0
    trophyBefore: int = 0
    trophyAfter: int = 0
    gameStartTs: int = 0
    gameEndTs: int = 0
    coinCost: int = 0
    killCnt: int = 0
    acBossInfo: list[Boss] = Field(default_factory=list)
    chessSquad: list[dict] = Field(default_factory=list)
    bondInfo: list[Bond] = Field(default_factory=list)

    @property
    def seconds(self):
        if 0 < self.gameStartTs <= self.gameEndTs:
            return self.gameEndTs - self.gameStartTs
        return None

    def archive_row(self):
        killed = [b for b in self.acBossInfo if b.isKilled]
        return self.id, self.seconds, len(killed), sum(b.isHidden for b in killed)

    def preference_row(self):
        layers = {}
        for bond in self.bondInfo:
            if bond.activate and bond.bondId.strip():
                layers[bond.bondId] = max(layers.get(bond.bondId, bond.layer), bond.layer)
        return (
            self.id,
            self.versionId,
            self.bandId.strip(),
            self.completeState == 1,
            json.dumps(layers),
        )


class History(BaseModel):
    records: list[Match] = Field(default_factory=list)
    favourRecords: list[Match] = Field(default_factory=list)

    @classmethod
    def for_query(cls, raw, favorites):
        if raw is None:
            return cls()
        if not isinstance(raw, dict):
            raise RequestException("卫戍战绩异常")
        # 收藏页仍归档有效的普通战绩，但另一列表损坏不能阻断本次查询。
        recent = raw.get("records")
        saved = raw.get("favourRecords") if favorites else None
        try:
            result = cls(favourRecords=[] if saved is None else saved)
        except ValidationError:
            raise RequestException("卫戍收藏战绩异常") from None
        if recent is not None:
            try:
                result.records = cls(records=recent).records
            except ValidationError:
                if not favorites:
                    raise RequestException("卫戍战绩异常") from None
        return result


def preferences(rows, activity, tables):
    uses, wins, activations = Counter(), Counter(), Counter()
    highest, names = {}, {}
    for version, band, won, encoded in rows:
        resources = tables.get((activity, version), {})
        if band:
            uses[band] += 1
            wins[band] += won
            names.setdefault(("bandInfo", band), title(resources, "bandInfo", band))
        try:
            layers = json.loads(encoded)
        except json.JSONDecodeError as exc:
            raise sqlite3.DataError("卫戍盟约归档异常") from exc
        for key, layer in layers.items():
            activations[key] += 1
            highest[key] = max(highest.get(key, layer), layer)
            names.setdefault(("bondInfo", key), title(resources, "bondInfo", key))
    strategies = [
        f"{names['bandInfo', key]} · {count} 局 · {wins[key]} 胜 · 胜率 {wins[key] / count:.1%}"
        for key, count in uses.most_common(5)
    ]
    bonds = [
        f"{names['bondInfo', key]} · {count} 局 · 最高 {highest[key]} 层"
        for key, count in activations.most_common(5)
    ]
    return [(key, lines) for key, lines in [("常用策略", strategies), ("常用盟约", bonds)] if lines]


def archive(path, owner, role, activity, records, *, overview=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    key = owner, role, activity
    current = [r for r in records if not r.activityId or r.activityId == activity]
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS matches (
            owner TEXT, role TEXT, activity TEXT, match_id TEXT, seconds INTEGER,
            bosses INTEGER, hidden INTEGER, PRIMARY KEY(owner,role,activity,match_id)
        ) WITHOUT ROWID""")
        # 独立扩展表使旧版仍可读取原表；不为已滑出接口窗口的旧局构造偏好。
        db.execute("""CREATE TABLE IF NOT EXISTS preferences (
            owner TEXT, role TEXT, activity TEXT, match_id TEXT, version TEXT,
            band TEXT, won INTEGER, layers TEXT, PRIMARY KEY(owner,role,activity,match_id)
        )""")
        db.executemany(
            """INSERT INTO matches VALUES(?,?,?,?,?,?,?) ON CONFLICT DO UPDATE SET
            seconds=excluded.seconds, bosses=excluded.bosses, hidden=excluded.hidden
            WHERE seconds IS NOT excluded.seconds OR bosses != excluded.bosses OR hidden != excluded.hidden""",
            ((*key, *r.archive_row()) for r in current),
        )
        db.executemany(
            """INSERT INTO preferences VALUES(?,?,?,?,?,?,?,?) ON CONFLICT DO UPDATE SET
            version=excluded.version, band=excluded.band, won=excluded.won, layers=excluded.layers
            WHERE version != excluded.version OR band != excluded.band
               OR won != excluded.won OR layers != excluded.layers""",
            ((*key, *r.preference_row()) for r in current),
        )
        totals = db.execute(
            """SELECT count(*), CASE WHEN count(seconds)=count(*) THEN sum(seconds) END,
            sum(bosses),sum(hidden) FROM matches WHERE owner=? AND role=? AND activity=?""",
            key,
        ).fetchone()
        if not overview:
            return totals, []
        rows = db.execute(
            """SELECT version,band,won,layers FROM preferences
            WHERE owner=? AND role=? AND activity=? ORDER BY rowid""",
            key,
        ).fetchall()
        return totals, rows


def duration(seconds):
    if seconds is None:
        return "—"
    hours, rest = divmod(seconds, 3600)
    return f"{hours:02}:{rest // 60:02}:{rest % 60:02}"


def title(resources, table, key, field="name"):
    return label(obj(obj(resources.get(table)).get(str(key))).get(field) or key)


def section(index, record, resources, detail):
    state = "完成" if record.completeState == 1 else "中断"
    head = f"#{index} · {label(record.mode)} · {state}"
    lines = [
        f"策略 {title(resources, 'bandInfo', record.bandId)} · {record.passRound} 回合 · {duration(record.seconds)}",
        f"奖杯 {record.trophyAfter}（{record.trophyAfter - record.trophyBefore:+}）",
    ]
    if detail:
        lines.append(f"击杀 {record.killCnt} · 花费金币 {record.coinCost}")
        squad = [
            label(obj(c.get("chessInfo")).get("charName"))
            if obj(c.get("chessInfo")).get("charName")
            else title(resources, "chessInfo", c.get("chessId") or c.get("charId"), "charName")
            for c in record.chessSquad
        ]
        bonds = [
            f"{title(resources, 'bondInfo', b.bondId)} {b.layer}层"
            for b in sorted(record.bondInfo, key=lambda b: b.layer, reverse=True)
        ]
        if squad:
            lines.append("阵容：" + "、".join(squad))
        if bonds:
            lines.append("盟约：" + "、".join(bonds))
    return head, lines


async def load(accounts, path, owner, user, cred, role, query, name, *, batch=False):
    raw = await accounts.api.get_garrison_resources(cred)
    versions = obj(raw).get("resources")
    if not isinstance(versions, list) or not versions:
        raise RequestException("卫戍资源缺失")
    tables = {}
    for entry in versions:
        meta = obj(obj(entry).get("versionInfo"))
        key = meta.get("activityId"), meta.get("versionId")
        if not all(isinstance(v, str) and v.strip() for v in key):
            raise RequestException("卫戍版本异常")
        tables.setdefault(key, entry)
    activity = next(iter(tables))[0]
    await accounts.require(owner, user)
    data = await accounts.api.get_garrison(cred, role.uid, activity)
    history = History.for_query(obj(data).get("history"), query.favorites)
    overview = not query.detail and query.number == 1
    async with accounts.lock:
        await accounts.require(owner, user)
        (total, seconds, bosses, hidden), rows = await asyncio.to_thread(
            archive, path, owner, role.role_key(), activity, history.records, overview=overview
        )
    career = obj(data.get("career"))
    stats = [
        (
            "独立胜/场",
            f"{label(career.get('totalSingleBattleWinCnt'))}/{label(career.get('totalSingleBattleCnt'))}",
        ),
        (
            "联合胜/场",
            f"{label(career.get('totalMultiBattleWinCnt'))}/{label(career.get('totalMultiBattleCnt'))}",
        ),
        ("生涯奖杯", label(career.get("totalTrophyCnt"))),
        ("本期已归档", str(total)),
        ("归档用时", duration(seconds)),
        ("领袖/其中隐秘", f"{label(bosses)}/{label(hidden)}"),
    ]
    records = history.favourRecords if query.favorites else history.records
    kind = "收藏" if query.favorites else "最近"
    pages = (len(records) + 3) // 4
    sections = []
    if total and overview:
        sections.append(("本期偏好", [f"已采集 {len(rows)}/{total} 局普通战绩"]))
        sections.extend(await asyncio.to_thread(preferences, rows, activity, tables))
    if not records:
        sections.append((kind, [f"暂无{kind}战绩"]))
    elif query.detail and query.number > len(records):
        raise BindingError(f"{kind}编号范围：1–{len(records)}")
    elif not query.detail and query.number > pages:
        raise BindingError(f"{kind}共 {pages} 页")
    size = 1 if query.detail else 4
    last = max(1, min(pages, MAX_BATCH_PAGES)) if batch else query.number
    cards = []
    for number in range(query.number, last + 1):
        start = (number - 1) * size
        heading = kind if query.detail or not records else f"{kind} {number}/{pages}"
        content = sections if number == query.number else []
        for i, r in enumerate(records[start : start + size], start + 1):
            table = tables.get((r.activityId or activity, r.versionId), {})
            content.append(section(i, r, table, query.detail))
        if batch and number == last and last < pages:
            prefix = "收藏" if query.favorites else ""
            hint = f"/sklandgarrison {prefix}页{last + 1}（临时选角请再附角色码）"
            content.append(("继续查看", [hint]))
        cards.append(
            Card(f"卫戍协议 · {heading}", label(name), label(role.channel_name), "", stats, content)
        )
    return cards
