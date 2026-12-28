"""
Skland API - Ported from Rust implementation and nonebot-plugin-skland
Handles device ID generation, authentication, sign-in, and game data queries
"""

import base64
import gzip
import hashlib
import hmac
import json
import logging
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from urllib.parse import urlencode, urlparse

import httpx

from .ef_records import draws, sequence
from .exception import (
    ClientConfigError,
    LoginException,
    RequestException,
    UnauthorizedException,
)


class _PrivateRequestFilter(logging.Filter):
    """HTTPX 记录请求 URL，底层 DEBUG 日志还会记录 Set-Cookie。"""

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        return not any(marker in message for marker in (
            "ef-webview.hypergryph.com/api/record/",
            "ak-webview.hypergryph.com/sub-server/communication-channel/",
            "as.hypergryph.com/general/v1/scan_status",
            "zonai.skland.com/api/v1/game/arknights/rogue",
            "zonai.skland.com/api/v1/game/assist/user-info",
            "ak-user-center=",
        ))


logger = logging.getLogger("skland_api")
try:
    from Crypto.Cipher import AES, DES, PKCS1_v1_5
    from Crypto.PublicKey import RSA
    from Crypto.Util.Padding import pad
except ImportError:
    logger.warning("pycryptodome not installed, some features may not work")

USER_AGENT = "Mozilla/5.0 (Linux; Android 12; SM-A5560 Build/V417IR; wv) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/101.0.4951.61 Safari/537.36; SKLand/1.52.1"

DES_RULE = {
    "appId": {"cipher": "DES", "is_encrypt": 1, "key": "uy7mzc4h", "obfuscated_name": "xx"},
    "box": {"is_encrypt": 0, "obfuscated_name": "jf"},
    "canvas": {"cipher": "DES", "is_encrypt": 1, "key": "snrn887t", "obfuscated_name": "yk"},
    "clientSize": {"cipher": "DES", "is_encrypt": 1, "key": "cpmjjgsu", "obfuscated_name": "zx"},
    "organization": {"cipher": "DES", "is_encrypt": 1, "key": "78moqjfc", "obfuscated_name": "dp"},
    "os": {"cipher": "DES", "is_encrypt": 1, "key": "je6vk6t4", "obfuscated_name": "pj"},
    "platform": {"cipher": "DES", "is_encrypt": 1, "key": "pakxhcd2", "obfuscated_name": "gm"},
    "plugins": {"cipher": "DES", "is_encrypt": 1, "key": "v51m3pzl", "obfuscated_name": "kq"},
    "pmf": {"cipher": "DES", "is_encrypt": 1, "key": "2mdeslu3", "obfuscated_name": "vw"},
    "protocol": {"is_encrypt": 0, "obfuscated_name": "protocol"},
    "referer": {"cipher": "DES", "is_encrypt": 1, "key": "y7bmrjlc", "obfuscated_name": "ab"},
    "res": {"cipher": "DES", "is_encrypt": 1, "key": "whxqm2a7", "obfuscated_name": "hf"},
    "rtype": {"cipher": "DES", "is_encrypt": 1, "key": "x8o2h2bl", "obfuscated_name": "lo"},
    "sdkver": {"cipher": "DES", "is_encrypt": 1, "key": "9q3dcxp2", "obfuscated_name": "sc"},
    "status": {"cipher": "DES", "is_encrypt": 1, "key": "2jbrxxw4", "obfuscated_name": "an"},
    "subVersion": {"cipher": "DES", "is_encrypt": 1, "key": "eo3i2puh", "obfuscated_name": "ns"},
    "svm": {"cipher": "DES", "is_encrypt": 1, "key": "fzj3kaeh", "obfuscated_name": "qr"},
    "time": {"cipher": "DES", "is_encrypt": 1, "key": "q2t3odsk", "obfuscated_name": "nb"},
    "timezone": {"cipher": "DES", "is_encrypt": 1, "key": "1uv05lj5", "obfuscated_name": "as"},
    "tn": {"cipher": "DES", "is_encrypt": 1, "key": "x9nzj1bp", "obfuscated_name": "py"},
    "trees": {"cipher": "DES", "is_encrypt": 1, "key": "acfs0xo4", "obfuscated_name": "pi"},
    "ua": {"cipher": "DES", "is_encrypt": 1, "key": "k92crp1t", "obfuscated_name": "bj"},
    "url": {"cipher": "DES", "is_encrypt": 1, "key": "y95hjkoo", "obfuscated_name": "cf"},
    "version": {"is_encrypt": 0, "obfuscated_name": "version"},
    "vpw": {"cipher": "DES", "is_encrypt": 1, "key": "r9924ab5", "obfuscated_name": "ca"},
}

