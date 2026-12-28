"""罗德岛动态频道：仅查询本人，不持久化频道令牌与动态。"""

import re
from dataclasses import dataclass

import httpx
from pydantic import BaseModel, Field, StrictBool

from .accounts import BindingError
from .cards import Card, label
from .exception import LoginException, RequestException
from .render import renderer
from .skland_api import _new_client

BASE = "https://ak-webview.hypergryph.com/sub-server/communication-channel/api/"
MAX_PAGES = 20


class ChannelCard(Card):
    async def image(self):
        return await renderer.render_template(
            "channel.html.jinja2", {"card": self}, viewport={"width": 720, "height": 1}
        )


class Author(BaseModel):
    name: str | None = None


class Post(BaseModel):
    title: str | None = None
    content: str | None = None
    author: Author | None = None


class Page(BaseModel):
    posts: list[Post] = Field(max_length=8)
    hasMore: StrictBool
    nextCursor: str | None = None


def _data(response):
    if response.status_code in (401, 403):
        raise LoginException("频道授权失效")
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict) or type(payload.get("code")) is not int:
        raise RequestException("频道响应异常")
    if payload["code"] == 1001:
        raise LoginException("频道授权失效")
    if payload["code"] or not isinstance(payload.get("data"), dict):
        raise RequestException("频道请求失败")
    return payload["data"]


@dataclass(frozen=True)
class Query:
    liked: bool
    page: int
    index: int | None

    @classmethod
    def parse(cls, action):
        match = re.fullmatch(r"(赞)?(?:页([1-9][0-9]?)|([1-9][0-9]{0,2}))?", action)
        if not match:
            raise BindingError("参数示例：/sklandchannel 页2、赞、赞页2、3 或 赞3")
        liked, page, index = match.groups()
        if int(page or 1) > MAX_PAGES or int(index or 0) > MAX_PAGES * 8:
            raise BindingError("单次查询最多读取前 20 页（最多 160 条）")
        return cls(bool(liked), int(page or 1), int(index) if index else None)

    async def load(self, api, token, uid):
        grant = await api.get_grant_code(token, 1)
        role = await api.get_role_token(uid, grant)
        try:
            async with _new_client() as client:
                auth = await client.post(BASE + "auth/token", json={"token": role}, timeout=10)
                bearer = _data(auth).get("accessToken")
                if not isinstance(bearer, str) or not re.fullmatch(r"[!-~]+", bearer):
                    raise RequestException("频道授权响应异常")
                client.headers["Authorization"] = f"Bearer {bearer}"
                return await self._select(client)
        except (ValueError, httpx.HTTPError, httpx.InvalidURL):
            raise RequestException("频道读取失败") from None

    async def _select(self, client):
        params = {"category": "favorites" if self.liked else "all", "limit": 8}
        seen = set()
        offset = 0
        for number in range(1, MAX_PAGES + 1):
            response = await client.get(BASE + "posts", params=params, timeout=10)
            payload = _data(response)
            if "posts" in payload and payload["posts"] is None and payload.get("hasMore") is False:
                payload = {**payload, "posts": []}
            page = Page.model_validate(payload)
            cursor = page.nextCursor
            if page.hasMore and (not cursor or not cursor.strip() or cursor in seen):
                raise RequestException("频道分页游标异常")
            if self.index and self.index <= offset + len(page.posts):
                return [(self.index, page.posts[self.index - offset - 1])], False
            if not self.index and number == self.page and page.posts:
                return list(enumerate(page.posts, offset + 1)), page.hasMore
            if not page.hasMore:
                break
            seen.add(cursor)
            params["cursor"] = cursor
            offset += len(page.posts)
        raise BindingError(
            "我的赞中没有对应动态" if self.liked else "未找到对应动态，请检查页码或编号"
        )

    def card(self, result):
        posts, more = result
        sections = []
        for i, post in posts:
            author = label(post.author.name if post.author else None)
            title = f"#{i} · {author}"
            if post.title:
                title += " · " + label(post.title)
            body = " ".join((post.content or "").split()) or "（无文字正文）"
            limit = 1500 if self.index else 120
            if len(body) > limit:
                body = body[:limit] + ("…（已截断）" if self.index else "…")
            sections.append((title, [body]))
        scope = "我的赞" if self.liked else "全部动态"
        position = f"第 {self.index} 条" if self.index else f"第 {self.page} 页"
        stats = []
        if more and self.page < MAX_PAGES:
            stats.append(("下一页", f"{'赞' if self.liked else ''}页{self.page + 1}"))
        return ChannelCard("罗德岛动态频道", scope, position, "", stats, sections)
