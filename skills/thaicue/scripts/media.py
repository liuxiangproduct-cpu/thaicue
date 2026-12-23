"""Local media adapters. No network or implicit model installation."""
import gc
import hashlib
import importlib.util
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import unicodedata
from urllib.parse import urlparse

from cues import Problem, clean, cue, flag, parse, sim

OPEN = "openthai"
VIS = "visai"
CHECKS = {
    OPEN: {
        "LICENSE": "15addcf5cd86cc603d919446b9d67e0b64a460657b45cd017fd6faf61e72604a",
        "NOTICE": "62b5c8e3c34973958134f9bcddbf2bce324fe4c5633a6b7f516b212311940b5a",
        "added_tokens.json": "3c51f66c4c21f9e126970078f11ae77a78c74aee8df606ee9daba86e467108e0",
        "config.json": "d6929285eeda7eeba12155ac6b74be050ae4b68b27451f4dcfc1e7e68f844be0",
        "generation_config.json": "8a8b70f5a89eee25b24085c1c22ce28d0df88524692a14fafaef7a54cd6378c6",
        "merges.txt": "2df2990a395e35e8dfbc7511e08c12d56018d8d04691e0133e5d63b21e154dc6",
        "model.safetensors": "140cd6849cea900970d4e355edb45625f2e8e289378328ae46e4a3f50ad61b94",
        "normalizer.json": "bf1c507dc8724ca9cf9903640dacfb69dae2f00edee4f21ceba106a7392f26dd",
        "preprocessor_config.json": "654cf18d3e163b948ceaf9766da56ce0b52de265d58673cf61c9376f126bd499",
        "special_tokens_map.json": "baea4ea09372eb4fca86b4e4346139fd73cb807d5087e9de0948e971739c3e74",
        "tokenizer.json": "bec7e01409a42e784a1b29905e61472893a95ffedef5c66c60413e99deb2bb09",
        "tokenizer_config.json": "3c75940dfce3a294fca7041a5faff011677f1b68fa85e47511bb8cf6dccaded6",
        "vocab.json": "6788c80b082e9b0d1393147d3a3e62ba19285ac0c82ace8e5ef00f37ead58971",
    },
    VIS: {
        "config.json": "f51fe895fe2f872050fbfb51cc4394167bf7623ea3cf168ed24c475eff58e644",
        "ctc_lp.fp32.onnx": "659f5012a90d358b978ca92590017660b9860298be66fc412005ab0732cee90a",
        "encoder5.fp32.onnx": "1968147fc2b1bb89e7d4e1cb6fed236a36dcccde36814104a5ec8277911fd514",
        "mel_stats.json": "0bcee66f50909bee5fdabd865bbbd427d3a32e194f4d09854c6808d06b4e847a",
        "spec.json": "dbffe1b3eb828259fae4aa581bc51bb5b897a01f63eadbfc13a003c4f6c802f2",
        "tokenizer.model": "09932f3fff6cd869cc91de5bfb4f76599bff373e22bc1d26fe334a21dba3775f",
    },
}
SR = 16000


def setting(key):
    config = Path(__file__).with_name("runtime.local.json")
    if config.is_file() and not config.is_symlink():
        try:
            value = json.loads(config.read_text(encoding="utf-8-sig")).get(key)
        except (ValueError, AttributeError, OSError):
            raise Problem("请检查 ThaiCue 本机配置文件") from None
        if value is not None and (not isinstance(value, str) or not Path(value).is_absolute()
                                  or Path(value).drive.startswith("\\\\")):
            raise Problem("资源目录必须为本机绝对路径")
        return value


def model_root():
    if "THAICUE_MODELS" in os.environ:
        return os.environ["THAICUE_MODELS"]
    return setting("models")


def media_tool(name):
    """An optional per-install tool path takes priority, without changing PATH."""
    base = os.environ.get("THAICUE_FFMPEG_DIR") or setting("ffmpeg_dir")
    if not base:
        return shutil.which(name)
    exe = Path(base) / (name + (".exe" if os.name == "nt" else ""))
    try:
        if exe.is_absolute() and exe.is_file() and not exe.is_symlink():
            return str(exe)
    except OSError:
        return None
    return None


