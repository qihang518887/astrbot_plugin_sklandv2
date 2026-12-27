"""抽卡记录：先完整读取所选角色，确认绑定仍有效后再原子合并历史。"""

import asyncio
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from .exception import RequestException
from .roles import characters
from .skland_api import Credential, SklandAPI, UserBinding

Batch = tuple[UserBinding, list[dict]]
EF_POOLS = ("Standard", "Special", "Beginner", "Joint", "Rerun", "Weapon")


class GachaSync:
    def __init__(self, api: SklandAPI, data_dir: Path):
        self.api = api
        self.path = data_dir / "gacha.sqlite3"
        self._ef_slots = asyncio.Semaphore(3)

    async def _fetch_endfield(self, role_token, server):
        # 多个用户共享分类名额；失败信号仅影响当前角色的排队请求。
        failed = False

        async def fetch_pool(pool):
            nonlocal failed
            async with self._ef_slots:
                if failed:
                    return []
                try:
                    return await self.api.get_all_ef_gacha_records(role_token, server, pool)
                except (Exception, asyncio.CancelledError):
                    failed = True
                    raise

        tasks = [asyncio.create_task(fetch_pool(pool)) for pool in EF_POOLS]
        try:
            groups = await asyncio.gather(*tasks)
        finally:
            # gather 遇到首个异常时不会自动取消其他分类。
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        return [record for group in groups for record in group]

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
                for character in characters([binding]):
                    server = character.channel_master_id
                    records = await self._fetch_endfield(role_token, server)
                    batches.append((character, records))
        return batches

    async def merge(self, owner: str, batches: list[Batch]) -> list[Batch]:
        if not batches:
            return []
        return await asyncio.to_thread(self._merge, owner, batches)

    async def cached_endfield(self, owner, bindings):
        selected = list(characters(b for b in bindings if b.app_code == "endfield" and b.uid))
        if not selected or not self.path.is_file():
            return []
        return await asyncio.to_thread(self._cached_endfield, owner, selected)

    def _cached_endfield(self, owner, selected):
        uri = self.path.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as db, db:
            return [(b, _history(db, owner, b.role_key(b.roles[0]))) for b in selected]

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
                    ON CONFLICT DO UPDATE SET
                        payload=json_set(pulls.payload, '$.poolVersion', excluded.pool_version),
                        pool_version=excluded.pool_version
                    WHERE pulls.pool_version IS NULL AND excluded.pool_version IS NOT NULL
                      AND json_extract(pulls.payload, '$.poolId') = json_extract(excluded.payload, '$.poolId')
                      AND json_extract(pulls.payload, '$.' || pulls.kind || 'Id') =
                          json_extract(excluded.payload, '$.' || pulls.kind || 'Id')""",
                    ((owner, role, *_row(binding.app_code, record)) for record in records),
                )
                history.append((binding, _history(db, owner, role)))
        return history


def _history(db, owner, role):
    rows = db.execute(
        "SELECT payload FROM pulls WHERE owner=? AND role=? ORDER BY ts DESC, pos DESC",
        (owner, role),
    )
    return [json.loads(row[0]) for row in rows]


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
