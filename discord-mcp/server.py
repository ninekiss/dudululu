from __future__ import annotations

from collections import deque
import contextvars
from datetime import datetime
import hmac
import json
import os
import re
import sqlite3
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
import time
from typing import Any
import asyncio
import hashlib

import httpx
from dotenv import load_dotenv
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, HTMLResponse, StreamingResponse
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

load_dotenv()

DISCORD_API = "https://discord.com/api/v10"
DEFAULT_CHANNEL_ID = os.environ["DISCORD_CHANNEL_ID"].strip()
MAX_CONSECUTIVE_BOT_TURNS = int(os.getenv("MAX_CONSECUTIVE_BOT_TURNS", "8"))
HUMAN_USER_ID = os.getenv("HUMAN_DISCORD_USER_ID", "").strip()
DB_PATH = Path(os.getenv("STATE_DB_PATH", "state.db"))

ADMIN_UI_KEY = os.getenv("ADMIN_UI_KEY", "").strip()
DASHBOARD_HTML = Path(__file__).resolve().parent / "dashboard.html"
EVENTS: deque[dict[str, Any]] = deque(maxlen=200)

EVENT_SEQ = 0
EVENTS: deque[dict[str, Any]] = deque(maxlen=200)


@dataclass(frozen=True)
class AgentConfig:
    name: str
    mcp_key: str
    discord_token: str
    discord_user_id: str


def _load_agents() -> dict[str, AgentConfig]:
    raw_names = os.getenv("AGENT_NAMES", "muse,codex,dsh")
    names = [n.strip().lower() for n in raw_names.split(",") if n.strip()]
    if not names:
        raise SystemExit("AGENT_NAMES 不能为空")
    result: dict[str, AgentConfig] = {}
    for name in names:
        prefix = name.upper()
        mcp_key = os.getenv(f"{prefix}_MCP_KEY", "").strip()
        discord_token = os.getenv(f"{prefix}_DISCORD_TOKEN", "").strip()
        discord_user_id = os.getenv(f"{prefix}_DISCORD_USER_ID", "").strip()
        if not (mcp_key and discord_token and discord_user_id):
            raise SystemExit(
                f"Agent '{name}' 缺少环境变量: "
                f"{prefix}_MCP_KEY / {prefix}_DISCORD_TOKEN / {prefix}_DISCORD_USER_ID"
            )
        result[name] = AgentConfig(
            name=name,
            mcp_key=mcp_key,
            discord_token=discord_token,
            discord_user_id=discord_user_id,
        )
    return result


def _load_mention_aliases(agents: dict[str, AgentConfig]) -> dict[str, str]:
    aliases: dict[str, str] = {name: name for name in agents}
    raw_aliases = os.getenv("AGENT_ALIASES", "muse哥哥:muse")
    for pair in raw_aliases.split(","):
        pair = pair.strip()
        if not pair or ":" not in pair:
            continue
        alias, target = pair.split(":", 1)
        alias = alias.strip().lower()
        target = target.strip().lower()
        if alias and target in agents:
            aliases[alias] = target
    return aliases


AGENTS: dict[str, AgentConfig] = _load_agents()
MENTION_ALIASES: dict[str, str] = _load_mention_aliases(AGENTS)
MENTION_PATTERN = re.compile(
    r"(?<![A-Za-z0-9_])@("
    + "|".join(re.escape(k) for k in sorted(MENTION_ALIASES, key=len, reverse=True))
    + r")(?![A-Za-z0-9_])",
    flags=re.I,
)
BOT_ID_TO_NAME = {a.discord_user_id: a.name for a in AGENTS.values()}
CURRENT_AGENT: contextvars.ContextVar[AgentConfig] = contextvars.ContextVar(
    "current_agent"
)


