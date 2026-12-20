# 更新记录

## 0.2.13 (2026-12-20)

### 修复

- 兼容 Minecraft 26.3+（含 26.4.1）系统消息日志的 `System chat: ` 前缀：
  - 为 `vanilla_handler` 注册兼容处理器，让 MCDR 重新识别带前缀的玩家聊天，
    游戏内 `!!` 命令等 MCDR 事件与命令也能正常触发。
  - 使用 Styled Chat 等聊天格式模组时，玩家聊天会以系统消息写入日志，MCDR
    不再触发 `on_user_info`；插件现在从 `on_info` 兜底识别并转发到 QQ。
  - 带前缀的成就/挑战/目标、玩家死亡、命名生物死亡通知恢复正常解析。
  - 兼容未签名聊天的 `[Not Secure] ` 前缀。
  - 转发到 QQ 的服务器输出不再携带 `System chat: ` 前缀。

## 0.2.12 (2026-12-10)

- 新增 `commands.server_executor`：`auto`（默认）/ `rcon` / `stdin`。
- `#cmd` / `!!mcqq cmd` 的普通服务器命令优先通过 RCON 执行并直接获取返回；RCON 不可用时 `auto` 回退 stdin。
- `!!` 开头命令继续走 MCDR 命令系统，兼容 `!!pb`、`!!MCDR`、`!!mcqq`。

## 0.2.11 (2026-11-29)

### 新增

- 游戏内新增 `!!mcqq cmd <命令1> / <命令2>`：与 QQ `#cmd` 相同，在服务端控制台执行命令，结果回到游戏内。

### 改进

- `#cmd` 与 `!!mcqq cmd` 支持混合执行：
  - `!!` 开头（如 `!!pb list`）交给 MCDR 命令系统；
  - 其他内容（如 `time set day`）作为服务器控制台命令。
- `!!mcqq mcdr` 改为和 `!!mcqq cmd` 一样，以 **owner 权限**执行，结果回到调用者；入口仍需 admin 3。
- 命令结果不再显示 `返回` 前缀：
  - 多条命令的结果之间空一行；
  - 同一条命令的多行输出保持连续换行；
  - QQ 与游戏内格式一致。
- MCDR 命令会同时捕获 `source.reply` 和插件日志（如 PB 的 `[PB]` 输出）。
- MCDR-only 批次不再混入等待期间的服务器日志，并过滤 `tellraw` 产生的 `No player was found` 诊断行。

### 修复

- 发送队列对命令结果再次 `normalize`，导致换行被压成空格的问题。

## 0.2.10 (2026-11-28)

- `#cmd` 执行服务器命令后，会收集服务器日志输出并回传 QQ；批量命令合并为一条回复，命令和返回内容都用 ` / ` 分隔。
- 输出收集采用 0.8 秒静默窗口，最长等待 5 秒；没有返回时提示“未收到服务器返回内容”。

## 0.2.9 (2026-11-28)

- 修复服务端已关闭、但 MCDR/QQ 网关仍在运行时，插件继续向服务端发送
  `tellraw`，触发 MCDR「服务端已关闭，不能向其标准输入流输入命令」警告的问题。
- 服务端未运行时直接丢弃发往游戏的消息，并捕获发送异常；服务端恢复后新消息正常。

## 0.2.8 (2026-11-28)

- @机器人 时普通内容不再自动转发，需使用 `#send <消息>`。
- 支持 `@机器人 #help` / `@机器人#help` 这类“@ 后跟命令”的写法，命令会正常执行；全量模式下也会识别对机器人的 @。


## 0.2.7 (2026-11-28)

- 权限收紧：`!!mcqq members/send/mcdr/reload/reconnect` 统一要求 MCDR
  权限 3（admin）；`!!mcqq` 与 `!!mcqq status` 保持公开。
- `!!mcqq mcdr` 仍以执行者自身权限运行，不会提权。

## 0.2.6 (2026-11-28)

- 新增游戏内/控制台命令 `!!mcqq mcdr <MCDR命令>`：以执行者自身权限运行
  MCDR 命令，支持省略 `!!` 前缀，不提升权限。
- 禁止通过 `!!mcqq mcdr` 递归执行自身；QQ 侧 `#mcdr` 保持不变。

## 0.2.5 (2026-11-27)

- 新增 `#mcdr <MCDR命令>`：通过 MCDR 命令系统执行 `!!` 命令（`!!` 可省略），
  命令回复转发回 QQ。
- 新增 `commands.allow_mcdr_command`（默认 `false`），仅限管理员，以 MCDR
  owner 权限执行；`#cmd` 仍然只走服务器控制台。

## 0.2.4 (2026-11-27)

- 新增 `notify.entity_names` 配置：可在 `config.json` 覆盖内置生物中文名，
  支持 `class_xxx` / `minecraft:pig` / `pig` / `PigEntity` 等键，
  保存后 `!!mcqq reload` 生效，无需重新打包。

## 0.2.3 (2026-11-27)

- 命名实体死亡改为显示中文生物名与死亡原因，例如
  `[Minecraft] 猪「Bessie」 被 Steve 杀死`，不再输出原始
  `Bessie was slain by Steve`。
- 玩家死亡也翻译成中文，例如 `[Minecraft] Steve 被 Alex 用矛刺死`。
- 新增 1.21.11 实体中文名映射（Yarn intermediary + 官方 zh_cn 语言文件）；
  未知实体回退为“未知生物”。
