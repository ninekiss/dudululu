from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path

import httpx
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent / ".env")

PORT = os.getenv("PORT", "8765").strip()
MODE = os.getenv("WATCHER_MODE", "headless").strip().lower()
CHECK_URL = os.getenv("WATCHER_CHECK_URL", f"http://127.0.0.1:{PORT}/check").strip()
CHANNEL_ID = os.getenv("WATCHER_CHANNEL_ID", "").strip()
KEY = os.getenv("DSH_MCP_KEY", "").strip()
INTERVAL_SEC = max(1.0, float(os.getenv("WATCHER_INTERVAL_SEC", "20")))
HTTP_TIMEOUT = float(os.getenv("WATCHER_HTTP_TIMEOUT", "10"))
PROMPT = os.getenv(
    "WATCHER_PROMPT",
    "Discord频道有新消息@dsh，请调用 read_unread 处理并按需用 post_message 回复。",
).strip()

# headless 配置
DSH_BIN = os.getenv("DSH_BIN", "dsh").strip()
HEADLESS_SESSION_ID = os.getenv("DSH_SESSION_ID", "").strip()
DSH_CWD = Path(
    os.getenv("WATCHER_DSH_CWD") or (Path(__file__).resolve().parent / "dsh-workspace")
)

# gui 配置（dsh-mesh-inject）
GUI_SESSION_ID = os.getenv("WATCHER_GUI_SESSION_ID", "").strip()
GUI_INJECT_URL = os.getenv(
    "WATCHER_GUI_INJECT_URL", "http://127.0.0.1:3560/dsh-mesh/inject"
).strip()
GUI_INJECT_TOKEN = os.getenv("WATCHER_GUI_INJECT_TOKEN", "").strip()
if MODE == "gui" and not GUI_INJECT_TOKEN:
    raise SystemExit("gui 模式下缺少 WATCHER_GUI_INJECT_TOKEN，请在 .env 中设置。")

gui_headers = {"Authorization": f"Bearer {GUI_INJECT_TOKEN}"}
check_trust_env = not CHECK_URL.startswith(
    ("http://127.0.0.1", "http://localhost", "http://[::1]")
)
gui_trust_env = not GUI_INJECT_URL.startswith(
    ("http://127.0.0.1", "http://localhost", "http://[::1]")
)
GUI_WAIT_MS = int(os.getenv("WATCHER_GUI_WAIT_MS", "300000"))

if MODE not in ("headless", "gui"):
    raise SystemExit(f"WATCHER_MODE 只能是 headless 或 gui，当前值: {MODE}")
if not KEY:
    raise SystemExit("缺少 DSH_MCP_KEY")

target_session = HEADLESS_SESSION_ID if MODE == "headless" else GUI_SESSION_ID
if not target_session:
    need = "DSH_SESSION_ID" if MODE == "headless" else "WATCHER_GUI_SESSION_ID"
    raise SystemExit(f"{MODE} 模式下缺少 {need}")

if MODE == "headless":
    DSH_CWD.mkdir(parents=True, exist_ok=True)
    dsh_exe = shutil.which(DSH_BIN) or DSH_BIN

headers = {"Authorization": f"Bearer {KEY}"}
params = {"channel_id": CHANNEL_ID} if CHANNEL_ID else None
seq = 0

print(
    f"[watcher] 启动 | mode={MODE} | url={CHECK_URL} | session={target_session} | interval={INTERVAL_SEC}s"
)

while True:
    try:
        with httpx.Client(trust_env=check_trust_env) as check_client:
            r = check_client.get(
                CHECK_URL, headers=headers, params=params, timeout=HTTP_TIMEOUT
            )
            r.raise_for_status()
            mentioned = r.json().get("mentioned")

        if mentioned:
            seq += 1
            print(f"[watcher] (#{seq}) 检测到 @dsh 新消息，mode={MODE} 正在唤醒...")
            if MODE == "headless":
                subprocess.run(
                    [dsh_exe, "headless", "--session-id", target_session, PROMPT],
                    cwd=str(DSH_CWD),
                    check=False,
                )
            else:
                # 加唯一前缀，并 wait=True 等本轮跑完，避免上一轮未结束就重复往队列塞消息
                msg = f"[discord-watch #{seq}] {PROMPT}"
                with httpx.Client(trust_env=gui_trust_env) as gui_client:
                    resp = gui_client.post(
                        GUI_INJECT_URL,
                        headers=gui_headers,
                        json={
                            "sessionId": target_session,
                            "message": msg,
                            "mode": "queue",
                            "wait": True,
                            "timeoutMs": GUI_WAIT_MS,
                        },
                        timeout=(GUI_WAIT_MS / 1000) + 20,
                    )
                if resp.is_error:
                    print(
                        f"[watcher] (#{seq}) inject HTTP {resp.status_code}: {resp.text}"
                    )
                resp.raise_for_status()
                res = resp.json()
                print(
                    f"[watcher] (#{seq}) GUI 投递完成 | ok={res.get('ok')} waitTimeout={res.get('waitTimeout')}"
                )
    except Exception as e:
        print("[watcher] error:", e)
    time.sleep(INTERVAL_SEC)
