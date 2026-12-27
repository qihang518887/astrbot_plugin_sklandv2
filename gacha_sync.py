"""抽卡记录：先完整读取所选角色，确认绑定仍有效后再原子合并历史。"""

import asyncio
import json
import sqlite3
from contextlib import closing
from dataclasses import replace
from pathlib import Path

from .exception import RequestException
from .skland_api import Credential, SklandAPI, UserBinding

Batch = tuple[UserBinding, list[dict]]
EF_POOLS = ("Standard", "Special", "Beginner", "Joint", "Rerun", "Weapon")


class GachaSync:
    def __init__(self, api: SklandAPI, data_dir: Path):
        self.api = api
        self.path = data_dir / "gacha.sqlite3"

    async def fetch(
        self,
        token: str,
        game: str | None = None,
        *,
        cred: Credential | None = None,
        bindings: list[UserBinding] | None = None,
    ) -> list[Batch]:
        if bindings is None:
            if cred is None:
                cred = await self.api.get_credential(await self.api.get_authorization(token))
            bindings = await self.api.get_binding_list(cred)
        batches = []
        for binding in bindings:
            if game is not None and binding.app_code != game:
                continue
            if not binding.uid:
                raise RequestException("抽卡记录缺少角色标识")
            grant = await self.api.get_grant_code(token, 1)
            role_token = await self.api.get_role_token(binding.uid, grant)
            if binding.app_code == "arknights":
                cookie = await self.api.get_ak_cookie(role_token)
                args = (binding.uid, role_token, token, cookie)
                records = []
                for cate in await self.api.get_gacha_categories(*args):
                    category = (
                        cate.get("id", cate.get("cateId")) if isinstance(cate, dict) else None
                    )
                    if category is None or category == "":
                        raise RequestException("抽卡分类缺少标识")
                    records.extend(await self.api.get_all_gacha_records(*args, str(category)))
                batches.append((binding, records))
            elif binding.app_code == "endfield":
                for role in binding.roles:
                    server = role.get("serverId")
                    if not server or not role.get("roleId"):
                        raise RequestException("终末地角色或服务器信息不完整")
                    character = replace(
                        binding,
                        roles=[role],
                        channel_master_id=str(server),
                        nickname=role.get("nickname") or binding.nickname,
                        channel_name=role.get("serverName") or binding.channel_name,
                    )
                    records = []
                    for pool in EF_POOLS:
                        records.extend(
                            await self.api.get_all_ef_gacha_records(role_token, str(server), pool)
                        )
                    batches.append((character, records))
        return batches

    async def merge(self, owner: str, batches: list[Batch]) -> list[Batch]:
        if not batches:
            return []
        return await asyncio.to_thread(self._merge, owner, batches)

    def _merge(self, owner: str, batches: list[Batch]) -> list[Batch]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        history = []
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS pulls (
                owner TEXT NOT NULL, role TEXT NOT NULL, kind TEXT NOT NULL,
                ts INTEGER NOT NULL, pos INTEGER NOT NULL, payload TEXT NOT NULL,
                pool_version INTEGER, PRIMARY KEY(owner, role, ts, pos, kind)
            ) WITHOUT ROWID""")
            for binding, records in batches:
                role = binding.role_key(
                    binding.roles[0] if binding.app_code == "endfield" else None
                )
                db.executemany(
                    """INSERT INTO pulls VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT DO UPDATE SET payload=excluded.payload, pool_version=excluded.pool_version
                    WHERE pulls.pool_version IS NULL AND excluded.pool_version IS NOT NULL""",
                    ((owner, role, *_row(binding.app_code, record)) for record in records),
                )
                rows = db.execute(
                    """SELECT payload FROM pulls WHERE owner=? AND role=?
                                     ORDER BY ts DESC, pos DESC""",
                    (owner, role),
                )
                history.append((binding, [json.loads(row[0]) for row in rows]))
        return history


def _row(game: str, record: dict) -> tuple:
    kind = record.get("_item_type", "char")
    pos = record.get("seqId" if game == "endfield" else "pos")
    ts = record.get("gachaTs")
    if not str(pos).isdecimal() or not str(ts).isdecimal():
        raise RequestException("抽卡记录缺少有效的时间或位置")
    if kind not in ("char", "weapon") or not record.get(kind + "Id") or not record.get("poolId"):
        raise RequestException("抽卡记录缺少物品或卡池标识")
    if not isinstance(record.get("rarity"), int):
        raise RequestException("抽卡记录稀有度无效")
    return (
        kind,
        int(ts),
        int(pos),
        json.dumps(record, ensure_ascii=False),
        record.get("poolVersion"),
    )
