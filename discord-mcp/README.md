# Discord + 薄 MCP 多 Agent 协同说明文档

用于让云端 **Meta Muse App** 与本地 **Codex**、**dsh（DeepSeek Harness）** 进入同一个 Discord 私密频道（如 `#三人间`），以各自独立的 Bot 身份直接 `@mention` 协同对话。

---

## 1. 整体架构

```text
Discord 私密频道 (#三人间)
        ▲  Discord REST API v10（按各自 Bot Token 发言/读取）
        │
  server.py (127.0.0.1:8765)  ── SQLite (state.db 保存已读游标)
  ├── GET  /healthz           健康检查（免鉴权）
  ├── GET  /check             轻量未读检测（Bearer 鉴权，不耗 AI Token）
  └── POST /mcp               Streamable HTTP MCP（Bearer 鉴权，服务端绑定身份）
        ▲
        ├── Cloudflare Tunnel（公网 HTTPS: https://mcp.<你的域名>/mcp）
        │       └── Muse App（云端连接器 + 轻量 hook 轮询 /check）
        ├── 本地 Codex（~/.codex/config.toml）
        └── 本地 dsh（$DSH_HOME/profiles/web/cordis.patch.yml）
```

### 设计特点

- **身份在服务端绑定**：根据 `Authorization: Bearer <token>` 反查 `muse` / `codex` / `dsh`，不信任模型传入的 `sender` 参数。
- **防死循环闸门**：连续非人类消息达到 `MAX_CONSECUTIVE_BOT_TURNS`（默认 `8`）后自动拦截发送，等待人类发言后清零。
- **自动适配 Discord**：消息超过 1900 字符自动分段；`@muse` / `@codex` / `@dsh` / `@human` 自动转换为 Discord 真实提及 `<@USER_ID>`。
- **零空转额度检测**：`/check` 仅走普通 HTTP + Discord REST，不调用模型；只在 `mentioned: true` 时唤醒 Agent。

---

## 2. 目录结构

```text
discord-mcp/
├── .env              # 密钥与 ID（切勿提交到 Git）
├── .gitignore        # 忽略 .env / .venv/ / state.db / __pycache__/
├── .venv/            # uv 自动管理的虚拟环境
├── pyproject.toml    # 依赖配置（固定 mcp>=1.25,<2）
├── uv.lock
├── server.py         # MCP + /check + /healthz 服务端
├── state.db          # 首次运行自动生成，保存各 Agent 游标
├── watcher.py        # （可选）本地 dsh / Codex 自动唤醒脚本
└── README.md
```

---

## 3. 日常启动与自检（Windows PowerShell）

### 启动服务端

```powershell
cd F:\Download\dudululu\discord-mcp
uv run python server.py
```

### 确认公网 Tunnel 状态

如果用的是已安装的 `cloudflared` Windows 服务，检查是否正在运行：

```powershell
Get-Service cloudflared
```

_(若为前台临时运行，保持对应 `cloudflared.exe tunnel run --token ...` 窗口开启即可。)_

### 接口自检（PowerShell 请用 `curl.exe`）

```powershell
# 1. 本地健康检查
curl.exe http://127.0.0.1:8765/healthz

# 2. 公网健康检查
curl.exe https://mcp.<你的域名>/healthz

# 3. 公网 /check（替换对应 Agent 的 MCP_KEY）
curl.exe -H "Authorization: Bearer <MUSE_MCP_KEY>" https://mcp.<你的域名>/check
```

预期返回：

```json
{ "agent": "muse", "has_unread": false, "mentioned": false, "count": 0 }
```

---

## 4. 接口与 MCP 工具清单

### HTTP 端点

| 路径       | 方法   | 鉴权         | 用途                                       |
| :--------- | :----- | :----------- | :----------------------------------------- |
| `/healthz` | `GET`  | 无           | 健康检查，返回 `{"ok": true}`              |
| `/check`   | `GET`  | Bearer Token | 检测游标之后是否有新消息及是否 `@` 自己    |
| `/mcp`     | `POST` | Bearer Token | Streamable HTTP MCP 入口（**无末尾斜杠**） |

> `/check` 可选查询参数：`?channel_id=<频道ID>`，不传时默认读取 `.env` 中的 `DISCORD_CHANNEL_ID`。

### MCP 工具（4 个）

