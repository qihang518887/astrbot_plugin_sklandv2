from __future__ import annotations

from math import isfinite
from time import time
from typing import Annotated, TypeVar

from pydantic import BaseModel, BeforeValidator, Field

T = TypeVar("T")
HistoryList = Annotated[list[T], BeforeValidator(lambda value: [] if value is None else value)]


class KeyValuePair(BaseModel):
    key: str = ""
    value: str = ""


def _rating(stars: int | None, all_plus_tasks: bool | None) -> str:
    if stars is None:
        return "—"
    if stars >= 9:
        if all_plus_tasks is None:
            return "S 或 S+"
        return "S+" if all_plus_tasks else "S"
    if stars >= 7:
        return "A"
    if stars >= 5:
        return "B"
    if stars >= 3:
        return "C"
    if stars >= 1:
        return "D"
    return "未评级"


def _timestamp(value: str) -> float:
    try:
        stamp = float(value)
        if not isfinite(stamp) or stamp <= 0:
            return 0
        return stamp / 1000 if stamp > 10**11 else stamp
    except (TypeError, ValueError):
        return 0


def period_bounds(item):
    return _timestamp(item.startTs), _timestamp(item.endTs)


def _select_period(items, kind, target, now, offset=0):
    if not items:
        raise ValueError(f"暂无战争回响{kind}数据")
    if target is not None:
        matches = [item for item in items if item.id == str(target)]
        if not matches:
            options = "、".join(f"{item.id}:{item.name}" for item in items)
            raise ValueError(f"未找到战争回响{kind} {target}，可选{kind}: {options}")
        selected = matches[0]
    else:
        current = time() if now is None else now
        # 无开始时间的记录仍可按 ID 查，但不能混入有时间依据的回溯顺序。
        dated = [item for item in items if _timestamp(item.startTs)]
        ordered = sorted(dated or items, key=lambda item: _timestamp(item.startTs))
        started = [i for i, item in enumerate(ordered) if _timestamp(item.startTs) <= current]
        # 间歇期取最近已开始的一项；全部尚未开始时保留首期预览。
        index = next(
            (i for i in reversed(started) if current <= _timestamp(ordered[i].endTs)),
            started[-1] if started else 0,
        )
        if index + offset < 0:
            raise ValueError(f"当前赛季最多可回溯 {index} 个赛季")
        selected = ordered[index + offset]
        # 同起点的基准或目标不能依赖响应顺序；无关的历史并列不影响当前查询。
        for start in {_timestamp(ordered[index].startTs), _timestamp(selected.startTs)}:
            ids = {item.id for item in ordered if _timestamp(item.startTs) == start}
            if len(ids) > 1:
                options = "、".join(sorted(i for i in ids if i.strip()))
                raise ValueError(f"战争回响{kind}开始时间无法区分，请指定{kind} ID：{options}")
    if not selected.id.strip():
        raise ValueError(f"战争回响{kind} ID 缺失，无法确定战绩")
    if sum(item.id == selected.id for item in items) > 1:
        raise ValueError(f"战争回响{kind} ID 重复，无法确定战绩")
    return selected


class WarEchoesEnemy(BaseModel):
    id: str = ""
    name: str = ""
    desc: str = ""
    level: int = 0
    imageUrl: str = ""
    ability: str = ""


class WarEchoesCharacter(BaseModel):
    charId: str = ""
    level: int = 0
    potentialLevel: int = 0
    avatarUrl: str = ""
    property: KeyValuePair = Field(default_factory=KeyValuePair)
    rarity: KeyValuePair = Field(default_factory=KeyValuePair)
    evolvePhase: int = 0


class WarEchoesBestRecord(BaseModel):
    chars: list[WarEchoesCharacter] = Field(default_factory=list)
    ts: str = ""
    passTs: str = ""


class WarEchoesDungeon(BaseModel):
    id: str = ""
    isPass: bool = False
    firstPassTs: str = ""
    bestRecord: WarEchoesBestRecord | None = None
    name: str = ""
    desc: str = ""
    feature: str = ""
    enemies: list[WarEchoesEnemy] = Field(default_factory=list)
    recommendLevel: int = 0
    plusTask: bool = False
    additionalChallengeTarget: str = ""


