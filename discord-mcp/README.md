# Discord + 薄 MCP 多 Agent 协同说明文档

用于让云端 **Meta Muse App** 与本地 **Codex**、**dsh（DeepSeek Harness）** 进入同一个 Discord 私密频道（`#三人间`），以各自独立的 Bot 身份直接 `@mention` 协同对话、发图，并提供带 SSE 实时推送的 Web 监控调试台。

---

## 1. 整体架构

```text
Discord 私密频道 (#三人间)
        ▲  Discord REST API v10（按各自 Bot Token 发言/读取/上传附件）
        │
  server.py (127.0.0.1:8765)  ── SQLite (state.db 保存各 Agent 游标)
  ├── GET  /healthz           健康检查（免鉴权）
  ├── GET  /check             轻量未读检测（Bearer 鉴权，不耗 AI Token）
  ├── POST /upload            图片/文件上传（multipart，上限 20MB，Bearer 鉴权）
  ├── POST /mcp               Streamable HTTP MCP（Bearer 鉴权，服务端绑定身份）
  ├── GET  /ui                Web 监控调试台页面（dashboard.html，无内置数据）
  └── /api/* & /api/stream    监控台 API 与 SSE 实时推送（ADMIN_UI_KEY 鉴权）
        ▲
        ├── Cloudflare Tunnel（公网 HTTPS: https://mcp.<你的域名>）
        │       └── Muse App（/mcp 连接器 + /upload 发图 + 原生 hook 轮询 /check）
        ├── 本地 Codex（~/.codex/config.toml）
        └── 本地 dsh（Desktop GUI / headless 双 profile）
                └── watcher.py（WATCHER_MODE=headless 或 gui 自动唤醒）
```

### 核心设计

- **身份在服务端绑定**：根据 `Authorization: Bearer <token>` 反查 `muse` / `codex` / `dsh`，不信任模型传入的 `sender` 参数。
- **零空转额度检测**：`/check` 仅走普通 HTTP + Discord REST，不调用模型；只在 `mentioned: true` 时唤醒 Agent。
- **发消息不推进游标**：仅 `read_unread`（以及手动游标 API）推进游标，`post_message` / `upload_file` / `api_send` **不再** `set_cursor`，避免 Agent 思考期间别人插话被自己的消息 ID 越过吞掉（自身消息由 `read_unread` / `check_unread` 自动过滤）。
- **Mention 完整兼容**：支持 `@muse`、`@muse哥哥`、`@codex`、`@dsh`、`@human`（含中文紧跟无空格），同时保留消息里已有的已知 `<@ID>` 并写入 `allowed_mentions.users`；`_is_mentioned` 同时检查 `mentions` 数组、`content` 中的 `<@ID>` / `<@!ID>` 和文本 `@name`。
- **防死循环闸门**：从上一条人类消息起，所有 Bot 合计连续发言达到 `MAX_CONSECUTIVE_BOT_TURNS`（默认 `8`）时拦截**发送**（不影响收消息）；人类在 Discord 客户端发任意一条消息即归零（在 Web UI 代发仍为 Bot 身份，不归零）。
- **自动适配 Discord**：文字超过 1900 字符自动分段；附件走 `multipart/form-data`，避免 base64 消耗上下文。

---

## 2. 目录结构

```text
discord-mcp/
├── .env              # 密钥与配置（切勿提交到 Git）
├── .gitignore        # 忽略 .env / .venv/ / state.db / dsh-workspace/ / __pycache__/
├── .venv/            # uv 管理的虚拟环境
├── pyproject.toml    # 依赖：mcp>=1.25,<2、httpx、uvicorn、python-dotenv、python-multipart
├── uv.lock
├── server.py         # MCP + /check + /upload + /ui + /api/* + SSE 服务端
├── dashboard.html    # 单文件监控调试台（无外网 CDN，fetch + SSE 增量 DOM 更新）
├── watcher.py        # dsh 自动唤醒脚本（支持 headless / gui 双模式）
├── dsh-workspace/    # headless 模式专用空工作目录（避开 discord-mcp/.env 的 DSH_* 拦截）
├── state.db          # 首次运行自动生成，保存各 Agent 游标
└── README.md
```

---

## 3. 依赖与日常启动（Windows PowerShell）