def resources(verify=False):
    missing = []
    root = model_root()
    for component, files in CHECKS.items():
        for name, sha in files.items():
            f = Path(root or ".") / component / name
            if not root or not f.is_file() or not f.stat().st_size or f.is_symlink():
                missing.append(component + "/" + name)
            elif verify and sha:
                with f.open("rb") as stream:
                    if hashlib.file_digest(stream, "sha256").hexdigest() != sha:
                        raise Problem(component+"/"+name+" 文件校验不通过，已停止")
    packages = ("torch", "numpy", "transformers", "onnxruntime", "sentencepiece", "speech_server",
                "soundfile", "soxr", "safetensors")
    return {"missing_files": missing,
            "missing_packages": [m for m in packages if not importlib.util.find_spec(m)],
            "missing_tools": [m for m in ("ffprobe", "ffmpeg") if not media_tool(m)]}


def require_models():
    result = resources(True)
    if any(result.values()):
        raise Problem("本机识别资源不完整。请运行 doctor 检查。未下载、未上传、未转写。")


def require_visai():
    root = model_root()
    for name, sha in CHECKS[VIS].items():
        f = Path(root or ".") / VIS / name
        if not root or not f.is_file() or not f.stat().st_size or f.is_symlink():
            raise Problem("本机 VISAI 对齐资源不完整。请运行 doctor 检查。")
        with f.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != sha:
                raise Problem(VIS + "/" + name + " 文件校验不通过，已停止")
    packages = ("numpy", "onnxruntime", "sentencepiece", "speech_server", "soundfile", "soxr")
    if any(not importlib.util.find_spec(m) for m in packages) or not media_tool("ffmpeg"):
        raise Problem("本机 VISAI 对齐依赖或 ffmpeg 不完整。请运行 doctor 检查。")


def file_signature(path):
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    return {"size": path.stat().st_size, "sha256": digest}


def local_file(name):
    p = Path(name)
    if ".." in p.parts or p.drive.startswith("\\\\") or ":" in p.name:
        raise Problem("请选择本机普通文件")
    p = p.absolute()
    if not p.is_file() or any(q.is_symlink() or getattr(q, "is_junction", lambda: False)()
                              for q in (p, *p.parents)):
        raise Problem("文件不存在或包含不支持的链接")
    return p


def media_cmd(tool, path, extra, timeout=300):
    executable = media_tool(tool)
    if not executable:
        raise Problem("缺少 "+tool)
    opts = ["-v", "error", "-protocol_whitelist", "file,pipe",
            "-format_whitelist", "mov,matroska,webm,mp3,wav,flac,ogg,aac"]
    if tool == "ffmpeg":
        opts += ["-nostdin"]
    proc = subprocess.run([executable, *opts, "-i", str(path), *extra],
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          stdin=subprocess.DEVNULL, timeout=timeout)
    if proc.returncode:
        raise Problem("媒体读取失败，请检查文件、编码和所选轨道")
    return proc.stdout


def probe(path):
    if path.suffix.lower() not in (".wav", ".mp3", ".m4a", ".mov", ".mp4", ".mkv", ".flac", ".ogg", ".webm"):
        raise Problem("不支持此媒体格式")
    d = json.loads(media_cmd("ffprobe", path, ["-show_entries",
        "format=start_time,duration:stream=index,codec_name,codec_type,start_time:stream_tags=language",
        "-of", "json"], 30))
    def ms(s):
        return round(float(s)*1000) if s not in (None, "N/A") else None
    tracks = []
    for st in d.get("streams", []):
        lang = st.get("tags", {}).get("language", "")
        tracks.append(dict(index=st["index"], kind=st["codec_type"], codec=st.get("codec_name"),
            language=lang if re.fullmatch("[a-zA-Z]{2,3}", lang) else "und", start=ms(st.get("start_time"))))
    times = [s["start"] for s in tracks if s["start"] is not None]
    zero = ms(d["format"].get("start_time"))
    return dict(streams=tracks, duration=ms(d["format"].get("duration")),
                origin=min(times, default=0) if zero is None else zero)


def pick(info, kind, index=None):
    choices = [s for s in info["streams"] if s["kind"] == kind and
               (index is None or s["index"] == index)]
    if len(choices) != 1:
        raise Problem("无可用轨道或存在多轨歧义，请先 inspect 并按全局索引选择")
    return choices[0]