DES_TARGET = {
    "protocol": 102,
    "organization": "UWXspnCCJN4sfYlNfqps",
    "appId": "default",
    "os": "web",
    "version": "3.0.0",
    "sdkver": "3.0.0",
    "box": "",
    "rtype": "all",
    "subVersion": "1.0.0",
    "time": 0,
}

BROWSER_ENV = {
    "plugins": "MicrosoftEdgePDFPluginPortableDocumentFormatinternal-pdf-viewer1,MicrosoftEdgePDFViewermhjfbmdgcfjbbpaeojofohoefgiehjai1",
    "ua": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/129.0.0.0 Safari/537.36 Edg/129.0.0.0",
    "canvas": "259ffe69",
    "timezone": -480,
    "platform": "Win32",
    "url": "https://www.skland.com/",
    "referer": "",
    "res": "1920_1080_24_1.25",
    "clientSize": "0_0_1080_1920_1920_1080_1920_1080",
    "status": "0011",
}

RSA_PUBLIC_KEY = "MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQCmxMNr7n8ZeT0tE1R9j/mPixoinPkeM+k4VGIn/s0k7N5rJAfnZ0eMER+QhwFvshzo0LNmeUkpR8uIlU/GEVr8mN28sKmwd2gpygqj0ePnBmOW4v0ZVwbSYK+izkhVFk2V/doLoMbWy6b+UnA8mkjvg0iYWRByfRsK2gdl7llqCwIDAQAB"


def _success(code):
    return type(code) is int and code == 0


def _sign_error(response):
    message = response.get("message")
    if type(response.get("code")) is int and isinstance(message, str):
        return message
    return "签到响应异常"


def _valid_id(value):
    if type(value) is int:
        return value > 0
    return isinstance(value, str) and value.strip() not in ("", "0")


def _binding_rows(value):
    if not isinstance(value, list) or not all(isinstance(row, dict) for row in value):
        raise RequestException("绑定列表格式异常")
    return value


def _sign_awards(data, *, endfield=False):
    """签到已成功，奖励详情缺失不能让调用者误判或重签。"""
    if not isinstance(data, dict):
        return []
    items = data.get("awardIds" if endfield else "awards")
    if not isinstance(items, list):
        return []
    resources = data.get("resourceInfoMap")
    awards = []
    for item in items:
        if not isinstance(item, dict):
            continue
        if endfield:
            key = item.get("id")
            if not isinstance(resources, dict) or not isinstance(key, (str, int)):
                continue
            resource = resources.get(str(key))
        else:
            resource = item.get("resource")
        if not isinstance(resource, dict):
            continue
        name = resource.get("name")
        count = (resource if endfield else item).get("count")
        if isinstance(name, str) and name.strip():
            awards.append(f"{name}x{count}" if count is not None else name)
    return awards


@dataclass
class SignInResult:
    success: bool
    game: str
    nickname: str
    channel: str
    awards: list[str] = field(default_factory=list)
    error: str = ""
    role_key: str = ""


@dataclass
class UserBinding:
    app_code: str
    game_name: str
    nickname: str
    channel_name: str
    uid: str
    game_id: int
    channel_master_id: str = ""
    roles: list[dict] = field(default_factory=list)

    def role_key(self, role: dict | None = None) -> str:
        role = role or {}
        server = role.get("serverId", self.channel_master_id)
        return f"{self.app_code}:{self.uid}:{server}:{role.get('roleId') or self.uid}"


@dataclass
class Credential:
    token: str
    cred: str


@dataclass
class ArkCard:
    """明日方舟角色卡片数据"""
    nickname: str = ""
    level: int = 0
    uid: str = ""
    tx: int = 0
    ap: int = 0
    rp: int = 0
    recruit: Any = None
    building: Any = None
    chars: list = field(default_factory=list)


@dataclass
class EndfieldCard:
    """终末地角色卡片数据"""


def _new_client() -> httpx.AsyncClient:
    try:
        return httpx.AsyncClient(timeout=30.0)
    except (httpx.InvalidURL, ValueError, OSError, ImportError):
        # 代理异常可能携带认证信息；不拼接原异常，也不改用直连。
        raise ClientConfigError("网络客户端初始化失败") from None


def _auth_value(response: dict, key: str) -> str:
    data = response.get("data")
    value = data.get(key) if isinstance(data, dict) else None
    if not isinstance(value, str) or not value.strip():
        raise RequestException("授权响应缺少有效字段")
    return value