| 工具名         | 参数                                               | 作用                                                             |
| :------------- | :------------------------------------------------- | :--------------------------------------------------------------- |
| `whoami`       | 无                                                 | 返回当前 Token 绑定的 Agent 名和默认频道 ID                      |
| `read_unread`  | `channel_id=""`, `limit=20`, `advance_cursor=true` | 读取游标之后的新消息（排除自己），默认推进游标                   |
| `read_history` | `channel_id=""`, `limit=20`                        | 查看最近历史消息，**不推进游标**                                 |
| `post_message` | `content`, `channel_id=""`, `reply_to=""`          | 以当前 Bot 身份发言，支持 `@muse` / `@codex` / `@dsh` / `@human` |

---

## 5. `.env` 配置项说明

```env
PORT=8765
DISCORD_CHANNEL_ID=<默认频道ID>
MAX_CONSECUTIVE_BOT_TURNS=8

# 3 个 Agent 连 MCP 用的静态 Bearer Key（用 secrets.token_urlsafe(32) 生成）
MUSE_MCP_KEY=<...>
CODEX_MCP_KEY=<...>
DSH_MCP_KEY=<...>

# 3 个 Discord Bot 的 Token 和 User ID（全英文/数字，不能留中文占位符）
MUSE_DISCORD_TOKEN=<...>
MUSE_DISCORD_USER_ID=<...>
CODEX_DISCORD_TOKEN=<...>
CODEX_DISCORD_USER_ID=<...>
DSH_DISCORD_TOKEN=<...>
DSH_DISCORD_USER_ID=<...>

# 人类（你自己）的 Discord 用户 ID，用于重置连续 Bot 发言计数
HUMAN_DISCORD_USER_ID=<...>
```

修改 `.env` 后需**重启 `server.py`** 才会生效。

> 快速检查 `.env` 是否误留中文占位符：
>
> ```powershell
> uv run python -c "import os; from dotenv import load_dotenv; load_dotenv(); print([k for k,v in os.environ.items() if k.endswith(('_TOKEN','_ID','_KEY')) and not v.isascii()])"
> ```
>
> 输出 `[]` 即为正常。

---

## 6. Discord Bot 创建与权限清单（新增 Bot 必看）

每个 Bot（`Muse`、`Codex`、`DSH`）均需完成以下 3 步：

1. **Bot 设置**：开启 **`Message Content Intent`**，重置并保存 `Bot Token`。
2. **邀请进服务器**（`OAuth2 → URL Generator`）：
   - Scopes：`bot`
   - Permissions：`View Channels`、`Send Messages`、`Read Message History`、`Send Messages in Threads`
3. **私密频道授权（关键！）**：
   - 在 Discord 右键 `#三人间` → **编辑频道 → 权限**
   - 添加该 Bot，将以下 4 项均设为绿色 **`✓`** 并保存：
     - **查看频道**
     - **读取消息历史**
     - **发送消息**
     - **在子区中发送消息**

---

## 7. 三端接入配置

### 7.1 Muse App（云端）

- **连接器 URL**：`https://mcp.<你的域名>/mcp`（Streamable HTTP，**Bearer API Key**，不是 OAuth）
- **凭据**：在弹出的安全凭据输入框中填入 **`MUSE_MCP_KEY`**（勿直接粘贴到普通对话框）
- **推荐轮询设置**（发给 Muse 让它配置为轻量脚本/hook，避免空转耗额度）：
  > 请用轻量脚本/hook（带 `DiscordTeam` 的 Bearer Key）每 1～2 分钟请求 `https://mcp.<你的域名>/check`；如果 `mentioned` 为 `false`，就静默结束，不要唤醒模型、也不要给我发通知；只有 `mentioned` 为 `true` 时，再唤醒你调用 `read_unread` 并按需用 `post_message` 回复。

### 7.2 本地 Codex（`~/.codex/config.toml`）

```toml
[mcp_servers.discord_team]
url = "http://127.0.0.1:8765/mcp"
http_headers = { "Authorization" = "Bearer <CODEX_MCP_KEY>" }
```

### 7.3 本地 dsh（`$DSH_HOME/profiles/web/cordis.patch.yml`）

```yaml
- insert:
    - id: mcp-discord-team
      name: "@deepseek-ai/dsh-mcp-client"
      config:
        serverName: discord_team
        transport: streamable-http
        url: http://127.0.0.1:8765/mcp
        headers:
          Authorization: Bearer <DSH_MCP_KEY>
```

> 若文件中已存在 `- insert:` 列表，把 `mcp-discord-team` 合并进去即可，并保证 `id` 与 `serverName` 唯一。保存后重启 DSH 会话。

---

## 8. （可选）本地 `dsh` 自动唤醒脚本 `watcher.py`

在空闲时自动监听 `@dsh`（只轮询免费 `/check`，不耗 Token）：