def ocr_tool():
    """Locate an offline Tesseract executable without modifying PATH."""
    explicit = os.environ.get("THAICUE_TESSERACT") or setting("tesseract")
    if explicit:
        exe = Path(explicit)
        try:
            if exe.is_absolute() and exe.is_file() and not exe.is_symlink():
                return str(exe)
        except OSError:
            return None
        return None
    return shutil.which("tesseract")


def ocr_backend():
    """Detect available offline OCR backend with Thai support."""
    if not media_tool("ffmpeg"):
        return None
    exe = ocr_tool()
    if exe:
        env = dict(os.environ)
        tessdata = os.environ.get("THAICUE_TESSDATA_DIR") or setting("tessdata_dir")
        if tessdata:
            env["TESSDATA_PREFIX"] = tessdata
        try:
            proc = subprocess.run([exe, "--list-langs"], stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                  env=env, timeout=10)
            langs = {line.strip().lower() for line in proc.stdout.decode("utf-8", "ignore").splitlines()}
            if proc.returncode == 0 and "tha" in langs:
                return "tesseract"
        except (OSError, subprocess.SubprocessError):
            pass
    return None


def require_ocr():
    backend = ocr_backend()
    if not backend:
        raise Problem("本机未检测到可用的离线泰语 OCR（需 ffmpeg 与含 tha 语言包的 tesseract）。未联网、未上传。")
    return backend


def is_url(value):
    return isinstance(value, str) and value.strip().lower().startswith(("http://", "https://"))


def safe_url(raw):
    """Allow only public HTTPS URLs; block localhost/private IPs and control characters."""
    url = str(raw).strip()
    if any(ch in url for ch in ("\r", "\n", "\x00")) or url.startswith("-"):
        raise Problem("链接格式无效")
    parsed = urlparse(url)
    if parsed.scheme.lower() != "https" or not parsed.netloc or not parsed.hostname:
        raise Problem("仅支持公开的 https:// 视频链接")
    host = parsed.hostname.strip().lower()
    if host in ("localhost",) or host.endswith((".local", ".internal", ".localhost")):
        raise Problem("不允许访问本机或内网地址")
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            raise Problem("不允许访问本机或内网地址")
    except ValueError:
        pass
    return url


def ytdlp_tool():
    """Locate a local yt-dlp executable without modifying PATH."""
    explicit = os.environ.get("THAICUE_YTDLP") or setting("ytdlp")
    if explicit:
        exe = Path(explicit)
        try:
            if exe.is_absolute() and exe.is_file() and not exe.is_symlink():
                return str(exe)
        except OSError:
            return None
        return None
    found = shutil.which("yt-dlp")
    if found:
        return found
    sibling = Path(sys.executable).resolve().parent / ("yt-dlp.exe" if os.name == "nt" else "yt-dlp")
    try:
        if sibling.is_file() and not sibling.is_symlink():
            return str(sibling)
    except OSError:
        return None
    return None


def require_ytdlp():
    exe = ytdlp_tool()
    if not exe:
        raise Problem("本机未检测到 yt-dlp，无法从在线链接提取音轨或字幕。请安装 yt-dlp 或配置 THAICUE_YTDLP。")
    return exe


def _ytdlp_env():
    env = dict(os.environ)
    ffmpeg_dir = os.environ.get("THAICUE_FFMPEG_DIR") or setting("ffmpeg_dir")
    if ffmpeg_dir:
        env["PATH"] = str(ffmpeg_dir) + os.pathsep + env.get("PATH", "")
    return env


def probe_url(raw_url):
    """Fetch minimal metadata and available Thai subtitle tracks for a public HTTPS link."""
    url = safe_url(raw_url)
    exe = require_ytdlp()
    proc = subprocess.run([exe, "--no-playlist", "--skip-download", "--dump-single-json",
                           "--no-warnings", "--", url],
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          stdin=subprocess.DEVNULL, env=_ytdlp_env(), timeout=60)
    if proc.returncode or not proc.stdout.strip():
        raise Problem("无法读取该链接信息，请检查链接有效性、网络状态或是否需要登录/受平台限制")
    try:
        info = json.loads(proc.stdout.decode("utf-8", "ignore"))
    except ValueError:
        raise Problem("链接元信息解析失败") from None
    manual = sorted(k for k in (info.get("subtitles") or {}) if k.lower().startswith("th"))
    auto = sorted(k for k in (info.get("automatic_captions") or {}) if k.lower().startswith("th"))
    duration = info.get("duration")
    return {
        "source": "url",
        "extractor": str(info.get("extractor_key") or info.get("extractor") or "unknown"),
        "duration": round(float(duration) * 1000) if duration is not None else None,
        "thai_subtitles": manual,
        "thai_auto_subtitles": auto,
        "has_media": bool(info.get("formats") or info.get("url")),
    }


