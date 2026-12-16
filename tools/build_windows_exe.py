"""Build the portable Windows ThaiCue.exe preview via PyInstaller (offline, no models bundled)."""
import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills" / "thaicue" / "scripts"


def build_exe(dist_dir, dry_run=False, make_zip=False):
    entry = SCRIPTS / "thaicue.py"
    if not entry.is_file():
        raise ValueError("缺少主入口脚本 thaicue.py")
    has_pyinstaller = importlib.util.find_spec("PyInstaller") is not None
    if dry_run:
        return {"state": "ready" if has_pyinstaller else "missing_pyinstaller",
                "pyinstaller": has_pyinstaller, "entry": str(entry), "dist": str(dist_dir)}
    if not has_pyinstaller:
        raise ValueError("未安装 PyInstaller，请先在构建环境安装 pyinstaller 后重试")
    dist_dir = Path(dist_dir).absolute()
    work_dir = dist_dir / "_build_work"
    dist_dir.mkdir(parents=True, exist_ok=True)
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean", "--onefile", "--console",
        "--name", "ThaiCue",
        "--paths", str(SCRIPTS),
        "--distpath", str(dist_dir),
        "--workpath", str(work_dir),
        "--specpath", str(work_dir),
        str(entry),
    ]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    exe = dist_dir / ("ThaiCue.exe" if sys.platform == "win32" else "ThaiCue")
    if proc.returncode or not exe.is_file():
        raise ValueError("PyInstaller 构建失败，请检查本机 Python 与构建日志")
    result = {
        "state": "built",
        "exe": str(exe),
        "sha256": hashlib.sha256(exe.read_bytes()).hexdigest(),
    }
    if make_zip:
        zpath = dist_dir / "ThaiCue-win64-preview.zip"
        with zipfile.ZipFile(zpath, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.write(exe, arcname=exe.name)
            zf.write(ROOT / "README.md", arcname="README.md")
        result["zip"] = str(zpath)
        result["zip_sha256"] = hashlib.sha256(zpath.read_bytes()).hexdigest()
    return result


def main():
    parser = argparse.ArgumentParser(description="使用 PyInstaller 打包 Windows 便携版 ThaiCue.exe（仅标准库路径）")
    parser.add_argument("--dist", type=Path, default=ROOT / "dist")
    parser.add_argument("--zip", action="store_true", help="同时打包为便携 ZIP")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    try:
        res = build_exe(args.dist, dry_run=args.dry_run, make_zip=args.zip)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        print(json.dumps({"state": "blocked", "error": str(exc)}, ensure_ascii=False))
        return 2
    print(json.dumps(res, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
