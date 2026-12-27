"""公开卡池资料：各来源独立更新，失败时保留上一次通过校验的快照。"""

import asyncio
import json
import logging
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import monotonic

import httpx

from . import catalog
from .config import CACHE_DIR, PLUGIN_DIR, github_sources

logger = logging.getLogger("skland_data_source")
REFRESH_SECONDS = 24 * 3600
RETRY_SECONDS = 60
PRTS_GACHA_TABLE_URL = "https://weedy.prts.wiki/gacha_table.json"
GITHUB_GACHA_TABLE_URLS = [
    "https://raw.gitmirror.com/yuanyan3060/ArknightsGameResource/main/gamedata/excel/gacha_table.json",
    "https://cdn.jsdelivr.net/gh/yuanyan3060/ArknightsGameResource@main/gamedata/excel/gacha_table.json",
    "https://raw.githubusercontent.com/yuanyan3060/ArknightsGameResource/main/gamedata/excel/gacha_table.json",
]
EF_GACHA_POOL_TABLE_URLS = [
    "https://raw.gitmirror.com/FrostN0v0/EndfieldGachaPoolTable/master/GachaPoolTable.json",
    "https://cdn.jsdelivr.net/gh/FrostN0v0/EndfieldGachaPoolTable@master/GachaPoolTable.json",
    "https://raw.githubusercontent.com/FrostN0v0/EndfieldGachaPoolTable/master/GachaPoolTable.json",
]
EF_POOL_CACHE_FILE = CACHE_DIR / "ef_gacha_pool_table.json"


def _publish(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = None
    try:
        with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            pending = Path(stream.name)
            stream.write(content)
        pending.replace(path)
    except OSError:
        if pending is not None:
            pending.unlink(missing_ok=True)
        raise


def _same_bytes(path, content):
    # 档案的键顺序决定实装排序；分块比对，避免再读一整份大表到内存。
    try:
        with path.open("rb") as stream:
            view = memoryview(content)
            for start in range(0, len(view), 65536):
                chunk = view[start : start + 65536]
                if stream.read(len(chunk)) != chunk:
                    return False
            return not stream.read(1)
    except OSError:
        return False


def _ark_pools(raw):
    pools = raw.get("gachaPoolClient") if isinstance(raw, dict) else None
    if not isinstance(pools, list) or not pools:
        raise ValueError("卡池列表为空")
    for item in pools:
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("gachaPoolId"), str)
            or not item["gachaPoolId"].strip()
        ):
            raise ValueError("卡池标识缺失")
    return pools


def _rules(raw):
    result = []
    for item in _ark_pools(raw):
        result.append(
            {
                "gachaPoolId": item["gachaPoolId"],
                "gachaPoolName": item.get("gachaPoolName", ""),
                "openTime": int(item.get("openTime", 0)),
                "endTime": int(item.get("endTime", 0)),
                "gachaRuleType": item.get("gachaRuleType"),
            }
        )
    if not any(type(item["gachaRuleType"]) is int for item in result):
        raise ValueError("缺少卡池规则")
    return result


def _details(raw):
    result = []
    for item in _ark_pools(raw):
        detail = item.get("gachaPoolDetail")
        if not detail:
            continue
        if not isinstance(detail, dict) or not isinstance(detail.get("detailInfo"), dict):
            raise TypeError("卡池详情格式异常")
        result.append({"gachaPoolId": item["gachaPoolId"], "gachaPoolDetail": detail})
    if not result:
        raise ValueError("缺少卡池详情")
    return result


def _endfield(raw):
    from .schemas.endfield.gacha.base import EfGachaContentPool

    if not isinstance(raw, dict) or not raw:
        raise ValueError("终末地卡池列表为空")
    pools = {}
    for key, value in raw.items():
        if not key or not isinstance(value, dict) or not value.get("pool_name"):
            raise ValueError("终末地卡池格式异常")
        pools[key] = EfGachaContentPool.model_validate(value)
    return pools


def _client():
    try:
        return httpx.AsyncClient(timeout=30, follow_redirects=True)
    except (httpx.InvalidURL, ValueError, OSError, ImportError):
        logger.warning("卡池客户端初始化失败，请检查代理和证书配置")
        return nullcontext(None)


