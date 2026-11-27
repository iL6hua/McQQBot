# McQQBot 设计说明

本文说明插件为什么这样分层、发送策略如何取舍，以及协议实现的边界。协议事实均来自
[QQ 机器人官方文档 API v2](https://bot.q.qq.com/wiki/develop/api-v2/)。

## 目标与非目标

**目标**

- 在 MCDReforged 管理的 Minecraft 服务器与 QQ 群之间做**双向文本互通**；
- 在官方群机器人的配额、被动窗口、内容审核限制下尽可能可靠地送达；
- 任何网络抖动都不阻塞 Minecraft 的 tick 或 MCDR 的事件线程；
- 配置可校验、可热重载，错误信息能直接指导排查。

**非目标**

- 不实现 QQ 频道（Guild）、C2C 私聊、群管理、富媒体上传；
- 不做 QQ 账号与游戏账号的强绑定（仅提供 openid 别名映射）；
- 不绕过平台的内容审核与频控。

## 线程模型

| 线程 | 来源 | 职责 | 约束 |
| --- | --- | --- | --- |
| MCDR 任务执行器 | MCDR | 派发 `on_user_info`、命令回调、执行 `tellraw` | 不能阻塞；单任务超过看门狗阈值会被判定卡死 |
| `McQQBot-Gateway` | 插件 | 读取 WebSocket、解析事件、去重、投递到游戏 | 只做轻量工作；投递通过 `schedule_task` 回到执行器 |
| `McQQBot-Sender` | 插件 | 限速、被动/主动选择、HTTP 发送、重试 | 可以阻塞；唯一修改发送计数的线程 |
| `McQQBot-Heartbeat` | 插件 | 按 Hello 下发的间隔发送 `op 1` | 未收到 ACK 时主动断开触发重连 |
| `McQQBot-Verify` | 插件 | 启动时调用 `/users/@me` 校验凭据 | 一次性 |
| 各命令后台线程 | 插件 | `reload` / `reconnect` 的重活 | 避免在命令回调里 join 网络线程 |

关键点：`ServerInterface` 的文档只承诺“任务执行器线程是某些 API 所需的线程”，因此插件不假设跨线程调用安全。
所有从网关线程发起的游戏操作都经过：

```python
if server.is_on_executor_thread():
    callback()
else:
    server.schedule_task(callback)
```

## 消息流

### 游戏 → QQ

1. MCDR 解析玩家聊天，派发 `on_user_info`，`info.content` 是**纯消息本体**（不含 `<player>` 前缀），`info.player` 是玩家名；
2. 插件过滤 `!!` 开头的 MCDR 命令；
3. `Bridge.on_mc_chat` 清洗文本（去控制字符、`§`、压缩空白、限长）、应用 `ignore_prefixes` / `block_patterns`；
4. 按群渲染 `mc_chat_template`，替换链接（`allow_urls=false` 时）；
5. 入有界队列；满了丢最旧的一条并计数；
6. 发送线程按群做限速、被动/主动选择、重试；
7. 成功后更新 `last_sent` 与统计。

### QQ → 游戏

1. 网关收到 `GROUP_AT_MESSAGE_CREATE`（@机器人）或 `GROUP_MESSAGE_CREATE`（群主开启全量消息）；
2. `GroupMessage.from_event` 解析 `id`、`group_openid`、`author.member_openid`、`member_nickname`、`member_role`、`timestamp`、`attachments`；
3. 忽略机器人消息、重复消息、未配置群；
4. 用该消息的 `id` 打开/刷新被动窗口（60 分钟内、最多 5 条）；
5. 去掉 @ 占位符、清洗、限长，附件转成 `[图片]` 等占位；
6. 以 `#` 开头则进入命令分发，否则构造 `tellraw` 分量投递到游戏；
7. 游戏内的 `[QQ] <昵称> 内容` 带悬浮信息（群 openid 尾部、发送者 openid、时间）。

## 网关状态机

```text
        ┌──────────── stop ────────────┐
        ▼                              │
   [获取 /gateway] ──失败──> 退避重试 ──┘
        │
        ▼
   [连接 wss] ──Hello(op10)──> [Identify(op2)] ──READY──> [已连接]
        │                              │                     │
        │                              └──4006/4007/op9──> 重新 Identify
        │                                                    │
        └──断线/心跳超时/op7──────────────────────────────> [Resume(op6)]
                                                             │
                                                             └──RESUMED──> [已连接]
```

- **心跳**：`op 1` 的 `d` 使用最近事件的 `s`（首次为 `null`）；服务端 `op 11` 为 ACK。两倍 `heartbeat_interval` 没收到 ACK 视为僵死连接，主动关闭以触发重连。
- **退避**：`1 → 2 → 4 → … → reconnect_max_seconds`，每次加 0–0.5 秒抖动；READY/RESUMED 后重置。
- **会话**：`session_id` 与 `seq` 只在内存中；`op 9` 会清空，之后重新 Identify。
- **致命关闭码**：`4914`（已下架）、`4915`（已封禁）不再重连，只记录错误。
- **握手 401**：刷新 access_token 后重试，不把错误 token 缓存到下一轮。

## 发送策略

```text
send(group, content):
    if reply_mode == passive:
        window = valid_window(group) or drop
        return send_passive(window)
    if reply_mode == active:
        return send_active(group)
    # auto
    window = valid_window(group)
    if window:
        result = send_passive(window)
        if result == sent:     return True
        if result == failed:   return False
        # expired → 继续走主动
    return send_active(group)
```

### 被动窗口

- `msg_id` = 触发事件的 `d.id`，窗口从收到事件时刻起算；
- 每次被动回复使用 `msg_seq = 已用次数 + 1`，同一 `msg_id` 下不可重复；
- 官方限制：60 分钟、5 条（群主/管理员 50 条）；配置默认 3540 秒 / 5 条；
- 发送前检查 `sent < passive_max_replies` 且未过期；过期/次数用尽时清除窗口；
- 平台返回 `304103/40034005/40034024/304027/40034128` → 视为窗口失效，`auto` 模式转主动消息。

### 主动消息

- 发送前先向 `StateStore.take_active(group, limit)` 申请配额；`limit=0` 直接拒绝；
- 配额按 `(本地日期, 群)` 记账并写入 `state.json`，重启后保留；
- 平台返回 `40034100/40034105` → **退回配额并当天封禁该群的主动消息**，后续只等被动窗口；
- 其他失败 → 退回配额，避免网络抖动吃掉每日额度；
- 发送成功 → `mark_sent`；同群两条消息之间至少间隔 `min_interval_seconds`；
- 人工审核（`304023/304024`）按已受理处理，不重试，避免重复。

### 重试与错误分类

| 类别 | 错误码示例 | 行为 |
| --- | --- | --- |
| 被动窗口失效 | `304103` `40034005` `40034128` | 关闭窗口，`auto` 模式转主动 |
| 主动消息被拒 | `40034100` `40034105` | 退配额、当天停用该群主动消息 |
| 内容审核/超长/URL | `40034006` `1100101` `40054010` `40054007` | 记日志丢弃，不重试 |
| 频控 | `429` `1100100` `1100308` | 指数退避重试，最多 3 次 |
| 重复 | `40054005` | 视为成功 |
| 机器人不在群/未连接 | `40034101` `40054003` `304018` | 记日志；提示重新拉群/重连 |
| 网络异常 | — | 退避重试，最多 3 次，最后退配额 |

日志对同一 `(群, 错误码)` 做 5 分钟节流，避免配额耗尽时刷屏。

### 去重、合并、限速

- **去重**：`OrderedDict` 保存最近 10 分钟、最多 2048 条消息 ID；平台重复投递只处理一次。
- **合并**：`merge_window_seconds > 0` 时，发送线程在窗口内收集同群聊天，用换行合并为一条消息，节省被动次数/主动配额；命令回复不参与合并。
- **限速**：发送线程按群等待 `min_interval_seconds`；命令回复和通知也走同一条队列。

## 安全边界

- **命令注入**：`#cmd` 仅管理员可用且默认关闭；去掉前导 `/`，拒绝换行/`\r`、长度 > 256；执行前记录 openid 审计日志。
- **JSON 注入**：`tellraw` 由 `json.dumps` 生成；玩家/群昵称中的引号、反斜杠、换行都会被转义，不能突破文本节点。
- **格式符注入**：QQ → 游戏前去掉 `§`，避免伪造颜色/混淆文本。
- **配置校验**：未知字段、类型错误、非法正则、非法枚举在启动时阻止机器人启动，并给出字段路径。
- **密钥**：支持环境变量覆盖；日志不打印 secret/token。

## 测试策略

- **HTTP**：`FakeSession` 按顺序返回 token / 业务响应，覆盖 token 缓存、刷新、401 重试、错误码映射、URL 编码。
- **WebSocket**：`FakeWebSocket` 模拟 Hello → READY → 事件 → 超时，验证 Identify 报文、回调分发、停止流程；另有 401 握手刷新测试。
- **Bridge**：`FakeSender` + 假时钟覆盖被动/主动选择、配额耗尽、窗口过期、频控重试、内容拒绝、去重、命令权限、附件占位、队列溢出。
- **配置/状态**：字段路径错误、环境变量覆盖、每日滚动、损坏状态文件、持久化重载。
- `mcdreforged` 在开发依赖中，测试会用它校验 `mcdreforged.plugin.json` 的 schema。

## 扩展点

- **新增发送内容类型**：在 `Bridge._deliver` 之前扩展 `Outgoing`，把富媒体 ID 一并带给客户端；
- **新增事件**：`GatewayClient` 已把 `t` 与 `d` 原样交给 `Bridge.on_qq_event`，可在此接入 `GROUP_ADD_ROBOT`、`GROUP_DEL_ROBOT` 之外的群事件；
- **多实例/多机器人**：`QQApi`、`GatewayClient`、`Bridge` 都不依赖全局状态，可以按群拆分多个实例；
- **不同群不同模板**：把 `mc_chat_template` 从全局移到「群 → 模板」映射即可。