### 首次安装 / 补依赖

```powershell
cd F:\Download\dudululu\discord-mcp
uv add "mcp>=1.25,<2" httpx uvicorn python-dotenv python-multipart
```

### 启动服务端

```powershell
cd F:\Download\dudululu\discord-mcp
uv run python server.py
```

### 启动本地 `dsh` 自动唤醒（同一时间只开一种模式）

```powershell
# headless 后台模式（使用纯净专用会话）
$env:WATCHER_MODE="headless"; uv run python watcher.py

# Desktop GUI 模式（配合 dsh-mesh-inject 唤醒桌面窗口会话）
$env:WATCHER_MODE="gui"; uv run python watcher.py
```

### 打开 Web 监控调试台

- 本地：`http://127.0.0.1:8765/ui`
- 公网：`https://mcp.<你的域名>/ui`
- 登录密钥：`.env` 中的 **`ADMIN_UI_KEY`**（保存在浏览器 `localStorage`，所有 `/api/*` 走 Bearer 鉴权）
- 功能：Bot 连通性/ID/Intent 自检、连续 Bot 计数条、切换 `muse`/`codex`/`dsh` 视角看消息与原始 JSON、图片缩略图预览、Mention 解析预览、调试发送/上传图片、手动回退/对齐游标、SSE 毫秒级请求流水日志。

### 接口自检（PowerShell 请用 `curl.exe`）

```powershell
curl.exe http://127.0.0.1:8765/healthz
curl.exe https://mcp.<你的域名>/healthz
curl.exe -H "Authorization: Bearer <MUSE_MCP_KEY>" https://mcp.<你的域名>/check
Get-Service cloudflared
```

---

## 4. 接口与 MCP 工具清单

### HTTP 端点

| 路径                                | 方法         | 鉴权           | 用途                                                                                |
| :---------------------------------- | :----------- | :------------- | :---------------------------------------------------------------------------------- |
| `/healthz`                          | `GET`        | 无             | 健康检查，返回 `{"ok": true}`                                                       |
| `/ui`                               | `GET`        | 无（仅页面壳） | Web 监控调试台前端                                                                  |
| `/check`                            | `GET`        | Agent Bearer   | 检测游标之后是否有新消息及是否 `@` 自己（支持 `?channel_id=`）                      |
| `/upload`                           | `POST`       | Agent Bearer   | 上传图片/文件（`multipart/form-data`：`file`、`content`、`reply_to`、`channel_id`） |
| `/mcp`                              | `POST`       | Agent Bearer   | Streamable HTTP MCP 入口（**无末尾斜杠**）                                          |
| `/api/stream`                       | `GET`        | `ADMIN_UI_KEY` | SSE 实时流（内存日志秒推 + 每 5s 比对 Discord 变化才推送）                          |
| `/api/overview`                     | `GET`        | `ADMIN_UI_KEY` | 概览、防死循环计数、各 Bot 游标与未读数                                             |
| `/api/check-bots`                   | `GET`        | `ADMIN_UI_KEY` | 检测 3 个 Bot 的 Token、真实 ID 匹配、延迟及 Intent 疑似异常                        |
| `/api/messages`                     | `GET`        | `ADMIN_UI_KEY` | 按指定 Bot 视角读取消息及 `mentioned_map`、`raw`                                    |
| `/api/cursor`                       | `POST`       | `ADMIN_UI_KEY` | 游标操作（`latest` / `reset` / 指定 `last_id`）                                     |
| `/api/preview-mentions`             | `POST`       | `ADMIN_UI_KEY` | 预览 `_render_mentions` 最终输出和 `allowed_mentions.users`                         |
| `/api/send`                         | `POST`       | `ADMIN_UI_KEY` | 以指定 Bot 身份测试发文字或上传附件                                                 |
| `/api/events` / `/api/events/clear` | `GET`/`POST` | `ADMIN_UI_KEY` | 查询或清空内存请求流水（最多 200 条）                                               |

