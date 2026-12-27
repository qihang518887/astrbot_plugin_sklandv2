from astrbot.api import logger

from .data_source import GachaTableData, ef_gacha_pool_data
from .render import render_ef_gacha_history, render_gacha_history


class GachaView:
    def __init__(self, api):
        self.api = api
        self.table = GachaTableData()

    async def render(self, binding, records, cred, name):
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
            card = await self.api.get_ark_card(cred, binding.uid)
            character = {
                "nickname": name,
                "uid": binding.uid,
                "channel_master_id": str(binding.channel_master_id),
            }
            return await render_gacha_history(grouped, character, (card or {}).get("status"))

        await ef_gacha_pool_data.load()
        grouped = self._group_ef_records(records)
        await self._apply_ef_pool_info(grouped, binding.channel_master_id)
        character = {"nickname": name, "role_id": binding.roles[0]["roleId"]}
        return await render_ef_gacha_history(grouped, character)

    async def _apply_ef_pool_info(self, grouped, server_id: str):
        """为每个 SPECIAL / WEAPON 卡池补充 UP 角色信息

        优先使用本地 GachaPoolTable 数据，缺失时调用 Content API 兜底。
        """
        target_pools = list(grouped.special_pools) + list(grouped.weapon_pools)
        for pool in target_pools:
            local_pool = ef_gacha_pool_data.get_pool(pool.pool_id)
            if local_pool:
                pool.up_six_chars = local_pool.up_six_char_ids
                pool.up6_img = local_pool.up6_image or local_pool.rotate_image
                pool.up6_name = local_pool.up6_name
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

    @staticmethod
    def split_ef_records(records):
        """独立保底的寻访不混入原模板的限定池。"""
        chart = []
        separate = {}
        labels = {"Joint": "联合寻访", "Rerun": "重构寻访"}
        for row in records:
            label = labels.get(row["_pool_type"])
            if not label:
                chart.append(row)
                continue
            total = separate.setdefault(label, [0, 0])
            total[0] += 1
            total[1] += row["rarity"] == 6
        lines = [f"{name}：{count} 抽，六星 {six} 次" for name, (count, six) in separate.items()]
        return chart, lines

    def _group_ef_records(self, records: list[dict]):
        """按请求时的卡池类型和 ID 分组，不再猜测 ID 前缀。"""
        from collections import defaultdict

        from .schemas.endfield.gacha.base import EfGachaGroup, EfGachaPull
        from .schemas.endfield.gacha.pool import EfGachaPoolInfo
        from .schemas.endfield.gacha.statistics import EfGroupedGachaRecord

        temp_grouped = defaultdict(lambda: defaultdict(list))
        for r in records:
            pool_id = r.get("poolId", "unknown")
            gacha_ts = int(r.get("gachaTs", "0")) // 1000
            temp_grouped[(r["_pool_type"], pool_id)][gacha_ts].append(r)

        pools = {key: [] for key in ("Beginner", "Standard", "Special", "Weapon")}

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
                        )
                    )
                gacha_groups.append(EfGachaGroup(gacha_ts=gacha_ts, pulls=pulls))

            first_pull = gacha_groups[0].pulls[0]

            pool_info = EfGachaPoolInfo(
                pool_id=pool_id,
                pool_name=first_pull.pool_name or pool_id,
                pool_type=first_pull.item_type,
                records=gacha_groups,
            )

            pools[category].append(pool_info)

        return EfGroupedGachaRecord(
            beginner_pools=pools["Beginner"],
            standard_pools=pools["Standard"],
            special_pools=pools["Special"],
            weapon_pools=pools["Weapon"],
        )
