"""只使用当前方舟档案的持有干员，不依赖另行下载的图鉴。"""

import re
from dataclasses import dataclass, field

from pydantic import BaseModel, Field, ValidationError

from .accounts import BindingError
from .cards import Card, label, obj
from .catalog import POSITIONS, PROFESSIONS
from .exception import RequestException

PAGE_SIZE = 16


class Skill(BaseModel):
    specializeLevel: int = Field(ge=0, le=3)


class Module(BaseModel):
    locked: bool
    level: int


class Operator(BaseModel):
    charId: str = Field(min_length=1)
    evolvePhase: int = Field(ge=0, le=2)
    level: int
    potentialRank: int = Field(ge=0, le=5)
    mainSkillLvl: int | None = None
    favorPercent: int | None = None
    gainTime: int | None = None
    skills: list[Skill] = Field(default_factory=list)
    equip: list[Module] = Field(default_factory=list)

    @property
    def training(self):
        mastery = [s.specializeLevel for s in self.skills]
        modules = [m.level for m in self.equip if not m.locked]
        return (
            self.evolvePhase,
            self.level,
            sum(mastery),
            mastery.count(3),
            max(modules, default=0),
            sum(modules),
            self.mainSkillLvl or 0,
            self.favorPercent or 0,
        )

    def detail(self):
        text = f"精{self.evolvePhase} Lv.{self.level} · 潜能 {self.potentialRank + 1}"
        if self.mainSkillLvl is not None:
            text += f" · 技能 {self.mainSkillLvl}"
        if self.skills:
            text += " · 专精 " + "/".join(str(s.specializeLevel) for s in self.skills)
        if self.favorPercent is not None:
            text += f" · 信赖 {self.favorPercent}%"
        return text


@dataclass
class Query:
    page: int
    phases: set[int] = field(default_factory=set)
    potentials: set[int] = field(default_factory=set)
    stars: set[int] = field(default_factory=set)
    professions: set[str] = field(default_factory=set)
    positions: set[str] = field(default_factory=set)
    branches: set[str] = field(default_factory=set)
    name: str = ""
    order: str = ""

    @classmethod
    def parse(cls, filters, page):
        if not re.fullmatch(r"[1-9][0-9]{0,5}", page):
            raise BindingError("页码应为正整数")
        q = cls(int(page))
        for term in re.split("[,，]", filters or "全部"):
            if term == "全部":
                continue
            star_term = term.translate(str.maketrans("一二三四五六", "123456"))
            if re.fullmatch(r"[1-6](?:-[1-6])?[星★]", star_term):
                low, high = int(star_term[0]), int(star_term[-2])
                if low > high:
                    raise BindingError("星级范围应从低到高，例如四-六星")
                q.stars.update(range(low, high + 1))
            elif term in PROFESSIONS.values():
                q.professions.add(term)
            elif term.removesuffix("位") + "位" in POSITIONS.values():
                q.positions.add(term.removesuffix("位") + "位")
            elif re.fullmatch(r"分支[:：][\w-]{1,48}", term):
                q.branches.add(term[3:].casefold())
            elif re.fullmatch("精[012]", term):
                q.phases.add(int(term[-1]))
            elif re.fullmatch("潜[1-6]", term) or term == "满潜":
                q.potentials.add(6 if term == "满潜" else int(term[-1]))
            elif term.startswith("名:") and term[2:] and not q.name:
                q.name = term[2:].casefold()
            elif term in ("获取", "练度") and not q.order:
                q.order = term
            else:
                raise BindingError("筛选示例：/sklandbox 精2,满潜,获取 1 或 /sklandbox 名:阿米娅")
        q.order = q.order or "练度"
        return q

    @property
    def needs_catalog(self):
        return bool(self.stars or self.professions or self.positions or self.branches)

    @property
    def needs_names(self):
        return any(not branch.isascii() for branch in self.branches)

    def report(self, data, binding, name, catalog=None):
        status = obj(obj(data).get("status"))
        if str(status.get("uid")) != str(binding.uid) or not isinstance(data.get("chars"), list):
            raise RequestException("干员档案缺失或身份不匹配")
        info = obj(data.get("charInfoMap"))
        if self.needs_catalog and not catalog and data["chars"]:
            raise BindingError("干员目录不可用，请稍后重试或请管理员执行 /sklandresources box")
        unknown = 0
        matches = []
        for raw in data["chars"]:
            try:
                op = Operator.model_validate(raw)
            except ValidationError:
                raise RequestException("干员档案格式异常") from None
            entry = catalog.get(op.charId) if catalog else None
            title = label(
                obj(info.get(op.charId)).get("name") or (entry.name if entry else op.charId)
            )
            if self.phases and op.evolvePhase not in self.phases:
                continue
            if self.potentials and op.potentialRank + 1 not in self.potentials:
                continue
            if self.needs_catalog and not entry:
                if obj(info.get(op.charId)).get("name") and self.name not in title.casefold():
                    continue
                unknown += 1
                continue
            if self.name not in title.casefold():
                continue
            if entry:
                if self.stars and entry.stars not in self.stars:
                    continue
                if self.professions and entry.profession not in self.professions:
                    continue
                if self.positions and entry.position and entry.position not in self.positions:
                    continue
                if (
                    self.branches
                    and entry.branch not in self.branches
                    and entry.branch_name not in self.branches
                ):
                    if entry.branch and (not self.needs_names or entry.branch_name):
                        continue
                    unknown += 1
                    continue
                if self.positions and not entry.position:
                    unknown += 1
                    continue
                title += f" · {entry.stars}★ {entry.profession}"
                if self.positions:
                    title += f" · {entry.position}"
                if self.branches:
                    title += f" · {entry.branch_name or entry.branch}"
            rank = op.training if self.order == "练度" else (op.gainTime or 0,)
            matches.append((rank, op, title))
        if not matches:
            if unknown:
                raise BindingError(f"已知目录中无匹配，另有 {unknown} 名干员资料不足，无法判断")
            raise BindingError("没有符合条件的已持有干员" if data["chars"] else "暂无持有干员记录")
        matches.sort(key=lambda item: (tuple(-n for n in item[0]), item[1].charId))
        pages = (len(matches) + PAGE_SIZE - 1) // PAGE_SIZE
        if self.page > pages:
            raise BindingError(f"筛选结果共 {pages} 页，请指定有效页码")
        start = (self.page - 1) * PAGE_SIZE
        sections = [
            (f"#{i} {title}", [op.detail()])
            for i, (_, op, title) in enumerate(matches[start : start + PAGE_SIZE], start + 1)
        ]
        stats = [
            ("持有", str(len(data["chars"]))),
            ("已知符合" if unknown else "符合", str(len(matches))),
            ("页码", f"{self.page}/{pages}"),
        ]
        if unknown:
            stats.append(("资料不足，未参与筛选", str(unknown)))
        return Card(
            f"方舟干员 · {self.order}排序",
            label(name),
            label(binding.channel_name),
            label(status.get("level")),
            stats,
            sections,
        )