def _pick_downloaded_subtitle(directory):
    candidates = [p for p in sorted(directory.iterdir())
                  if p.is_file() and not p.is_symlink() and p.suffix.lower() in (".srt", ".vtt")]
    if not candidates:
        return None
    # Prefer .srt over .vtt and shorter lang tags (e.g. .th.srt)
    candidates.sort(key=lambda p: (0 if p.suffix.lower() == ".srt" else 1, len(p.name)))
    return candidates[0]


def fetch_url_subtitles(raw_url, dest_dir):
    """Download Thai platform subtitles (manual preferred, then auto) without downloading video."""
    url = safe_url(raw_url)
    exe = require_ytdlp()
    dest_dir.mkdir(parents=True, exist_ok=True)
    out_tpl = str(dest_dir / "source.%(ext)s")
    proc = subprocess.run([exe, "--no-playlist", "--skip-download",
                           "--write-subs", "--write-auto-subs",
                           "--sub-langs", "th,th-TH,th.*",
                           "--sub-format", "srt/vtt/best",
                           "--no-warnings", "-o", out_tpl, "--", url],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                          stdin=subprocess.DEVNULL, env=_ytdlp_env(), timeout=120)
    sub_file = _pick_downloaded_subtitle(dest_dir)
    if proc.returncode and sub_file is None:
        raise Problem("在线字幕提取失败，请检查链接或网络状态")
    if sub_file is None:
        raise Problem("该链接没有可直接提取的泰语字幕，可改用 run --allow-network 下载音轨转写")
    return sub_file


def fetch_url_media(raw_url, dest_dir, need_video=False):
    """Download audio (or video when OCR is enabled) and optional Thai subtitles into dest_dir."""
    url = safe_url(raw_url)
    exe = require_ytdlp()
    dest_dir.mkdir(parents=True, exist_ok=True)
    out_tpl = str(dest_dir / "source.%(ext)s")
    fmt = "bv*+ba/b" if need_video else "bestaudio/best"
    cmd = [exe, "--no-playlist", "-f", fmt,
           "--write-subs", "--write-auto-subs",
           "--sub-langs", "th,th-TH,th.*",
           "--sub-format", "srt/vtt/best",
           "--no-warnings", "-o", out_tpl]
    ffmpeg_dir = os.environ.get("THAICUE_FFMPEG_DIR") or setting("ffmpeg_dir")
    if ffmpeg_dir:
        cmd.extend(["--ffmpeg-location", str(ffmpeg_dir)])
    cmd.extend(["--", url])
    proc = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                          stdin=subprocess.DEVNULL, env=_ytdlp_env(), timeout=600)
    media_exts = (".wav", ".mp3", ".m4a", ".mov", ".mp4", ".mkv", ".flac", ".ogg", ".webm")
    media_files = [p for p in sorted(dest_dir.iterdir())
                   if p.is_file() and not p.is_symlink() and p.suffix.lower() in media_exts]
    if proc.returncode or not media_files:
        raise Problem("在线媒体下载失败，请检查链接有效性、网络状态或是否受登录/平台限制")
    return media_files[0], _pick_downloaded_subtitle(dest_dir)


def _split_png_stream(data):
    """Split concatenated PNG bytes strictly by PNG chunk lengths."""
    sig = b"\x89PNG\r\n\x1a\n"
    frames = []
    pos = 0
    total = len(data)
    while pos + 8 <= total:
        if data[pos:pos+8] != sig:
            raise Problem("视频抽帧流解析失败")
        start = pos
        pos += 8
        ended = False
        while pos + 12 <= total:
            length = int.from_bytes(data[pos:pos+4], "big")
            ctype = data[pos+4:pos+8]
            pos += 12 + length
            if pos > total:
                raise Problem("视频抽帧流不完整")
            if ctype == b"IEND":
                frames.append(data[start:pos])
                ended = True
                break
        if not ended:
            raise Problem("视频抽帧流缺少结束标记")
    return frames


