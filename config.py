"""随包只读资源、运行缓存和卡池下载设置。"""
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = PLUGIN_DIR / "templates"
RES_DIR = TEMPLATES_DIR


def get_data_dir() -> Path:
    try:
        from astrbot.api.star import StarTools
    except ImportError:
        # 离线导入模型时不创建目录，也不向插件目录落盘。
        return Path.cwd() / "data" / "plugin_data" / PLUGIN_DIR.name
    return StarTools.get_data_dir("astrbot_plugin_sklandv2")


DATA_DIR = get_data_dir()
CACHE_DIR = DATA_DIR / "cache"
_github_proxy = ""
auto_download_assets = True


def configure_resources(config) -> None:
    global _github_proxy, auto_download_assets
    value = str(config.get("github_proxy_url") or "").strip()
    _github_proxy = "" if value in ("", "auto") else value.rstrip("/") + "/"
    auto_download_assets = config.get("auto_download_assets", True)


def github_sources(mirrors: list[str]) -> list[str]:
    """最后一项是 GitHub 原站。只代理公开卡池文件，不向镜像传递凭证。"""
    if not _github_proxy:
        return mirrors
    return [_github_proxy + mirrors[-1], *mirrors]
