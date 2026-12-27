"""仅在当前插件实例内复用方舟档案，不缓存凭证或渲染结果。"""

import asyncio
from collections import OrderedDict
from time import monotonic

from pydantic import ValidationError

from .cards import obj
from .exception import RequestException
from .roster import Operator


def _cacheable(data, uid):
    status = obj(obj(data).get("status"))
    if not status.get("uid") or str(status["uid"]) != str(uid):
        return False
    chars = data.get("chars")
    if not isinstance(chars, list) or not chars:
        return False
    count = status.get("charCnt")
    if count is not None and (type(count) is not int or count != len(chars)):
        return False
    try:
        return len({Operator.model_validate(item).charId for item in chars}) == len(chars)
    except ValidationError:
        return False


class ArkCardCache:
    def __init__(self, api, ttl=120, capacity=64):
        self.api = api
        self.ttl = ttl
        self.capacity = capacity
        self.values = OrderedDict()
        self.pending = {}
        self.tasks = set()
        self.closed = False

    def _key(self, owner, user, role):
        if (
            self.closed
            or not self.ttl
            or not self.capacity
            or not user.get("account_id")
            or not user.get("bound_at")
        ):
            return None
        return (
            owner,
            user["slot"],
            user["account_id"],
            user["bound_at"],
            role.channel_master_id,
            role.uid,
        )

    def peek(self, owner, user, role):
        """只读已完成的档案，不触发或等待完整档案请求。"""
        return self._lookup(self._key(owner, user, role))

    def _lookup(self, key):
        now = monotonic()
        for old, (expiry, _) in list(self.values.items()):
            if expiry <= now:
                del self.values[old]
        if key in self.values:
            self.values.move_to_end(key)
            return self.values[key][1]
        return None

    async def get(self, owner, user, cred, role):
        if self.closed:
            raise RequestException("档案服务已关闭")
        key = self._key(owner, user, role)
        if key is None:
            return await self.api.get_ark_card(cred, role.uid)
        cached = self._lookup(key)
        if cached is not None:
            return cached
        task = self.pending.get(key)
        if task is None:
            task = asyncio.create_task(self._fetch(key, cred, role.uid))
            self.pending[key] = task
            self.tasks.add(task)
            task.add_done_callback(self._finished)
        return await asyncio.shield(task)

    async def _fetch(self, key, cred, uid):
        try:
            data = await self.api.get_ark_card(cred, uid)
            # 解绑可在请求进行时发生；旧请求既不能写回，也不能移除新请求。
            if self.pending.get(key) is asyncio.current_task() and _cacheable(data, uid):
                self.values[key] = (monotonic() + self.ttl, data)
                if len(self.values) > self.capacity:
                    self.values.popitem(last=False)
            return data
        finally:
            if self.pending.get(key) is asyncio.current_task():
                del self.pending[key]

    def _finished(self, task):
        self.tasks.discard(task)
        if not task.cancelled():
            task.exception()

    def invalidate(self, owner, slot):
        for mapping in (self.values, self.pending):
            for key in list(mapping):
                if key[:2] == (owner, slot):
                    del mapping[key]

    async def close(self):
        self.closed = True
        self.values.clear()
        self.pending.clear()
        tasks = list(self.tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
