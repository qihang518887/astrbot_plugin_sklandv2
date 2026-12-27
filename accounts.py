"""平台实例内的绑定、签到快照和群订阅。网络请求不持有 KV 写锁。"""

import asyncio
import json
from collections import Counter
from datetime import date, datetime

USERS = "sklandv2_users"
GROUPS = "sklandv2_groups"


class BindingError(Exception):
    """可直接显示的绑定状态提示。"""


def identity(platform, sender):
    if not platform or not sender:
        raise BindingError("无法确认平台或用户身份")
    return json.dumps([str(platform), str(sender)], ensure_ascii=False)


def owner_of(event):
    return identity(event.get_platform_id(), event.get_sender_id())


def signed(result):
    error = (result.error or "").lower()
    return result.success or any(
        word in error
        for word in (
            "已签到",
            "请勿重复签到",
            "重复签到",
            "已经签到",
            "签到过",
            "already signed",
            "already checked in",
        )
    )


def sign_report(results):
    rows = {}
    for result in results:
        ok = signed(result)
        if result.success:
            text = "、".join(result.awards) or "签到成功"
        else:
            text = "已签到" if ok else "签到失败"
        rows[result.role_key] = {
            "game": result.game,
            "name": result.nickname,
            "ok": ok,
            "text": text,
        }
    count = sum(row["ok"] for row in rows.values())
    if not rows:
        state = "无角色"
    elif not count:
        state = "失败"
    elif count < len(rows):
        state = "部分成功"
    else:
        state = "成功" if any(r.success for r in results) else "已签到"
    return {"date": date.today().isoformat(), "state": state, "roles": rows}


def status_text(user, show_name):
    report = user.get("sign", {})
    today = date.today().isoformat()
    if report.get("date") != today:
        legacy = [
            name
            for key, name in [("arknights", "明日方舟"), ("endfield", "终末地")]
            if user.get("last_sign", {}).get(key) == today
        ]
        return (
            "今日已签到：" + "、".join(legacy)
            if legacy
            else "今日暂无签到记录，可使用 /sklandsign 签到"
        )
    lines = [f"{today} 签到：{report['state']}"]
    for row in report["roles"].values():
        name = row["name"] if show_name else user["last_username"]
        lines.append(f"{row['game']} {name} {'✅' if row['ok'] else '❌'} {row['text']}")
    return "\n".join(lines)


def summary(states):
    counts = Counter(states)
    details = " / ".join(
        f"{state} {counts[state]}"
        for state in ("成功", "已签到", "部分成功", "失败", "无角色", "暂无记录")
        if counts[state]
    )
    if not counts:
        return "本平台暂无已绑定用户"
    return f"本平台今日签到（非群成员统计）共 {sum(counts.values())} 人：{details}"


class Accounts:
    def __init__(self, store, api, config):
        self.store = store
        self.api = api
        self.config = config
        self.lock = asyncio.Lock()

    async def _table(self, key):
        # 旧表以裸 ID 为键。仅在会话来源明确时映射，未确认的旧行原样保留、不参与调度。
        raw = await self.store.get_kv_data(key, {}) or {}
        table = dict(raw)
        kind = "FriendMessage" if key == USERS else "GroupMessage"
        for old, row in raw.items():
            if "platform" in row:
                continue
            parts = (row.get("umo") or "").split(":", 2)
            if len(parts) != 3 or parts[1] != kind or not parts[0] or not parts[2] or not old:
                continue
            new = identity(parts[0], old)
            if new not in table:
                table[new] = dict(table.pop(old), platform=parts[0])
        return table

    async def active(self, key=USERS):
        return {k: v for k, v in (await self._table(key)).items() if v.get("platform")}

    async def require(self, owner, expected=None):
        user = (await self.active()).get(owner)
        if not user:
            raise BindingError("请先私聊使用 /sklandqrcode 或 /sklandlogin <token> 登录")
        if expected is not None and not self._same(user, expected):
            raise BindingError("绑定已变更，请重新操作")
        return user

    @staticmethod
    def _same(current, expected):
        if not current or not expected:
            return current is expected
        return (current["token"], current.get("bound_at")) == (
            expected["token"],
            expected.get("bound_at"),
        )

    def _check_limit(self, users, owner):
        limit = self.config.get("max_users", 0)
        if (
            limit > 0
            and owner not in users
            and sum(bool(u.get("platform")) for u in users.values()) >= limit
        ):
            raise BindingError(f"已达到最大用户数限制（{limit}）")

    async def prepare(self, event):
        if not event.is_private_chat() or event.get_group_id():
            raise BindingError("请在私聊中使用此命令；若已发送令牌，请撤回消息")
        owner = owner_of(event)
        users = await self.active()
        self._check_limit(users, owner)
        return users.get(owner)

    async def authenticate(self, token):
        cred = await self.api.get_credential(await self.api.get_authorization(token))
        return cred, await self.api.get_binding_list(cred)

    async def bind(self, event, token, expected):
        owner = owner_of(event)
        cred, bindings = await self.authenticate(token)
        async with self.lock:
            users = await self._table(USERS)
            self._check_limit(users, owner)
            if not self._same(users.get(owner), expected):
                raise BindingError("绑定已变更，请重新登录")
            user = {
                "token": token,
                "platform": str(event.get_platform_id()),
                "umo": event.unified_msg_origin,
                "last_username": event.get_sender_name(),
                "bound_at": datetime.now().isoformat(),
                "nickname": bindings[0].nickname if bindings else "",
            }
            users[owner] = user
            await self.store.put_kv_data(USERS, users)
        return user, cred, bindings

    async def logout(self, owner):
        async with self.lock:
            users = await self._table(USERS)
            if owner not in users or not users[owner].get("platform"):
                return False
            del users[owner]
            await self.store.put_kv_data(USERS, users)
            return True

    async def sign(self, owner, expected=None, *, cred=None, bindings=None):
        user = await self.require(owner, expected)
        results, _ = await self.api.do_full_sign_in(user["token"], cred=cred, bindings=bindings)
        report = sign_report(results)
        async with self.lock:
            users = await self._table(USERS)
            if not self._same(users.get(owner), user):
                raise BindingError("绑定已变更，未写入签到记录")
            updated = dict(users[owner], sign=report)
            users[owner] = updated
            await self.store.put_kv_data(USERS, users)
        return updated

    async def toggle_group(self, event):
        key = identity(event.get_platform_id(), event.get_group_id())
        async with self.lock:
            groups = await self._table(GROUPS)
            enabled = key not in groups
            if enabled:
                groups[key] = {
                    "platform": str(event.get_platform_id()),
                    "umo": event.unified_msg_origin,
                }
            else:
                del groups[key]
            await self.store.put_kv_data(GROUPS, groups)
        return enabled