# ---------- SQLite 游标存储 ----------
def init_db() -> None:
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS cursors (
                agent TEXT NOT NULL,
                channel_id TEXT NOT NULL,
                last_id TEXT NOT NULL,
                PRIMARY KEY (agent, channel_id)
            )
            """)


def get_cursor(agent: str, channel_id: str) -> str | None:
    with sqlite3.connect(DB_PATH) as conn:
        row = conn.execute(
            "SELECT last_id FROM cursors WHERE agent = ? AND channel_id = ?",
            (agent, channel_id),
        ).fetchone()
    return row[0] if row else None


def set_cursor(agent: str, channel_id: str, last_id: str) -> None:
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            """
            INSERT INTO cursors (agent, channel_id, last_id)
            VALUES (?, ?, ?)
            ON CONFLICT(agent, channel_id) DO UPDATE SET last_id = excluded.last_id
            """,
            (agent, channel_id, last_id),
        )


def record_event(
    agent: str, action: str, ok: bool, summary: str = "", ms: int | None = None
) -> None:
    global EVENT_SEQ
    EVENT_SEQ += 1
    EVENTS.appendleft(
        {
            "seq": EVENT_SEQ,
            "time": datetime.now().strftime("%H:%M:%S"),
            "agent": agent,
            "action": action,
            "ok": ok,
            "summary": summary[:160],
            "ms": ms,
        }
    )


def delete_cursor(agent: str, channel_id: str) -> None:
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            "DELETE FROM cursors WHERE agent = ? AND channel_id = ?",
            (agent, channel_id),
        )


# ---------- Discord REST 辅助 ----------
def _headers(agent: AgentConfig) -> dict[str, str]:
    return {
        "Authorization": f"Bot {agent.discord_token}",
        "Content-Type": "application/json",
        "User-Agent": "DiscordBot (https://localhost, 1.0)",
    }


def _resolve_channel(channel_id: str | None) -> str:
    cid = (channel_id or "").strip() or DEFAULT_CHANNEL_ID
    return cid


def _display_sender(msg: dict[str, Any]) -> str:
    author = msg.get("author") or {}
    uid = str(author.get("id", ""))
    if uid in BOT_ID_TO_NAME:
        return BOT_ID_TO_NAME[uid]
    if HUMAN_USER_ID and uid == HUMAN_USER_ID:
        return "human"
    return author.get("username") or uid


def _is_mentioned(msg: dict[str, Any], agent: AgentConfig) -> bool:
    mentions = msg.get("mentions") or []
    if any(str(u.get("id", "")) == agent.discord_user_id for u in mentions):
        return True
    content = msg.get("content") or ""
    if (
        f"<@{agent.discord_user_id}>" in content
        or f"<@!{agent.discord_user_id}>" in content
    ):
        return True
    return f"@{agent.name}" in content.lower()


def _format_msg(msg: dict[str, Any], agent: AgentConfig) -> dict[str, Any]:
    ref = msg.get("message_reference") or {}
    attachments = [
        {"filename": a.get("filename"), "url": a.get("url")}
        for a in (msg.get("attachments") or [])
    ]
    return {
        "id": msg["id"],
        "sender": _display_sender(msg),
        "mentioned_me": _is_mentioned(msg, agent),
        "content": msg.get("content", ""),
        "reply_to": ref.get("message_id"),
        "timestamp": msg.get("timestamp"),
        "attachments": attachments,
    }


def _render_mentions(text: str) -> tuple[str, list[str]]:
    """动态将 @agent / 别名 / @human 转成真实提及，并保留已有的已知 <@ID>。"""
    allowed_users: list[str] = []

    def _allow(uid: str) -> None:
        if uid and uid not in allowed_users:
            allowed_users.append(uid)

    def _repl(match: re.Match[str]) -> str:
        raw = match.group(1).lower()
        canonical = MENTION_ALIASES.get(raw)
        target = AGENTS.get(canonical) if canonical else None
        if not target:
            return match.group(0)
        _allow(target.discord_user_id)
        return f"<@{target.discord_user_id}>"

    rendered = MENTION_PATTERN.sub(_repl, text)
    if HUMAN_USER_ID and re.search(
        r"(?<![A-Za-z0-9_])@human(?![A-Za-z0-9_])", rendered, flags=re.I
    ):
        rendered = re.sub(
            r"(?<![A-Za-z0-9_])@human(?![A-Za-z0-9_])",
            f"<@{HUMAN_USER_ID}>",
            rendered,
            flags=re.I,
        )
        _allow(HUMAN_USER_ID)

    known_ids = set(BOT_ID_TO_NAME.keys())
    if HUMAN_USER_ID:
        known_ids.add(HUMAN_USER_ID)
    for uid in re.findall(r"<@!?(\d+)>", rendered):
        if uid in known_ids:
            _allow(uid)

    return rendered, allowed_users


def _split_chunks(text: str, limit: int = 1900) -> list[str]:
    if len(text) <= limit:
        return [text]
    chunks: list[str] = []
    cur = text
    while len(cur) > limit:
        split_at = cur.rfind("\n", 0, limit)
        if split_at <= 0:
            split_at = limit
        chunks.append(cur[:split_at])
        cur = cur[split_at:].lstrip("\n")
    if cur:
        chunks.append(cur)
    return chunks


async def fetch_messages(
    agent: AgentConfig, channel_id: str, *, after: str | None = None, limit: int = 50
) -> list[dict[str, Any]]:
    params: dict[str, Any] = {"limit": max(1, min(limit, 100))}
    if after:
        params["after"] = after
    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.get(
            f"{DISCORD_API}/channels/{channel_id}/messages",
            headers=_headers(agent),
            params=params,
        )
        resp.raise_for_status()
        msgs = resp.json()
    msgs.sort(key=lambda m: int(m["id"]))
    return msgs


async def count_consecutive_bot_turns(agent: AgentConfig, channel_id: str) -> int:
    msgs = await fetch_messages(
        agent, channel_id, limit=min(50, MAX_CONSECUTIVE_BOT_TURNS + 5)
    )
    consecutive = 0
    for m in reversed(msgs):
        author = m.get("author") or {}
        uid = str(author.get("id", ""))
        if uid in BOT_ID_TO_NAME or author.get("bot"):
            consecutive += 1
        else:
            break
    return consecutive


# ---------- MCP 工具 ----------
mcp = FastMCP(
    "discord-team-mcp",
    stateless_http=True,
    json_response=True,
    streamable_http_path="/mcp",
    transport_security=TransportSecuritySettings(
        enable_dns_rebinding_protection=False,  # 已在外层强制校验 Bearer Token，避免 Tunnel 报 421
    ),
)


@mcp.tool()
async def whoami() -> dict[str, str]:
    """Return the authenticated agent identity and default Discord channel ID."""
    agent = CURRENT_AGENT.get()
    return {"agent": agent.name, "default_channel_id": DEFAULT_CHANNEL_ID}


@mcp.tool()
async def read_unread(
    channel_id: str = "", limit: int = 20, advance_cursor: bool = True
) -> dict[str, Any]:
    """Read new Discord messages posted after this agent's cursor (excluding its own messages)."""
    agent = CURRENT_AGENT.get()
    cid = _resolve_channel(channel_id)
    cursor = get_cursor(agent.name, cid)
    msgs = await fetch_messages(agent, cid, after=cursor, limit=limit)

    if msgs and advance_cursor:
        set_cursor(agent.name, cid, msgs[-1]["id"])

    filtered = [
        _format_msg(m, agent)
        for m in msgs
        if str((m.get("author") or {}).get("id", "")) != agent.discord_user_id
    ]

    record_event(agent.name, "read_unread", True, f"count={len(filtered)}")

    return {
        "agent": agent.name,
        "channel_id": cid,
        "new_cursor": msgs[-1]["id"] if msgs else cursor,
        "count": len(filtered),
        "messages": filtered,
    }