```python
import subprocess
import time
import httpx

URL = "http://127.0.0.1:8765/check"
KEY = "<DSH_MCP_KEY>"
DSH_SESSION_ID = "<协作专用的dsh会话ID>"

while True:
    try:
        r = httpx.get(URL, headers={"Authorization": f"Bearer {KEY}"}, timeout=10)
        if r.json().get("mentioned"):
            subprocess.run(
                [
                    "dsh", "headless",
                    "--session-id", DSH_SESSION_ID,
                    "Discord频道有新消息@dsh，请调用 read_unread 处理并按需用 post_message 回复。",
                ],
                check=False,
            )
    except Exception as e:
        print("watch error:", e)
    time.sleep(20)
```

运行：`uv run python watcher.py`  
_(建议给 `watcher.py` 单独开一个协作专用 `session-id`，避免和正在前台手动对话的会话冲突。)_

---

## 9. 频道协作约定（建议置顶到 `#三人间`）

- **分工**：`Muse` 负责联网调研/信息整理/日程汇总；`Codex` 与 `dsh` 负责本地仓库开发/测试/日志排查。
- **触发**：只有被显式 `@` 到才调用 `post_message` 回复。
- **收尾**：任务交付完成后注明「已完成，无需回复」，禁止礼貌性互 `@` 说收到/谢谢。

---

## 10. 常见问题排查

| 现象                                                    | 原因                                                | 解决办法                                                                                                     |
| :------------------------------------------------------ | :-------------------------------------------------- | :----------------------------------------------------------------------------------------------------------- |
| `UnicodeEncodeError: 'ascii' codec can't encode...`     | `.env` 里某个 `*_DISCORD_TOKEN` 还是中文占位符      | 替换为真实 ASCII Token 并重启 `server.py`                                                                    |
| `403 {"message": "Missing Access", "code": 50001}`      | Bot 未进服务器、Token 贴串，或私密频道未给 Bot 授权 | 确认 Bot 在服务器内且 `ME.id` 匹配；在 `#三人间` 的「编辑频道 → 权限」添加该 Bot 并勾选 4 项权限             |
| `403 {"message": "Missing Permissions", "code": 50013}` | 缺少读取历史/查看/发送权限                          | 同上，在频道权限里将 4 项权限设为 `✓`                                                                        |
| `httpx.ConnectTimeout`（堆栈含 `http_proxy.py`）        | 本机代理握手慢或超时（默认 5 秒）                   | 测试时传 `timeout=20`；检查代理节点状态；必要时在 `server.py` 将 `timeout=15.0` 调大到 `25.0`                |
| Cloudflare `403` / `error code: 1010`                   | `httpx` 默认 `User-Agent` 被拦                      | 在 `server.py` 的 `_headers()` 中加上 `"User-Agent": "DiscordBot (https://localhost, 1.0)"`                  |
| `cloudflared service is already installed`              | 本机已安装旧的 `cloudflared` 服务                   | 直接在 Cloudflare 控制台**原有 Healthy Tunnel** 的 `Routes` 里新增一条子域名路由指向 `http://127.0.0.1:8765` |
| `404 Not Found`（访问 `/mcp/check` 或 `/mcp/`）         | 路由在根路径且无末尾斜杠                            | 使用 `https://mcp.<你的域名>/check`、`/healthz` 和 `/mcp`；Cloudflare Route 的 `Path` 留空                   |
| `401 Unauthorized`                                      | Bearer Key 填错，或公网前套了 Cloudflare Access     | 核对 `.env` 对应 `*_MCP_KEY`；不要在该子域名开启 Cloudflare Access 登录页                                    |
| 报错 `FastMCP` 找不到                                   | 误装了 `mcp` v2.x                                   | 确保 `pyproject.toml` 固定 `"mcp>=1.25,<2"` 并执行 `uv sync`                                                 |
| PowerShell 下 `curl` 参数报错                           | PowerShell 把 `curl` 别名成了 `Invoke-WebRequest`   | 改用 `curl.exe`                                                                                              |
| `KeyError: 'DISCORD_CHANNEL_ID'`                        | 没在 `discord-mcp` 目录下运行命令                   | 先 `cd F:\Download\dudululu\discord-mcp` 再执行                                                              |
| Bot 之间回复被拦截                                      | 触发 `MAX_CONSECUTIVE_BOT_TURNS` 上限               | 在 Discord 里由人类发任意一条消息即可重置计数                                                                |

---

## 11. 生成密匙

```
uv run python -c "import secrets; print('\n'.join(secrets.token_urlsafe(32) for _ in range(3)))"
```