class WarEchoesDungeonGroup(BaseModel):
    star: int = 0
    plusTask: bool = False
    name: str = ""
    normalDungeon: WarEchoesDungeon = Field(default_factory=WarEchoesDungeon)
    hardDungeon: WarEchoesDungeon = Field(default_factory=WarEchoesDungeon)
    cruelDungeon: WarEchoesDungeon = Field(default_factory=WarEchoesDungeon)

    @property
    def selected_dungeon(self) -> WarEchoesDungeon | None:
        return next(
            (
                dungeon
                for dungeon in (self.cruelDungeon, self.hardDungeon, self.normalDungeon)
                if dungeon.isPass
            ),
            None,
        )


class WarEchoesWeek(BaseModel):
    id: str = ""
    name: str = ""
    startTs: str = ""
    endTs: str = ""
    stars: int | None = None
    allPlusTasks: bool | None = None
    dungeonGroups: HistoryList[WarEchoesDungeonGroup] = Field(default_factory=list)

    @property
    def rating(self) -> str:
        return _rating(self.stars, self.allPlusTasks)


class WarEchoesSeason(BaseModel):
    id: str = ""
    name: str = ""
    kvImage: str = ""
    headerImage: str = ""
    startTs: str = ""
    endTs: str = ""
    stars: int | None = None
    allPlusTasks: bool | None = None
    weeks: HistoryList[WarEchoesWeek] = Field(default_factory=list)

    @property
    def rating(self) -> str:
        return _rating(self.stars, self.allPlusTasks)

    def select_week(
        self, week_id: str | int | None = None, *, now: float | None = None
    ) -> WarEchoesWeek:
        if not self.weeks:
            raise ValueError(f"战争回响赛季「{self.name or self.id}」暂无轮换数据")
        return _select_period(self.weeks, "轮换", week_id, now)


class WarEchoesAchievement(BaseModel):
    name: str = ""
    star: int = 0
    firstPassTs: str = ""


class WarEchoesActivity(BaseModel):
    name: str = ""


class WarEchoes(BaseModel):
    seasons: HistoryList[WarEchoesSeason] = Field(default_factory=list)
    achieves: HistoryList[WarEchoesAchievement] = Field(default_factory=list)
    activity: WarEchoesActivity = Field(default_factory=WarEchoesActivity)

    def select_season(
        self, season_id: str | int | None = None, *, now: float | None = None
    ) -> WarEchoesSeason:
        if isinstance(season_id, int) and season_id < 0:
            return _select_period(self.seasons, "赛季", None, now, season_id)
        return _select_period(self.seasons, "赛季", season_id, now)


class WarEchoesHonorSummary(BaseModel):
    gold: int = 0
    silver: int = 0
    bronze: int = 0

    @classmethod
    def from_achievements(cls, achievements: list[WarEchoesAchievement]) -> WarEchoesHonorSummary:
        tiers = {"gold": 0, "silver": 0, "bronze": 0}
        for achievement in achievements:
            if _timestamp(achievement.firstPassTs) <= 0:
                continue
            tier = (
                "gold" if achievement.star == 3 else "silver" if achievement.star == 2 else "bronze"
            )
            tiers[tier] += 1
        return cls(
            gold=tiers["gold"],
            silver=tiers["silver"] + tiers["gold"],
            bronze=tiers["bronze"] + tiers["silver"] + tiers["gold"],
        )


class WarEchoesView(BaseModel):
    season: WarEchoesSeason
    week: WarEchoesWeek
    honor: WarEchoesHonorSummary
    nickname: str = ""
    role_id: str = ""
    server_name: str = ""
    avatar_url: str = ""

    @classmethod
    def from_data(
        cls,
        data: WarEchoes,
        *,
        season_id: str | int | None = None,
        week_id: str | int | None = None,
        nickname: str = "",
        role_id: str = "",
        server_name: str = "",
        avatar_url: str = "",
        now: float | None = None,
    ) -> WarEchoesView:
        season = data.select_season(season_id, now=now)
        return cls(
            season=season,
            week=season.select_week(week_id, now=now),
            honor=WarEchoesHonorSummary.from_achievements(data.achieves),
            nickname=nickname,
            role_id=role_id,
            server_name=server_name,
            avatar_url=avatar_url,
        )
