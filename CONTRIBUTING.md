# 参与森空岛助手开发

[项目首页](README.md) · [用户命令与配置](docs/guide.md) · [问题反馈](https://github.com/qihang518887/astrbot_plugin_sklandv2/issues)

**不需要真实账号就能参与开发。** 从一条命令、一份模拟响应和一条失败断言开始。修复后同时检查截图正常和只能返回文字两种情况。

## 先跑一个用例

在插件仓库根目录、具备 [项目依赖](requirements.txt) 的独立 Python 环境中执行：

```bash
python -B -X utf8 -m unittest discover -s tests -k rogue -v
```

这组用例涵盖六个集成战略主题、列表与单局、收藏和生涯。默认跳过依赖真实浏览器的测试；想验证图片，请看下方的完整验收步骤。普通单元测试使用模拟宿主、模拟网络和临时数据，不要指向正在运行的机器人目录。

## 从哪里改

| 场景 | 入口与职责 |
|---|---|
| 命令与生命周期 | [main.py](main.py)：`SklandPluginV2`、`@filter.command`、帮助、定时任务和卸载。配置面板见 [_conf_schema.json](_conf_schema.json) |
| 登录、账号与选角 | [skland_api.py](skland_api.py) 负责请求与认证；[accounts.py](accounts.py) 管理绑定；[roles.py](roles.py) 处理角色选择；[exception.py](exception.py) 定义业务异常 |
| 双游戏档案 | [cards.py](cards.py) 构建卡片；[card_cache.py](card_cache.py) 处理方舟档案复用；[render.py](render.py) 与 [templates](templates/) 负责图片 |
| 干员和游戏资料 | [roster.py](roster.py) 解析筛选和排序；[catalog.py](catalog.py) 匹配公开目录；[data_source.py](data_source.py) 加载与刷新资源 |
| 方舟玩法 | [rogue.py](rogue.py) 集成战略、[garrison.py](garrison.py) 卫戍与归档、[channel.py](channel.py) 本人私聊动态 |
| 抽卡同步与展示 | [gacha_sync.py](gacha_sync.py) 同步与历史、[gacha_range.py](gacha_range.py) 选池、[gacha_view.py](gacha_view.py) 分组与资料补全、[ef_records.py](ef_records.py) 终末地记录、[ef_pages.py](ef_pages.py) 分页 |
| 战争回响 | [war.py](war.py) 编排查询和展示；[war_echoes.py](schemas/endfield/war_echoes.py) 处理赛季、轮换与评级 |

### 示例：给战争回响增加一个字段

1. 在 [命令测试](tests/test_commands.py) 的 `war_fixture` 构造字段，分别覆盖真实零值和缺失。先跑 `-k efwar`，确认断言能复现问题。
2. 对照接口模型，判断字段属于赛季、轮换、关卡组还是单个难度。在对应模型中保留缺失语义，不要在模板里猜测默认值。
3. 在 `war.report` 生成展示内容。检查文字、渲染输入与真实 PNG；若只是新增字段，不必新增命令或网络请求。
4. 更新[战争回响说明](docs/guide.md#战争回响)。若改动了参数，再补 [宿主路由测试](tests/host_smoke.py)。

## 修改前要了解的边界

### 身份和隐私

- 平台用户、森空岛账号、游戏角色和区服是不同维度。账号编号不是 UID，临时选角不能更改默认角色。复用现有选角逻辑，不接受任意外部 UID 查询。
- 参考 `skland_garrison`：取数后、写入前和发送前分别确认绑定；批量发送还要在续页渲染前复查。解绑或重新绑定后，不继续发送旧请求的结果。
- 凭证和频道授权不要写入日志、异常消息、测试快照或公共资料缓存。排障请使用虚构角色、模拟响应和脱敏截图。不要提交数据库、二维码、宿主 KV、真实请求头或完整请求 URL。

### 同步与统计

- 终末地**六类请求、七类展示**：武器数据在展示时拆成普通与重构。分类可并发，同类游标必须顺序推进。同一实例共享 3 个分类请求名额；任一分类失败时取消同角色其余分类，不能把部分成功当完整历史入库。
- 游标取原始页末序号，非空末页也要验证推进。赠礼和武器箱不计抽数。角色记录必须有抽取类型与免费标记，只有旧武器格式允许缺事件类型。跨页重叠可去重，同秒不同序号不能合并为一抽。
- 旧期次仅在卡池和物品 ID 均匹配时补缺。不覆盖已有期次、星级、名称或免费标记。先算完整历史，再选池和分页。统计规则见[用户手册](docs/guide.md#抽卡分析)，实现见[七类展示模型](schemas/endfield/gacha/view.py)。
- 插件重载时，停止排队与拉取中的同步任务，等待已开始的历史写入结束再关闭连接。修改存储前先设计兼容和恢复路径；解绑不等于清空历史。

## 完整验收

| 验证目标 | 对应用例 |
|---|---|
| 参数、权限、绑定变更、业务图文 | [test_commands.py](tests/test_commands.py) |
| 图片渲染与异常 | [test_render.py](tests/test_render.py) |
| 公开资料和缓存 | [test_resources.py](tests/test_resources.py) |
| 同步、历史与并发 | [test_sync.py](tests/test_sync.py) |
| 真实 AstrBot 加载、命令、KV、重载、通知与卸载 | [host_smoke.py](tests/host_smoke.py) |

**离线回归**：在插件根目录执行。`unittest` 的 `skipped` 表示未执行，不等同于截图验证通过。

```bash
python -B -X utf8 -m unittest discover -s tests -q
```

**真实截图与隔离宿主**：需要已安装的 Chromium、可写的临时目录，以及可导入 AstrBot 的 Python 环境。下面两组命令任选一组。使用已安装的 AstrBot 包时，省略 `PYTHONPATH` 设置；使用源码时替换为包含 `astrbot/` 的仓库根目录。

```bash
# Linux / macOS
SKLAND_SCREENSHOT_TEST=1 python -B -X utf8 -m unittest discover -s tests -q
PYTHONPATH=/path/to/AstrBot python -B -X utf8 tests/host_smoke.py
```

```powershell
# Windows PowerShell，在单独的终端会话内执行
$env:SKLAND_SCREENSHOT_TEST = '1'
python -B -X utf8 -m unittest discover -s tests -q
$env:PYTHONPATH = 'D:\path\to\AstrBot'
python -B -X utf8 tests/host_smoke.py
```

宿主测试在临时目录中使用真实插件管理和路由，平台发送端是本地替身。它不能证明线上游戏接口、群消息权限或特定适配器的多消息投递正常。

## 提交前

- 用一个可复现的问题说明改动。列出命令、预期与实际行为、Python / AstrBot / 插件版本和适配器；不要提供凭证或真实账号数据。
- 在已有 Ruff 的环境中检查改动文件，例如 `ruff check --no-cache main.py war.py tests`。运行 `git diff --check`，暂存后检查 `git diff --cached --check` 和文件清单。
- 新增或调整命令时，同步 `HELP`、[命令表](docs/guide.md#命令一览) 与宿主路由测试；配置变动同步面板和默认值说明。发布版本时核对 [metadata.yaml](metadata.yaml) 与 `@register` 的版本号。
- PR 写清测试结果、跳过项、升级影响和回退方式。纯文档修改不需要更改插件版本。移植上游代码请标明来源并保留[许可](LICENSE.nonebot-plugin-skland)。
