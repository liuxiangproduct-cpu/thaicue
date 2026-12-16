"""Explicit download only. The offline Skill does not import this utility."""
import argparse
import hashlib
import os
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"skills"/"thaicue"/"scripts"))
from media import CHECKS, OPEN, VIS

REVISIONS = {
    OPEN: ("iapp/OpenThai2.1-ASR-Offline-20261212", "dc71e78f9f5b7e216bae785a13dab3f11266dda7"),
    VIS: ("VISAI-AI/visai-openspeech-offline-flash-preview", "3305a4c99d3a6d33aa0a28a1faa88b3fd78959f5"),
}


def checked(path, expected):
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
            raise ValueError(f"{path.name} SHA-256 校验失败，未启用本次下载。请检查已有文件。")


def fetch(root, component, name, expected):
    repo, rev = REVISIONS[component]
    dest = root.absolute()/component/name
    part = dest.with_suffix(dest.suffix+".part")
    if ".." in dest.parts or dest.drive.startswith("\\\\") or any(
            p.is_symlink() or getattr(p, "is_junction", lambda: False)()
            for p in (part, dest, *dest.parents)):
        raise ValueError("请使用本机目录，不接受链接或跳转")
    if dest.exists():
        checked(dest, expected)
        return
    dest.parent.mkdir(exist_ok=True, parents=True)
    if part.exists() and (not part.is_file() or part.stat().st_nlink != 1):
        raise ValueError("下载暂存文件异常")
    url = f"https://huggingface.co/{repo}/resolve/{rev}/{name}?download=true"
    subprocess.run(["curl.exe" if os.name == "nt" else "curl", "--disable", "--proto", "=https",
                    "--proto-redir", "=https", "--fail", "--location", "--retry", "3",
                    "--connect-timeout", "25", "--speed-limit", "1024", "--speed-time", "90",
                    "--continue-at", "-", "--output", str(part), url], check=True)
    checked(part, expected)
    if dest.exists():
        raise FileExistsError("下载期间目标已变化")
    part.rename(dest)


def main():
    parser = argparse.ArgumentParser(description="手动获取固定版本的 OpenThai 和 VISAI 文件，约 4.36 GB")
    parser.add_argument("directory", type=Path)
    parser.add_argument("--download", action="store_true", help="确认已了解模型许可并开始联网下载")
    args = parser.parse_args()
    for component, (repo, rev) in REVISIONS.items():
        print(f"{component}  https://huggingface.co/{repo}/tree/{rev}", flush=True)
    if not args.download:
        print("仅列出来源，未联网。阅读许可后可加 --download 下载。")
        return 0
    try:
        for component, files in CHECKS.items():
            for name, sha in files.items():
                fetch(args.directory, component, name, sha)
                print(component+"/"+name, "SHA-256 OK", flush=True)
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