def merge_ocr_frames(observations, step_ms):
    """Collapse consecutive similar OCR frames into non-overlapping subtitle spans."""
    groups = []
    for ts, raw_text in observations:
        text = clean(raw_text)
        if not text or not any(unicodedata.category(c)[0] in "LN" for c in text):
            continue
        if groups and ts - groups[-1]["last_ts"] <= round(step_ms * 1.6) and sim(groups[-1]["rep"], text) >= 0.85:
            g = groups[-1]
            g["last_ts"] = ts
            g["texts"].append(text)
            if len(text) > len(g["rep"]):
                g["rep"] = text
        else:
            groups.append({"start": ts, "last_ts": ts, "rep": text, "texts": [text]})
    signals = []
    for i, g in enumerate(groups):
        counts = {}
        for t in g["texts"]:
            counts[t] = counts.get(t, 0) + 1
        best = max(counts, key=lambda t: (counts[t], len(t)))
        start = g["start"]
        end = g["last_ts"] + step_ms
        if i + 1 < len(groups):
            end = min(end, groups[i+1]["start"])
        if end <= start:
            end = start + 1
        signals.append(dict(start=start, end=end, text=best))
    return signals


def _ocr_png_tesseract(png_bytes):
    exe = ocr_tool()
    if not exe:
        raise Problem("缺少 tesseract")
    env = dict(os.environ)
    tessdata = os.environ.get("THAICUE_TESSDATA_DIR") or setting("tessdata_dir")
    if tessdata:
        env["TESSDATA_PREFIX"] = tessdata
    proc = subprocess.run([exe, "stdin", "stdout", "-l", "tha+eng", "--psm", "6"],
                          input=png_bytes, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          env=env, timeout=30)
    if proc.returncode:
        return ""
    return clean(proc.stdout.decode("utf-8", "ignore"))


def extract_hard_subtitles(path, info, fps=1.0, region="full", recognizer=None):
    """Sample video frames via ffmpeg pipe and extract burned-in text via offline OCR."""
    if not any(t["kind"] == "video" for t in info["streams"]):
        raise Problem("该媒体文件不含视频轨，无法执行画面硬字幕 OCR")
    if not (0.2 <= fps <= 4.0):
        raise Problem("OCR 抽帧频率须在 0.2 到 4.0 之间")
    if region not in ("full", "bottom"):
        raise Problem("OCR 区域仅支持 full 或 bottom")
    if recognizer is None:
        require_ocr()
        recognizer = _ocr_png_tesseract
    vf = f"fps={fps}"
    if region == "bottom":
        vf = f"crop=iw:ih*0.45:0:ih*0.55,{vf}"
    raw = media_cmd("ffmpeg", path, ["-map", "0:v:0", "-vf", vf,
                                     "-f", "image2pipe", "-vcodec", "png", "pipe:1"], timeout=600)
    frames = _split_png_stream(raw)
    step_ms = max(1, round(1000 / fps))
    observations = [(i * step_ms, recognizer(frame)) for i, frame in enumerate(frames)]
    signals = merge_ocr_frames(observations, step_ms)
    duration = info.get("duration")
    if duration is not None:
        trimmed = []
        for s in signals:
            if s["start"] >= duration:
                continue
            s["end"] = min(s["end"], duration)
            if s["end"] > s["start"]:
                trimmed.append(s)
        signals = trimmed
    return signals


def embedded(path, info, index):
    st = pick(info, "subtitle", index)
    if st["codec"] not in {"mov_text", "subrip", "webvtt", "ass", "ssa", "text"}:
        raise Problem("只支持内嵌文本字幕轨")
    return parse(media_cmd("ffmpeg", path, ["-map", f"0:{index}", "-f", "srt", "pipe:1"]).decode("utf-8"))


def pcm(path, index):
    return media_cmd("ffmpeg", path, ["-map", f"0:{index}", "-ac", "1", "-ar", str(SR),
                                      "-f", "s16le", "pipe:1"])


