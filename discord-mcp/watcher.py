from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import httpx
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent / ".env")

PORT = os.getenv("PORT", "8765").strip()
DEFAULT_CHECK_URL = os.getenv(
    "WATCHER_CHECK_URL", f"http://127.0.0.1:{PORT}/check"
).strip()
DEFAULT_CHANNEL_ID = os.getenv("WATCHER_CHANNEL_ID", "").strip()
DEFAULT_INTERVAL = max(1.0, float(os.getenv("WATCHER_INTERVAL_SEC", "20")))
DEFAULT_TIMEOUT = float(os.getenv("WATCHER_HTTP_TIMEOUT", "10"))
DEFAULT_CWD = Path(
    os.getenv("WATCHER_DSH_CWD") or (Path(__file__).resolve().parent / "dsh-workspace")
)


def is_local_url(url: str) -> bool:
    return url.startswith(("http://127.0.0.1", "http://localhost", "http://[::1]"))


@dataclass
class WatchTarget:
    name: str
    mode: str  # headless | gui
    mcp_key: str
    check_url: str
    channel_id: str
    interval_sec: float
    http_timeout: float
    prompt: str
    # headless
    bin_name: str = "dsh"
    session_id: str = ""
    cwd: Path = DEFAULT_CWD
    # gui (dsh-mesh-inject)
    inject_url: str = "http://127.0.0.1:3560/dsh-mesh/inject"
    inject_token: str = ""
    wait_ms: int = 300000


def build_target(name: str) -> WatchTarget:
    prefix = name.upper()
    mcp_key = os.getenv(f"{prefix}_MCP_KEY", "").strip()
    if not mcp_key:
        raise SystemExit(f"缺少 {prefix}_MCP_KEY")

    # 兼容你现有针对 dsh 的变量名；其他 agent 可用 CODEX_WATCHER_MODE 等
    if name == "dsh":
        mode = os.getenv("WATCHER_MODE", "headless").strip().lower()
        session_id = os.getenv("DSH_SESSION_ID", "").strip()
        bin_name = os.getenv("DSH_BIN", "dsh").strip()
        prompt = os.getenv(
            "WATCHER_PROMPT",
            "Discord频道有新消息@dsh，请调用 read_unread 处理并按需用 post_message 回复。",
        ).strip()
        gui_session = os.getenv("WATCHER_GUI_SESSION_ID", "").strip()
        inject_url = os.getenv(
            "WATCHER_GUI_INJECT_URL", "http://127.0.0.1:3560/dsh-mesh/inject"
        ).strip()
        inject_token = os.getenv("WATCHER_GUI_INJECT_TOKEN", "").strip()
        wait_ms = int(os.getenv("WATCHER_GUI_WAIT_MS", "300000"))
    else:
        mode = os.getenv(f"{prefix}_WATCHER_MODE", "headless").strip().lower()
        session_id = os.getenv(f"{prefix}_WATCHER_SESSION_ID", "").strip()
        bin_name = os.getenv(f"{prefix}_WATCHER_BIN", name).strip()
        prompt = os.getenv(
            f"{prefix}_WATCHER_PROMPT",
            f"Discord频道有新消息@{name}，请调用 read_unread 处理并按需用 post_message 回复。",
        ).strip()
        gui_session = session_id
        inject_url = os.getenv(f"{prefix}_WATCHER_INJECT_URL", "").strip()
        inject_token = os.getenv(f"{prefix}_WATCHER_INJECT_TOKEN", "").strip()
        wait_ms = int(os.getenv(f"{prefix}_WATCHER_WAIT_MS", "300000"))

    if mode not in ("headless", "gui"):
        raise SystemExit(f"{name} 的 mode 只能是 headless 或 gui，当前值: {mode}")

    target_session = gui_session if mode == "gui" else session_id
    if not target_session:
        raise SystemExit(f"{name} ({mode}) 缺少对应的 session_id 配置")
    if mode == "gui" and (not inject_url or not inject_token):
        raise SystemExit(f"{name} (gui) 缺少 inject_url 或 inject_token 配置")

    return WatchTarget(
        name=name,
        mode=mode,
        mcp_key=mcp_key,
        check_url=os.getenv(f"{prefix}_WATCHER_CHECK_URL", DEFAULT_CHECK_URL).strip(),
        channel_id=os.getenv(
            f"{prefix}_WATCHER_CHANNEL_ID", DEFAULT_CHANNEL_ID
        ).strip(),
        interval_sec=max(
            1.0,
            float(os.getenv(f"{prefix}_WATCHER_INTERVAL_SEC", str(DEFAULT_INTERVAL))),
        ),
        http_timeout=float(
            os.getenv(f"{prefix}_WATCHER_HTTP_TIMEOUT", str(DEFAULT_TIMEOUT))
        ),
        prompt=prompt,
        bin_name=bin_name,
        session_id=target_session,
        cwd=Path(os.getenv(f"{prefix}_WATCHER_CWD") or DEFAULT_CWD),
        inject_url=inject_url,
        inject_token=inject_token,
        wait_ms=wait_ms,
    )