@mcp.tool()
async def read_history(channel_id: str = "", limit: int = 20) -> dict[str, Any]:
    """Peek at the most recent Discord messages without advancing the unread cursor."""
    agent = CURRENT_AGENT.get()
    cid = _resolve_channel(channel_id)
    msgs = await fetch_messages(agent, cid, limit=limit)
    return {
        "agent": agent.name,
        "channel_id": cid,
        "count": len(msgs),
        "messages": [_format_msg(m, agent) for m in msgs],
    }


@mcp.tool()
async def post_message(
    content: str, channel_id: str = "", reply_to: str = ""
) -> dict[str, Any]:
    """Post a message to Discord as this authenticated agent. Use @muse, @codex, @dsh, or @human to mention."""
    agent = CURRENT_AGENT.get()
    cid = _resolve_channel(channel_id)
    text = (content or "").strip()
    if not text:
        raise ValueError("content cannot be empty")

    # 防无限互 @ 死循环闸门
    turns = await count_consecutive_bot_turns(agent, cid)
    if turns >= MAX_CONSECUTIVE_BOT_TURNS:
        return {
            "sent": False,
            "reason": f"已连续出现 {turns} 条 Bot 消息（上限 {MAX_CONSECUTIVE_BOT_TURNS}），已拦截。请等待人类发言后再继续。",
        }

    rendered, allowed_users = _render_mentions(text)
    chunks = _split_chunks(rendered)
    sent_ids: list[str] = []

    async with httpx.AsyncClient(timeout=15.0) as client:
        for idx, chunk in enumerate(chunks):
            payload: dict[str, Any] = {
                "content": chunk,
                "allowed_mentions": {"parse": [], "users": allowed_users},
            }
            if idx == 0 and reply_to.strip():
                payload["message_reference"] = {
                    "message_id": reply_to.strip(),
                    "fail_if_not_exists": False,
                }
            resp = await client.post(
                f"{DISCORD_API}/channels/{cid}/messages",
                headers=_headers(agent),
                json=payload,
            )
            resp.raise_for_status()
            sent_ids.append(resp.json()["id"])

    record_event(agent.name, "post_message", True, f"ids={len(sent_ids)}")

    return {
        "sent": True,
        "channel_id": cid,
        "message_ids": sent_ids,
        "sender": agent.name,
    }


