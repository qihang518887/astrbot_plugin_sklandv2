"""平台实例内的绑定、签到快照和群订阅。网络请求不持有 KV 写锁。"""

import asyncio
import json
import re
from collections import Counter
from datetime import date, datetime

from .exception import LoginException, RequestException, UnauthorizedException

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
    if result.success:
        return True
    if not isinstance(result.error, str):
        return False
    # 只接受完整的重复签到提示，避免误认“尚未签到过”“签到过于频繁”。
    return re.fullmatch(
        r"(?:您|你)?(?:今日|今天)?已(?:经)?签到(?:过)?(?:了)?(?:[，,。 ]*请勿重复签到)?"
        r"|(?:请勿)?重复签到|already (?:signed(?: in)?|checked in)(?: today)?",
        result.error.strip().rstrip("。！!."),
        re.IGNORECASE,
    ) is not None


def sign_report(results):
    rows = {}
    for result in results:
        ok = signed(result)
        if result.success:
            text = "、".join(result.awards) or "签到成功，奖励详情暂不可用"
        else:
            text = "已签到" if ok else "签到失败"
        rows[result.role_key] = {
            "game": result.game,
            "name": result.nickname,
            "ok": ok,
            "text": text,
            "already": ok and not result.success,
        }
    return _report(rows, date.today().isoformat())


def _report(rows, day):
    count = sum(row["ok"] for row in rows.values())
    if not rows:
        state = "无角色"
    elif not count:
        state = "失败"
    elif count < len(rows):
        state = "部分成功"
    else:
        state = (
            "已签到"
            if all(r.get("already", r["text"] == "已签到") for r in rows.values())
            else "成功"
        )
    return {"date": day, "state": state, "roles": rows}


def status_text(user, show_name, role_key=""):
    report = user.get("sign", {})
    today = date.today().isoformat()
    if role_key:
        row = report.get("roles", {}).get(role_key)
        if report.get("date") != today or not row:
            return "该角色今日暂无签到记录，请私聊 /sklandcard 核对角色码"
        report = _report({role_key: row}, today)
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
        for state in ("成功", "已签到", "部分成功", "部分记录", "失败", "无角色", "暂无记录")
        if counts[state]
    )
    if not counts:
        return "本平台暂无已绑定用户"
    return f"本平台今日签到（非群成员统计）共 {sum(counts.values())} 个账号：{details}"


