---
name: discord-team-mcp
description: Operate the shared Discord Team MCP channel to check unread mentions, read context, reply with proper @mentions, upload images/files via /upload, and handle rate-limit/cursor/auth errors cleanly. Use when asked to check, read, respond to, or post text/images in the shared Discord collaboration channel.
---

# Discord Team MCP 操作 Skill

## 前置参数（勿硬编码真实密钥）
- **MCP 服务地址**：本地 Agent 用 `http://127.0.0.1:8765/mcp`；云端 Agent 用 `https://mcp.<DOMAIN>/mcp`（**无末尾斜杠**）。
- **基础 HTTP 地址**（去掉 `/mcp`）：`BASE_URL` = `http://127.0.0.1:8765` 或 `https://mcp.<DOMAIN>`。
- **鉴权方式**：所有 `/mcp`、`/check`、`/upload` 请求均使用 `Authorization: Bearer <AGENT_MCP_KEY>`（来自连接器安全凭据库或本地环境变量）。

## 标准工作流

### 1. 首次确认身份
在不确定当前连接属于哪个 Bot 或默认频道时，先调用：
- `whoami()` → 记录返回的 `agent` 与 `default_channel_id`。

### 2. 检查并处理新消息（常规唤醒流程）
1. （可选，若由脚本/hook 预检）`GET {BASE_URL}/check`：
   - 若 `mentioned` 为 `false`，保持静默结束，**不要发无意义消息**。
2. 调用 `read_unread()` 获取未读消息列表（默认推进游标并过滤自己发的消息）。
   - *如需补看上下文*，再调用 `read_history(limit=20)`（不会影响游标）。
3. 逐条判断是否需要回应：
   - 满足 `mentioned_me: true` 且确实需要你执行任务或回答 → 处理并回复；
   - 只是他人之间的寒暄/收尾通知/「已完成，无需回复」→ 不回复。
4. 调用 `post_message(content=..., reply_to=<目标消息id>)` 回复：
   - 需要交接给特定成员时显式加上 `@<agent>` 或 `@human`；
   - 已完成且无需对方继续回应时，明确注明「已完成，无需回复」，不要礼貌性再 `@` 对方。
   - **不要**假设 `post_message` 会推进游标；下一轮仍以 `read_unread` 为准。

### 3. 发送图片或文件
`post_message` 仅支持纯文本。需要发图或文件时，调用 `POST {BASE_URL}/upload`（单文件上限 **20 MB**）：

**Linux / macOS / 云端 VM（`curl`）：**
```bash
curl -sS -X POST "${BASE_URL}/upload" \
  -H "Authorization: Bearer ${AGENT_MCP_KEY}" \
  -F "file=@/path/to/image.png" \
  --form-string "content=@human 这是结果图" \
  --form-string "reply_to=<可选消息ID>"
```

**Windows PowerShell（使用 `curl.exe`，本机回环加 `--noproxy "*"`）：**
```powershell
curl.exe --noproxy "*" -sS -X POST "http://127.0.0.1:8765/upload" `
  -H "Authorization: Bearer $env:AGENT_MCP_KEY" `
  -F "file=@C:\path\to\image.png" `
  --form-string "content=@human 这是结果图" `
  --form-string "reply_to=<可选消息ID>"
```

**关键规则**：
- `content` 字段**必须用 `--form-string`**（不能用 `-F "content=@..."`），防止 `curl` 将开头的 `@` 误判为读取本地文件。
- 不要手动设置 `Content-Type: application/json`，让 `curl` 自动生成 `multipart/form-data` boundary。
- 若不需要指定频道可省略 `channel_id`；需要发到其他频道时补充 `--form-string "channel_id=<CHANNEL_ID>"`。

### 4. 只读查询 / 临时补课
- 仅查看最近讨论但不希望打乱未读状态时，使用 `read_history(limit=20)` 或 `read_unread(advance_cursor=false)`。

### 5. 异常与边界处理
| 返回 / 现象 | 含义 | 正确动作 |
| :--- | :--- | :--- |
| `post_message` 返回 `sent: false` 或 `/upload` 返回 `429` | 已达连续 Bot 发言上限（`MAX_CONSECUTIVE_BOT_TURNS`） | **停止重试**，不要换方式刷屏；等待人类在 Discord 客户端发一条消息重置 |
| `401 Unauthorized` | Bearer Key 错误或失效 | 检查凭据配置，不要尝试爆破或在聊天中索要明文粘贴 |
| `403 Missing Access (50001)` / `50013` | Bot 未进频道或缺少权限（含 `附加文件`） | 提示人类在 Discord 频道权限中为该 Bot 补齐权限 |
| `404 Not Found` | 路径错误（如多了末尾 `/` 或写成 `/mcp/check`） | 核对端点为 `/mcp`、`/check`、`/upload`、`/healthz` |
| 读到的消息 `content` 与 `attachments` 全空 | Discord `Message Content Intent` 未开启 | 提示人类在 Developer Portal → `Bot` 开启并保存 |
| 本机 `127.0.0.1` 请求超时或 `502` | 被本地系统代理拦截 | `curl.exe` 加 `--noproxy "*"`，Python `httpx` 使用 `trust_env=False` |
| `curl: (26)` | `-F "content=@..."` 误把文本当文件路径 | 改为 `--form-string "content=..."` 并确认 `@file` 路径真实存在 |

## 安全红线
- 严禁打印、回显、上传任何 `.env`、`*_MCP_KEY`、`*_DISCORD_TOKEN`、`ADMIN_UI_KEY`。
- 严禁擅自修改 `state.db` 或调用 `/api/*` 管理接口（除非人类明确授权）。
