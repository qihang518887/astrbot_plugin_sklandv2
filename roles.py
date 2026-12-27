"""游戏角色的可复制选择符；不依赖远端列表顺序。"""

from dataclasses import replace

from .accounts import BindingError
from .exception import RequestException


def characters(bindings):
    for binding in bindings:
        if binding.app_code == "arknights":
            yield binding
        elif binding.app_code == "endfield":
            for role in binding.roles:
                if not role.get("serverId") or not role.get("roleId"):
                    raise RequestException("终末地角色或服务器信息不完整")
                yield replace(
                    binding,
                    roles=[role],
                    channel_master_id=str(role["serverId"]),
                    nickname=role.get("nickname") or binding.nickname,
                    channel_name=role.get("serverName") or binding.channel_name,
                )


def selector(slot, binding):
    role = binding.roles[0] if binding.app_code == "endfield" else None
    return f"{slot}:{binding.role_key(role)}"


def select_role(slot, bindings, choice, game=None):
    candidates = (b for b in bindings if not game or b.app_code == game)
    matches = [b for b in characters(candidates) if selector(slot, b) == choice]
    if len(matches) != 1:
        raise BindingError("角色不存在、游戏不匹配或选择不唯一，请私聊 /sklandcard 核对角色码")
    return matches[0]


async def resolve_role(accounts, owner, game, choice):
    """单角色查询：临时选择不写 KV，不跨账号回退。"""
    profile = await accounts.profile(owner)
    choice = choice or profile["defaults"].get(game, "")
    user = accounts.pick(profile, choice.partition(":")[0])
    cred, bindings = await accounts.authenticate(user["token"])
    await accounts.require(owner, user)
    if choice:
        role = select_role(user["slot"], bindings, choice, game)
    else:
        roles = list(characters(b for b in bindings if b.app_code == game))
        if not roles:
            raise BindingError("当前账号未绑定该游戏，请私聊 /sklandaccounts 查看账号")
        if len(roles) > 1:
            raise BindingError(
                "有多个角色，请私聊 /sklandcard 复制角色码，或用 /sklanddefault 设置默认角色"
            )
        role = roles[0]
    return user, cred, role
