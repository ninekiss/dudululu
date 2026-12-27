# MCP 服务合集仓库

统一管理自建的多个 MCP 服务（每个子目录为一个独立服务、独立 `uv` 环境与独立 `.env`），方便给 **Muse App**、**Codex**、**dsh（DeepSeek Harness）** 等多端 Agent 统一接入与维护。

---

## 服务索引

| 服务目录                        | 用途                                                                                        | 传输 / 鉴权                    | 默认端口 |  状态  | 文档入口                                                                                                                                                                            |
| :------------------------------ | :------------------------------------------------------------------------------------------ | :----------------------------- | :------: | :----: | :---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| [`discord-mcp`](./discord-mcp/) | Discord 私密频道多 Agent 协同（MCP + `/check` + `/upload` + SSE 监控台 + `asyncio` 唤醒器） | Streamable HTTP / Bearer Token |  `8765`  | 运行中 | [README](./discord-mcp/README.md) · [AGENTS](./discord-mcp/AGENTS.md) · [ONBOARDING](./discord-mcp/ONBOARDING.md) · [SKILL](./discord-mcp/.agents/skills/discord-team-mcp/SKILL.md) |
| `<next-mcp>`                    | _（后续新增服务占位）_                                                                      | -                              |  `8766`  | 规划中 | -                                                                                                                                                                                   |

---

## 仓库目录约定

```text
<repo-root>/
├── README.md                 # 本文件：多 MCP 总索引与端口/规范登记
├── .gitignore                # 统一拦截各子目录的 .env / .venv / *.db 等敏感或生成文件
└── discord-mcp/              # 独立 MCP 服务子目录
    ├── .env                  # 仅本地保留（不入库）
    ├── .agents/skills/
    │   └── discord-team-mcp/
    │       └── SKILL.md      # 服务对应的 Agent Skill
    ├── AGENTS.md
    ├── ONBOARDING.md
    ├── README.md
    ├── pyproject.toml
    ├── uv.lock
    ├── server.py
    ├── dashboard.html
    └── watcher.py
```

> **Skill 存放提示**：
>
> - 每个服务自身的 Skill 放在 `<service>/.agents/skills/<skill-name>/SKILL.md`（跟着服务一起版本管理）；
> - 如果你在**仓库根目录**或**其他代码项目**里也想让 Codex / `dsh` 自动发现某个 Skill，用 Windows 目录联接（`mklink /J`）挂到用户级 `%USERPROFILE%\.agents\skills\<skill-name>` 即可，只维护一份源文件。

---

## 端口与域名登记表

新增服务前先在这里占号，避免本机或 Cloudflare Tunnel 冲突：

| 端口 / 域名              | 归属          | 说明                                                                         |
| :----------------------- | :------------ | :--------------------------------------------------------------------------- |
| `127.0.0.1:8765`         | `discord-mcp` | `server.py`（`/mcp`、`/check`、`/upload`、`/ui`）                            |
| `https://mcp.<你的域名>` | `discord-mcp` | Cloudflare Tunnel 公网入口（供 Muse App 等云端 Agent 使用）                  |
| `127.0.0.1:3560`         | DSH Desktop   | `dsh-mesh-inject` 本地注入端口（固定在 `profiles/desktop/cordis.patch.yml`） |
| `127.0.0.1:8766+`        | 预留          | 供后续新增 MCP 服务按序使用                                                  |

---

## 新增一个 MCP 子项目的标准步骤

1. **初始化独立子目录**（单文件服务推荐 `--bare`，不生成多余 `src/`）：
   ```powershell
   uv init --bare <service-name>
   cd <service-name>
   uv add "mcp>=1.25,<2" httpx uvicorn python-dotenv
   ```
2. **约定命名与隔离**：
   - 使用独立端口（并在上方「端口与域名登记表」登记）；
   - 自定义 `.env` 变量**不要以 `DSH_` 开头**（避免在该目录启动 `dsh` 时触发启动保护拦截）；
   - 如需提供脱敏配置示例，提交 `.env.example`，切勿提交 `.env`。
3. **补齐配套文档**：
   - `README.md`（启动/配置/排查）
   - `AGENTS.md`（协作规则，如涉及多 Agent）
   - `.agents/skills/<skill-name>/SKILL.md`（如需要让 Agent 规范调用）
4. **公网暴露（可选）**：
   - 如需给云端 Agent（如 Muse App）使用，在 Cloudflare 现有 Healthy Tunnel 的 `Routes` 里新增独立一级子域名指向新端口（`Path` 留空），并在服务外层做好 Bearer Token 鉴权。
5. **更新本文件**：在「服务索引」和「端口与域名登记表」新增一行。

---

## 推荐根级 `.gitignore`

放到仓库根目录，兜底防止任何子目录误提交密钥或本地状态：

```gitignore
# 环境变量与密钥（每个子目录都拦截）
**/.env
**/.env.*
!**/.env.example

# Python / uv 虚拟环境与缓存
**/.venv/
**/__pycache__/
**/*.py[cod]
**/.pytest_cache/

# 本地运行时状态与工作区
**/*.db
**/*.sqlite
**/*.sqlite3
**/state.db
**/dsh-workspace/

# 系统/编辑器杂项
.DS_Store
Thumbs.db
```

---

## 提交前安全自检

每次 `git commit` 前快速确认没有把密钥或本地库带进去：

```powershell
git status --short
git diff --cached --name-only | Select-String -Pattern "\.env$|\.db$|state\.db|dsh-workspace"
```

第二条命令**无输出**再提交。