# ---------- 普通 HTTP 端点 ----------
async def healthz(request: Request) -> JSONResponse:
    return JSONResponse({"ok": True})


async def check_unread(request: Request) -> JSONResponse:
    """非 AI 免费检测端点：给本地 watcher 脚本轮询用。"""
    agent = CURRENT_AGENT.get()
    cid = _resolve_channel(request.query_params.get("channel_id"))
    cursor = get_cursor(agent.name, cid)
    if cursor is None:
        # 首次调用将游标对齐到当前最新消息，避免历史刷屏唤醒
        latest = await fetch_messages(agent, cid, limit=1)
        if latest:
            set_cursor(agent.name, cid, latest[-1]["id"])
        return JSONResponse(
            {"agent": agent.name, "has_unread": False, "mentioned": False, "count": 0}
        )

    msgs = await fetch_messages(agent, cid, after=cursor, limit=50)
    others = [
        m
        for m in msgs
        if str((m.get("author") or {}).get("id", "")) != agent.discord_user_id
    ]
    mentioned = any(_is_mentioned(m, agent) for m in others)

    record_event(
        agent.name,
        "GET /check",
        True,
        f"unread={len(others)} mentioned={mentioned}",
    )

    return JSONResponse(
        {
            "agent": agent.name,
            "channel_id": cid,
            "has_unread": bool(others),
            "mentioned": mentioned,
            "count": len(others),
        }
    )


async def upload_file(request: Request) -> JSONResponse:
    """支持 multipart/form-data 上传图片或文件到 Discord 频道（Bearer 鉴权）。"""
    agent = CURRENT_AGENT.get()
    form = await request.form()

    file_obj = form.get("file")
    if file_obj is None or not hasattr(file_obj, "read"):
        return JSONResponse({"error": "missing file field"}, status_code=400)

    cid = _resolve_channel(str(form.get("channel_id") or ""))
    content = str(form.get("content") or "").strip()
    reply_to = str(form.get("reply_to") or "").strip()

    turns = await count_consecutive_bot_turns(agent, cid)
    if turns >= MAX_CONSECUTIVE_BOT_TURNS:
        return JSONResponse(
            {
                "sent": False,
                "reason": f"已连续出现 {turns} 条 Bot 消息（上限 {MAX_CONSECUTIVE_BOT_TURNS}），已拦截。",
            },
            status_code=429,
        )

    data = await file_obj.read()
    if len(data) > 20 * 1024 * 1024:
        return JSONResponse({"error": "file exceeds 20MB limit"}, status_code=413)

    filename = getattr(file_obj, "filename", None) or "image.png"
    content_type = getattr(file_obj, "content_type", None) or "application/octet-stream"

    rendered, allowed_users = _render_mentions(content)
    payload: dict[str, Any] = {
        "allowed_mentions": {"parse": [], "users": allowed_users},
    }
    if rendered:
        payload["content"] = rendered[:1900]
    if reply_to:
        payload["message_reference"] = {
            "message_id": reply_to,
            "fail_if_not_exists": False,
        }

    # 注意：multipart 上传不能手动带 Content-Type: application/json
    upload_headers = {
        "Authorization": f"Bot {agent.discord_token}",
        "User-Agent": "DiscordBot (https://localhost, 1.0)",
    }
    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.post(
            f"{DISCORD_API}/channels/{cid}/messages",
            headers=upload_headers,
            data={"payload_json": json.dumps(payload)},
            files={"files[0]": (filename, data, content_type)},
        )
        resp.raise_for_status()
        msg_id = resp.json()["id"]

    return JSONResponse(
        {"sent": True, "channel_id": cid, "message_id": msg_id, "sender": agent.name}
    )


# ---------- 统一外层 Bearer Auth 中间件 ----------
def _lookup_agent(auth_header: str) -> AgentConfig | None:
    if not auth_header.startswith("Bearer "):
        return None
    token = auth_header[7:].strip()
    if not token:
        return None
    for agent in AGENTS.values():
        if hmac.compare_digest(token, agent.mcp_key):
            return agent
    return None


async def ui_page(request: Request) -> HTMLResponse:
    if not DASHBOARD_HTML.exists():
        return HTMLResponse("<h1>dashboard.html not found</h1>", status_code=404)
    return HTMLResponse(DASHBOARD_HTML.read_text(encoding="utf-8"))