class Accounts:
    def __init__(self, store, api, config, *, invalidate_cards=None):
        self.invalidate_cards = invalidate_cards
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
        if key == USERS:
            for owner, row in table.items():
                if row.get("platform") and "accounts" not in row:
                    table[owner] = {
                        "platform": row["platform"],
                        "current": "1",
                        "next": 2,
                        "defaults": {},
                        "accounts": {"1": dict(row, slot="1")},
                    }
        return table

    async def active(self, key=USERS):
        return {k: v for k, v in (await self._table(key)).items() if v.get("platform")}

    async def profile(self, owner):
        profile = (await self.active()).get(owner)
        if not profile:
            raise BindingError("请先私聊使用 /sklandqrcode 或 /sklandlogin <token> 登录")
        return profile

    @staticmethod
    def pick(profile, slot=""):
        user = profile["accounts"].get(slot or profile["current"])
        if not user:
            raise BindingError("账号不存在，请私聊 /sklandaccounts 查看编号")
        return user

    async def require(self, owner, expected=None, *, slot=""):
        profile = await self.profile(owner)
        user = self.pick(profile, expected["slot"] if expected else slot)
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
        account_id = await self.api.get_account_id(cred)
        # 旧版只有一个无账号 ID 的绑定。能核实时补全；授权失效时保留并允许单独解绑。
        legacy_ids = {}
        for slot, old in (expected or {}).get("accounts", {}).items():
            if not old.get("account_id"):
                if old["token"] == token:
                    legacy_ids[slot] = account_id
                else:
                    try:
                        auth = await self.api.get_authorization(old["token"])
                        legacy_ids[slot] = await self.api.get_account_id(
                            await self.api.get_credential(auth)
                        )
                    except (LoginException, UnauthorizedException, RequestException):
                        continue
        async with self.lock:
            users = await self._table(USERS)
            self._check_limit(users, owner)
            profile = users.get(owner) or {
                "platform": str(event.get_platform_id()),
                "next": 1,
                "accounts": {},
                "defaults": {},
            }
            accounts = dict(profile["accounts"])
            before = (expected or {}).get("accounts", {})
            if accounts.keys() != before.keys() or any(
                not self._same(accounts[k], before[k]) for k in accounts
            ):
                raise BindingError("绑定已变更，请重新登录")
            for key, uid in legacy_ids.items():
                # 暂时失效的旧绑定可能已有新编号；不能覆盖后来已验证的账号。
                if not any(a.get("account_id") == uid for a in accounts.values()):
                    accounts[key] = dict(accounts[key], account_id=uid)
            slot = next((k for k, v in accounts.items() if v.get("account_id") == account_id), None)
            if slot is None:
                slot = str(profile["next"])
                profile = dict(profile, next=profile["next"] + 1)
            user = {
                **accounts.get(slot, {}),
                "slot": slot,
                "account_id": account_id,
                "token": token,
                "platform": str(event.get_platform_id()),
                "umo": event.unified_msg_origin,
                "last_username": event.get_sender_name(),
                "bound_at": datetime.now().isoformat(),
                "nickname": bindings[0].nickname if bindings else "",
            }
            accounts[slot] = user
            users[owner] = dict(profile, accounts=accounts, current=slot)
            await self.store.put_kv_data(USERS, users)
            if self.invalidate_cards:
                self.invalidate_cards(owner, slot)
        return user, cred, bindings

    async def choose(self, owner, user, *, game=None, choice=None):
        async with self.lock:
            users = await self._table(USERS)
            profile = users.get(owner)
            if not profile or not self._same(profile["accounts"].get(user["slot"]), user):
                raise BindingError("绑定已变更，请重新操作")
            if game:
                defaults = dict(profile["defaults"])
                if choice:
                    defaults[game] = choice
                else:
                    defaults.pop(game, None)
                users[owner] = dict(profile, defaults=defaults)
            else:
                users[owner] = dict(profile, current=user["slot"])
            await self.store.put_kv_data(USERS, users)

    async def logout(self, owner, slot="", confirm=""):
        async with self.lock:
            users = await self._table(USERS)
            if owner not in users or not users[owner].get("platform"):
                return "尚未绑定"
            profile = users[owner]
            accounts = dict(profile["accounts"])
            if not slot and len(accounts) > 1:
                raise BindingError(
                    "已绑定多个账号，请用 /sklandaccounts 查看编号，再发送 /sklandlogout 编号 确认"
                )
            slot = self.pick(profile, slot)["slot"]
            if confirm != "确认":
                return f"将解绑账号 {slot}，保留抽卡历史。请发送 /sklandlogout {slot} 确认"
            del accounts[slot]
            if accounts:
                defaults = {
                    g: c for g, c in profile["defaults"].items() if not c.startswith(slot + ":")
                }
                current = (
                    profile["current"] if profile["current"] in accounts else next(iter(accounts))
                )
                users[owner] = dict(profile, accounts=accounts, defaults=defaults, current=current)
            else:
                del users[owner]
            await self.store.put_kv_data(USERS, users)
            if self.invalidate_cards:
                self.invalidate_cards(owner, slot)
            return f"账号 {slot} 已解绑，抽卡历史保留"

    async def sign(self, owner, expected=None, *, cred=None, bindings=None, scope=None):
        user = await self.require(owner, expected)
        results, _ = await self.api.do_full_sign_in(user["token"], cred=cred, bindings=bindings)
        report = sign_report(results)
        async with self.lock:
            users = await self._table(USERS)
            accounts = dict(users.get(owner, {}).get("accounts", {}))
            slot = user["slot"]
            if not self._same(accounts.get(slot), user):
                raise BindingError("绑定已变更，未写入签到记录")
            if scope is not None:
                # 在写锁内读取最新快照；只合并同日、仍属于此账号的角色。
                previous = accounts[slot].get("sign", {})
                rows = {}
                if previous.get("date") == report["date"]:
                    rows = {k: v for k, v in previous["roles"].items() if k in scope}
                rows.update(report["roles"])
                report = _report(rows, report["date"])
                if scope.difference(rows):
                    report["state"] = "部分记录"
            updated = dict(accounts[slot], sign=report)
            accounts[slot] = updated
            users[owner] = dict(users[owner], accounts=accounts)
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