- 成就/挑战/目标通知保持原格式不变。

## 0.2.2 (2026-11-27)

- 新增 `notify.player_deaths`：转发玩家死亡，包括 PvP（如
  `Steve was speared by Alex`）、怪物击杀、摔落/溺水/岩浆等环境死亡。
- 玩家死亡与命名实体死亡、成就转发共用通知队列，默认关闭。

## 0.2.1 (2026-11-27)

- 许可证从 CC BY-NC-SA 4.0 改为 **GPL-3.0-only**：允许商业使用，
  但分发/修改版必须提供完整源代码并继续使用 GPL-3.0；README、
  NOTICE、插件元数据与徽章同步更新。

## 0.2.0 (2026-11-27)

- 新增 `notify.advancements`：转发玩家达成进度/完成挑战/达成目标。
- 新增 `notify.named_entity_deaths`：转发命名生物（宠物、命名牌生物）死亡，
  例如 `Named entity ... died: Bessie was slain by Steve` → `[Minecraft] Bessie was slain by Steve`。
- 两类事件从 MCDR `on_info` 解析，只处理服务器英文日志，默认关闭。

## 0.1.9 (2026-11-27)

- README 增加 Python / Minecraft / MCDReforged / License 徽章，Python 要求
  标注为 3.11+。
- 许可证由 MIT 改为 **CC BY-NC-SA 4.0**：禁止商业使用、必须署名、
  衍生作品需以相同许可证共享并提供对应源代码；新增 `NOTICE` 文件，
  插件元数据同步更新。

## 0.1.8 (2026-11-27)

- 玩家加入通知支持地域：`[Minecraft] Steve 加入了游戏，来自：中国广东东莞`。
- 新增 `geo` 配置（`enabled` / `api_url` / `timeout` / `cache_seconds`）；
  默认关闭，开启后仅对公网 IP 查询，本机/局域网直接显示“本机/局域网”。
- 地域查询在后台线程执行并带缓存，接口失败显示“未知”，不会阻塞服务端。

## 0.1.7 (2026-11-27)

- `#cmd` 单次批量上限从 10 条提升到 20 条；总长度仍受 `bridge.max_mc_length`
  限制，超限仍整批拒绝。

## 0.1.6 (2026-11-27)

- `#cmd` 支持批量执行：`#cmd 命令1 / 命令2 / ...`，斜杠两侧需要空格，
  单次最多 10 条；URL、`a/b` 不会被误拆，每条命令可带前导 `/`。
- 批量中任意一条超长/非法会整批拒绝；执行时逐条写审计日志。

## 0.1.5 (2026-11-27)

- 新增 `bridge.accept_bot_messages`（默认 `false`）：需要接收其他 QQ 机器人
  消息时设为 `true`，仍不会执行机器人发来的命令，避免机器人互相刷屏/循环。

## 0.1.4 (2026-11-27)

- 移除成员首次出现时打印的 `记录 QQ 成员：...（openid=...）` INFO 日志；
  需要查询时仍可用 QQ 群 `#whoami` 或 MCDR 命令 `!!mcqq members`。

## 0.1.3 (2026-11-27)

- 统一上下线通知的服务器名前缀：玩家加入/离开也使用
  `bridge.server_name`，不再写死 `[服务器]`，与启动/停止通知保持一致。

## 0.1.2 (2026-11-27)

- 新增 QQ 群命令 `#whoami`：回复发送者自己的 `member_openid` 与昵称。
- 新增 MCDR 命令 `!!mcqq members`（权限 2）：列出最近记录到的 QQ 成员
  `openid → 昵称`；`!!mcqq status` 也会显示已记录人数。
- 成员首次出现时在日志打印 `记录 QQ 成员：昵称（openid=...）`，方便填
  `commands.admins` 与 `bridge.member_aliases`。

## 0.1.1 (2026-11-27)

- 修复 QQ → 游戏时 @ 被吞掉：现在按事件 `mentions` 把 `<@openid>` 还原为
  `@昵称`（优先 `member_aliases`，其次群昵称/用户名，最后 openid 尾部），
  `<@all>` 显示为 `@全体成员`。
- `bridge.member_aliases` 同时作用于发送者与被 @ 的成员。

## 0.1.0 (2026-11-27)

首个版本。

- MCDReforged 插件入口：`!!mcqq status / send / reload / reconnect`，配置热重载。
- QQ 官方群机器人 API v2：access_token 自动刷新、WebSocket 网关（Hello/Identify/心跳/Resume/重连）。
- 游戏 → QQ：模板渲染、前缀/正则过滤、链接替换、多条合并、限速、失败重试。
- QQ → 游戏：@ 消息与「接收全量消息」两种事件，昵称清洗、附件占位、`tellraw` 悬浮信息。
- 发送策略：被动窗口优先（60 分钟 / 5 条，可配到 50）、主动消息按天配额记账并持久化、平台拒绝后当天停用。
- 群内命令：`#help`、`#status`、`#cmd`（默认关闭，仅管理员）。
- 安全：JSON 注入防护、控制字符与 `§` 清洗、命令换行/长度校验、密钥环境变量覆盖。
- 测试：118 个 pytest 用例，覆盖 HTTP 报文、网关状态机、限流/配额/去重、命令与配置。