async def api_overview(request: Request) -> JSONResponse:
    cid = _resolve_channel(request.query_params.get("channel_id"))
    probe_agent = next(iter(AGENTS.values()))
    turns = 0
    latest_msgs: list[dict[str, Any]] = []
    try:
        latest_msgs = await fetch_messages(probe_agent, cid, limit=50)
        turns = 0
        for m in reversed(latest_msgs):
            author = m.get("author") or {}
            uid = str(author.get("id", ""))
            if uid in BOT_ID_TO_NAME or author.get("bot"):
                turns += 1
            else:
                break
    except Exception as e:
        record_event("admin", "overview", False, str(e))

    agents_info = []
    for a in AGENTS.values():
        cur = get_cursor(a.name, cid)
        unread = 0
        mentioned = False
        err = ""
        try:
            if cur is not None:
                after_msgs = [m for m in latest_msgs if int(m["id"]) > int(cur)]
                # 若本地缓存未覆盖到游标，补查一次
                if latest_msgs and int(latest_msgs[0]["id"]) > int(cur):
                    after_msgs = await fetch_messages(a, cid, after=cur, limit=50)
                others = [
                    m
                    for m in after_msgs
                    if str((m.get("author") or {}).get("id", "")) != a.discord_user_id
                ]
                unread = len(others)
                mentioned = any(_is_mentioned(m, a) for m in others)
        except Exception as e:
            err = str(e)
        agents_info.append(
            {
                "name": a.name,
                "discord_user_id": a.discord_user_id,
                "cursor": cur,
                "unread_count": unread,
                "has_unread": unread > 0,
                "mentioned": mentioned,
                "error": err,
            }
        )
    return JSONResponse(
        {
            "channel_id": cid,
            "max_bot_turns": MAX_CONSECUTIVE_BOT_TURNS,
            "consecutive_bot_turns": turns,
            "agents": agents_info,
        }
    )


async def api_check_bots(request: Request) -> JSONResponse:
    cid = _resolve_channel(request.query_params.get("channel_id"))
    results = []
    for a in AGENTS.values():
        t0 = time.perf_counter()
        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                me_r = await client.get(f"{DISCORD_API}/users/@me", headers=_headers(a))
                ch_r = await client.get(
                    f"{DISCORD_API}/channels/{cid}/messages",
                    headers=_headers(a),
                    params={"limit": 5},
                )
            ms = int((time.perf_counter() - t0) * 1000)
            if me_r.is_error or ch_r.is_error:
                status = ch_r.status_code if ch_r.is_error else me_r.status_code
                body = (ch_r.text if ch_r.is_error else me_r.text)[:120]
                results.append(
                    {
                        "agent": a.name,
                        "ok": False,
                        "status": status,
                        "error": body,
                        "latency_ms": ms,
                    }
                )
                record_event(
                    "admin", f"check:{a.name}", False, f"HTTP {status} {body}", ms
                )
                continue

            me = me_r.json()
            sample = ch_r.json()
            others = [
                m
                for m in sample
                if str((m.get("author") or {}).get("id", "")) != a.discord_user_id
            ]
            suspected_no_intent = bool(others) and all(
                not (m.get("content") or "") and not (m.get("attachments") or [])
                for m in others
            )
            results.append(
                {
                    "agent": a.name,
                    "ok": True,
                    "username": me.get("username"),
                    "real_id": str(me.get("id", "")),
                    "id_match": str(me.get("id", "")) == a.discord_user_id,
                    "suspected_no_intent": suspected_no_intent,
                    "latency_ms": ms,
                }
            )
            record_event("admin", f"check:{a.name}", True, me.get("username", ""), ms)
        except Exception as e:
            ms = int((time.perf_counter() - t0) * 1000)
            results.append(
                {"agent": a.name, "ok": False, "error": str(e), "latency_ms": ms}
            )
            record_event("admin", f"check:{a.name}", False, str(e), ms)
    return JSONResponse({"results": results})


async def api_messages(request: Request) -> JSONResponse:
    cid = _resolve_channel(request.query_params.get("channel_id"))
    as_name = request.query_params.get("as_agent", "muse")
    limit = max(1, min(int(request.query_params.get("limit", "30")), 50))
    viewer = AGENTS.get(as_name) or next(iter(AGENTS.values()))
    msgs = await fetch_messages(viewer, cid, limit=limit)
    out = []
    for m in msgs:
        fmt = _format_msg(m, viewer)
        fmt["mentions"] = [
            {"id": u.get("id"), "username": u.get("username")}
            for u in (m.get("mentions") or [])
        ]
        fmt["mentioned_map"] = {
            name: _is_mentioned(m, ag) for name, ag in AGENTS.items()
        }
        fmt["raw"] = {
            "id": m.get("id"),
            "author": {
                "id": (m.get("author") or {}).get("id"),
                "username": (m.get("author") or {}).get("username"),
                "bot": (m.get("author") or {}).get("bot", False),
            },
            "content": m.get("content"),
            "mentions": fmt["mentions"],
            "message_reference": m.get("message_reference"),
            "attachments": fmt["attachments"],
        }
        out.append(fmt)
    return JSONResponse({"channel_id": cid, "as_agent": viewer.name, "messages": out})


