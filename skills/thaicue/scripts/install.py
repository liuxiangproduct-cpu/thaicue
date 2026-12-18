"""Install this local Skill only. Never edit the host settings or fetch dependencies."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import uuid


SKILL = Path(__file__).resolve().parents[1]
PARTS = ("SKILL.md", "agents/openai.yaml", "scripts/cues.py", "scripts/media.py",
         "scripts/translate.py", "scripts/bootstrap.py", "scripts/serve.py",
         "scripts/native_host.py", "scripts/example.py", "scripts/thaicue.py",
         "scripts/install.py", "scripts/tc.ps1", "scripts/tc.sh")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def install(target, ffmpeg_dir=None, dry_run=False, models_dir=None,
            tesseract=None, ytdlp=None, llm_url=None, llm_model=None, upgrade=False):
    target = target.absolute()
    if ".." in target.parts or target.drive.startswith("\\\\") or any(
            p.is_symlink() or getattr(p, "is_junction", lambda: False)()
            for p in (target, *target.parents)):
        raise ValueError("不接受链接、网络目录或路径跳转")
    if target.name != "thaicue":
        raise ValueError("技能目录名必须为 thaicue")
    existing = target.exists()
    if existing and not upgrade:
        raise FileExistsError("已有同名技能，未覆盖")
    if existing and (not target.is_dir() or target.is_symlink()):
        raise ValueError("目标不是普通技能目录，无法升级")
    if sys.version_info < (3, 11):
        raise ValueError("需要 Python 3.11 或更高版本")
    files = {}
    for part in PARTS:
        f = SKILL/part
        if not f.is_file() or f.is_symlink() or not f.resolve().is_relative_to(SKILL):
            raise ValueError("安装包不完整或包含链接")
        files[part] = digest(f)
    config = {}
    old_terms_bytes = None
    if existing and upgrade:
        old_cfg = target/"scripts/runtime.local.json"
        if old_cfg.is_file() and not old_cfg.is_symlink():
            try:
                loaded = json.loads(old_cfg.read_text(encoding="utf-8-sig"))
                if isinstance(loaded, dict):
                    config.update(loaded)
            except (ValueError, OSError):
                raise ValueError("旧版 runtime.local.json 损坏，请先人工检查") from None
        old_terms = target/"terms.local.csv"
        if old_terms.is_file() and not old_terms.is_symlink():
            try:
                old_terms_bytes = old_terms.read_bytes()
            except OSError:
                old_terms_bytes = None
    if ffmpeg_dir is not None:
        root = ffmpeg_dir.resolve(strict=True)
        suffix = ".exe" if os.name == "nt" else ""
        for tool in ("ffmpeg", "ffprobe"):
            path = root/(tool+suffix)
            if not path.is_file() or path.is_symlink():
                raise ValueError("媒体目录缺少 ffmpeg 或 ffprobe")
        config["ffmpeg_dir"] = str(root)
    if tesseract is not None:
        exe = tesseract.resolve(strict=True)
        if not exe.is_file() or exe.is_symlink():
            raise ValueError("指定的 tesseract 可执行文件无效")
        config["tesseract"] = str(exe)
    if ytdlp is not None:
        exe = ytdlp.resolve(strict=True)
        if not exe.is_file() or exe.is_symlink():
            raise ValueError("指定的 yt-dlp 可执行文件无效")
        config["ytdlp"] = str(exe)
    if llm_url or llm_model:
        if not (llm_url and llm_model):
            raise ValueError("同时指定 --llm-url 和 --llm-model 才可启用本机翻译配置")
        config["llm_url"] = str(llm_url).strip()
        config["llm_model"] = str(llm_model).strip()
    if models_dir is not None:
        root = models_dir.absolute()
        if root.drive.startswith("\\\\") or not root.is_dir() or root.is_symlink():
            raise ValueError("请选择本机模型目录")
        config.update(models=str(root), python=sys.executable)
        env = dict(os.environ, THAICUE_MODELS=str(root))
        env.pop("THAICUE_FFMPEG_DIR", None)
        if ffmpeg_dir is not None:
            env["THAICUE_FFMPEG_DIR"] = config["ffmpeg_dir"]
        check = subprocess.run([sys.executable, "-B", "-X", "utf8", str(SKILL/"scripts/thaicue.py"),
                                "doctor", "--verify"], env=env, capture_output=True, timeout=180)
        if check.returncode or not json.loads(check.stdout).get("media_prerequisites_present"):
            raise ValueError("模型、依赖或媒体工具未通过验证，请在推理环境中运行 doctor --verify")
    if dry_run:
        return {"state":"ready", "files":len(files)}
    target.parent.mkdir(parents=True, exist_ok=True)
    # Build outside the discovery directory, on the same filesystem.
    stage = target.parent.parent/(".thaicue-stage-"+uuid.uuid4().hex)
    stage.mkdir(mode=0o700)
    for part, expected in files.items():
        dest = stage/part
        dest.parent.mkdir(exist_ok=True)
        shutil.copyfile(SKILL/part, dest)
        if digest(dest) != expected:
            raise ValueError("复制后校验失败，未启用技能")
        if os.name != "nt" and part.endswith(".sh"):
            dest.chmod(0o755)
    if config:
        (stage/"scripts/runtime.local.json").write_text(
            json.dumps(config, ensure_ascii=False), encoding="utf-8")
    if old_terms_bytes is not None:
        (stage/"terms.local.csv").write_bytes(old_terms_bytes)
    checked = subprocess.run([sys.executable, "-B", "-X", "utf8", str(stage/"scripts/thaicue.py"),
                              "doctor"], capture_output=True, timeout=30, check=True)
    health = json.loads(checked.stdout)
    if not (health.get("demo") and health.get("subtitle_only")):
        raise ValueError("自检未通过，未启用技能")
    if stage.resolve().parent != target.parent.parent.resolve():
        raise FileExistsError("目标变化，未启用技能")
    if existing and upgrade:
        backup = target.parent.parent/(".thaicue-backup-"+uuid.uuid4().hex)
        target.rename(backup)
        try:
            stage.rename(target)
        except Exception:
            backup.rename(target)
            raise
        shutil.rmtree(backup, ignore_errors=True)
        return {"state":"upgraded", "name":target.name, "files":len(files), "doctor":health}
    if target.exists() or target.is_symlink():
        raise FileExistsError("目标变化，未启用技能")
    stage.rename(target)
    return {"state":"installed", "name":target.name, "files":len(files), "doctor":health}


def main():
    parser = argparse.ArgumentParser(description="安装 ThaiCue 到当前用户的技能目录，不联网")
    parser.add_argument("--host",choices=("codex","claude"),default="codex")
    parser.add_argument("--ffmpeg-dir",type=Path)
    parser.add_argument("--tesseract",type=Path, help="绑定本机 tesseract 可执行文件路径（用于离线硬字幕 OCR）")
    parser.add_argument("--ytdlp",type=Path, help="绑定本机 yt-dlp 可执行文件路径（用于显式联网提取在线链接音轨与字幕）")
    parser.add_argument("--llm-url", help="绑定 OpenAI 兼容翻译接口地址（本地如 http://127.0.0.1:11434/v1）")
    parser.add_argument("--llm-model", help="绑定翻译模型名称（API Key 仅通过环境变量提供，不写入配置文件）")
    parser.add_argument("--models-dir",type=Path, help="核验本地模型，同时绑定当前 Python 推理环境")
    parser.add_argument("--dry-run",action="store_true")
    parser.add_argument("--upgrade",action="store_true", help="平滑升级已有安装，并保留本机 runtime.local.json 配置")
    args = parser.parse_args()
    home = Path.home()
    root = (Path(os.environ.get("CODEX_HOME") or home/".codex") if args.host=="codex"
            else home/".claude")
    try:
        if args.host=="codex" and (home/".agents/skills/thaicue").exists():
            raise FileExistsError("共享技能目录已有同名技能")
        result = install(root/"skills/thaicue", args.ffmpeg_dir, args.dry_run,
                         args.models_dir, args.tesseract, args.ytdlp,
                         args.llm_url, args.llm_model, upgrade=args.upgrade)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        msg = exc.args[0] if isinstance(exc,(ValueError,FileExistsError)) else type(exc).__name__
        print(json.dumps({"state":"blocked","error":msg},ensure_ascii=False))
        return 2
    print(json.dumps(result,ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