def windows(x):
    """Cut on adaptive noise-floor pauses. Resilient to BGM while preserving pure silence detection."""
    import numpy as np
    step = SR//50
    frames = np.pad(x, (0, (-len(x)) % step)).reshape(-1, step)
    rms = np.sqrt(np.mean(frames*frames, axis=1))
    if not len(rms) or float(np.max(rms)) <= .001:
        return
    # Adaptive noise floor: 20th percentile handles noisy BGM, clamped so pure silence stays 0.001.
    floor = float(np.percentile(rms, 20))
    peak = float(np.percentile(rms, 95))
    thresh = .001 if floor < .002 else min(max(.001, floor * 2.2), peak * 0.6)
    active = np.flatnonzero(rms > thresh)
    if not len(active):
        return
    start = prev = int(active[0])
    for i in list(map(int, active[1:])) + [len(frames)+100]:
        if i-prev > 22 or i-start >= 1400:
            if prev-start >= 3:
                yield start*step, min(len(x), (prev+1)*step)
            start = i
        prev = i


def _escape_ffmpeg_filter_path(path):
    return str(path).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")


def burn_subtitles(video_path, srt_path, out_path, mode="soft"):
    """Mux soft subtitles (lossless) or burn hard subtitles into a local video file."""
    executable = media_tool("ffmpeg")
    if not executable:
        raise Problem("缺少 ffmpeg，无法回写字幕到视频")
    if mode not in ("soft", "hard"):
        raise Problem("字幕封装模式仅支持 soft 或 hard")
    out_path = Path(out_path).absolute()
    if ".." in out_path.parts or out_path.drive.startswith("\\\\") or any(
            p.is_symlink() or getattr(p, "is_junction", lambda: False)()
            for p in (out_path, *out_path.parents)):
        raise Problem("输出视频路径必须位于本机且不可包含链接或上级跳转")
    if out_path.suffix.lower() not in (".mp4", ".mkv", ".mov"):
        raise Problem("输出视频仅支持 .mp4、.mkv 或 .mov")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    base = [executable, "-v", "error", "-nostdin", "-y",
            "-protocol_whitelist", "file,pipe",
            "-format_whitelist", "mov,matroska,webm,mp3,wav,flac,ogg,aac,srt",
            "-i", str(video_path)]
    if mode == "soft":
        sub_codec = "srt" if out_path.suffix.lower() == ".mkv" else "mov_text"
        cmd = [*base, "-i", str(srt_path), "-map", "0:v", "-map", "0:a?", "-map", "1:0",
               "-c:v", "copy", "-c:a", "copy", "-c:s", sub_codec, str(out_path)]
    else:
        vf = f"subtitles='{_escape_ffmpeg_filter_path(srt_path)}'"
        cmd = [*base, "-vf", vf, "-c:a", "copy", str(out_path)]
    proc = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                          stdin=subprocess.DEVNULL, timeout=900)
    if proc.returncode or not out_path.is_file():
        raise Problem("字幕回写视频失败，请检查视频编码与 ffmpeg 支持")
    return out_path


def _extract_aligned_spans(text, chars, length):
    required = {i for i, c in enumerate(text) if unicodedata.category(c)[0] in "NLM"}
    spans = []
    seen = set()
    for item in chars:
        idx = item.get("index")
        if idx not in required or item.get("aligned") is False or item.get("char") != text[idx]:
            continue
        if item.get("start") is None or item.get("end") is None:
            continue
        a, b = round(item["start"]*1000), round(item["end"]*1000)
        # VISAI assigns Thai vowel and tone marks the interval of their base.
        shared = (spans and idx == spans[-1][0]+1 and unicodedata.category(text[idx])[0] == "M"
                  and (a, min(b, length)) == spans[-1][1:])
        if 0 <= a < length and a < b <= length+80 and (not spans or a >= spans[-1][2] or shared):
            spans.append((idx, a, min(b, length)))
            seen.add(idx)
    if not required or seen != required or [s[0] for s in spans] != sorted(required):
        return None
    return spans


def aligned_cues(text, chars, offset, length, fall_start, fall_end):
    """Map VISAI character times to media ms. Never infer missing letters by interpolation."""
    spans = _extract_aligned_spans(text, chars, length)
    if spans is None:
        row = cue(fall_start, fall_end, text, "speech_fallback")
        flag(row, "部分字符未对齐，整段时间待核")
        return [row]
    result = []
    start = 0
    for i, (_, a, b) in enumerate(spans):
        last = i == len(spans)-1
        if not last:
            j, na, nb = spans[i+1]
            boundary = re.search(r"[\s!?。]", text[spans[i][0]+1:j])
            elapsed = b-spans[start][1]
            # Do not strand a final English term or a short number on a flashing cue.
            if na-b < 600 and (elapsed < 800 or spans[-1][2]-na < 800):
                continue
            if na-b < 300 and not (boundary and elapsed >= 3500):
                continue
        left = 0 if start == 0 else spans[start][0]
        right = len(text) if last else spans[i+1][0]
        row = cue(offset+spans[start][1], offset+b, text[left:right], "ctc")
        if b-spans[start][1] > 7500:
            flag(row, "连续口播过长，需检查断句")
        result.append(row)
        start = i+1
    return result