class _Source:
    def __init__(self, path, parse, legacy=None):
        self.path = path
        self.legacy = legacy
        self.parse = parse
        self.due = 0
        self.status = "尚未加载"

    def _decode(self, content):
        return self.parse(json.loads(content))

    def _unchanged(self, content, snapshot):
        return _same_bytes(self.path, content)

    def _store(self, content, snapshot):
        if self._unchanged(content, snapshot):
            return False
        _publish(self.path, content)
        return True

    async def _download(self, client, url):
        response = await client.get(url)
        response.raise_for_status()
        return response.content

    async def refresh(self, client, urls, current):
        if monotonic() < self.due:
            return current
        for url in urls if client is not None else ():
            try:
                content = await self._download(client, url)
                snapshot = await asyncio.to_thread(self._decode, content)
            except (
                httpx.HTTPError,
                httpx.InvalidURL,
                OSError,
                ValueError,
                TypeError,
                OverflowError,
            ) as exc:
                logger.debug("%s 下载或校验失败：%s", self.path.name, type(exc).__name__)
                continue
            try:
                # 取消不能停止已运行的线程；持锁等原子替换完成，再允许新实例写入。
                writing = asyncio.create_task(asyncio.to_thread(self._store, content, snapshot))
                try:
                    changed = await asyncio.shield(writing)
                except asyncio.CancelledError:
                    await asyncio.gather(writing, return_exceptions=True)
                    raise
            except OSError as exc:
                self.status = "已更新，仅内存可用（缓存写入失败）"
                logger.warning("%s 缓存写入失败：%s", self.path.name, type(exc).__name__)
            else:
                self.status = "已更新并缓存" if changed else "已校验，缓存无变化"
            self.due = monotonic() + REFRESH_SECONDS
            return snapshot

        # 回退成功也只能短暂退避，不能把旧数据当作刚下载的资料。
        if not current:
            for path in (self.path, self.legacy):
                if path is None:
                    continue
                try:
                    content = await asyncio.to_thread(path.read_bytes)
                    current = await asyncio.to_thread(self._decode, content)
                    break
                except (OSError, ValueError, TypeError, OverflowError):
                    continue
        self.due = monotonic() + RETRY_SECONDS
        self.status = "更新失败，沿用缓存" if current else "更新失败，暂无可用资料"
        logger.warning("%s %s", self.path.name, self.status)
        return current


class GachaTableData:
    def __init__(self) -> None:
        self.gacha_table: list[dict] = []
        self.gacha_details: list[dict] = []
        self._rules = _Source(CACHE_DIR / "ark_rules.json", _rules)
        self._details = _Source(CACHE_DIR / "ark_details.json", _details)
        self._lock = asyncio.Lock()

    async def load(self, force: bool = False) -> bool:
        async with self._lock:
            if force:
                self.invalidate()
            if monotonic() >= min(self._rules.due, self._details.due):
                async with _client() as client:
                    self.gacha_table = await self._rules.refresh(
                        client, github_sources(GITHUB_GACHA_TABLE_URLS), self.gacha_table
                    )
                    self.gacha_details = await self._details.refresh(
                        client, [PRTS_GACHA_TABLE_URL], self.gacha_details
                    )
            return bool(self.gacha_table or self.gacha_details)

    def invalidate(self):
        self._rules.due = self._details.due = 0

    def report(self):
        return [
            f"方舟分类：{self._rules.status}（{len(self.gacha_table)} 池）",
            f"方舟 UP 详情：{self._details.status}（{len(self.gacha_details)} 池）",
        ]


class _EfPoolSource(_Source):
    def _unchanged(self, content, snapshot):
        try:
            return self._decode(self.path.read_bytes()) == snapshot
        except (OSError, ValueError, TypeError, OverflowError, RecursionError):
            return False


class EfGachaPoolTableData:
    def __init__(self) -> None:
        self.pool_table: dict = {}
        self._source = _EfPoolSource(
            EF_POOL_CACHE_FILE, _endfield, PLUGIN_DIR / ".cache" / EF_POOL_CACHE_FILE.name
        )
        self._lock = asyncio.Lock()

    async def load(self, force: bool = False) -> bool:
        async with self._lock:
            if force:
                self.invalidate()
            if monotonic() >= self._source.due:
                async with _client() as client:
                    self.pool_table = await self._source.refresh(
                        client, github_sources(EF_GACHA_POOL_TABLE_URLS), self.pool_table
                    )
            return bool(self.pool_table)

    def get_pool(self, pool_id: str):
        return self.pool_table.get(pool_id)

    def invalidate(self):
        self._source.due = 0

    def report(self):
        return [f"终末地卡池：{self._source.status}（{len(self.pool_table)} 池）"]


ef_gacha_pool_data = EfGachaPoolTableData()


class _BranchSource(_Source):
    async def _download(self, client, url):
        rows = []
        for offset in range(0, 5000, 500):
            response = await client.get(
                url,
                params={
                    "action": "cargoquery",
                    "format": "json",
                    "tables": "chara,chara_extra_info",
                    "fields": (
                        "chara.charId=char_id,chara.subProfession=branch,"
                        "chara_extra_info.sex=gender,chara_extra_info.race=race"
                    ),
                    "join_on": "chara._pageName=chara_extra_info._pageName",
                    "where": "chara.charIndex>0",
                    "order_by": "chara.charId",
                    "limit": 500,
                    "offset": offset,
                },
            )
            response.raise_for_status()
            raw = response.json()
            page = raw.get("cargoquery") if isinstance(raw, dict) else None
            if not isinstance(page, list) or len(page) > 500:
                raise ValueError("分支分页异常")
            rows.extend(page)
            if len(page) < 500:
                return json.dumps(rows, ensure_ascii=False).encode()
        raise ValueError("分支分页超过上限")


