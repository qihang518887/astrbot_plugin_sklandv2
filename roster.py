"""只使用当前方舟档案的持有干员，不依赖另行下载的图鉴。"""

import re
from dataclasses import dataclass, field

from pydantic import BaseModel, Field, ValidationError

from .accounts import BindingError
from .cards import Card, label, obj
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
            if re.fullmatch("精[012]", term):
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

    def report(self, data, binding, name):
        status = obj(obj(data).get("status"))
        if str(status.get("uid")) != str(binding.uid) or not isinstance(data.get("chars"), list):
            raise RequestException("干员档案缺失或身份不匹配")
        info = obj(data.get("charInfoMap"))
        matches = []
        for raw in data["chars"]:
            try:
                op = Operator.model_validate(raw)
            except ValidationError:
                raise RequestException("干员档案格式异常") from None
            title = label(obj(info.get(op.charId)).get("name") or op.charId)
            if self.phases and op.evolvePhase not in self.phases:
                continue
            if self.potentials and op.potentialRank + 1 not in self.potentials:
                continue
            if self.name not in title.casefold():
                continue
            rank = op.training if self.order == "练度" else (op.gainTime or 0,)
            matches.append((rank, op, title))
        if not matches:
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
            ("符合", str(len(matches))),
            ("页码", f"{self.page}/{pages}"),
        ]
        return Card(
            f"方舟干员 · {self.order}排序",
            label(name),
            label(binding.channel_name),
            label(status.get("level")),
            stats,
            sections,
        )
