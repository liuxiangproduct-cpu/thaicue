"""Chrome/Edge Native Messaging host for auto-starting/restarting local `thaicue serve`.
Zero third-party dependencies. Runs strictly locally and binds to 127.0.0.1 only."""
import base64
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import time
from urllib.error import URLError
from urllib.request import urlopen

SCRIPTS = Path(__file__).resolve().parent
HOST_NAME = "com.thaicue.host"
FIXED_EXTENSION_ID = "ohmhdikklhgbpjlgkldfkiidhmhnnbgp"


def extension_id_from_key(b64_key):
    der = base64.b64decode(b64_key)
    digest = hashlib.sha256(der).hexdigest()[:32]
    return "".join(chr(97 + int(ch, 16)) for ch in digest)


def _read_runtime_cfg():
    cfg_path = SCRIPTS / "runtime.local.json"
    if cfg_path.is_file() and not cfg_path.is_symlink():
        try:
            data = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
            if isinstance(data, dict):
                return data
        except (ValueError, OSError):
            pass
    return {}


def _is_healthy(port):
    try:
        with urlopen(f"http://127.0.0.1:{int(port)}/api/health", timeout=1.5) as resp:
            return resp.status == 200
    except (URLError, OSError, ValueError):
        return False


def _launch_serve(port=18765):
    cfg = _read_runtime_cfg()
    py = cfg.get("python") or sys.executable
    if not py or not Path(py).is_file():
        return {"ok": False, "error": "未找到本机 Python 运行环境"}
    target_port = int(cfg.get("live_port") or port or 18765)
    if _is_healthy(target_port):
        return {"ok": True, "already_running": True, "port": target_port}

    cmd = [str(py), "-B", "-X", "utf8", str(SCRIPTS / "thaicue.py"),
           "serve", "--port", str(target_port)]
    kwargs = {
        "cwd": str(SCRIPTS.parents[2]),
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }
    if os.name == "nt":
        kwargs["creationflags"] = (
            getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) |
            getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
        )
    else:
        kwargs["start_new_session"] = True
    try:
        subprocess.Popen(cmd, **kwargs)
    except OSError as exc:
        return {"ok": False, "error": f"拉起本机服务失败: {exc}"}

    for _ in range(25):
        time.sleep(0.25)
        if _is_healthy(target_port):
            return {"ok": True, "restarted": True, "port": target_port}
    return {"ok": False, "error": "已尝试拉起本机服务，但等待超时，请稍后再点刷新"}


def _read_native_msg():
    raw_len = sys.stdin.buffer.read(4)
    if len(raw_len) < 4:
        return None
    length = struct.unpack("<I", raw_len)[0]
    if length <= 0 or length > 1024 * 64:
        return None
    payload = sys.stdin.buffer.read(length)
    return json.loads(payload.decode("utf-8"))


def _write_native_msg(obj):
    encoded = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    sys.stdout.buffer.write(struct.pack("<I", len(encoded)))
    sys.stdout.buffer.write(encoded)
    sys.stdout.buffer.flush()


def register_native_host(extension_ids=None, host_dir=None):
    """Register Chrome & Edge user-level Native Messaging host manifest (no admin needed)."""
    raw_ids = [FIXED_EXTENSION_ID] + list(extension_ids or [])
    ids = []
    for item in raw_ids:
        val = (item or "").strip()
        if val and val not in ids:
            ids.append(val)
    base = Path(host_dir).resolve() if host_dir else (Path.home() / ".thaicue-native-host")
    base.mkdir(parents=True, exist_ok=True)
    cfg = _read_runtime_cfg()
    py = cfg.get("python") or sys.executable
    if os.name == "nt":
        launcher = base / "thaicue_native_host.cmd"
        launcher.write_text(
            f'@echo off\r\n"{py}" -B -X utf8 "{SCRIPTS / "native_host.py"}" %*\r\n',
            encoding="utf-8",
        )
    else:
        launcher = base / "thaicue_native_host.sh"
        launcher.write_text(
            f'#!/bin/sh\nexec "{py}" -B -X utf8 "{SCRIPTS / "native_host.py"}" "$@"\n',
            encoding="utf-8",
        )
        launcher.chmod(0o755)
    manifest = {
        "name": HOST_NAME,
        "description": "ThaiCue Live local service auto-restart bridge",
        "path": str(launcher),
        "type": "stdio",
        "allowed_origins": [f"chrome-extension://{eid}/" for eid in ids],
    }
    manifest_path = base / f"{HOST_NAME}.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    registered = []
    if os.name == "nt":
        import winreg
        for key_path in (
            rf"Software\Google\Chrome\NativeMessagingHosts\{HOST_NAME}",
            rf"Software\Microsoft\Edge\NativeMessagingHosts\{HOST_NAME}",
        ):
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key_path) as k:
                winreg.SetValueEx(k, "", 0, winreg.REG_SZ, str(manifest_path))
                registered.append("HKCU\\" + key_path)
    elif sys.platform == "darwin":
        for folder in (
            Path.home() / "Library/Application Support/Google/Chrome/NativeMessagingHosts",
            Path.home() / "Library/Application Support/Microsoft Edge/NativeMessagingHosts",
        ):
            folder.mkdir(parents=True, exist_ok=True)
            dst = folder / f"{HOST_NAME}.json"
            dst.write_text(manifest_path.read_text(encoding="utf-8"), encoding="utf-8")
            registered.append(str(dst))
    else:
        for folder in (
            Path.home() / ".config/google-chrome/NativeMessagingHosts",
            Path.home() / ".config/chromium/NativeMessagingHosts",
        ):
            folder.mkdir(parents=True, exist_ok=True)
            dst = folder / f"{HOST_NAME}.json"
            dst.write_text(manifest_path.read_text(encoding="utf-8"), encoding="utf-8")
            registered.append(str(dst))
    return {"ok": True, "extension_ids": ids, "manifest": str(manifest_path), "registered": registered}


def main():
    if len(sys.argv) >= 2 and sys.argv[1] == "--register":
        res = register_native_host(sys.argv[2:])
        print(json.dumps(res, ensure_ascii=False))
        return 0
    msg = _read_native_msg()
    if not isinstance(msg, dict):
        return 0
    action = msg.get("action")
    if action in ("restart_serve", "ensure_serve"):
        res = _launch_serve(port=msg.get("port", 18765))
    else:
        res = {"ok": False, "error": "未知指令"}
    _write_native_msg(res)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
