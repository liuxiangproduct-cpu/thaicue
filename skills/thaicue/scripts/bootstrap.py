"""First-run environment bootstrap for ThaiCue Skill.
Default mode inspects and returns a setup plan without network access.
Pass --confirm-setup after user consent to install deps, download verified models,
bind runtime.local.json, and verify with `doctor --verify`."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import zipfile

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
from media import CHECKS, OPEN, VIS, media_tool, resources

REVISIONS = {
    OPEN: ("iapp/OpenThai2.1-ASR-Offline-20261212", "dc71e78f9f5b7e216bae785a13dab3f11266dda7"),
    VIS: ("VISAI-AI/visai-openspeech-offline-flash-preview", "3305a4c99d3a6d33aa0a28a1faa88b3fd78959f5"),
}
LOCAL_TRANSLATOR_PRESETS = {
    "nllb-600m": {
        "repo": "facebook/nllb-200-distilled-600M",
        "size_gb": 1.2,
        "license": "CC BY-NC 4.0",
        "note": "极速专用翻译模型，CPU/GPU 均可在 0.3 秒内出句",
    },
    "hy-mt-1.8b": {
        "repo": "tencent/HY-MT1.5-1.8B",
        "size_gb": 3.6,
        "license": "Tencent Hunyuan Community License",
        "note": "轻量专用翻译小模型，泰语电商口语与术语表现均衡",
    },
    "qwen2.5-3b": {
        "repo": "Qwen/Qwen2.5-3B-Instruct",
        "size_gb": 6.1,
        "license": "Qwen Research / Apache-2.0",
        "note": "中文口语极其自然，适合 12GB+ 显存或大内存 Mac",
    },
}
VISAI_REV = "0e972c61dd02bb498faddd049de19e304f999ffe"
VISAI_ZIP_SHA = "ef1a0d85483b96957729f7b6ccd06df6af6f3bef81ab795ad9186a85b0d35532"
PINNED_DEPS = [
    "torch==2.9.1",
    "transformers==4.57.6",
    "numpy==2.3.5",
    "onnxruntime==1.32.0",
    "sentencepiece==0.2.3",
    "soundfile==0.14.0",
    "soxr==1.2.0",
    "scipy==1.18.1",
]


def _safe_dir(raw):
    p = Path(raw).expanduser()
    if ".." in p.parts or p.drive.startswith("\\\\"):
        raise ValueError("引擎目录必须位于本机且不可包含上级跳转")
    p = p.absolute()
    for q in (p, *p.parents):
        if q.is_symlink() or getattr(q, "is_junction", lambda: False)():
            raise ValueError("引擎目录不可包含符号链接或跳转")
    return p


def _sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _curl_bin():
    return shutil.which("curl.exe" if os.name == "nt" else "curl") or shutil.which("curl")


def _download_verified(url, dest, expected_sha):
    if dest.is_file() and not dest.is_symlink():
        if _sha256(dest) != expected_sha:
            raise ValueError(f"{dest.name} SHA-256 校验失败，请检查已有文件")
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(dest.suffix + ".part")
    if part.exists() and (not part.is_file() or part.is_symlink()):
        raise ValueError("下载暂存文件异常")
    curl = _curl_bin()
    if not curl:
        raise ValueError("缺少 curl，无法下载文件")
    subprocess.run([
        curl, "--disable", "--proto", "=https", "--proto-redir", "=https",
        "--fail", "--location", "--retry", "3", "--connect-timeout", "25",
        "--speed-limit", "1024", "--speed-time", "90", "--continue-at", "-",
        "--output", str(part), url,
    ], check=True)
    if _sha256(part) != expected_sha:
        raise ValueError(f"{dest.name} 下载后 SHA-256 校验失败，已停止")
    if dest.exists():
        raise FileExistsError("下载期间目标文件已变化")
    part.rename(dest)


def _venv_python(engine_dir):
    return (engine_dir / "venv" / "Scripts" / "python.exe" if os.name == "nt"
            else engine_dir / "venv" / "bin" / "python")


def _read_runtime_config():
    cfg = SCRIPTS / "runtime.local.json"
    if cfg.is_file() and not cfg.is_symlink():
        try:
            data = json.loads(cfg.read_text(encoding="utf-8-sig"))
            if isinstance(data, dict):
                return data
        except (ValueError, OSError):
            pass
    return {}


def _write_runtime_config(updates):
    cfg = SCRIPTS / "runtime.local.json"
    if cfg.is_symlink():
        raise ValueError("拒绝写入符号链接配置文件")
    data = _read_runtime_config()
    data.update(updates)
    cfg.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def plan_setup(engine_dir, ffmpeg_dir=None, local_translator=None):
    engine = _safe_dir(engine_dir)
    if local_translator is not None and local_translator not in LOCAL_TRANSLATOR_PRESETS:
        raise ValueError("不支持的本地翻译预设，可选：" + ", ".join(LOCAL_TRANSLATOR_PRESETS))
    models_dir = engine / "models"
    missing_models = []
    for component, files in CHECKS.items():
        for name in files:
            f = models_dir / component / name
            if not f.is_file() or not f.stat().st_size or f.is_symlink():
                missing_models.append(component + "/" + name)
    has_uv = bool(shutil.which("uv"))
    has_curl = bool(_curl_bin())
    has_ffmpeg = bool(ffmpeg_dir) or (bool(media_tool("ffmpeg")) and bool(media_tool("ffprobe")))
    missing_sys = []
    if not has_uv:
        missing_sys.append("uv")
    if not has_curl:
        missing_sys.append("curl")
    if not has_ffmpeg:
        missing_sys.append("ffmpeg/ffprobe")
    est_gb = 4.36 if missing_models else 0.0
    licenses = {
        "openthai": "OpenThai Community License 1.1",
        "visai": "CC BY-SA 4.0",
    }
    translator_plan = None
    if local_translator:
        meta = LOCAL_TRANSLATOR_PRESETS[local_translator]
        tdir = models_dir / "translator" / local_translator
        exists = tdir.is_dir() and (tdir / "config.json").is_file()
        if not exists:
            est_gb = round(est_gb + meta["size_gb"], 2)
        licenses["local_translator"] = meta["license"]
        translator_plan = {
            "preset": local_translator,
            "repo": meta["repo"],
            "dir": str(tdir),
            "installed": exists,
            "size_gb": meta["size_gb"],
            "note": meta["note"],
        }
    return {
        "state": "plan",
        "engine_dir": str(engine),
        "venv_exists": _venv_python(engine).is_file(),
        "missing_model_count": len(missing_models),
        "total_model_count": sum(len(v) for v in CHECKS.values()),
        "estimated_download_gb": est_gb,
        "missing_system_tools": missing_sys,
        "local_translator": translator_plan,
        "licenses": licenses,
        "needs_confirmation": True,
    }


def _download_local_translator(py, preset, dest_dir):
    meta = LOCAL_TRANSLATOR_PRESETS[preset]
    dest_dir.mkdir(parents=True, exist_ok=True)
    if (dest_dir / "config.json").is_file():
        return
    code = (
        "import sys; from huggingface_hub import snapshot_download; "
        "snapshot_download(repo_id=sys.argv[1], local_dir=sys.argv[2])"
    )
    subprocess.run([str(py), "-B", "-c", code, meta["repo"], str(dest_dir)], check=True)
    if not (dest_dir / "config.json").is_file():
        raise ValueError("本地翻译模型下载不完整，缺少 config.json")


def run_setup(engine_dir, ffmpeg_dir=None, confirm=False, local_translator=None):
    plan = plan_setup(engine_dir, ffmpeg_dir=ffmpeg_dir, local_translator=local_translator)
    if not confirm:
        return plan
    if plan["missing_system_tools"]:
        raise ValueError("缺少系统工具: " + ", ".join(plan["missing_system_tools"])
                         + "。请先安装或通过 --ffmpeg-dir 指定本机目录。")
    engine = _safe_dir(engine_dir)
    engine.mkdir(parents=True, exist_ok=True)
    uv = shutil.which("uv")
    venv_dir = engine / "venv"
    py = _venv_python(engine)
    if not py.is_file():
        subprocess.run([uv, "venv", str(venv_dir), "--python", "3.12"], check=True)
    visai_zip = engine / "visai.zip"
    visai_url = f"https://codeload.github.com/visai-ai/visai-openspeech-inference-server/zip/{VISAI_REV}"
    _download_verified(visai_url, visai_zip, VISAI_ZIP_SHA)
    vendor_dir = engine / "vendor"
    visai_src = vendor_dir / f"visai-openspeech-inference-server-{VISAI_REV}"
    if not visai_src.is_dir():
        vendor_dir.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(visai_zip) as zf:
            for member in zf.namelist():
                if ".." in Path(member).parts or Path(member).is_absolute():
                    raise ValueError("压缩包包含非法路径")
            zf.extractall(vendor_dir)
    has_nvidia = (os.name == "nt" or sys.platform.startswith("linux")) and bool(shutil.which("nvidia-smi"))
    if has_nvidia:
        try:
            subprocess.run([
                uv, "pip", "install", "--python", str(py),
                "--index-url", "https://download.pytorch.org/whl/cu128",
                "torch==2.9.1+cu128",
            ], check=True)
            other_deps = [d for d in PINNED_DEPS if not d.startswith("torch==")]
            subprocess.run([uv, "pip", "install", "--python", str(py), *other_deps, str(visai_src)], check=True)
        except subprocess.SubprocessError:
            subprocess.run([uv, "pip", "install", "--python", str(py), *PINNED_DEPS, str(visai_src)], check=True)
    else:
        subprocess.run([uv, "pip", "install", "--python", str(py), *PINNED_DEPS, str(visai_src)], check=True)
    models_dir = engine / "models"
    for component, files in CHECKS.items():
        repo, rev = REVISIONS[component]
        for name, sha in files.items():
            url = f"https://huggingface.co/{repo}/resolve/{rev}/{name}?download=true"
            _download_verified(url, models_dir / component / name, sha)
    updates = {"python": str(py), "models": str(models_dir)}
    if local_translator:
        tdir = models_dir / "translator" / local_translator
        _download_local_translator(py, local_translator, tdir)
        updates["local_translator_dir"] = str(tdir)
    if ffmpeg_dir is not None:
        froot = Path(ffmpeg_dir).resolve(strict=True)
        suffix = ".exe" if os.name == "nt" else ""
        for tool in ("ffmpeg", "ffprobe"):
            if not (froot / (tool + suffix)).is_file():
                raise ValueError("指定的 ffmpeg 目录缺少 ffmpeg 或 ffprobe")
        updates["ffmpeg_dir"] = str(froot)
    _write_runtime_config(updates)
    env = dict(os.environ)
    env.pop("THAICUE_MODELS", None)
    env.pop("THAICUE_FFMPEG_DIR", None)
    check = subprocess.run([str(py), "-B", "-X", "utf8", str(SCRIPTS / "thaicue.py"),
                            "doctor", "--verify"], env=env, capture_output=True, text=True, timeout=180)
    if check.returncode:
        raise ValueError("初始化后自检失败，请检查模型与依赖")
    doctor = json.loads(check.stdout)
    if not doctor.get("media_prerequisites_present"):
        raise ValueError("环境验证未通过，仍有缺失依赖或模型文件")
    from serve import ensure_local_pairing
    from native_host import FIXED_EXTENSION_ID, register_native_host
    _, ext_cfg = ensure_local_pairing()
    native_host_ok = False
    try:
        nh_res = register_native_host()
        native_host_ok = bool(nh_res.get("ok"))
    except OSError:
        native_host_ok = False
    return {
        "state": "ready",
        "engine_dir": str(engine),
        "extension_paired": bool(ext_cfg),
        "extension_id": FIXED_EXTENSION_ID,
        "native_host_registered": native_host_ok,
        "extension_dir": str(Path(ext_cfg).parent) if ext_cfg else None,
        "doctor": doctor,
    }


def main():
    parser = argparse.ArgumentParser(description="ThaiCue 首次使用一键环境初始化（默认仅输出计划，加 --confirm-setup 才联网安装）")
    parser.add_argument("--engine-dir", type=Path, default=Path.home() / ".thaicue-engine")
    parser.add_argument("--ffmpeg-dir", type=Path)
    parser.add_argument("--with-local-translator", choices=tuple(LOCAL_TRANSLATOR_PRESETS.keys()),
                        help="可选：一并下载免 Ollama 的本机轻量泰中翻译模型并自动绑定")
    parser.add_argument("--confirm-setup", action="store_true",
                        help="确认已阅读模型许可并同意联网安装依赖与下载模型")
    args = parser.parse_args()
    try:
        result = run_setup(args.engine_dir, ffmpeg_dir=args.ffmpeg_dir,
                           confirm=args.confirm_setup, local_translator=args.with_local_translator)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        print(json.dumps({"state": "blocked", "error": str(exc)}, ensure_ascii=False))
        return 2
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