def realign_bounds(text, chars, offset, length, fall_start, fall_end, min_start=0, max_end=None):
    """Align a single edited cue within neighbor bounds without breaking monotonicity."""
    spans = _extract_aligned_spans(text, chars, length)
    if spans is None:
        return fall_start, fall_end, "speech_fallback", "手改重对齐部分字符未对齐，时间边界待核"
    new_start = offset + spans[0][1]
    new_end = offset + spans[-1][2]
    if new_start < min_start or (max_end is not None and new_end > max_end) or new_start >= new_end:
        return fall_start, fall_end, "speech_fallback", "手改重对齐超出邻句边界，已保留原时间待核"
    warning = "连续口播过长，需检查断句" if new_end - new_start > 7500 else None
    return new_start, new_end, "ctc", warning


def realign_cue(path, track_index, span, new_text, fall_start, fall_end,
                min_start=0, max_end=None, audio=None, aligner=None):
    """Re-run VISAI forced alignment for one edited audio cue only."""
    lo, hi, delay = span["lo"], span["hi"], span["delay"]
    if audio is None:
        import numpy as np
        audio = np.frombuffer(pcm(path, track_index), dtype="<i2").astype(np.float32)/32768
    segment = audio[lo:hi]
    if aligner is None:
        require_visai()
        os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1")
        from speech_server.runtime import Engine, InputError
        root = Path(model_root()).resolve()
        aligner = Engine(str(root/VIS), device="cpu", precision="fp32", mode="ctc",
                         encoder_graph="encoder5", batch_size=1, align=True,
                         full_encoder=True, word_boost=False)
        if aligner._align_why is not None:
            raise Problem("VISAI 无法执行强制对齐，请核对本机推理库与模型版本")
        input_err = InputError
    else:
        input_err = Exception
    try:
        chars = aligner.align(segment, new_text, levels=("char",))["chars"]
    except input_err:
        chars = []
    offset = round(lo/16) + delay
    length = round(hi/16) - round(lo/16)
    return realign_bounds(new_text, chars, offset, length, fall_start, fall_end, min_start, max_end)


def _select_torch_device(torch_mod):
    if torch_mod.cuda.is_available():
        return "cuda", torch_mod.float16
    mps = getattr(getattr(torch_mod, "backends", None), "mps", None)
    if mps is not None and mps.is_available():
        # float32 avoids occasional fp16 NaN in Whisper decoding on Apple Silicon MPS.
        return "mps", torch_mod.float32
    return "cpu", torch_mod.float32


def _load_openthai(root):
    import torch
    from transformers import WhisperForConditionalGeneration, WhisperProcessor
    device, dtype = _select_torch_device(torch)
    proc = WhisperProcessor.from_pretrained(root/OPEN, local_files_only=True)
    model = WhisperForConditionalGeneration.from_pretrained(
        root/OPEN, local_files_only=True, use_safetensors=True, dtype=dtype).eval().to(device)
    model.generation_config.forced_decoder_ids = None
    return proc, model, device, dtype


def _load_visai(root):
    from speech_server.runtime import Engine, InputError
    aligner = Engine(str(root/VIS), device="cpu", precision="fp32", mode="ctc",
                     encoder_graph="encoder5", batch_size=1, align=True,
                     full_encoder=True, word_boost=False)
    if aligner._align_why is not None:
        raise Problem("VISAI 无法执行强制对齐，请核对本机推理库与模型版本")
    return aligner, InputError