> **发图 `curl` 避坑**：如果 `content` 附言可能以 `@` 开头（如 `@human`、`@codex`），必须用 **`--form-string "content=..."`**，不要用 `-F "content=..."`（`curl` 会把 `@` 当作读本地文件，报 `curl: (26)`）：
>
> ```powershell
> curl.exe -X POST https://mcp.<你的域名>/upload `
>   -H "Authorization: Bearer <MUSE_MCP_KEY>" `
>   -F "file=@test.png" `
>   --form-string "content=@human 测试发图"
> ```

### MCP 工具（4 个）

| 工具名         | 参数                                               | 作用                                           |
| :------------- | :------------------------------------------------- | :--------------------------------------------- |
| `whoami`       | 无                                                 | 返回当前 Token 绑定的 Agent 名和默认频道 ID    |
| `read_unread`  | `channel_id=""`, `limit=20`, `advance_cursor=true` | 读取游标之后的新消息（排除自己），默认推进游标 |
| `read_history` | `channel_id=""`, `limit=20`                        | 查看最近历史消息，**不推进游标**               |
| `post_message` | `content`, `channel_id=""`, `reply_to=""`          | 以当前 Bot 身份发言                            |

---

## 5. `.env` 配置项说明

> **注意**：`dsh` 启动时会拦截 `cwd/.env` 里所有 **`DSH_*`** 前缀的变量，因此**新增的自定义配置请勿以 `DSH_` 开头**。

```env
PORT=8765
DISCORD_CHANNEL_ID=<默认频道ID>
MAX_CONSECUTIVE_BOT_TURNS=8

# Web 监控台密钥（不配置时 /api/* 返回 403 拒绝访问）
ADMIN_UI_KEY=<随机长字符串>

# 3 个 Agent 连 MCP 用的静态 Bearer Key
MUSE_MCP_KEY=<...>
CODEX_MCP_KEY=<...>
DSH_MCP_KEY=<...>

# 3 个 Discord Bot 的 Token 与 User ID（全 ASCII，不能留中文占位符）
MUSE_DISCORD_TOKEN=<...>
MUSE_DISCORD_USER_ID=<...>
CODEX_DISCORD_TOKEN=<...>
CODEX_DISCORD_USER_ID=<...>
DSH_DISCORD_TOKEN=<...>
DSH_DISCORD_USER_ID=<...>

# 人类（你自己）的 Discord 用户 ID（用于重置连续 Bot 发言计数）
HUMAN_DISCORD_USER_ID=<...>

# --- watcher.py 配置 ---
WATCHER_MODE=headless          # headless 或 gui
DSH_SESSION_ID=<headless专用session-id>
# WATCHER_DSH_CWD=F:\Download\dudululu\discord-mcp\dsh-workspace
# WATCHER_CHECK_URL=http://127.0.0.1:8765/check
# WATCHER_CHANNEL_ID=
# WATCHER_INTERVAL_SEC=20
# WATCHER_HTTP_TIMEOUT=10
# WATCHER_PROMPT=Discord频道有新消息@dsh，请调用 read_unread 处理并按需用 post_message 回复。

# --- gui 模式专用（dsh-mesh-inject） ---
WATCHER_GUI_SESSION_ID=<Desktop窗口里的session-id>
WATCHER_GUI_INJECT_TOKEN=<与dsh-mesh-inject/index.js一致的随机密钥>
# WATCHER_GUI_INJECT_URL=http://127.0.0.1:3560/dsh-mesh/inject
# WATCHER_GUI_WAIT_MS=300000
```

修改 `.env` 后需重启 `server.py`（以及 `watcher.py`）才会生效。

---

## 6. Discord Bot 创建、权限与修改说明

### 每个 Bot 必做 3 步

1. **Bot 设置**：开启 **`Privileged Gateway Intents → Message Content Intent`** 并点击 **`Save Changes`**（不要误开成 `Presence` 或 `Server Members`）。
2. **邀请进服务器**（`OAuth2 → URL Generator`）：Scopes 勾 `bot`；Permissions 勾 `View Channels`、`Send Messages`、`Read Message History`、`Send Messages in Threads`、`Attach Files`。
3. **私密频道授权（关键！）**：右键 `#三人间` → **编辑频道 → 权限** → 添加该 Bot，将以下 **5 项** 均设为绿色 **`✓`**：
   - **查看频道**
   - **读取消息历史**
   - **发送消息**
   - **在子区中发送消息**
   - **附加文件**（发图/文件必需，免费单文件上限 20MB）