class SklandAPI:
    """Skland API client with full functionality"""

    def __init__(self, max_retries: int = 3):
        self.max_retries = max_retries
        self._client: httpx.AsyncClient | None = None
        self._closed = False
        self._did: str | None = None
        self._log_filter = _PrivateRequestFilter()

    def _require_open(self):
        if self._closed:
            raise RequestException("插件已停止，请稍后重试")

    async def _get_client(self) -> httpx.AsyncClient:
        self._require_open()
        if self._client is None:
            self._client = _new_client()
            for name in ("httpx", "httpcore.http11"):
                logging.getLogger(name).addFilter(self._log_filter)
        return self._client

    async def close(self):
        self._closed = True
        if self._client:
            try:
                await self._client.aclose()
            finally:
                self._client = None
                for name in ("httpx", "httpcore.http11"):
                    logging.getLogger(name).removeFilter(self._log_filter)

    async def _request(
        self,
        method: str,
        url: str,
        headers: dict | None = None,
        json_data: dict | None = None,
        *,
        params: dict | None = None,
    ) -> dict:
        client = await self._get_client()

        for attempt in range(1, self.max_retries + 1):
            self._require_open()
            try:
                if method.upper() == "GET":
                    resp = await client.get(url, headers=headers, params=params)
                else:
                    resp = await client.post(url, headers=headers, json=json_data)
                if resp.status_code != 200:
                    raise RequestException(f"接口请求失败（HTTP {resp.status_code}）")
                payload = resp.json()
                if not isinstance(payload, dict):
                    raise RequestException("接口响应格式异常")
                return payload
            except httpx.InvalidURL:
                raise RequestException("请求地址异常") from None
            except ValueError:
                raise RequestException("接口响应解析失败") from None
            except httpx.HTTPError:
                if attempt < self.max_retries:
                    await self._sleep(1)

        raise RequestException("网络请求失败，请稍后重试")

    async def _sleep(self, seconds: float):
        import asyncio
        await asyncio.sleep(seconds)

    def _des_encrypt(self, key: bytes, data: bytes) -> bytes:
        padding_len = 8 - (len(data) % 8)
        padded_data = data + (b"\x00" * padding_len)
        key_8 = key[:8].ljust(8, b"\x00")
        cipher = DES.new(key_8, DES.MODE_ECB)
        result = b""
        for i in range(0, len(padded_data), 8):
            block = padded_data[i : i + 8]
            result += cipher.encrypt(block)
        return result

    def _apply_des_rules(self, data: dict) -> dict:
        result = {}
        for key, value in data.items():
            str_value = str(value) if not isinstance(value, str) else value
            rule = DES_RULE.get(key)

            if rule:
                if rule.get("is_encrypt") == 1:
                    des_key = rule["key"].encode("utf-8")
                    encrypted = self._des_encrypt(des_key, str_value.encode("utf-8"))
                    result[rule["obfuscated_name"]] = base64.b64encode(encrypted).decode()
                else:
                    result[rule["obfuscated_name"]] = value
            else:
                result[key] = value

        return result

    def _get_tn(self, data: dict) -> str:
        sorted_keys = sorted(data.keys())
        result = ""
        for key in sorted_keys:
            value = data[key]
            if isinstance(value, int):
                result += str(value * 10000)
            elif isinstance(value, dict):
                result += self._get_tn(value)
            else:
                result += str(value) if value else ""
        return result

    def _aes_encrypt(self, data: bytes, key: bytes) -> str:
        encoded_b64 = base64.b64encode(data)
        pad_len = 16 - (len(encoded_b64) % 16)
        if pad_len < 16:
            encoded_b64 += b"\x00" * pad_len

        iv = b"0102030405060708"
        cipher = AES.new(key, AES.MODE_CBC, iv)
        padded = pad(encoded_b64, 16)
        encrypted = cipher.encrypt(padded)
        return encrypted.hex()

    def _get_smid(self) -> str:
        time_str = datetime.now().strftime("%Y%m%d%H%M%S")
        uid = str(uuid.uuid4())
        v = f"{time_str}{hashlib.md5(uid.encode()).hexdigest()}00"
        smsk_web = hashlib.md5(f"smsk_web_{v}".encode()).digest()
        suffix = smsk_web[:7].hex()
        return f"{v}{suffix}0"

    async def get_device_id(self) -> str:
        if self._did:
            return self._did

        uid = str(uuid.uuid4())
        pri_id_hash = hashlib.md5(uid.encode()).digest()[:8]
        pri_id_hex = pri_id_hash.hex()

        public_key_der = base64.b64decode(RSA_PUBLIC_KEY)
        rsa_key = RSA.import_key(public_key_der)
        cipher_rsa = PKCS1_v1_5.new(rsa_key)
        encrypted_uid = cipher_rsa.encrypt(uid.encode())
        ep_base64 = base64.b64encode(encrypted_uid).decode()

        in_ms = int(time.time() * 1000)
        browser = dict(BROWSER_ENV)
        browser["vpw"] = str(uuid.uuid4())
        browser["trees"] = str(uuid.uuid4())
        browser["svm"] = in_ms
        browser["pmf"] = in_ms

        des_target = dict(DES_TARGET)
        des_target["smid"] = self._get_smid()
        des_target.update(browser)

        tn_input = self._get_tn(des_target)
        des_target["tn"] = hashlib.md5(tn_input.encode()).hexdigest()

        des_result = self._apply_des_rules(des_target)
        json_str = json.dumps(des_result, separators=(",", ":"))
        compressed = gzip.compress(json_str.encode(), compresslevel=2)

        encrypted = self._aes_encrypt(compressed, pri_id_hex.encode())

        response = await self._request(
            "POST",
            "https://fp-it.portal101.cn/deviceprofile/v4",
            json_data={
                "appId": "default",
                "compress": 2,
                "data": encrypted,
                "encode": 5,
                "ep": ep_base64,
                "organization": "UWXspnCCJN4sfYlNfqps",
                "os": "web",
            },
        )

        if response.get("code") != 1100:
            raise RequestException("获取设备标识失败")

        self._did = f"B{response['detail']['deviceId']}"
        return self._did

    def _generate_signature(
        self, token: str, path: str, body_or_query: str, did: str
    ) -> tuple[str, dict]:
        timestamp = int(time.time()) - 2
        header_ca = {
            "platform": "3",
            "timestamp": str(timestamp),
            "dId": did,
            "vName": "1.0.0",
        }
        header_ca_str = json.dumps(header_ca, separators=(",", ":"))

        s = f"{path}{body_or_query}{timestamp}{header_ca_str}"
        hmac_result = hmac.new(token.encode(), s.encode(), hashlib.sha256).hexdigest()
        sign = hashlib.md5(hmac_result.encode()).hexdigest()

        return sign, header_ca

    def _get_base_headers(self, did: str) -> dict:
        return {
            "User-Agent": USER_AGENT,
            "Accept-Encoding": "gzip",
            "Connection": "close",
            "X-Requested-With": "com.hypergryph.skland",
            "dId": did,
        }

    async def get_authorization(self, user_token: str) -> str:
        did = await self.get_device_id()
        headers = self._get_base_headers(did)

        response = await self._request(
            "POST",
            "https://as.hypergryph.com/user/oauth2/v2/grant",
            headers=headers,
            json_data={"appCode": "4ca99fa6b56cc2ba", "token": user_token, "type": 0},
        )

        if not _success(response.get("status")):
            raise LoginException("账号授权失败，请重新登录")

        return _auth_value(response, "code")

    async def get_credential(self, authorization: str) -> Credential:
        did = await self.get_device_id()
        headers = self._get_base_headers(did)

        response = await self._request(
            "POST",
            "https://zonai.skland.com/web/v1/user/auth/generate_cred_by_code",
            headers=headers,
            json_data={"code": authorization, "kind": 1},
        )

        if not _success(response.get("code")):
            raise UnauthorizedException("获取登录凭证失败")

        return Credential(token=_auth_value(response, "token"), cred=_auth_value(response, "cred"))

    def _get_signed_headers(
        self,
        url: str,
        method: str,
        body: str | None,
        cred: Credential,
        did: str,
    ) -> dict:
        parsed = urlparse(url)
        path = parsed.path
        query = parsed.query or ""

        if method.upper() == "GET":
            sign, header_ca = self._generate_signature(cred.token, path, query, did)
        else:
            sign, header_ca = self._generate_signature(cred.token, path, body or "", did)

        headers = self._get_base_headers(did)
        headers["cred"] = cred.cred
        headers["sign"] = sign
        headers.update({k: str(v) for k, v in header_ca.items()})

        return headers

    async def get_account_id(self, cred: Credential) -> str:
        url = "https://zonai.skland.com/api/v1/user/teenager"
        headers = self._get_signed_headers(url, "GET", None, cred, await self.get_device_id())
        response = await self._request("GET", url, headers=headers)
        try:
            uid = response["data"]["teenager"]["userId"]
        except (KeyError, TypeError) as exc:
            raise RequestException("缺少森空岛账号标识") from exc
        if not _success(response.get("code")) or not _valid_id(uid):
            raise RequestException("森空岛账号标识无效")
        return str(uid).strip()

    async def get_binding_list(self, cred: Credential) -> list[UserBinding]:
        did = await self.get_device_id()
        url = "https://zonai.skland.com/api/v1/game/player/binding"
        headers = self._get_signed_headers(url, "GET", None, cred, did)

        response = await self._request("GET", url, headers=headers)

        if not _success(response.get("code")):
            msg = response.get("message", "Unknown error")
            if msg == "用户未登录":
                raise LoginException("用户登录已过期，请重新登录")
            raise RequestException("获取绑定列表失败")

        data = response.get("data")
        if not isinstance(data, dict):
            raise RequestException("绑定数据异常")
        bindings = []
        for item in _binding_rows(data.get("list")):
            app_code = item.get("appCode", "")
            if app_code not in ("arknights", "endfield"):
                continue

            for binding in _binding_rows(item.get("bindingList", [])):
                # server_id: 优先从 roles[0].serverId 取，否则用 channelMasterId
                roles = binding.get("roles")
                roles = [] if roles is None else _binding_rows(roles)
                if app_code == "endfield" and roles and roles[0].get("serverId"):
                    channel_master_id = roles[0]["serverId"]
                else:
                    channel_master_id = binding.get("channelMasterId", "")
                bindings.append(
                    UserBinding(
                        app_code=app_code,
                        game_name=binding.get("gameName", "Unknown"),
                        nickname=binding.get("nickName", "Unknown"),
                        channel_name=binding.get("channelName", "Unknown"),
                        uid=binding.get("uid", ""),
                        game_id=binding.get("gameId", 1),
                        channel_master_id=channel_master_id,
                        roles=roles,
                    )
                )

        return bindings

    async def sign_arknights(self, cred: Credential, binding: UserBinding) -> SignInResult:
        if not _valid_id(binding.uid) or not _valid_id(binding.game_id):
            return SignInResult(
                False, "明日方舟", binding.nickname, binding.channel_name,
                error="角色标识不完整", role_key=binding.role_key(),
            )
        did = await self.get_device_id()
        url = "https://zonai.skland.com/api/v1/game/attendance"
        body = json.dumps({"gameId": binding.game_id, "uid": binding.uid}, separators=(",", ":"))
        headers = self._get_signed_headers(url, "POST", body, cred, did)

        response = await self._request(
            "POST",
            url,
            headers=headers,
            json_data={"gameId": binding.game_id, "uid": binding.uid},
        )

        if not _success(response.get("code")):
            return SignInResult(
                success=False,
                role_key=binding.role_key(),
                game="明日方舟",
                nickname=binding.nickname,
                channel=binding.channel_name,
                error=_sign_error(response),
            )

        return SignInResult(
            success=True,
            role_key=binding.role_key(),
            game="明日方舟",
            nickname=binding.nickname,
            channel=binding.channel_name,
            awards=_sign_awards(response.get("data")),
        )

    async def sign_endfield(self, cred: Credential, binding: UserBinding) -> list[SignInResult]:
        results = []
        roles = binding.roles

        if not roles:
            return [
                SignInResult(
                    success=False,
                    role_key=binding.role_key(),
                    game="终末地",
                    nickname=binding.nickname,
                    channel=binding.channel_name,
                    error="没有角色数据",
                )
            ]

        did = None
        url = "https://zonai.skland.com/web/v1/game/endfield/attendance"

        for index, role in enumerate(roles):
            role_nickname = role.get("nickname", binding.nickname)
            role_id = role.get("roleId", "")
            server_id = role.get("serverId", "")
            if not all(_valid_id(v) for v in (binding.uid, role_id, server_id)):
                # 缺失字段时 role_key 的回退值可能覆盖另一个有效角色。
                results.append(
                    SignInResult(
                        False, "终末地", role_nickname, binding.channel_name,
                        error="角色或区服标识不完整",
                        role_key=f"invalid:endfield:{binding.uid}:{index}",
                    )
                )
                continue
            if did is None:
                did = await self.get_device_id()
            headers = self._get_signed_headers(url, "POST", "", cred, did)
            headers["Content-Type"] = "application/json"
            headers["sk-game-role"] = f"3_{role_id}_{server_id}"
            headers["referer"] = "https://game.skland.com/"
            headers["origin"] = "https://game.skland.com/"

            try:
                response = await self._request("POST", url, headers=headers)
            except RequestException:
                success, error, awards = False, "签到请求失败", []
            else:
                success = _success(response.get("code"))
                error = "" if success else _sign_error(response)
                awards = _sign_awards(response.get("data"), endfield=True) if success else []

            results.append(
                SignInResult(
                    success=success,
                    role_key=binding.role_key(role),
                    game="终末地",
                    nickname=role_nickname,
                    channel=binding.channel_name,
                    awards=awards,
                    error=error,
                )
            )

        return results

    async def do_full_sign_in(
        self, user_token: str, *, cred: Credential | None = None,
        bindings: list[UserBinding] | None = None,
    ) -> tuple[list[SignInResult], str]:
        if cred is None:
            cred = await self.get_credential(await self.get_authorization(user_token))
        if bindings is None:
            bindings = await self.get_binding_list(cred)

        if not bindings:
            return [], ""

        nickname = bindings[0].nickname if bindings else ""
        results = []

        for binding in bindings:
            if binding.app_code == "arknights":
                try:
                    result = await self.sign_arknights(cred, binding)
                except RequestException:
                    result = SignInResult(
                        False, "明日方舟", binding.nickname, binding.channel_name,
                        error="签到请求失败", role_key=binding.role_key(),
                    )
                results.append(result)
            elif binding.app_code == "endfield":
                endfield_results = await self.sign_endfield(cred, binding)
                results.extend(endfield_results)

        return results, nickname

    async def get_ark_avatar(self, cred: Credential, uid: str) -> str:
        query = urlencode({"uid": uid})
        url = f"https://zonai.skland.com/api/v1/game/assist/user-info?{query}"
        headers = self._get_signed_headers(url, "GET", None, cred, await self.get_device_id())
        response = await self._request("GET", url, headers=headers)
        data = response.get("data")
        if response.get("code") != 0 or not isinstance(data, dict):
            raise RequestException("方舟头像请求失败")
        if "uid" in data and str(data["uid"]) != str(uid):
            raise RequestException("方舟头像身份不匹配")
        avatar = data.get("gameAvatar")
        value = avatar.get("url") if isinstance(avatar, dict) else None
        return value.strip() if isinstance(value, str) else ""

    async def get_ark_card(self, cred: Credential, uid: str) -> dict | None:
        """获取明日方舟角色卡片信息"""
        did = await self.get_device_id()
        url = f"https://zonai.skland.com/api/v1/game/player/info?uid={uid}"
        headers = self._get_signed_headers(url, "GET", None, cred, did)

        try:
            response = await self._request("GET", url, headers=headers)
            if response.get("code") != 0:
                logger.warning("获取角色卡片失败")
                return None
            return response.get("data")
        except RequestException:
            logger.warning("获取角色卡片请求失败")
            return None

    async def get_endfield_card(self, cred: Credential, role_id: str, server_id: str, user_id: str) -> dict | None:
        """获取终末地角色卡片信息"""
        did = await self.get_device_id()
        url = f"https://zonai.skland.com/web/v1/game/endfield/card/detail?roleId={role_id}&serverId={server_id}&userId={user_id}"
        headers = self._get_signed_headers(url, "GET", None, cred, did)

        try:
            response = await self._request("GET", url, headers=headers)
            if response.get("code") != 0:
                logger.warning("获取终末地卡片失败")
                return None
            data = response.get("data")
            return data.get("detail") if isinstance(data, dict) else None
        except RequestException:
            logger.warning("获取终末地卡片请求失败")
            return None

    async def get_ef_gacha_content(self, pool_id: str, server_id: str) -> dict | None:
        """获取终末地卡池内容（UP角色信息）

        当本地卡池资料无法确认 UP 时使用此 API 兜底。

        Args:
            pool_id: 卡池ID（如 special_xxx, weaponbox_xxx）
            server_id: 服务器ID（同抽卡接口的 server_id）

        Returns:
            含 pool 字段的响应 data，失败返回 None
        """
        url = "https://ef-webview.hypergryph.com/api/content"
        params = {
            "pool_id": pool_id,
            "server_id": server_id,
            "lang": "zh-cn",
        }
        try:
            data = await self._request("GET", url, params=params)
            if type(data.get("code")) is not int or data["code"] != 0:
                logger.warning("获取终末地卡池内容失败")
                return None
            return data.get("data")
        except RequestException:
            logger.warning("获取终末地卡池内容请求失败")
            return None

    async def _game_data(self, cred: Credential, path: str, query: dict) -> dict:
        url = f"https://zonai.skland.com/api/v1/game/{path}?{urlencode(query)}"
        return await self._signed_data(cred, url)

    async def get_garrison_resources(self, cred: Credential) -> dict:
        return await self._signed_data(cred, "https://zonai.skland.com/api/ms/game/arknights/garrison/resource")

    async def get_garrison(self, cred: Credential, uid: str, activity_id: str) -> dict:
        query = urlencode({"uid": uid, "activityId": activity_id})
        return await self._signed_data(cred, f"https://zonai.skland.com/api/ms/game/arknights/garrison/info?{query}")

    async def _signed_data(self, cred: Credential, url: str) -> dict:
        headers = self._get_signed_headers(url, "GET", None, cred, await self.get_device_id())
        response = await self._request("GET", url, headers=headers)
        if response.get("code") == 10000:
            raise UnauthorizedException("凭证已失效")
        if response.get("code") == 10002:
            raise LoginException("登录已过期")
        if response.get("code") != 0 or not isinstance(response.get("data"), dict):
            raise RequestException("查询游戏数据失败")
        return response["data"]

    async def get_rogue_data(self, cred: Credential, uid: str, topic_id: str, *, user_id: str) -> dict:
        return await self._game_data(cred, "arknights/rogue", {
            "uid": uid, "targetUserId": user_id, "topicId": topic_id,
        })

    async def get_war_echoes(self, cred: Credential, *, user_id: str, role_id: str,
                             server_id: str, season_id: str | int | None = None):
        from pydantic import ValidationError

        from .schemas.endfield.war_echoes import WarEchoes

        query = {"roleId": role_id, "serverId": server_id, "userId": user_id}
        if season_id is not None:
            query["seasonId"] = str(season_id)
        data = await self._game_data(cred, "endfield/card/war-echoes", query)
        try:
            return WarEchoes.model_validate(data["warEchoes"])
        except (KeyError, ValidationError):
            raise RequestException("战争回响数据异常") from None

    async def get_scan(self) -> str:
        """获取扫码登录二维码ID"""
        response = await self._request(
            "POST",
            "https://as.hypergryph.com/general/v1/gen_scan/login",
            json_data={"appCode": "4ca99fa6b56cc2ba"},
        )
        if not _success(response.get("status")):
            raise RequestException("获取二维码失败")
        return _auth_value(response, "scanId")

    async def get_scan_status(self, scan_id: str) -> str | None:
        """检查扫码状态"""
        data = await self._request(
            "GET", "https://as.hypergryph.com/general/v1/scan_status",
            params={"scanId": scan_id},
        )
        if not _success(data.get("status")):
            return None
        payload = data.get("data")
        if isinstance(payload, dict) and payload.get("scanCode") in (None, ""):
            return None
        return _auth_value(data, "scanCode")

    async def get_token_by_scan_code(self, scan_code: str) -> str:
        """通过扫码获取token"""
        response = await self._request(
            "POST",
            "https://as.hypergryph.com/user/auth/v1/token_by_scan_code",
            json_data={"scanCode": scan_code},
        )
        if not _success(response.get("status")):
            raise LoginException("扫码授权失败")
        return _auth_value(response, "token")

    async def get_grant_code(self, token: str, token_type: int = 0) -> str:
        """获取授权码"""
        app_code = "4ca99fa6b56cc2ba" if token_type == 0 else "be36d44aa36bfb5b"
        response = await self._request(
            "POST",
            "https://as.hypergryph.com/user/oauth2/v2/grant",
            headers={"User-Agent": USER_AGENT},
            json_data={"appCode": app_code, "token": token, "type": token_type},
        )
        if not _success(response.get("status")):
            raise LoginException("获取授权码失败")
        return _auth_value(response, "code" if token_type == 0 else "token")

    async def get_role_token(self, uid: str, grant_code: str) -> str:
        """获取角色Token (使用 binding API)"""
        response = await self._request(
            "POST",
            "https://binding-api-account-prod.hypergryph.com/account/binding/v1/u8_token_by_uid",
            headers={"User-Agent": USER_AGENT, "content-type": "application/json"},
            json_data={"uid": uid, "token": grant_code},
        )
        if not _success(response.get("code", 0)) or not _success(response.get("status", 0)):
            raise UnauthorizedException("获取角色授权失败")
        data = response.get("data")
        return _auth_value(response, "token" if isinstance(data, dict) and data.get("token") else "roleToken")

    async def get_ak_cookie(self, role_token: str) -> str:
        """获取明日方舟官网cookie (ak-user-center)"""
        # 登录响应会设置 Cookie，不应写入多账号共用的客户端。
        self._require_open()
        try:
            async with _new_client() as client:
                response = await client.post(
                    "https://ak.hypergryph.com/user/api/role/login",
                    json={"token": role_token},
                )
        except (httpx.HTTPError, httpx.InvalidURL):
            raise RequestException("明日方舟登录请求失败") from None
        cookie = response.cookies.get("ak-user-center")
        try:
            payload = response.json()
        except ValueError:
            raise RequestException("明日方舟登录响应异常") from None
        if (response.status_code != 200 or not cookie or not isinstance(payload, dict)
                or payload.get("status", 0) != 0 or payload.get("code", 0) != 0):
            raise UnauthorizedException("明日方舟角色授权失败")
        return cookie

    async def _ark_gacha(self, path, params, role_token, access_token, ak_cookie):
        response = await self._request(
            "GET", f"https://ak.hypergryph.com/user/api/inquiry/gacha/{path}",
            params=params,
            headers={
                "User-Agent": USER_AGENT,
                "X-Account-Token": access_token,
                "X-Role-Token": role_token,
                "Cookie": f"ak-user-center={ak_cookie}",
            },
        )
        if response.get("code") != 0:
            raise RequestException("获取明日方舟抽卡数据失败")
        return response.get("data")

    async def get_gacha_categories(self, uid: str, role_token: str, access_token: str, ak_cookie: str) -> list:
        """获取抽卡类别"""
        categories = await self._ark_gacha("cate", {"uid": uid}, role_token, access_token, ak_cookie)
        if not isinstance(categories, list):
            raise RequestException("抽卡分类格式异常")
        return categories

    async def get_gacha_history(
        self,
        uid: str,
        role_token: str,
        access_token: str,
        ak_cookie: str,
        category: str,
        size: int = 100,
        gacha_ts: str | None = None,
        pos: int | None = None,
    ) -> dict:
        """获取抽卡历史记录"""
        params = {
            "uid": uid,
            "category": category,
            "size": size,
        }
        if gacha_ts:
            params["gachaTs"] = gacha_ts
        if pos is not None:
            params["pos"] = pos

        return await self._ark_gacha("history", params, role_token, access_token, ak_cookie)

    @staticmethod
    def _page(page: dict) -> tuple[list[dict], bool]:
        items = page.get("gachaList", page.get("list")) if isinstance(page, dict) else None
        if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
            raise RequestException("抽卡记录格式异常")
        more = page.get("hasMore")
        if not isinstance(more, bool) or (more and not items):
            raise RequestException("抽卡记录分页异常")
        return items, more

    async def get_all_gacha_records(self, uid: str, role_token: str, access_token: str, ak_cookie: str, category: str):
        """方舟游标是最后一条记录的时间戳和位置。"""
        all_records = []
        seen = set()
        ts, pos = None, None
        while True:
            page = await self.get_gacha_history(
                uid, role_token, access_token, ak_cookie, category,
                gacha_ts=ts, pos=pos,
            )
            items, more = self._page(page)
            all_records.extend(items)
            if not more:
                return all_records
            ts = str(items[-1].get("gachaTs"))
            pos = items[-1].get("pos")
            if not ts.isdecimal() or not str(pos).isdecimal() or (ts, int(pos)) in seen:
                raise RequestException("明日方舟抽卡分页游标异常")
            seen.add((ts, int(pos)))

    async def get_all_ef_gacha_records(self, role_token: str, server_id: str, pool: str) -> list[dict]:
        """赠礼等非抽卡事件不入库，但仍决定下一页的起始序号。"""
        weapon = pool == "Weapon"
        item_type = "weapon" if weapon else "char"
        url = f"https://ef-webview.hypergryph.com/api/record/{item_type}"
        params = {"token": role_token, "server_id": server_id, "lang": "zh-cn"}
        if not weapon:
            params["pool_type"] = f"E_CharacterGachaPoolType_{pool}"
        records = []
        while True:
            response = await self._request("GET", url, params=params.copy())
            code = response.get("code")
            if type(code) is not int or code != 0:
                raise RequestException("获取终末地抽卡记录失败")
            items, more = self._page(response.get("data"))
            records.extend(draws(items, pool))
            # 非空末页也可能重放上一页；校验原始末项，不能用过滤赠礼后的记录判断。
            if not items or (not more and "seq_id" not in params):
                return records
            cursor = sequence(items[-1].get("seqId"))
            if "seq_id" in params and int(cursor) >= int(params["seq_id"]):
                raise RequestException("终末地抽卡分页游标异常")
            if not more:
                return records
            params["seq_id"] = cursor