class OperatorCatalog:
    def __init__(self):
        self.sources = {
            "character_table.json": _Source(CACHE_DIR / "character_table.json", catalog.parse),
            "char_patch_table.json": _Source(
                CACHE_DIR / "char_patch_table.json", lambda raw: catalog.parse(raw, patch=True)
            ),
        }
        self.snapshots = {key: {} for key in self.sources}
        self.branches = _BranchSource(
            CACHE_DIR / "operator_branches.json",
            lambda rows: catalog.metadata(rows, self.entries()),
        )
        self.metadata = None
        self.handbook = _Source(CACHE_DIR / "handbook_info_table.json", catalog.handbook)
        self.profiles = {}
        self.teams = _Source(CACHE_DIR / "handbook_team_table.json", catalog.power_names)
        self.power_names = {}
        self.lock = asyncio.Lock()

    def entries(self):
        return {key: entry for table in self.snapshots.values() for key, entry in table.items()}

    async def load(
        self,
        force=False,
        *,
        branches=False,
        gender=False,
        race=False,
        factions=False,
        release=False,
    ):
        branches = branches or gender or race
        async with self.lock:
            if (
                force
                or (branches and monotonic() >= self.branches.due)
                or (factions and monotonic() >= self.teams.due)
                or (release and monotonic() >= self.handbook.due)
                or any(monotonic() >= src.due for src in self.sources.values())
                or (
                    (gender or race)
                    and monotonic() >= self.handbook.due
                    and self._needs_handbook(gender, race)
                )
            ):
                async with _client() as client:
                    for key, source in self.sources.items():
                        if force:
                            source.due = 0
                        urls = [
                            url.rsplit("/", 1)[0] + "/" + key for url in GITHUB_GACHA_TABLE_URLS
                        ]
                        self.snapshots[key] = await source.refresh(
                            client, github_sources(urls), self.snapshots[key]
                        )
                    if force:
                        self.branches.due = 0
                    if force or branches:
                        self.metadata = await self.branches.refresh(
                            client, ["https://prts.wiki/api.php"], self.metadata
                        )
                    if (
                        force
                        or release
                        or ((gender or race) and self._needs_handbook(gender, race))
                    ):
                        if force:
                            self.handbook.due = 0
                        urls = [
                            url.rsplit("/", 1)[0] + "/handbook_info_table.json"
                            for url in GITHUB_GACHA_TABLE_URLS
                        ]
                        self.profiles = await self.handbook.refresh(
                            client, github_sources(urls), self.profiles
                        )
                    if force or factions:
                        if force:
                            self.teams.due = 0
                        urls = [
                            url.rsplit("/", 1)[0] + "/handbook_team_table.json"
                            for url in GITHUB_GACHA_TABLE_URLS
                        ]
                        self.power_names = await self.teams.refresh(
                            client, github_sources(urls), self.power_names
                        )
            entries = self.entries()
            if not branches and not factions and not release:
                return entries
            order = catalog.release_order(entries, self.profiles) if release else {}
            names, profiles = self.metadata or ({}, {})
            for key, entry in entries.items():
                sex, races = profiles.get(key, ("", frozenset()))
                fallback_sex, fallback_races = self.profiles.get(
                    entry.base_id or key, ("", frozenset())
                )
                entries[key] = replace(
                    entry,
                    branch_name=names.get(entry.branch, ""),
                    gender=sex or fallback_sex,
                    races=races or fallback_races,
                    power_names=tuple(self.power_names.get(pid, "") for pid in entry.power_ids),
                    release=order.get(key, -1),
                )
            return entries

    def _needs_handbook(self, gender, race):
        profiles = self.metadata[1] if self.metadata else {}
        for key in self.entries():
            sex, races = profiles.get(key, ("", frozenset()))
            if (gender and not sex) or (race and not races):
                return True
        return False

    def report(self):
        return [
            f"{title}：{self.sources[key].status}（{len(self.snapshots[key])} 条）"
            for key, title in zip(self.sources, ("干员主表", "职业形态补表"), strict=True)
        ] + [
            f"分支中文名：{self.branches.status}（{len(self.metadata[0]) if self.metadata else 0} 条）",
            f"干员档案：{self.handbook.status}（{len(self.profiles)} 条）",
            f"阵营表：{self.teams.status}（{len(self.power_names)} 条）",
        ]


class ResourceUpdater:
    """手动和定时刷新互斥；复用分析使用的表和锁，不排队。"""

    def __init__(self, ark):
        self.tables = {"ak": ark, "ef": ef_gacha_pool_data}
        self.catalog = OperatorCatalog()
        self.lock = asyncio.Lock()

    async def update(self, game: str, *, include_catalog=False) -> str:
        key = game.strip().lower() or "all"
        if key not in ("all", "box") and key not in self.tables:
            return "用法：/sklandresources [all|ak|ef|box]（卡池资料或干员目录）"
        if self.lock.locked():
            return "公开资料正在更新，请稍后再试"
        async with self.lock:
            lines = []
            for name, table in self.tables.items():
                if key in (name, "all"):
                    await table.load(force=True)
                    lines.extend(table.report())
            if key == "box" or include_catalog:
                await self.catalog.load(force=True)
                lines.extend(self.catalog.report())
            return "\n".join(lines)
