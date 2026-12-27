"""异常定义"""


class RequestException(Exception):
    """请求错误"""


class ClientConfigError(RequestException):
    """宿主网络客户端无法初始化，与账号有效性无关。"""


class UnauthorizedException(Exception):
    """登录授权错误"""


class LoginException(Exception):
    """登录错误"""