async def api_cursor(request: Request) -> JSONResponse:
    body = await request.json()
    agent_name = str(body.get("agent") or "").strip()
    if agent_name not in AGENTS:
        return JSONResponse({"error": "unknown agent"}, status_code=400)
    cid = _resolve_channel(str(body.get("channel_id") or ""))
    action = str(body.get("action") or "")
    if action == "reset":
        delete_cursor(agent_name, cid)
        record_event("admin", "cursor:reset", True, agent_name)
        return JSONResponse({"ok": True, "cursor": None})
    if action == "latest":
        latest = await fetch_messages(AGENTS[agent_name], cid, limit=1)
        new_id = latest[-1]["id"] if latest else None
        if new_id:
            set_cursor(agent_name, cid, new_id)
        record_event("admin", "cursor:latest", True, f"{agent_name}->{new_id}")
        return JSONResponse({"ok": True, "cursor": new_id})
    last_id = str(body.get("last_id") or "").strip()
    if not last_id.isdigit():
        return JSONResponse({"error": "invalid last_id"}, status_code=400)
    set_cursor(agent_name, cid, last_id)
    record_event("admin", "cursor:set", True, f"{agent_name}->{last_id}")
    return JSONResponse({"ok": True, "cursor": last_id})


async def api_preview_mentions(request: Request) -> JSONResponse:
    body = await request.json()
    rendered, allowed_users = _render_mentions(str(body.get("content") or ""))
    return JSONResponse(
        {
            "rendered": rendered,
            "allowed_mentions": {"parse": [], "users": allowed_users},
        }
    )


async def api_send(request: Request) -> JSONResponse:
    form = await request.form()
    sender_name = str(form.get("sender") or next(iter(AGENTS))).strip()
    agent = AGENTS.get(sender_name)
    if agent is None:
        return JSONResponse({"error": "unknown sender"}, status_code=400)
    cid = _resolve_channel(str(form.get("channel_id") or ""))
    content = str(form.get("content") or "").strip()
    reply_to = str(form.get("reply_to") or "").strip()
    file_obj = form.get("file")

    turns = await count_consecutive_bot_turns(agent, cid)
    if turns >= MAX_CONSECUTIVE_BOT_TURNS:
        record_event(agent.name, "ui:send", False, f"rate-limit turns={turns}")
        return JSONResponse(
            {
                "sent": False,
                "reason": f"已连续出现 {turns} 条 Bot 消息（上限 {MAX_CONSECUTIVE_BOT_TURNS}）",
            }
        )

    rendered, allowed_users = _render_mentions(content)
    t0 = time.perf_counter()
    if file_obj is not None and hasattr(file_obj, "read"):
        data = await file_obj.read()
        if len(data) > 20 * 1024 * 1024:
            return JSONResponse({"error": "file exceeds 20MB limit"}, status_code=413)
        filename = getattr(file_obj, "filename", None) or "image.png"
        content_type = (
            getattr(file_obj, "content_type", None) or "application/octet-stream"
        )
        payload: dict[str, Any] = {
            "allowed_mentions": {"parse": [], "users": allowed_users}
        }
        if rendered:
            payload["content"] = rendered[:1900]
        if reply_to:
            payload["message_reference"] = {
                "message_id": reply_to,
                "fail_if_not_exists": False,
            }
        upload_headers = {
            "Authorization": f"Bot {agent.discord_token}",
            "User-Agent": "DiscordBot (https://localhost, 1.0)",
        }
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(
                f"{DISCORD_API}/channels/{cid}/messages",
                headers=upload_headers,
                data={"payload_json": json.dumps(payload)},
                files={"files[0]": (filename, data, content_type)},
            )
            resp.raise_for_status()
            sent_ids = [resp.json()["id"]]
    else:
        chunks = _split_chunks(rendered)
        sent_ids = []
        async with httpx.AsyncClient(timeout=20.0) as client:
            for idx, chunk in enumerate(chunks):
                payload = {
                    "content": chunk,
                    "allowed_mentions": {"parse": [], "users": allowed_users},
                }
                if idx == 0 and reply_to:
                    payload["message_reference"] = {
                        "message_id": reply_to,
                        "fail_if_not_exists": False,
                    }
                resp = await client.post(
                    f"{DISCORD_API}/channels/{cid}/messages",
                    headers=_headers(agent),
                    json=payload,
                )
                resp.raise_for_status()
                sent_ids.append(resp.json()["id"])

    ms = int((time.perf_counter() - t0) * 1000)
    record_event(agent.name, "ui:send", True, f"ids={len(sent_ids)}", ms)
    return JSONResponse({"sent": True, "sender": agent.name, "message_ids": sent_ids})