def infer(path, info, track, checkpoint=None):
    require_models()
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1")
    import numpy as np
    import torch
    x = np.frombuffer(pcm(path, track["index"]), dtype="<i2").astype(np.float32)/32768
    delay = (track["start"] if track["start"] is not None else info["origin"]) - info["origin"]
    saved = checkpoint.load() if checkpoint is not None else None
    if saved and saved.get("segments"):
        segments = [tuple(s) for s in saved["segments"]]
        asr_map = {int(k): v for k, v in saved.get("asr", {}).items()}
        align_map = {int(k): v for k, v in saved.get("align", {}).items()}
    else:
        raw_segs = list(windows(x))
        if not raw_segs:
            return []
        segments = []
        for idx, (a, b) in enumerate(raw_segs):
            lo = max(raw_segs[idx-1][1] if idx else 0, a-2400)
            hi = min(raw_segs[idx+1][0] if idx+1<len(raw_segs) else len(x), b+2400)
            segments.append((a, b, lo, hi))
        asr_map = {}
        align_map = {}
        if checkpoint is not None:
            checkpoint.save_segments(segments, delay)
    root = Path(model_root()).resolve()
    pending_asr = [idx for idx in range(len(segments)) if idx not in asr_map]
    if pending_asr:
        proc, model, device, dtype = _load_openthai(root)
        try:
            with torch.inference_mode():
                for idx in pending_asr:
                    a, b, lo, hi = segments[idx]
                    inputs = proc(x[lo:hi], sampling_rate=SR, return_tensors="pt", return_attention_mask=True)
                    prediction = model.generate(inputs.input_features.to(device=device, dtype=dtype),
                        attention_mask=inputs.attention_mask.to(device), use_cache=True,
                        language="th", task="transcribe", num_beams=5, no_repeat_ngram_size=16, do_sample=False)
                    text = clean(proc.batch_decode(prediction, skip_special_tokens=True)[0])
                    asr_map[idx] = text
                    if checkpoint is not None:
                        checkpoint.save_asr(idx, text)
        finally:
            del model, proc
            gc.collect()
            if device == "cuda":
                torch.cuda.empty_cache()
            elif device == "mps" and hasattr(torch, "mps") and hasattr(torch.mps, "empty_cache"):
                torch.mps.empty_cache()
    pending_align = [idx for idx in range(len(segments)) if idx not in align_map]
    if pending_align:
        aligner, input_err = _load_visai(root)
        for idx in pending_align:
            a, b, lo, hi = segments[idx]
            text = asr_map[idx]
            if not text:
                cues = []
            else:
                try:
                    chars = aligner.align(x[lo:hi], text, levels=("char",))["chars"]
                except input_err:
                    chars = []
                def at(n):
                    return round(n/16)+delay
                cues = aligned_cues(text, chars, at(lo), at(hi)-at(lo), at(a), at(b))
                span = {"lo": lo, "hi": hi, "a": a, "b": b, "delay": delay}
                for row in cues:
                    row["audio_span"] = dict(span)
            align_map[idx] = cues
            if checkpoint is not None:
                checkpoint.save_align(idx, cues)
    out = []
    for idx in range(len(segments)):
        out.extend(align_map.get(idx, []))
    return out


def extract_audio_mp3(source_path, out_path):
    """Extract a lightweight 16kHz mono MP3 audio track from a local media file."""
    src = local_file(source_path)
    out = Path(out_path).expanduser()
    if ".." in out.parts or out.drive.startswith("\\\\"):
        raise Problem("音频输出路径必须位于本机且不可包含上级跳转")
    out = out.absolute()
    if out.exists() and (out.is_symlink() or out.is_dir()):
        raise Problem("音频输出路径无效")
    for p in out.parents:
        if p.is_symlink() or getattr(p, "is_junction", lambda: False)():
            raise Problem("音频输出目录不可使用链接")
    out.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg = media_tool("ffmpeg")
    if not ffmpeg:
        raise Problem("缺少 ffmpeg，无法提取音频轨")
    cmd = [ffmpeg, "-y", "-v", "error", "-protocol_whitelist", "file,pipe",
           "-i", str(src), "-vn", "-ac", "1", "-ar", str(SR), "-b:a", "64k", str(out)]
    try:
        res = subprocess.run(cmd, capture_output=True, timeout=300)
    except subprocess.TimeoutExpired:
        raise Problem("提取音频超时") from None
    except OSError:
        raise Problem("无法调用 ffmpeg 提取音频") from None
    if res.returncode or not out.is_file() or not out.stat().st_size:
        raise Problem("提取音频失败，请确认视频包含有效音轨")
    return out