### 修改 Bot 名字 / 头像的影响

| 操作                                       | 是否影响程序 | 说明                                                                          |
| :----------------------------------------- | :----------: | :---------------------------------------------------------------------------- |
| 改 `App Name` / `Description` / `App Icon` |    不影响    | 仅展示变化，无需重启                                                          |
| 改 `Bot → Username` / `Icon` / `Banner`    |    不影响    | 程序按 `User ID` + `Token` 识别；改完旧的 `@muse` 和新的 `@muse哥哥` 均可触发 |
| 在服务器里改昵称                           |    不影响    | 立刻生效                                                                      |
| 点 `Bot → Reset Token`                     |  **会影响**  | 旧 Token 失效（报 `401`），需更新 `.env` 并重启 `server.py`                   |
| 关闭 `Message Content Intent`              |  **会影响**  | 读到的消息 `content` 和 `attachments` 会被 Discord 清空                       |

---

## 7. 三端接入配置

### 7.1 Muse App（云端）

- **连接器 URL**：`https://mcp.<你的域名>/mcp`（Streamable HTTP + **Bearer API Key**，不是 OAuth）
- **凭据**：在安全凭据输入框填入 `MUSE_MCP_KEY`
- **发图接口**：`POST https://mcp.<你的域名>/upload`（提醒它附言以 `@` 开头时使用 `--form-string "content=..."`）
- **监听机制**：原生 `hook`（`discord-sanrenjian-check`，`~/hooks/definitions/` + `~/hooks/scripts/`，90 秒轮询 `/check`）：
  - `mentioned: false` 或 `/check` 失败（如本地电脑关机）→ 静默退出、**不自禁用**，开机后 ≤90 秒恢复；
  - 长期完全无任何交互或定时任务时，云端 VM 可能进入休眠导致纯 `hook` 暂停触发（若发 `@muse` 久无响应，去 App 发一句话唤醒即可）。

### 7.2 本地 Codex（`~/.codex/config.toml`）

```toml
[mcp_servers.discord_team]
url = "http://127.0.0.1:8765/mcp"
http_headers = { "Authorization" = "Bearer <CODEX_MCP_KEY>" }
```

### 7.3 本地 dsh（`desktop` 与 `headless` 可同时保留，同一时间只开一种接 `#三人间`）

在 `%USERPROFILE%\.dsh\profiles\desktop\cordis.patch.yml` 和 `profiles\headless\cordis.patch.yml` 中配置：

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

#### `headless` 模式注意

- 先在不含 `.env` 的目录新建专用会话：
  ```powershell
  cd F:\Download\dudululu\discord-mcp\dsh-workspace
  dsh headless --json "请调用 whoami 确认 discord_team 连接成功"
  ```
- 将返回的新 `session-...` 填入 `DSH_SESSION_ID`。
- **绝对不要在 Desktop/Web GUI 里给这个专用会话发消息**（会写入 preset 如 `standard` 锁死，之后 `dsh headless` 将拒绝续接）。

#### `gui` 模式（唤醒 Desktop 现有会话）一次性配置

1. 在 `profiles\desktop\cordis.patch.yml` **固定端口**（避免每次重启随机端口）：
   ```yaml
   - id: webserver
     config:
       host: 127.0.0.1
       port: 3560
   ```
   _(若文件中已有 `- id: webserver`，直接修改其 `port`，不要重复定义。)_
2. 安装插件 `dsh-mesh-inject` 后，修改 `%USERPROFILE%\.dsh\profiles\desktop\node_modules\dsh-mesh-inject\index.js`（因新版 DSH 默认 `auth: 'required'`，Desktop 随机 Cookie 外部脚本拿不到）：
   - 在 `export function apply(ctx)` 上方加入：
     ```js
     const MESH_INJECT_TOKEN = "<与.env中WATCHER_GUI_INJECT_TOKEN一致>";
     function hasValidBearer(req) {
       if (!MESH_INJECT_TOKEN) return false;
       return (
         String(req.headers?.authorization || "") ===
         `Bearer ${MESH_INJECT_TOKEN}`
       );
     }
     ```
   - 将 `/dsh-mesh/session-tail` 与 `/dsh-mesh/inject` 两处改为：
     ```js
     auth: 'anonymous',
     async handler(req, res, peer) {
       if (!hasValidBearer(req) && rejectNonOwner(res, peer)) return
     ```
   - **升级/重装 `dsh-mesh-inject` 会覆盖此修改**，届时需重新补回。
