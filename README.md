# 森空岛助手 · AstrBot

在聊天里查明日方舟和终末地。看看理智几点回满、上一赛季战争回响用了哪支队伍，或把两个游戏的抽卡记录按角色存下来。

[安装](#安装) · [命令速查](docs/guide.md#命令一览) · [使用手册](docs/guide.md) · [备份与升级](docs/guide.md#升级与存储) · [参与开发](CONTRIBUTING.md)

## 第一次使用

机器人已经装好插件？在**私聊**里依次发送：

1. `/sklandqrcode` — 用森空岛 App 扫码绑定。登录成功后会自动签到，并同步官方接口可见的抽卡记录。
2. `/sklandcard` — 查看账号下的角色和区服。若有多个角色，复制需要的角色码，用 `/sklanddefault 角色码` 分别设置两款游戏的默认角色。
3. `/sklandarkcard` 或 `/sklandendcard` — 打开博士或管理员档案。想看其他功能，发送 `/skland`。

> **只在信任的机器人上绑定。** 宿主会保存账号凭证，便于后续查询和自动签到。不要转发登录二维码，也不要把 Token、角色码或未打码的日志贴到群聊和公开 Issue。解绑不会删除本地历史，详见[存储说明](docs/guide.md#升级与存储)。

## 可以查什么

| 想做的事 | 试试这条命令 |
|---|---|
| 查看今天的签到记录，不触发签到 | `/sklandstatus` |
| 查看方舟最近 3 个卡池的抽卡分析 | `/sklandarkgacha 池-3` |
| 看看哪些六星干员已精二、潜能至少为 3 | `/sklandbox 六星,精2,潜3-6` |
| 查看集成战略的通关结局、常用干员和蚀刻章 | `/sklandrogue 当前 生涯` |
| 私聊批量翻看卫戍协议收藏战绩，最多 5 页 | `/sklandgarrison 收藏全部` |
| 私聊查看罗德岛动态中的「我的赞」 | `/sklandchannel 赞` |
| 查看终末地七类卡池、付费保底和武器申领 | `/sklandendgacha` |
| 查看终末地全部干员名单的第 2 页 | `/sklandendcard 页2` |
| 回顾上一赛季战争回响的评级与最佳队伍 | `/sklandefwar -1` |

抽卡历史只能从接口仍可见的记录开始积累。换设备或升级前请备份。卡片上的 `—` 表示资料不足，不等于零；终末地分析出现「未更新」时，展示的是已验证角色的本地记录。[了解统计口径与分页](docs/guide.md#抽卡分析)

## 安装

在 AstrBot 插件管理页通过仓库地址安装：

```text
https://github.com/qihang518887/astrbot_plugin_sklandv2
```

也可在 AstrBot 的插件目录（通常为 `data/plugins`）手动部署。以下命令中的 `python` 必须指向**运行 AstrBot 的环境**；容器部署请在容器环境中处理依赖和浏览器。

```bash
git clone https://github.com/qihang518887/astrbot_plugin_sklandv2.git
cd astrbot_plugin_sklandv2
python -m pip install -r requirements.txt
python -m playwright install chromium
```

如果插件管理器已经安装了 [Python 依赖](requirements.txt)，无需再执行 pip 安装。图片渲染还需要可用的 Chromium 和中文字体。重载插件后发送 `/skland` 验证命令注册，再用私聊测试卡片。

**已验证环境**：Python 3.12.13、AstrBot 4.30.5 隔离宿主。不是最低版本声明，也不代表所有平台适配器均已实测。插件使用 AstrBot 原生命令与 KV，无需安装 NoneBot。

### 管理员常见问题

- **什么时候自动签到？** 默认每天 01:00 为所有绑定账号签到。`/sklandgroup` 切换本群签到汇总，不是动态频道订阅。[配置说明](docs/guide.md#签到与配置)
- **新卡池没有 UP 信息？** 管理员可用 `/sklandresources ak` 或 `/sklandresources ef` 刷新公开卡池表。这不会拉取个人历史，个人记录用 `/sklandimport`。[刷新与缓存](docs/guide.md#公开资料刷新)
- **只能收到文字？** 先检查宿主运行用户能否启动 Chromium、写入临时目录。图片中的中文显示为方框时请检查字体。不要为排查渲染问题重新绑定账号。

## 反馈与贡献

欢迎带着具体场景来[反馈问题或建议](https://github.com/qihang518887/astrbot_plugin_sklandv2/issues)。请附版本、平台、脱敏命令和期望结果。想修一个问题或补充玩法？[贡献指南](CONTRIBUTING.md)列出了代码入口、离线复现方法及提交检查项。

## 致谢与许可

基于 [FrostN0v0/nonebot-plugin-skland](https://github.com/FrostN0v0/nonebot-plugin-skland) 移植，运行于 [AstrBot](https://github.com/AstrBotDevs/AstrBot)。终末地抽卡与战争回响模型参考上游 `9198763`，适配 Pydantic v2 和 AstrBot。项目沿用 MIT 许可，请保留[上游版权及许可声明](LICENSE.nonebot-plugin-skland)。

玩家记录来自森空岛及游戏接口。感谢 [ArknightsGameResource](https://github.com/yuanyan3060/ArknightsGameResource)、[PRTS](https://weedy.prts.wiki/gacha_table.json)、[EndfieldGachaPoolTable](https://github.com/FrostN0v0/EndfieldGachaPoolTable) 和 [BeyondUID](https://lulush.microgg.cn/BeyondUID) 提供公开资料与图片资源。
