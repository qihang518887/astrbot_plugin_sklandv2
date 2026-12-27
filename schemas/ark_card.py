from datetime import datetime

from pydantic import BaseModel, model_validator

from .ark_models import (
    AssistChar,
    BaseCount,
    Building,
    Campaign,
    Character,
    Equipment,
    ManufactureFormulaInfo,
    Medal,
    Recruit,
    Routine,
    Skin,
    Status,
    Tower,
)


class CharInfo(BaseModel):
    id: str
    name: str


class ArkCard(BaseModel):
    status: Status
    medal: Medal
    assistChars: list[AssistChar]
    chars: list[Character]
    skins: list[Skin]
    recruit: list[Recruit]
    campaign: Campaign
    tower: Tower
    routine: Routine
    building: Building
    equipmentInfoMap: dict[str, Equipment]
    manufactureFormulaInfoMap: dict[str, ManufactureFormulaInfo]
    charInfoMap: dict[str, CharInfo]

    @property
    def recruit_finished(self) -> int:
        return len([recruit for recruit in self.recruit if recruit.state == 1])

    @property
    def recruit_complete_time(self) -> str:
        from ..filters import format_timestamp

        finish_ts = max((recruit.finishTs for recruit in self.recruit), default=-1)
        remaining = finish_ts - datetime.now().timestamp()
        if remaining <= 0:
            return "招募已全部完成"
        format_time = format_timestamp(remaining)
        return f"{format_time}后全部完成"

    @property
    def trainee_char(self) -> str:
        trainee = self.building.training.trainee
        if trainee:
            return self.charInfoMap[trainee.charId].name
        return ""

    @model_validator(mode="after")
    def inject_uniequip_uris(self) -> "ArkCard":
        from ..config import RES_DIR

        for char in self.assistChars:
            if char.equip and (equip := self.equipmentInfoMap.get(char.equip.id)):
                equip_id = equip.typeIcon
            else:
                equip_id = "original"

            char.uniequip = (RES_DIR / "images" / "ark_card" / "uniequip" / f"{equip_id}.png").as_uri()
        return self

    @model_validator(mode="after")
    def inject_manufacture_stoke(self) -> "ArkCard":
        formula_map = self.manufactureFormulaInfoMap
        if not formula_map:
            return self

        stoke_max = 0
        stoke_count = 0
        now = datetime.now().timestamp()
        for manu in self.building.manufactures:
            if manu.formulaId in formula_map:
                formula_weight = formula_map[manu.formulaId].weight
                stoke_max += int(manu.capacity / formula_weight)
                elapsed_time = now - manu.lastUpdateTime
                cost_time = formula_map[manu.formulaId].costPoint / manu.speed
                if now >= manu.completeWorkTime:
                    stoke_count += manu.capacity // formula_weight
                else:
                    to_be_processed = (manu.completeWorkTime - manu.lastUpdateTime) / (cost_time / manu.speed)
                    has_processed = to_be_processed - int(to_be_processed)
                    additional_complete = (elapsed_time - has_processed * cost_time) / cost_time
                    stoke_count += manu.complete + int(additional_complete) + 1

        self.building.manufacture_stoke = BaseCount(current=stoke_count, total=stoke_max)
        return self
