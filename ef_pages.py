"""用相同的分页数据生成终末地抽卡图和降级文字。"""

from .filters import format_timestamp_md
from .render import renderer


def known(value):
    return "—" if value is None else str(value)


def summary(cat):
    avg = "—" if cat.average is None else f"{cat.average:.1f}"
    pity = f"垫 {known(cat.pity_count)}/{cat.pity_limit}" if cat.pity_label else "各池独立"
    spook = f"（歪 {known(cat.spook_count)}）" if cat.average_label == "UP平均" else ""
    return f"{cat.total_pulls} 抽（免 {cat.free_pulls}） · 6★ {cat.six_count}{spook} · {cat.average_label} {avg} · {pity}"


def event_line(event):
    prefix = f"免费 {event.pull_count} 抽" if event.is_free else ""
    details = []
    for star in event.six_stars:
        status = " UP" if star.is_up else " 歪" if star.is_spook else ""
        interval = "" if event.is_free else f" [{known(star.pity_count)}]"
        details.append(f"{star.item_name or star.item_id}{status}{interval}")
        if star.five_stars:
            details.append(
                "5★ " + " / ".join(f"{s.item_name or s.item_id}×{s.count}" for s in star.five_stars)
            )
    if event.five_stars:
        details.append(
            "5★ " + " / ".join(f"{s.item_name or s.item_id}×{s.count}" for s in event.five_stars)
        )
    return f"{format_timestamp_md(event.gacha_ts)}　{prefix} {'、'.join(details)}".strip()


def _first_paid_up(progress):
    if progress.up_obtained:
        return "已付费抽到 UP"
    if progress.up_remaining is None:
        return "首次付费 UP 进度未知"
    if progress.up_remaining == 0:
        return "已达保证门槛，未见付费 UP 记录"
    return f"首次付费 UP 保证还差 {progress.up_remaining} {progress.unit}"


def pages(view):
    # 先按完整历史算出各类统计和跨期进度，再按事件分页，续页保留池名及期次。
    result = [[]]
    remaining = 17 - len(view.categories)
    page_size, header_size = 22, 3
    for category in view.categories:
        for series in category.pools:
            progress = series.rerun_progress
            for period in series.periods:
                head = f"{category.title} / {series.pool.pool_name}"
                if progress:
                    head += (
                        f" · 第 {period.pool_version} 期"
                        if period.pool_version is not None
                        else " · 期次未知"
                    )
                info = (
                    f"{period.total_pulls} 抽 · 免费 {period.free_pulls} · 六星 {period.six_count}"
                )
                if category.key == "weapon":
                    info += f" · 连续未出六星 {known(period.pity_count)} 次付费申领"
                elif category.key == "rerun_weapon":
                    info += (
                        f" · 已垫 {known(period.pity_count)}/{period.pity_limit} {period.pity_unit}"
                    )
                lines = []
                if progress and period is series.periods[0]:
                    lines.append(
                        f"系列累计付费 {known(progress.paid_count)} {progress.unit} · "
                        f"距{progress.next_reward_name} {known(progress.reward_remaining)} {progress.unit}"
                    )
                    lines.append(_first_paid_up(progress))
                    if progress.free_ten_pulls_unlocked is not None:
                        lines.append(
                            f"按累计付费推算已解锁 {progress.free_ten_pulls_unlocked} 次免费十连"
                        )
                # 短期次整体换页；长段首块至少保留系列进度和一个完整事件。
                minimum = header_size + len(lines) + bool(period.events)
                lines.extend(event_line(event) for event in period.events)
                size = header_size + len(lines)
                if result[-1] and (remaining < minimum or remaining < size <= page_size):
                    result.append([])
                    remaining = page_size
                start = 0
                while True:
                    part = lines[start : start + remaining - header_size]
                    result[-1].append((head + (" · 续" if start else ""), info, part))
                    remaining -= header_size + len(part)
                    start += len(part)
                    if start >= len(lines):
                        break
                    result.append([])
                    remaining = page_size
    return result


async def render_page(view, page, *, pools=slice(None)):
    prefix = "【未更新 · 本地历史】" if view.is_cached else ""
    scope = ""
    if pools.start is not None:
        span = f"池{pools.start + 1}-{pools.stop or ''}"
        scope = span + " "
        prefix += f"【各类{span} · 全历史统计】"
        if not any(category.pools for category in view.categories):
            return None, f"{prefix}{view.nickname} · {view.server_name} · 所选范围内没有卡池"
    chunks = pages(view)
    if not 1 <= page <= len(chunks):
        return None, f"{prefix}{view.nickname} · {view.server_name} · 共 {len(chunks)} 页，请指定有效页码"
    overview = [(c.title, summary(c)) for c in view.categories] if page == 1 else []
    if page == 1:
        record = view.record
        overview.append(
            (
                "武库配额估算",
                f"获得 {record.char_arsenal_quota_earned} · 消耗 {known(record.weapon_arsenal_quota_consumed)} · 净值 {known(record.arsenal_quota_net)}",
            )
        )
    groups = chunks[page - 1]
    title = f"{prefix}{view.nickname} · {view.server_name}　{page}/{len(chunks)}"
    note = "方括号为系列出货间隔 · — 表示未知 · 免费抽不计入保底"
    if page < len(chunks):
        note += f"\n下一页：/sklandendgacha {scope}{page + 1}（临时选角请把角色码放在命令后的首位）"
    image = await renderer.render_template(
        "ef_pages.html.jinja2",
        {"title": title, "overview": overview, "groups": groups, "note": note},
        viewport={"width": 800, "height": 1},
    )
    if image:
        return image, ""
    lines = [title, *(f"{k}：{v}" for k, v in overview)]
    for head, info, events in groups:
        lines.extend([head, info, *events])
    return None, "\n".join([*lines, note])