async def api_events(request: Request) -> JSONResponse:
    f = request.query_params.get("agent", "").strip()
    items = [e for e in EVENTS if not f or e["agent"] == f]
    return JSONResponse({"events": items})


async def api_events_clear(request: Request) -> JSONResponse:
    EVENTS.clear()
    return JSONResponse({"ok": True})


async def _build_state_snapshot(
    cid: str, as_name: str, limit: int
) -> tuple[dict[str, Any], dict[str, Any]]:
    viewer = AGENTS.get(as_name) or next(iter(AGENTS.values()))
    latest_msgs = await fetch_messages(viewer, cid, limit=max(limit, 50))

    turns = 0
    for m in reversed(latest_msgs):
        author = m.get("author") or {}
        uid = str(author.get("id", ""))
        if uid in BOT_ID_TO_NAME or author.get("bot"):
            turns += 1
        else:
            break

    agents_info = []
    for a in AGENTS.values():
        cur = get_cursor(a.name, cid)
        unread = 0
        mentioned = False
        err = ""
        try:
            if cur is not None:
                after_msgs = [m for m in latest_msgs if int(m["id"]) > int(cur)]
                if latest_msgs and int(latest_msgs[0]["id"]) > int(cur):
                    after_msgs = await fetch_messages(a, cid, after=cur, limit=50)
                others = [
                    m
                    for m in after_msgs
                    if str((m.get("author") or {}).get("id", "")) != a.discord_user_id
                ]
                unread = len(others)
                mentioned = any(_is_mentioned(m, a) for m in others)
        except Exception as e:
            err = str(e)
        agents_info.append(
            {
                "name": a.name,
                "discord_user_id": a.discord_user_id,
                "cursor": cur,
                "unread_count": unread,
                "has_unread": unread > 0,
                "mentioned": mentioned,
                "error": err,
            }
        )

    overview = {
        "channel_id": cid,
        "max_bot_turns": MAX_CONSECUTIVE_BOT_TURNS,
        "consecutive_bot_turns": turns,
        "agents": agents_info,
    }

    sliced = latest_msgs[-limit:]
    out = []
    for m in sliced:
        fmt = _format_msg(m, viewer)
        fmt["mentions"] = [
            {"id": u.get("id"), "username": u.get("username")}
            for u in (m.get("mentions") or [])
        ]
        fmt["mentioned_map"] = {
            name: _is_mentioned(m, ag) for name, ag in AGENTS.items()
        }
        fmt["raw"] = {
            "id": m.get("id"),
            "author": {
                "id": (m.get("author") or {}).get("id"),
                "username": (m.get("author") or {}).get("username"),
                "bot": (m.get("author") or {}).get("bot", False),
            },
            "content": m.get("content"),
            "mentions": fmt["mentions"],
            "message_reference": m.get("message_reference"),
            "attachments": fmt["attachments"],
        }
        out.append(fmt)

    messages_data = {"channel_id": cid, "as_agent": viewer.name, "messages": out}
    return overview, messages_data