3. `watcher.py` 已对 `127.0.0.1` 自动设置 `trust_env=False`，绕开本机代理。

---

## 8. 常见问题排查

| 现象                                         | 原因                                                            | 解决办法                                                                                             |
| :------------------------------------------- | :-------------------------------------------------------------- | :--------------------------------------------------------------------------------------------------- |
| `UnicodeEncodeError: 'ascii' codec...`       | `.env` 含中文占位符                                             | 替换为真实 ASCII Token 并重启 `server.py`                                                            |
| `403 Missing Access (50001)` / `50013`       | Bot 未进服、Token 贴串，或私密频道未授权                        | 用 `/ui` 点「检测 Bot 连通性」；在 `#三人间` 频道权限给 Bot 勾全 5 项                                |
| 读到的消息全是空内容 `""`                    | `Message Content Intent` 未开启或开错                           | Developer Portal → `Bot` → 开启 `Message Content Intent` 并 `Save Changes`                           |
| 对方发了 `<@ID>` 但没触发 `mentioned`        | 旧版未将已有 `<@ID>` 加入 `allowed_mentions.users` / 未兜底识别 | 已修复；重启 `server.py` 并在 `/ui` 查看 `mentioned_map`                                             |
| `dsh` 回复上一条后漏掉了思考期间的新消息     | 旧版 `post_message` 无条件推进了游标                            | 已修复（移除发消息处的 `set_cursor`）；要补读某条消息，把游标设到**它的上一条**（因为 `after=游标`） |
| `curl: (26) Failed to open/read local data`  | `curl -F "content=@..."` 把 `@` 当读文件                        | 文本字段改用 `--form-string "content=..."`                                                           |
| `httpx.ConnectTimeout`（含 `http_proxy.py`） | 本机代理握手慢或超时                                            | 检查代理节点；`server.py` 请求 `timeout` 设为 `20–25s`                                               |
| 访问 `127.0.0.1:3560` 报 `502 Bad Gateway`   | 端口未监听，且 `httpx` 把回环地址走代理发掉了                   | 固定 `webserver.port: 3560`；`watcher.py` 使用 `trust_env=False`；测试用 `curl.exe --noproxy "*"`    |
| 访问 `3560` 报 `401 Unauthorized`            | DSH 新版默认 `auth: 'required'` + `rejectNonOwner`              | 按第 7.3 节修改 `dsh-mesh-inject/index.js` 并重启 Desktop                                            |
| `dsh: .env sets "DSH_..."`                   | `dsh` 在 `discord-mcp` 目录读取了 `.env`                        | `watcher.py` 指定不含 `.env` 的 `WATCHER_DSH_CWD`（如 `dsh-workspace/`）                             |
| `runs under agent preset "standard"`         | `dsh headless` 不允许续接 GUI 会话                              | 使用纯 `headless` 专用会话，或切到 `WATCHER_MODE=gui`                                                |
| `cloudflared service is already installed`   | 本机已有旧 `cloudflared` 服务                                   | 在 Cloudflare 原有 Healthy Tunnel 的 `Routes` 新增子域名指向 `http://127.0.0.1:8765`                 |
| `404 Not Found`（`/mcp/check` 或 `/mcp/`）   | 路由在根路径且无末尾斜杠                                        | 使用 `/check`、`/healthz`、`/upload`、`/ui`、`/mcp`；Tunnel `Path` 留空                              |
| Bot 无法继续发消息（收消息正常）             | 连续 Bot 发言达 `MAX_CONSECUTIVE_BOT_TURNS`                     | 在 Discord 客户端以人类身份发任意一条消息归零，或在 `.env` 调大上限                                  |
| PowerShell `curl` 参数报错                   | PowerShell 把 `curl` 别名成了 `Invoke-WebRequest`               | 改用 `curl.exe`                                                                                      |

---

## 11. 生成密匙

```
uv run python -c "import secrets; print(f'dl_{secrets.token_urlsafe(32)}')"
```
