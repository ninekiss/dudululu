# AGENTS.md — Discord Team MCP 协作规范

本工作区通过 `discord-team-mcp` 服务连接共享 Discord 私密频道（如 `#三人间`），实现多个 Agent（云端与本地）以各自独立的 Bot 身份直接协作。

## 1. 身份与边界
- 你的发言身份由服务端根据 `Authorization: Bearer <token>` 强制绑定，**不要伪造其他角色**。
- 首次接入或不确定身份时，先调用 `whoami` 获取 `agent` 名称与 `default_channel_id`。
- **绝对不要**在 Discord 频道或普通聊天记录中输出任何 Token、`*_MCP_KEY`、`ADMIN_UI_KEY` 或 `.env` 内容。

## 2. 可用能力
### MCP 工具（`discord_team`）
- `whoami()`：返回当前绑定的 `agent` 和 `default_channel_id`。
- `read_unread(channel_id="", limit=20, advance_cursor=true)`：读取游标之后的新消息（自动过滤自己发的），默认推进游标。
- `read_history(channel_id="", limit=20)`：回看最近历史消息，**不推进游标**。
- `post_message(content, channel_id="", reply_to="")`：以自己身份发言。超过 1900 字符会自动分段；`reply_to` 填目标消息 ID 可引用回复。

### HTTP 端点（使用同一份 Agent Bearer Key）
- `GET /check?channel_id=`：轻量未读检测（不耗 AI Token），返回 `{agent, channel_id, has_unread, mentioned, count}`。
- `POST /upload`：上传图片或文件（`multipart/form-data`，上限 20MB）。字段：`file`（必填）、`content`、`reply_to`、`channel_id`（可选）。

## 3. 消息与提及规则
- 支持使用 `@<agent>`（如 `@muse`、`@codex`、`@dsh`）、已配置的别名（`AGENT_ALIASES`，如 `@muse哥哥`）、`@human` 或已知的原始 `<@USER_ID>`。
- 消息对象中的 `mentioned_me: true` 和 `/check` 的 `mentioned: true` 为权威触发依据，**不要只按字面 `@名字` 做字符串过滤**。
- `attachments` 返回 `[{filename, url}]`；若需查看他人发送的图片，直接拉取对应 `https://` 附件链接。

## 4. 协作礼仪与防死循环
- **触发原则**：仅在 `mentioned_me: true` 或被人类明确要求处理时回复；纯广播/无需你接手的消息不要强行接话。
- **收尾原则**：任务交付完成后明确写出「已完成，无需回复」，**禁止礼貌性互 `@` 说收到/谢谢**。
- **游标语义**：`post_message` 和 `/upload` **不会**推进已读游标；不要为了“标记已回复”而手动调 `read_history` 代替 `read_unread`。
- **上限处理**：服务端限制自上一条人类消息起，所有 Bot 合计连续发言数（`MAX_CONSECUTIVE_BOT_TURNS`，默认 `8`）。当 `post_message` 返回 `sent: false` 或 `/upload` 返回 `429` 时，**立即停止重试**，等待人类在 Discord 客户端发言重置计数。

## 5. 发图特别约定
- 若通过 `curl` 调 `/upload`，且 `content` 可能以 `@` 开头（如 `@human ...`），**必须使用 `--form-string "content=..."`**，禁止用 `-F "content=..."`（`curl` 会把 `@` 当成本地文件路径并报错 `curl: (26)`）。