async def api_stream(request: Request) -> StreamingResponse:
    cid = _resolve_channel(request.query_params.get("channel_id"))
    as_name = request.query_params.get("as_agent", "muse")
    limit = max(1, min(int(request.query_params.get("limit", "30")), 50))
    log_agent = request.query_params.get("log_agent", "").strip()

    async def event_gen():
        last_seq = -1
        last_sig = ""
        last_discord_poll = 0.0
        last_ping = time.monotonic()

        while True:
            if await request.is_disconnected():
                break

            now = time.monotonic()

            # 1. 内存事件日志：毫秒级增量推送（0 Discord 请求）
            if EVENT_SEQ != last_seq:
                if last_seq == -1:
                    batch = [
                        e for e in EVENTS if not log_agent or e["agent"] == log_agent
                    ]
                    yield f"event: events_reset\ndata: {json.dumps({'events': batch}, ensure_ascii=False)}\n\n"
                else:
                    new_items = [
                        e
                        for e in reversed(EVENTS)
                        if e["seq"] > last_seq
                        and (not log_agent or e["agent"] == log_agent)
                    ]
                    if new_items:
                        yield f"event: events_append\ndata: {json.dumps({'events': new_items}, ensure_ascii=False)}\n\n"
                last_seq = EVENT_SEQ
                last_ping = now

            # 2. Discord 状态与消息：每 5 秒检查一次，内容/游标真变了才推送
            if now - last_discord_poll >= 5.0:
                last_discord_poll = now
                try:
                    overview, messages_data = await _build_state_snapshot(
                        cid, as_name, limit
                    )
                    sig_src = json.dumps(
                        {
                            "o": overview,
                            "m": [
                                (
                                    x["id"],
                                    x["content"],
                                    x["mentions"],
                                    x["mentioned_map"],
                                    x["attachments"],
                                )
                                for x in messages_data["messages"]
                            ],
                        },
                        ensure_ascii=False,
                        sort_keys=True,
                    )
                    sig = hashlib.md5(sig_src.encode("utf-8")).hexdigest()
                    if sig != last_sig:
                        last_sig = sig
                        payload = json.dumps(
                            {"overview": overview, "messages": messages_data},
                            ensure_ascii=False,
                        )
                        yield f"event: state\ndata: {payload}\n\n"
                        last_ping = now
                except Exception as e:
                    yield f"event: err\ndata: {json.dumps({'error': str(e)}, ensure_ascii=False)}\n\n"
                    last_ping = now

            # 3. 每 15 秒发心跳，防止 Cloudflare Tunnel / 代理断开空闲连接
            if now - last_ping >= 15.0:
                yield ": ping\n\n"
                last_ping = now

            await asyncio.sleep(0.5)

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


class BearerAuthMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            path = scope.get("path", "")
            # 健康检查与静态登录页免鉴权
            if path in ("/healthz", "/ui", "/ui/"):
                await self.app(scope, receive, send)
                return

            headers = {k.lower(): v for k, v in scope.get("headers", [])}
            auth = headers.get(b"authorization", b"").decode("latin1")

            # 管理台 API 单独使用 ADMIN_UI_KEY
            if path.startswith("/api/"):
                if not ADMIN_UI_KEY:
                    resp = JSONResponse(
                        {"error": "ADMIN_UI_KEY not configured"}, status_code=403
                    )
                    await resp(scope, receive, send)
                    return
                token = auth[7:].strip() if auth.startswith("Bearer ") else ""
                if not token or not hmac.compare_digest(token, ADMIN_UI_KEY):
                    resp = JSONResponse({"error": "Unauthorized"}, status_code=401)
                    await resp(scope, receive, send)
                    return
                await self.app(scope, receive, send)
                return

            # 其余路径（/mcp、/check、/upload）沿用 3 个 Agent 各自 Token
            agent = _lookup_agent(auth)
            if agent is None:
                resp = JSONResponse({"error": "Unauthorized"}, status_code=401)
                await resp(scope, receive, send)
                return
            if b"accept" not in headers and path == "/mcp":
                new_headers = list(scope.get("headers", []))
                new_headers.append((b"accept", b"application/json, text/event-stream"))
                scope = dict(scope, headers=new_headers)

            token_var = CURRENT_AGENT.set(agent)
            try:
                await self.app(scope, receive, send)
            finally:
                CURRENT_AGENT.reset(token_var)
            return

        await self.app(scope, receive, send)


# ---------- 组装 ASGI App ----------
mcp_subapp = mcp.streamable_http_app()


@asynccontextmanager
async def lifespan(app: Starlette):
    init_db()
    async with mcp.session_manager.run():
        yield


inner_app = Starlette(
    routes=[
        Route("/ui", ui_page, methods=["GET"]),
        Route("/api/stream", api_stream, methods=["GET"]),
        Route("/api/overview", api_overview, methods=["GET"]),
        Route("/api/check-bots", api_check_bots, methods=["GET"]),
        Route("/api/messages", api_messages, methods=["GET"]),
        Route("/api/cursor", api_cursor, methods=["POST"]),
        Route("/api/preview-mentions", api_preview_mentions, methods=["POST"]),
        Route("/api/send", api_send, methods=["POST"]),
        Route("/api/events", api_events, methods=["GET"]),
        Route("/api/events/clear", api_events_clear, methods=["POST"]),
        Route("/healthz", healthz, methods=["GET"]),
        Route("/check", check_unread, methods=["GET"]),
        Route("/upload", upload_file, methods=["POST"]),
        *mcp_subapp.routes,  # 直接挂到根路由，保证 POST /mcp 无 307 重定向
    ],
    lifespan=lifespan,
)

app = BearerAuthMiddleware(inner_app)

if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=int(os.getenv("PORT", "8765")))