def run_cli_sync(t: WatchTarget) -> None:
    """在工作线程里同步执行 CLI，避免阻塞事件循环及 Windows .cmd 兼容问题。"""
    t.cwd.mkdir(parents=True, exist_ok=True)
    exe = shutil.which(t.bin_name) or t.bin_name
    if t.name == "dsh":
        cmd = [exe, "headless", "--session-id", t.session_id, t.prompt]
    elif t.name == "codex":
        cmd = [exe, "exec", "resume", t.session_id, t.prompt]
    else:
        cmd = [exe, t.prompt]
    subprocess.run(cmd, cwd=str(t.cwd), check=False)


async def watch_one(t: WatchTarget) -> None:
    check_headers = {"Authorization": f"Bearer {t.mcp_key}"}
    params = {"channel_id": t.channel_id} if t.channel_id else None
    seq = 0

    print(
        f"[{t.name}] 启动 | mode={t.mode} | session={t.session_id} | interval={t.interval_sec}s"
    )

    async with (
        httpx.AsyncClient(trust_env=not is_local_url(t.check_url)) as check_client,
        httpx.AsyncClient(trust_env=not is_local_url(t.inject_url)) as gui_client,
    ):
        while True:
            try:
                r = await check_client.get(
                    t.check_url,
                    headers=check_headers,
                    params=params,
                    timeout=t.http_timeout,
                )
                r.raise_for_status()
                if r.json().get("mentioned"):
                    seq += 1
                    print(
                        f"[{t.name}] (#{seq}) 检测到 @{t.name}，mode={t.mode} 正在唤醒..."
                    )
                    if t.mode == "headless":
                        await asyncio.to_thread(run_cli_sync, t)
                    else:
                        msg = f"[discord-watch #{seq}] {t.prompt}"
                        resp = await gui_client.post(
                            t.inject_url,
                            headers={"Authorization": f"Bearer {t.inject_token}"},
                            json={
                                "sessionId": t.session_id,
                                "message": msg,
                                "mode": "queue",
                                "wait": True,
                                "timeoutMs": t.wait_ms,
                            },
                            timeout=(t.wait_ms / 1000) + 20,
                        )
                        if resp.is_error:
                            print(
                                f"[{t.name}] (#{seq}) inject HTTP {resp.status_code}: {resp.text}"
                            )
                        resp.raise_for_status()
                        res = resp.json()
                        print(
                            f"[{t.name}] (#{seq}) GUI 投递完成 | ok={res.get('ok')} waitTimeout={res.get('waitTimeout')}"
                        )
            except asyncio.CancelledError:
                print(f"[{t.name}] 已停止")
                raise
            except Exception as e:
                print(f"[{t.name}] error:", e)
            await asyncio.sleep(t.interval_sec)


async def main() -> None:
    names = [
        n.strip().lower()
        for n in os.getenv("WATCHER_AGENTS", "dsh").split(",")
        if n.strip()
    ]
    if not names:
        raise SystemExit("WATCHER_AGENTS 为空")
    targets = [build_target(n) for n in names]
    await asyncio.gather(*(watch_one(t) for t in targets))


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n[watcher] 收到退出信号，已停止。")
