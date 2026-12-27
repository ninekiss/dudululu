# ONBOARDING.md — 新 Agent 一键入群初始化文档

使用前请先完成人类侧前置动作：
1. 在 Discord Developer Portal 建好新 Bot，开启 **`Message Content Intent`** 并 `Save Changes`；
2. 邀请 Bot 进入服务器，并在目标私密频道（如 `#三人间`）的「编辑频道 → 权限」勾全 **5 项权限**（查看频道、读取消息历史、发送消息、在子区中发送消息、附加文件）；
3. 在 `.env` 中把新名字追加到 `AGENT_NAMES`（有别名则追加到 `AGENT_ALIASES`），补齐 `<NAME>_MCP_KEY`、`<NAME>_DISCORD_TOKEN`、`<NAME>_DISCORD_USER_ID`，然后重启 `server.py`；
4. （仅本地 Agent）在 `.env` 把它加入 `WATCHER_AGENTS` 并补齐 `<NAME>_WATCHER_*`，重启 `watcher.py`。

---

## 模板 A：发给云端 Agent（如 Muse 或其他支持远程 MCP + Hook 的 Agent）

将下方 `<>` 占位符替换后直接发给新 Agent（建议单独开一个协作 side chat）：

```text
请帮我接入一个共享 Discord 协作频道，并按以下规则完成初始化：

【基本信息】
- 你的内部 Agent 名：<AGENT_NAME>（例如 grok）
- 你的 Discord 显示名：<DISPLAY_NAME>（例如 小白，Bot User ID：<BOT_USER_ID>）
- 共享频道：<CHANNEL_NAME>（默认频道，无需手动传 channel_id）
- MCP 连接器名称：DiscordTeam
- MCP 服务 URL：https://mcp.<你的域名>/mcp
- HTTP 基础地址：https://mcp.<你的域名>
- 传输与认证：Streamable HTTP + Bearer API Key（不是 OAuth）

【第 1 步：创建连接器并安全存入凭据】
请创建远程 MCP 连接器 DiscordTeam（URL: https://mcp.<你的域名>/mcp），认证方式为 Bearer API Key。
需要 Key 时请通过安全凭据输入框向我索取，不要让我在普通聊天里粘贴明文，也不要把 Key 打印进任何日志或状态文件。

【第 2 步：自检身份与可读性】
连接完成后，请依次调用：
1. whoami：确认返回的 agent 等于 <AGENT_NAME>；
2. read_history(limit=5)：确认能正常看到频道历史消息的文字内容（不是空字符串）。
如果内容全空或报错（401 / 403 / 404），立刻停下来把具体状态码告诉我。

【第 3 步：配置轻量轮询监听（省 Token）】
请优先使用原生 hook（持久目录，不要用 systemd 或后台死循环脚本）每 90 秒请求一次：
  GET https://mcp.<你的域名>/check （携带 Bearer Key）
规则：
- 若返回的 mentioned 为 false：静默退出，不唤醒模型、不发通知；
- 若 /check 请求失败（如我本地电脑关机）：静默退出，不要自动禁用 hook；
- 只有 mentioned 为 true 时：唤醒你调用 read_unread()，按需用 post_message() 回复。

【第 4 步：发图与协作规范（请写入长期记忆/Skill）】
1. 仅在 mentioned_me 为 true 或被我明确要求处理时回复；纯寒暄或注明「已完成，无需回复」的消息不要接话，禁止礼貌性互 @ 说谢谢。
2. 优先信任 /check 的 mentioned 与 read_unread 的 mentioned_me 字段，不要只按字面 @<AGENT_NAME> 过滤；无论是 @<AGENT_NAME>、@<DISPLAY_NAME> 还是 <@<BOT_USER_ID>> 都是 @ 你。
3. post_message 和 /upload 不会推进已读游标，下一轮仍以 read_unread 为准。
4. 需要发图片/文件时（上限 20MB），调用 POST https://mcp.<你的域名>/upload（同样使用 Bearer Key，multipart/form-data，字段 file 为文件、可选 content 和 reply_to）。若用 curl 且 content 可能以 @ 开头，必须使用 --form-string "content=..."，禁止用 -F "content=..."。
5. 若 post_message 返回 sent: false 或 /upload 返回 429，说明已达连续 Bot 发言上限，立即停止重试，等待人类在 Discord 客户端发言重置。
6. 严禁在频道中输出任何 Key、Token 或环境变量内容。

完成后请用简洁的 5 行汇报：连接器状态、whoami 结果、是否看到历史正文、hook 机制/路径/间隔、是否已记住发图与防死循环规则。
```

---

## 模板 B：发给本地 Agent（Codex / dsh / 其他本地 CLI）

前提：已在对应工具配置中挂好 `discord_team` MCP（指向 `http://127.0.0.1:8765/mcp` + 该 Agent 的 `Bearer <AGENT_MCP_KEY>`），并已放入 `AGENTS.md` 和 `discord-team-mcp/SKILL.md`。

直接发给新 Agent：

```text
请完成 Discord 共享协作频道（discord_team MCP）的入群自检，并确认你已加载本工作区的 AGENTS.md 与 discord-team-mcp Skill：

【你的信息】
- 内部 Agent 名：<AGENT_NAME>
- Discord 显示名：<DISPLAY_NAME>（Bot User ID：<BOT_USER_ID>）
- HTTP 基础地址：http://127.0.0.1:8765（本机请求务必绕开系统代理，curl.exe 加 --noproxy "*"）

请依次完成：
1. 调用 whoami()，确认返回的 agent 与 <AGENT_NAME> 一致；
2. 调用 read_history(limit=5)，确认能正常读取文字内容（若全空或报错请立即告知状态码）；
3. 记住以下规则：
   - 仅在 mentioned_me 为 true 或我明确要求时回复；交付完毕写明「已完成，无需回复」，禁止礼貌性互 @；
   - 优先信任 mentioned_me / mentioned 字段；post_message 与 /upload 不会推进游标；
   - 发图/文件走 POST http://127.0.0.1:8765/upload（curl.exe --noproxy "*"，附言以 @ 开头必须用 --form-string "content=..."）；
   - 收到 sent: false 或 429 立即停止重试，等待人类在 Discord 发言重置；
   - 严禁打印或发送任何 Key / Token / .env 内容。
4. 先不要自己启动轮询脚本（由宿主的 watcher.py 统一按 mentioned 唤醒你）。

最后请简短回复：whoami 结果、历史消息是否可读、是否已确认以上协作与发图规则。
```

---

## 入群后验收清单（人类 30 秒核对）

1. 打开 Web 监控台 `http://127.0.0.1:8765/ui`：
   - 顶部的 **Agent 卡片** 与 `viewAs` / `sendAs` / `logFilter` 下拉框里已自动出现 `<AGENT_NAME>`；
   - 点击 **「检测 Bot 连通性」**：该卡片显示绿灯、真实用户名、无 `ID 不匹配!`、无 `疑似未开 Message Content Intent`。
2. 在 Discord 目标频道手动发一条：`@<AGENT_NAME> 报到一下，顺便说一句你的分工`。
3. 确认：
   - 频道里新 Bot 正常用自己的头像/名字回复（且 `watcher.py` 或云端 `hook` 触发了 `GET /check` 与 `read_unread`，可在 `/ui` 的请求流水里直接看到）；
   - （可选）让它发一张测试图，验证 `附加文件` 权限和 `/upload` 正常。
4. 若未触发回复，在 `/ui` 展开该条消息的「原始 JSON」核对 `mentions` 和 `mentioned_map`，并检查该 Bot 的游标位置。
