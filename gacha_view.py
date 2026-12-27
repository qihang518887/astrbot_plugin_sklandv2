import asyncio
from urllib.parse import urlsplit

from astrbot.api import logger

from .cards import obj
from .data_source import GachaTableData, ef_gacha_pool_data
from .exception import LoginException, RequestException, UnauthorizedException
from .render import render_gacha_history

ARK_PAGE_SIZE = 5


def _avatar_url(value):
    if not isinstance(value, str):
        return ""
    try:
        url = urlsplit(value.strip())
        if url.scheme == "https" and url.netloc.lower() in {"web.hycdn.cn", "bbs.hycdn.cn"}:
            return value.strip()
    except ValueError:
        return ""
    return ""


class GachaView:
    def __init__(self, api):
        self.api = api
        self.table = GachaTableData()

    async def _ark_status(self, binding, cred, card):
        status = obj(obj(card).get("status"))
        if str(status.get("uid")) != str(binding.uid):
            status = {}
        url = _avatar_url(obj(status.get("avatar")).get("url"))
        if not url and cred is not None:
            try:
                url = _avatar_url(
                    await asyncio.wait_for(self.api.get_ark_avatar(cred, binding.uid), 5)
                )
            except (RequestException, LoginException, UnauthorizedException, TimeoutError):
                return None
        if not url:
            return None
        level = status.get("level")
        return {
            "avatar": {"url": url},
            "level": level if type(level) is int and level > 0 else None,
        }

    async def render(
        self,
        binding,
        records,
        cred,
        name,
        page=1,
        *,
        cached=False,
        ark_card=None,
        pools=slice(None),
    ):
        if binding.app_code == "arknights":
            from .gacha_utils import GachaRecordItem, group_gacha_records

            await self.table.load()
            items = [
                GachaRecordItem(
                    pool_id=r["poolId"],
                    pool_name=r.get("poolName", ""),
                    char_id=r["charId"],
                    char_name=r.get("charName", ""),
                    rarity=r["rarity"],
                    is_new=r.get("isNew", False),
                    gacha_ts=int(r["gachaTs"]) // 1000,
                    pos=int(r["pos"]),
                )
                for r in records
            ]
            grouped = group_gacha_records(items, self.table)
            total = len(grouped.pools)
            begin, end, _ = pools.indices(total)
            if begin >= end:
                return (
                    None,
                    f"{name} · {binding.channel_name} · 共 {total} 个卡池，所选范围内没有卡池",
                )
            pages = (end - begin + ARK_PAGE_SIZE - 1) // ARK_PAGE_SIZE
            if not 1 <= page <= pages:
                return None, f"{name} · {binding.channel_name} · 共 {pages} 页，请指定有效页码"
            start = begin + (page - 1) * ARK_PAGE_SIZE
            stop = min(start + ARK_PAGE_SIZE, end)
            heading = f"第 {page}/{pages} 页 · 卡池 {start + 1}–{stop} / {total}"
            status = await self._ark_status(binding, cred, ark_card)
            character = {
                "nickname": name,
                "uid": binding.uid,
                "channel_master_id": str(binding.channel_master_id),
                "heading": heading,
            }
            image = await render_gacha_history(
                grouped, character, status, start_index=start, end_index=stop
            )
            if image:
                return image, ""
            lines = [
                f"{name} · {binding.channel_name} · {heading}",
                f"累计 {grouped.total_pulls} 抽 · 六星 {grouped.total_six} · 六星率 {grouped.six_star_rate}%",
                f"UP率 {grouped.up_label} · 未分类 {grouped.unclassified} 抽",
            ]
            for n, pool in enumerate(grouped.pools[start:stop], start + 1):
                lines.append(
                    f"#{n} {pool.gachaPoolName or pool.gachaPoolId}：{pool.total_pulls} 抽 · 六星 {pool.total_six_stars}"
                    + (
                        " · 六星 UP 未知"
                        if not pool.up_six_chars
                        else f" · 歪 {pool.total_six_spook}"
                    )
                )
            return None, "\n".join(lines)

        from .ef_pages import render_page
        from .schemas.endfield.gacha.view import EfGachaView

        if not cached:
            await ef_gacha_pool_data.load()
        grouped = self._group_ef_records(records)
        await self._apply_ef_pool_info(grouped, binding.channel_master_id, local_only=cached)
        view = EfGachaView.from_record(
            grouped,
            nickname=name,
            role_id=str(binding.roles[0]["roleId"]),
            server_name=binding.channel_name,
            is_cached=cached,
            begin=pools.start,
            limit=pools.stop,
        )
        return await render_page(view, page, pools=pools)

    async def _apply_ef_pool_info(self, grouped, server_id: str, *, local_only=False):
        """为每个 SPECIAL / WEAPON 卡池补充 UP 角色信息

        优先使用本地 GachaPoolTable 数据，缺失时调用 Content API 兜底。
        """
        target_pools = grouped.special_pools + grouped.rerun_pools + grouped.weapon_pools
        for pool in target_pools:
            local_pool = ef_gacha_pool_data.get_pool(pool.pool_id)
            if local_pool:
                pool.up_six_chars = local_pool.up_six_char_ids
                pool.up6_img = local_pool.up6_image or local_pool.rotate_image
                pool.up6_name = local_pool.up6_name
                continue

            if local_only:
                continue
            # 本地无数据，调 API 兜底
            try:
                content = await self.api.get_ef_gacha_content(pool.pool_id, server_id)
                if not content:
                    continue
                pool_data = content.get("pool", {})
                if not pool_data:
                    continue
                # 解析 up6 信息
                up6_name = pool_data.get("up6_name", "")
                up6_image = pool_data.get("up6_image", "")
                rotate_image = pool_data.get("rotate_image", "")
                all_items = pool_data.get("all", []) or []
                up_ids = []
                if up6_name:
                    for item in all_items:
                        if not isinstance(item, dict):
                            continue
                        if item.get("rarity") == 6 and item.get("name") == up6_name:
                            up_ids.append(item.get("id", ""))
                pool.up_six_chars = [i for i in up_ids if i]
                pool.up6_img = up6_image or rotate_image
                pool.up6_name = up6_name
                logger.info(f"卡池 {pool.pool_name}({pool.pool_id}) UP信息已通过 API 兜底获取")
            except (ValueError, TypeError, KeyError) as e:
                logger.warning(f"获取卡池 UP 信息失败：{type(e).__name__}")

    def _group_ef_records(self, records: list[dict]):
        """保留每抽期次；武器身份优先于角色池分类。"""
        from collections import defaultdict

        from .schemas.endfield.gacha.base import EfGachaGroup, EfGachaPull
        from .schemas.endfield.gacha.pool import EfGachaPoolInfo
        from .schemas.endfield.gacha.statistics import EfGroupedGachaRecord

        temp_grouped = defaultdict(lambda: defaultdict(list))
        for r in records:
            pool_id = r.get("poolId", "unknown")
            gacha_ts = int(r.get("gachaTs", "0")) // 1000
            temp_grouped[(r["_pool_type"], pool_id)][gacha_ts].append(r)

        pools = defaultdict(list)

        for (category, pool_id), ts_dict in temp_grouped.items():
            gacha_groups = []
            for gacha_ts, pulls_raw in ts_dict.items():
                pulls = []
                for p in pulls_raw:
                    item_type = p.get("_item_type", "char")
                    if item_type == "weapon":
                        item_id = p.get("weaponId", "")
                        item_name = p.get("weaponName", "")
                    else:
                        item_id = p.get("charId", "")
                        item_name = p.get("charName", "")
                    pulls.append(
                        EfGachaPull(
                            pool_name=p.get("poolName", ""),
                            item_id=item_id,
                            item_name=item_name,
                            item_type=item_type,
                            rarity=p.get("rarity", 3),
                            is_new=p.get("isNew", False),
                            is_free=p.get("isFree", False),
                            seq_id=int(p.get("seqId", "0")),
                            pool_version=p.get("poolVersion"),
                        )
                    )
                gacha_groups.append(EfGachaGroup(gacha_ts=gacha_ts, pulls=pulls))

            first_pull = gacha_groups[0].pulls[0]

            pool_info = EfGachaPoolInfo(
                pool_id=pool_id,
                pool_name=first_pull.pool_name or pool_id,
                pool_type=first_pull.item_type,
                source_category=category.lower(),
                records=gacha_groups,
            )

            pools[pool_info.pool_category + "_pools"].append(pool_info)

        return EfGroupedGachaRecord(**pools)
