"""卫戍协议：按版本解析实时战绩，归档只保留普通对局的累计指标。"""

import asyncio
import sqlite3
from contextlib import closing

from pydantic import BaseModel, Field, ValidationError

from .accounts import BindingError
from .cards import Card, label, obj
from .exception import RequestException


class Boss(BaseModel):
    isKilled: bool = False
    isHidden: bool = False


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
    bondInfo: list[dict] = Field(default_factory=list)

    @property
    def seconds(self):
        if 0 < self.gameStartTs <= self.gameEndTs:
            return self.gameEndTs - self.gameStartTs
        return None

    def archive_row(self):
        killed = [b for b in self.acBossInfo if b.isKilled]
        return self.id, self.seconds, len(killed), sum(b.isHidden for b in killed)


class History(BaseModel):
    records: list[Match] = Field(default_factory=list)
    favourRecords: list[Match] = Field(default_factory=list)


def archive(path, owner, role, activity, records):
    path.parent.mkdir(parents=True, exist_ok=True)
    key = owner, role, activity
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS matches (
            owner TEXT, role TEXT, activity TEXT, match_id TEXT, seconds INTEGER,
            bosses INTEGER, hidden INTEGER, PRIMARY KEY(owner,role,activity,match_id)
        ) WITHOUT ROWID""")
        db.executemany(
            """INSERT INTO matches VALUES(?,?,?,?,?,?,?) ON CONFLICT DO UPDATE SET
            seconds=excluded.seconds, bosses=excluded.bosses, hidden=excluded.hidden
            WHERE seconds IS NOT excluded.seconds OR bosses != excluded.bosses OR hidden != excluded.hidden""",
            (
                (*key, *r.archive_row())
                for r in records
                if not r.activityId or r.activityId == activity
            ),
        )
        return db.execute(
            """SELECT count(*), CASE WHEN count(seconds)=count(*) THEN sum(seconds) END,
            sum(bosses),sum(hidden) FROM matches WHERE owner=? AND role=? AND activity=?""",
            key,
        ).fetchone()


def duration(seconds):
    if seconds is None:
        return "—"
    hours, rest = divmod(seconds, 3600)
    return f"{hours:02}:{rest // 60:02}:{rest % 60:02}"


def section(index, record, resources, detail):
    def title(table, key, field="name"):
        return label(obj(obj(resources.get(table)).get(str(key))).get(field) or key)

    state = "完成" if record.completeState == 1 else "中断"
    head = f"#{index} · {label(record.mode)} · {state}"
    lines = [
        f"策略 {title('bandInfo', record.bandId)} · {record.passRound} 回合 · {duration(record.seconds)}",
        f"奖杯 {record.trophyAfter}（{record.trophyAfter - record.trophyBefore:+}）",
    ]
    if detail:
        lines.append(f"击杀 {record.killCnt} · 花费金币 {record.coinCost}")
        squad = [
            label(obj(c.get("chessInfo")).get("charName"))
            if obj(c.get("chessInfo")).get("charName")
            else title("chessInfo", c.get("chessId") or c.get("charId"), "charName")
            for c in record.chessSquad
        ]
        bonds = [
            f"{title('bondInfo', b.get('bondId'))} {label(b.get('layer'))}层"
            for b in record.bondInfo
        ]
        if squad:
            lines.append("阵容：" + "、".join(squad))
        if bonds:
            lines.append("盟约：" + "、".join(bonds))
    return head, lines


async def load(accounts, path, owner, user, cred, role, query, name):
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
    try:
        history = History.model_validate(obj(data).get("history"))
    except ValidationError:
        raise RequestException("卫戍战绩异常") from None
    async with accounts.lock:
        await accounts.require(owner, user)
        total, seconds, bosses, hidden = await asyncio.to_thread(
            archive, path, owner, role.role_key(), activity, history.records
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
    if not records:
        sections.append((kind, [f"暂无{kind}战绩"]))
    elif query.detail and query.number > len(records):
        raise BindingError(f"{kind}编号范围：1–{len(records)}")
    elif not query.detail and query.number > pages:
        raise BindingError(f"{kind}共 {pages} 页")
    else:
        size = 1 if query.detail else 4
        start = (query.number - 1) * size
        if not query.detail:
            kind += f" {query.number}/{pages}"
        for i, r in enumerate(records[start : start + size], start + 1):
            table = tables.get((r.activityId or activity, r.versionId), {})
            sections.append(section(i, r, table, query.detail))
    return Card(f"卫戍协议 · {kind}", label(name), label(role.channel_name), "", stats, sections)
