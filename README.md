# 森空岛助手｜明日方舟与终末地 · AstrBot 插件

私聊扫码绑定森空岛账号，定时为明日方舟和终末地签到，按角色保存抽卡历史并生成分析图。群聊可订阅每日签到汇总。

移植自 [nonebot-plugin-skland](https://github.com/FrostN0v0/nonebot-plugin-skland)，保留 Jinja2 模板风格，使用 Playwright 生成图片。

## 功能

- **自动签到** — 每日定时签到明日方舟和终末地，支持群内通知
- **抽卡分析** — 明日方舟/终末地抽卡记录可视化，含六星统计、保底计数、UP/歪判定、欧非评分
- **自动导入** — 登录后拉取接口可见的抽卡记录，按角色合并历史，重复同步不会重复计数
- **扫码登录** — 支持森空岛APP二维码扫码绑定
- **角色查询** — 查看已绑定的游戏角色信息

## 命令一览

| 命令 | 说明 | 备注 |
|------|------|------|
| `/skland` | 显示帮助 | |
| `/sklandlogin <token>` | 登录绑定 | 私聊使用，登录后自动导入抽卡 |
| `/sklandqrcode` | 扫码登录 | 私聊使用 |
| `/sklandaccounts [编号]` | 查看或切换当前账号 | 仅私聊，★ 标记当前账号 |
| `/sklandlogout [编号]` | 查看解绑提示 | 私聊发送 `/sklandlogout 编号 确认` 才会解绑 |
| `/sklandsign [编号或角色码]` | 手动签到 | 编号签到整个账号，角色码仅签到该角色 |
| `/sklandstatus [编号或角色码]` | 只读今日签到记录 | 私聊按账号或角色查看；已订阅群只显示本平台汇总 |
| `/sklandcard [编号]` | 查看绑定角色 | 私聊显示角色码，终末地按服务器分别列出 |
| `/sklandarkcard [角色码]` | 博士档案 | 理智、日周任务、主线、剿灭、基建、公招与助战 |
| `/sklandrogue [主题] [操作] [角色码]` | 集成战略 | 最近与收藏列表、单局详情，支持六个主题 |
| `/sklandendcard [角色码]` | 管理员档案 | 理智、任务、探索进度、地区及接口返回的前 8 位干员与武器 |
| `/sklandefwar [赛季] [轮换] [角色码]` | 终末地战争回响 | 赛季与轮换评级、荣勋、最高通关难度及最佳用时 |
| `/sklanddefault 角色码` | 设置该游戏的默认分析角色 | 仅私聊；用 `ak` 或 `ef` 代替角色码可清除对应默认值 |
| `/sklandarkgacha [角色码]` | 明日方舟抽卡分析 | 可临时指定角色 |
| `/sklandendgacha [角色码] [页码]` | 终末地七类抽卡分析 | 默认返回首页，可用 `/sklandendgacha 2` 查看第 2 页 |
| `/sklandimport [编号]` | 手动导入抽卡记录 | 所选账号的全部角色 |
| `/sklandgroup` | 群签到订阅 | 开启后自动签到会在群内通知 |
| `/sklandusers` | 用户统计 | 仅管理员 |

## 使用方法

### 1. 选择登录方式

推荐私聊发送 `/sklandqrcode` 并由本人扫码，不要转发二维码。若选择 Token 登录，请注意聊天平台和机器人宿主可能保留消息原文，不要在群内发送。

1. 浏览器打开 https://web-api.hypergryph.com/account/info/hg
2. 登录鹰角网络通行证
3. 复制页面中 `content` 字段的值（一串字符串）

### 2. 绑定账号

**私聊**机器人发送：

```
/sklandlogin <你的token>
```

再次扫码可以添加其他账号。登录成功的账号成为当前账号，并自动签到、导入抽卡记录。同一个森空岛账号重新登录会更新凭证，不会新增编号。`max_users` 按平台用户计数，不按账号数计数。

绑定、签到和抽卡同步分别报告结果。签到或同步失败不需要重新绑定，除非提示登录授权过期。

### 3. 查看角色档案与抽卡分析

`/sklandarkcard` 和 `/sklandendcard` 优先使用命令中指定的角色，其次使用该游戏的默认角色。没有默认值时，若当前账号仅有一个对应角色则直接查询，否则提示选角。卡片不加载外部图片，截图不可用时返回同内容文字。缺失字段用 `—` 表示，数据以森空岛返回的快照为准。

例如，想让方舟默认使用账号 2 的角色，其他命令仍使用账号 1，在私聊中依次操作：

1. `/sklandaccounts 1` 切换当前账号，`/sklandcard 2` 查看账号 2 的角色。
2. 复制方舟角色码，发送 `/sklanddefault 2:arknights:55:1:55`（请替换为实际角色码）。终末地可单独设置，互不覆盖。
3. `/sklandarkgacha` 使用默认角色。临时查另一个角色时，在命令后加空格和对应角色码，不会改变默认值。角色码包含游戏标识和 UID，建议在私聊中使用。
4. `/sklanddefault ak` 清除方舟默认值，`/sklanddefault ef` 清除终末地默认值。未设置时分析当前账号在该游戏下的全部角色。已选角色失效时会提示重新选择，不会静默查询其他角色。

```
/sklandarkgacha    # 明日方舟
/sklandendgacha    # 终末地
```

分析时会先同步，再按角色展示合并后的本地历史。终末地分为限定、重构角色、普通武器、重构武器、联合、基础、启程七类。首页展示累计统计，后续页按完整出货事件续排；临时选角翻页时需再次提供角色码。免费抽不推进或重置付费保底。重构按接口期次分段，未知期次不推算为当前期；系列奖励仅按可见历史估算，不代表实际领取记录。未知数值显示 `—`。截图不可用时终末地返回当前页文字。接口失败不会用空结果覆盖历史，可稍后用 `/sklandimport` 重试。

**终末地同步失败时**：若本次已成功验证绑定，拉取抽卡记录时发生接口或授权错误，分析命令会只读展示所选角色已有的本地历史。每页均标注「未更新」，不再联网补充卡池资料，部分 UP 信息可能未知。登录或选角失败不会回退；没有本地记录时仍提示失败。`/sklandimport` 和登录后的自动导入不会把历史数据当作同步成功。

### 集成战略战绩

主题可填 `当前`、`傀影`、`水月`、`萨米`、`萨卡兹`、`界园` 或 `黑流树海`。不带参数时查询当前主题最近战绩。每页 5 条，编号从 1 开始，按本次接口响应顺序排列。最近和收藏列表独立编号，查询不会修改收藏。

- `/sklandrogue 界园 页2`：查看最近第 6 至 10 条。
- `/sklandrogue 界园 6`：查看最近第 6 局的阵容、收藏品与作战数据。
- `/sklandrogue 当前 收藏`、`/sklandrogue 当前 收藏页2`：查看收藏列表。
- `/sklandrogue 水月 收藏1`：查看水月主题第 1 条收藏。临时选角请在操作后追加角色码，例如 `/sklandrogue 当前 最近 1:arknights:55:1:55`。

### 战争回响

- `/sklandefwar` 查看当前赛季和轮换；`/sklandefwar -1` 回溯上一赛季，`-2` 回溯两个赛季。回溯按开始时间排序，不假设赛季 ID 连续。
- `/sklandefwar 19 7` 指定赛季 ID 和轮换 ID（示例，实际以接口为准），不是列表序号。当前赛季的指定轮换也可写作 `/sklandefwar 当前 7`。
- `/sklandefwar 当前 当前 1:endfield:66:2:12` 临时选角，请替换为自己的角色码。每组只展示已通关的最高难度。高阶荣勋同时计入低阶达成数。

### 4. 自动签到

手动签到不带参数时仍为当前账号的全部角色签到，不受抽卡默认角色影响。要只签到一个角色，在私聊 `/sklandcard` 复制完整角色码，例如 `/sklandsign 1:endfield:66:2:12`。用 `/sklandstatus 1:endfield:66:2:12` 只读取该角色今天的本地记录，不联网。账号内还有角色没有今日记录时，汇总标为「部分记录」，不代表全员已签到。

插件默认每天凌晨 1:00 为所有绑定账号签到，不受当前账号和默认角色限制。群汇总按账号数统计。可通过配置项调整：

| 配置项 | 默认值 | 说明 |
|--------|--------|------|
| `auto_sign_enabled` | `true` | 自动签到开关 |
| `auto_sign_hour` | `1` | 签到时间（0-23） |
| `auto_sign_delay` | `10` | 随机延迟秒数 |
| `show_player_name` | `true` | 显示玩家昵称 |
| `max_users` | `0` | 最大绑定用户数，0 为无限；已有配置保持原值 |
| `github_proxy_url` | 空 | 公开卡池数据的代理前缀，默认依次尝试内置镜像和原站 |
| `auto_download_assets` | `true` | 抽卡图是否加载在线图片，不影响卡池数据下载 |

### 5. 群签到通知

在群内发送 `/sklandgroup` 可开启/关闭该群的自动签到结果通知。通知只包含当前平台实例的汇总，不是群成员统计。`/sklandstatus` 不会主动签到，暂无记录不代表游戏端未签到。

## 升级与存储

- 升级前备份 AstrBot 的插件 KV 和插件数据目录。依赖宿主提供插件 KV、平台实例 ID 和 `StarTools.get_data_dir`。不要在新旧版本之间交替写入同一份数据。
- 旧绑定和群订阅按原会话来源识别平台，写入时更新为平台实例与用户或群 ID 的组合键。来源不明或来自群聊的旧账号记录保留但停用，请私聊重新绑定。
- v2.2.0 将已有单账号映射为编号 1，首次写入时升级 KV。若旧授权失效，无法确认归属的旧账号会保留并标记为「身份未核实」，请核对后按编号解绑。回退旧版时请恢复升级前的 KV 备份。
- 抽卡历史按平台用户、游戏、游戏 UID、服务器与角色隔离，保存在 `data/plugin_data/astrbot_plugin_sklandv2/gacha.sqlite3`。解绑仅移除指定账号和关联默认值，停止其后续自动签到，不删除历史。
- 旧版抽卡 KV 缺失可靠的角色归属或抽取位置，不直接混入新库，也不删除。升级后请执行一次 `/sklandimport`，官方接口已不可见的记录无法通过同步恢复。

## 安装

```bash
cd /path/to/astrbot/plugins
git clone https://github.com/qihang518887/astrbot_plugin_sklandv2.git
```

首次使用需安装 Playwright 浏览器：

```bash
playwright install chromium
```

## 依赖

- httpx >= 0.25.0
- pycryptodome >= 3.19.0
- apscheduler >= 3.10.0, < 4
- qrcode[pil] >= 7.4.0
- playwright >= 1.40.0
- jinja2 >= 3.1.0
- pydantic >= 2.0.0, < 3

## 离线验证

在已具备插件依赖的环境中，从插件目录执行 `python -B -m unittest discover -s tests -v`。设置进程环境变量 `SKLAND_SCREENSHOT_TEST=1` 可增加真实无头 Chromium 截图验证，要求浏览器已安装且临时目录可写。测试使用模拟宿主、模拟接口和临时数据库，不需要真实账号。

如需验证真实宿主兼容性，在已具备 AstrBot 及插件依赖的环境中单独运行 `python -B tests/host_smoke.py`。使用源码时将 AstrBot 仓库根目录放入当前进程的 `PYTHONPATH`。脚本在临时目录内验证插件加载、命令路由、KV 持久化、热重载、通知和卸载；平台发送端为本地替身，不会向真实用户发消息。

## 数据来源

- 卡池元数据（gachaRuleType、开放时间）：[ArknightsGameResource](https://github.com/yuanyan3060/ArknightsGameResource)
- UP角色详情：[PRTS Wiki](https://weedy.prts.wiki/gacha_table.json)
- 抽卡记录：森空岛 Skland API
- 终末地角色头像：[BeyondUID](https://lulush.microgg.cn/BeyondUID)

## 致谢

- [nonebot-plugin-skland](https://github.com/FrostN0v0/nonebot-plugin-skland) — 原始实现；终末地抽卡与战争回响模型基于上游 `9198763`，适配 Pydantic v2 与 AstrBot，原许可见 [LICENSE.nonebot-plugin-skland](LICENSE.nonebot-plugin-skland)。
- [AstrBot](https://github.com/Soulter/AstrBot) — 机器人框架

## 许可

MIT License
