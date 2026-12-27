"""按本人方舟档案查持有记录，或与公开目录比对未持有候选。"""

import re
from dataclasses import dataclass, field

from pydantic import BaseModel, Field, ValidationError

from .accounts import BindingError
from .cards import Card, label, obj
from .catalog import POSITIONS, PROFESSIONS, gender, races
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
    genders: set[str] = field(default_factory=set)
    races: set[str] = field(default_factory=set)
    factions: set[str] = field(default_factory=set)
    tag_groups: set[frozenset[str]] = field(default_factory=set)
    name: str = ""
    order: str = ""
    missing: bool = False

    @classmethod
    def parse(cls, filters, page):
        if not re.fullmatch(r"[1-9][0-9]{0,5}", page):
            raise BindingError("页码应为正整数")
        q = cls(int(page))
        for term in re.split("[,，]", filters or "全部"):
            if term == "未持有":
                q.missing = True
                continue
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
            elif term in ("男", "女", "男性", "女性", "其他"):
                q.genders.add(gender(term))
            elif re.fullmatch(r"种族[:：][\w·-]{1,32}", term):
                q.races.update(races(term[3:]))
            elif term in ("不明", "未知", "不公开", "未公开"):
                q.races.update(races(term))
            elif re.fullmatch(r"势力[:：][\w·-]{1,48}", term):
                q.factions.add(term[3:].casefold())
            elif term.startswith(("标签:", "标签：")):
                tags = term[3:].split("+")
                if not all(re.fullmatch(r"[\w-]{1,32}", tag) for tag in tags):
                    raise BindingError("标签示例：/sklandbox 标签:输出+生存 或 标签:输出,标签:治疗")
                q.tag_groups.add(frozenset(tags))
            elif re.fullmatch("精[012]", term):
                q.phases.add(int(term[-1]))
            elif term == "满潜":
                q.potentials.add(6)
            elif term.startswith("潜"):
                match = re.fullmatch(r"潜能?([1-6])(?:-([1-6]))?", term)
                if not match:
                    raise BindingError("潜能请填 1 到 6。筛选示例：/sklandbox 精2,潜3-6")
                low, high = int(match[1]), int(match[2] or match[1])
                if low > high:
                    raise BindingError("潜能范围应从低到高，例如潜3-6")
                q.potentials.update(range(low, high + 1))
            elif term.startswith("名:") and term[2:] and not q.name:
                q.name = term[2:].casefold()
            elif term in ("获取", "练度", "实装") and not q.order:
                q.order = term
            else:
                raise BindingError("筛选示例：/sklandbox 精2,满潜,获取 1 或 /sklandbox 名:阿米娅")
        if q.missing and (q.order in ("获取", "练度") or q.phases or q.potentials):
            raise BindingError("未持有不能按练度、获取时间、精英阶段或潜能筛选排序")
        q.order = q.order or "练度"
        return q

    @property
    def needs_catalog(self):
        return self.order == "实装" or self.filters_catalog

    @property
    def filters_catalog(self):
        return bool(
            self.missing
            or self.stars
            or self.professions
            or self.positions
            or self.branches
            or self.genders
            or self.races
            or self.factions
            or self.tag_groups
        )

    @property
    def needs_faction_name(self):
        return any(not faction.isascii() for faction in self.factions)

    @property
    def needs_branch_name(self):
        return any(not branch.isascii() for branch in self.branches)

    def _candidates(self, chars, status, catalog):
        if not self.missing:
            for raw in chars:
                try:
                    op = Operator.model_validate(raw)
                except ValidationError:
                    raise RequestException("干员档案格式异常") from None
                yield op.charId, op
            return
        count = status.get("charCnt")
        if type(count) is not int or count != len(chars) or not chars:
            raise BindingError("档案干员总数缺失或与明细不符，无法可靠判断未持有")
        owned = set()
        for raw in chars:
            key = obj(raw).get("charId")
            if (
                not isinstance(key, str)
                or not re.fullmatch(r"char_[a-zA-Z0-9_]+", key)
                or key in owned
            ):
                raise BindingError("档案干员标识缺失或重复，无法可靠判断未持有")
            owned.add(key)
        if not catalog or not any(entry.obtainable for entry in catalog.values()):
            raise BindingError("可获取干员主表不可用，请管理员执行 /sklandresources box")
        if not owned.issubset(catalog) or any(catalog[key].base_id not in catalog for key in owned):
            raise BindingError("目录未覆盖全部持有记录，无法可靠判断未持有，请更新干员目录")
        excluded = owned | {catalog[key].base_id for key in owned}
        for key, entry in catalog.items():
            if entry.obtainable and key not in excluded:
                yield key, None

    def report(self, data, binding, name, catalog=None):
        status = obj(obj(data).get("status"))
        if str(status.get("uid")) != str(binding.uid) or not isinstance(data.get("chars"), list):
            raise RequestException("干员档案缺失或身份不匹配")
        info = obj(data.get("charInfoMap"))
        if self.needs_catalog and not catalog and data["chars"]:
            raise BindingError("干员目录不可用，请稍后重试或请管理员执行 /sklandresources box")
        unknown = 0
        matches = []
        for key, op in self._candidates(data["chars"], status, catalog):
            entry = catalog.get(key) if catalog else None
            title = label(obj(info.get(key)).get("name") or (entry.name if entry else key))
            if op and self.phases and op.evolvePhase not in self.phases:
                continue
            if op and self.potentials and op.potentialRank + 1 not in self.potentials:
                continue
            if self.filters_catalog and not entry:
                if obj(info.get(key)).get("name") and self.name not in title.casefold():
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
                if self.genders and entry.gender and entry.gender not in self.genders:
                    continue
                if self.races and entry.races and self.races.isdisjoint(entry.races):
                    continue
                if (
                    self.tag_groups
                    and entry.tags is not None
                    and not any(group <= entry.tags for group in self.tag_groups)
                ):
                    continue
                if self.factions:
                    powers = entry.power_ids + entry.power_names
                    if not any(value.casefold() in self.factions for value in powers):
                        if not entry.power_ids or (
                            self.needs_faction_name and not all(entry.power_names)
                        ):
                            unknown += 1
                        continue
                if (
                    self.branches
                    and entry.branch not in self.branches
                    and entry.branch_name not in self.branches
                ):
                    if entry.branch and (not self.needs_branch_name or entry.branch_name):
                        continue
                    unknown += 1
                    continue
                if (
                    (self.positions and not entry.position)
                    or (self.genders and not entry.gender)
                    or (self.races and not entry.races)
                    or (self.tag_groups and entry.tags is None)
                ):
                    unknown += 1
                    continue
                title += f" · {entry.stars}★ {entry.profession}"
                if self.positions:
                    title += f" · {entry.position}"
                if self.branches:
                    title += f" · {entry.branch_name or entry.branch}"
                if self.genders:
                    title += f" · {entry.gender}"
                if self.races:
                    title += " · " + "/".join(sorted(entry.races))
                if self.tag_groups:
                    title += " · " + "/".join(sorted(entry.tags))
                if self.factions:
                    names = entry.power_names or entry.power_ids
                    title += " · " + "/".join(
                        name or pid for name, pid in zip(names, entry.power_ids, strict=True)
                    )
            if self.order == "实装":
                rank = (entry.release if entry else -1,)
                detail = op.detail() if op else "当前档案未列出"
                if rank[0] < 0:
                    detail += " · 实装顺序未知"
            elif op:
                rank = op.training if self.order == "练度" else (op.gainTime or 0,)
                detail = op.detail()
            else:
                rank = (entry.stars,)
                detail = "当前档案未列出"
            matches.append((rank, key, title, detail))
        if not matches:
            if unknown:
                raise BindingError(f"已知目录中无匹配，另有 {unknown} 名干员资料不足，无法判断")
            if self.missing:
                raise BindingError("当前可获取主表中没有符合筛选的未持有候选")
            raise BindingError("没有符合条件的已持有干员" if data["chars"] else "暂无持有干员记录")
        matches.sort(key=lambda item: (tuple(-n for n in item[0]), item[1]))
        if self.order == "实装" and matches[0][0][0] < 0:
            raise BindingError("匹配干员的实装顺序不可用，请管理员执行 /sklandresources box")
        pages = (len(matches) + PAGE_SIZE - 1) // PAGE_SIZE
        if self.page > pages:
            raise BindingError(f"筛选结果共 {pages} 页，请指定有效页码")
        start = (self.page - 1) * PAGE_SIZE
        sections = [
            (f"#{i} {title}", [detail])
            for i, (_, _, title, detail) in enumerate(matches[start : start + PAGE_SIZE], start + 1)
        ]
        stats = [
            ("持有", str(len(data["chars"]))),
            ("已知符合" if unknown else "符合", str(len(matches))),
            ("页码", f"{self.page}/{pages}"),
        ]
        if unknown:
            stats.append(("资料不足，未参与筛选", str(unknown)))
        heading = (
            "未持有候选 · 仅当前可获取主表" if self.missing else f"方舟干员 · {self.order}排序"
        )
        if self.missing and self.order == "实装":
            heading += " · 实装排序"
        return Card(
            heading,
            label(name),
            label(binding.channel_name),
            label(status.get("level")),
            stats,
            sections,
        )
