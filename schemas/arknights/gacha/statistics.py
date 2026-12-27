"""抽卡统计和称号模型"""
from collections.abc import Sequence
from typing import Any, ClassVar

from pydantic import BaseModel, model_validator

from .pool import GachaPool


class GachaTitleInfo(BaseModel):
    title: str
    six_star_rate: float
    up_rate: float | None
    total_score: float | None


class GroupedGachaRecord(BaseModel):
    GACHA_RULE_TYPES: ClassVar[dict[str, list[int]]] = {"limit": [1, 2, 3, 8], "norm": [0, 5, 9, 11], "doub": [4, 6, 7, 10]}

    pools: list[GachaPool]
    gacha_title: GachaTitleInfo | None = None

    @model_validator(mode="before")
    @classmethod
    def sort_pools(cls, values) -> Any:
        if "pools" in values:
            values["pools"] = sorted(values["pools"], key=lambda x: x.openTime, reverse=True)
        return values

    @model_validator(mode="after")
    def calculate_gacha_title(self):
        if self.gacha_title is None:
            self.gacha_title = self.calculate_title()
        return self

    def _sum_by(self, attr: str, group: str) -> int:
        ids = self.GACHA_RULE_TYPES[group]
        return sum(getattr(pool, attr) for pool in self.pools if pool.gachaRuleType in ids)

    def _iter_pulls(self, group: str):
        ids = self.GACHA_RULE_TYPES[group]
        for pool in self.pools:
            if pool.gachaRuleType in ids:
                for grp in pool.records:
                    yield from grp.pulls

    def _pity(self, group: str) -> int:
        count = 0
        for pull in self._iter_pulls(group):
            if pull.rarity == 5:
                break
            count += 1
        return count

    @property
    def limit_total_pulls(self) -> int:
        return self._sum_by("total_pulls", "limit")

    @property
    def norm_total_pulls(self) -> int:
        return self._sum_by("total_pulls", "norm")

    @property
    def doub_total_pulls(self) -> int:
        return self._sum_by("total_pulls", "doub")

    @property
    def limit_pity(self) -> int:
        return self._pity("limit")

    @property
    def norm_pity(self) -> int:
        return self._pity("norm")

    @property
    def doub_pity(self) -> int:
        return self._pity("doub")

    @property
    def limit_total_six(self) -> int:
        return self._sum_by("total_six_stars", "limit")

    @property
    def norm_total_six(self) -> int:
        return self._sum_by("total_six_stars", "norm")

    @property
    def doub_total_six(self) -> int:
        return self._sum_by("total_six_stars", "doub")

    def _spooks(self, group: str) -> int | None:
        total = 0
        for pool in self.pools:
            if pool.gachaRuleType in self.GACHA_RULE_TYPES[group]:
                count = pool.total_six_spook
                if count is None:
                    return None
                total += count
        return total

    @property
    def limit_six_spook(self) -> int | None:
        return self._spooks("limit")

    @property
    def norm_six_spook(self) -> int | None:
        return self._spooks("norm")

    @property
    def doub_six_spook(self) -> int | None:
        return self._spooks("doub")

    @property
    def limit_six_avg(self) -> float:
        total = self.limit_total_six
        return round(self._sum_by("bare_six_consume", "limit") / total, 1) if total else 0.0

    @property
    def norm_six_avg(self) -> float:
        total = self.norm_total_six
        return round(self._sum_by("bare_six_consume", "norm") / total, 1) if total else 0.0

    @property
    def doub_six_avg(self) -> float:
        total = self.doub_total_six
        return round(self._sum_by("bare_six_consume", "doub") / total, 1) if total else 0.0

    @property
    def total_pulls(self) -> int:
        return sum(p.total_pulls for p in self.pools)

    @property
    def unclassified(self) -> int:
        return self.total_pulls - self.limit_total_pulls - self.norm_total_pulls - self.doub_total_pulls

    @property
    def total_six(self) -> int:
        return sum(p.total_six_stars for p in self.pools)

    @property
    def total_spook(self) -> int | None:
        limit, norm = self.limit_six_spook, self.norm_six_spook
        return None if limit is None or norm is None else limit + norm

    @property
    def non_doub_six(self) -> int:
        return self.limit_total_six + self.norm_total_six

    @property
    def six_star_rate(self) -> float:
        if self.total_pulls == 0:
            return 0.0
        return round(self.total_six / self.total_pulls * 100, 1)

    @property
    def up_rate(self) -> float | None:
        count, spooks = self.non_doub_six, self.total_spook
        if not count or spooks is None or self.total_six != count + self.doub_total_six:
            return None
        return round((count - spooks) / count * 100, 1)

    @property
    def up_label(self) -> str:
        rate = self.up_rate
        return "—" if rate is None else f"{rate:.1f}%"

    @staticmethod
    def _calculate_score(value: float, thresholds: Sequence[tuple[float, int]]) -> int:
        return next((score for threshold, score in thresholds if value >= threshold), 0)

    def calculate_title(self) -> GachaTitleInfo:
        RATE_SCORES = [
            (4.5, 100), (4.0, 95), (3.5, 88), (3.2, 76), (3.0, 68), (2.8, 60),
            (2.6, 54), (2.4, 50), (2.2, 45), (2.0, 40), (1.8, 32), (1.5, 24),
            (1.2, 14), (0.0, 5),
        ]
        UP_SCORES = [
            (90, 100), (85, 95), (80, 88), (75, 80), (70, 70), (65, 60),
            (60, 50), (55, 40), (50, 30), (40, 20), (30, 10), (20, 5), (0, 0),
        ]
        TITLES = [
            (95, "绝世欧皇"), (80, "双层至尊欧皇"), (70, "传说级欧皇"),
            (56, "歪打正着的欧皇"), (48, "薛定谔的欧洲人"),
            (35, "脱欧入非"), (20, "面目全非"), (10, "非入骨髓"), (0, "绝世非酋"),
        ]
        six_star_rate = self.six_star_rate
        up_rate = self.up_rate
        if up_rate is None:
            return GachaTitleInfo(title="资料不足", six_star_rate=six_star_rate, up_rate=None, total_score=None)
        total_score = round(
            self._calculate_score(six_star_rate, RATE_SCORES) * 0.7 + self._calculate_score(up_rate, UP_SCORES) * 0.3, 2
        )
        title = next(name for threshold, name in TITLES if total_score >= threshold)
        return GachaTitleInfo(title=title, six_star_rate=six_star_rate, up_rate=up_rate, total_score=total_score)
