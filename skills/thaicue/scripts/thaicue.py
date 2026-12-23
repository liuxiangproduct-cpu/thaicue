"""ThaiCue v0.1 dev. The normal command interface returns metadata only."""
import argparse
import contextlib
import csv
import json
import os
from pathlib import Path
import secrets
import sqlite3
import sys

from cues import (Problem, TRANSLATION_ISSUE_PREFIXES, bind, check_translation,
                  clean, clear_translation_issues, cue, export, extract_ecommerce_facts,
                  flag, glossary, markdown, parse, srt, validate)
from example import demo
from media import (burn_subtitles, embedded, extract_audio_mp3, extract_hard_subtitles,
                   fetch_url_media, fetch_url_subtitles, file_signature, infer, is_url,
                   local_file, ocr_backend, pick, probe, probe_url, realign_cue,
                   require_models, require_ocr, require_ytdlp, resources, safe_url,
                   ytdlp_tool)
from translate import load_local_terms, require_translator, translate_rows, translation_backend

ALIGN_ISSUE_PREFIXES = ("部分字符未对齐", "手改重对齐", "连续口播过长")


def init_db(db):
    db.execute("CREATE TABLE IF NOT EXISTS versions(rev INTEGER PRIMARY KEY, body TEXT NOT NULL)")
    db.execute("CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    db.execute("CREATE TABLE IF NOT EXISTS checkpoints("
               "stage TEXT NOT NULL, idx INTEGER NOT NULL, body TEXT NOT NULL, PRIMARY KEY(stage, idx))")


def save_meta(db, mapping):
    for k, v in mapping.items():
        db.execute("INSERT OR REPLACE INTO meta VALUES(?, ?)", (k, json.dumps(v, ensure_ascii=False)))


def load_meta(db):
    rows = db.execute("SELECT key, value FROM meta").fetchall()
    return {k: json.loads(v) for k, v in rows}


class JobCheckpoint:
    def __init__(self, db_path):
        self.db_path = db_path

    def load(self):
        with contextlib.closing(sqlite3.connect(self.db_path, timeout=3)) as db:
            meta = load_meta(db)
            asr = {idx: json.loads(body) for idx, body in
                   db.execute("SELECT idx, body FROM checkpoints WHERE stage='asr'").fetchall()}
            align = {idx: json.loads(body) for idx, body in
                     db.execute("SELECT idx, body FROM checkpoints WHERE stage='align'").fetchall()}
            return {"segments": meta.get("segments"), "delay": meta.get("delay", 0),
                    "asr": asr, "align": align}

    def save_segments(self, segments, delay):
        with contextlib.closing(sqlite3.connect(self.db_path, timeout=3)) as db:
            db.execute("BEGIN IMMEDIATE")
            save_meta(db, {"segments": [list(s) for s in segments], "delay": delay})
            db.commit()

    def save_asr(self, idx, text):
        with contextlib.closing(sqlite3.connect(self.db_path, timeout=3)) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT OR REPLACE INTO checkpoints VALUES('asr', ?, ?)",
                       (idx, json.dumps(text, ensure_ascii=False)))
            db.commit()

    def save_align(self, idx, cues):
        with contextlib.closing(sqlite3.connect(self.db_path, timeout=3)) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT OR REPLACE INTO checkpoints VALUES('align', ?, ?)",
                       (idx, json.dumps(cues, ensure_ascii=False)))
            db.commit()


def read_sub(file):
    return parse(local_file(file).read_text(encoding="utf-8-sig"))


def attach_chinese(doc, zh, summary):
    rows = doc["rows"]
    translated = read_sub(zh)
    if [(s["start"], s["end"]) for s in translated] != [(r["start"], r["end"]) for r in rows]:
        raise Problem("中文稿时间码或条数不匹配，未套用译文")
    for r, s in zip(rows, translated):
        r["zh"] = s["text"]
        check_translation(r)
    doc["summary"] = clean(local_file(summary).read_text(encoding="utf-8-sig")) if summary else ""
    doc["warnings"] = [w for w in doc["warnings"] if not w.startswith(("尚未提供翻译","未提供概括"))]
    if not doc["summary"]:
        doc["warnings"].append("未提供概括，以下按时间列出译文。")


def attach_thai(doc, th, summary):
    rows = doc["rows"]
    translated = read_sub(th)
    if [(s["start"], s["end"]) for s in translated] != [(r["start"], r["end"]) for r in rows]:
        raise Problem("泰文稿时间码或条数不匹配，未套用译文")
    for r, s in zip(rows, translated):
        r["th"] = s["text"]
    doc["summary"] = clean(local_file(summary).read_text(encoding="utf-8-sig")) if summary else ""
    doc["warnings"] = [w for w in doc["warnings"] if not w.startswith(("尚未提供翻译", "未提供概括"))]
    if not doc["summary"]:
        doc["warnings"].append("未提供概括，以下按时间列出译文。")


def apply_auto_translation(doc, allow_network=False, terms=None):
    rows = doc["rows"]
    zh_list, summary = translate_rows(rows, allow_network=allow_network, terms=terms)
    for r, zh in zip(rows, zh_list):
        r["zh"] = zh
        check_translation(r)
    doc["summary"] = summary
    doc["warnings"] = [w for w in doc["warnings"] if not w.startswith(("尚未提供翻译", "未提供概括"))]
    if not doc["summary"]:
        doc["warnings"].append("未提供概括，以下按时间列出译文。")


def finalize_audio_doc(path, info, rows, opts):
    if not rows:
        raise Problem("未识别出有效对白，未生成字幕或摘要")
    warnings = []
    extras = []
    duration = info["duration"]
    if opts.get("embedded") is not None:
        extras += bind(rows, embedded(path, info, opts["embedded"]), "内嵌字幕")
    if opts.get("sub"):
        extras += bind(rows, read_sub(opts["sub"]), "外挂字幕")
    if opts.get("platform_sub"):
        extras += bind(rows, read_sub(opts["platform_sub"]), "平台字幕")
    if opts.get("ocr"):
        ocr_signals = extract_hard_subtitles(
            path, info, fps=opts.get("ocr_fps", 1.0), region=opts.get("ocr_region", "full"))
        if ocr_signals:
            extras += bind(rows, ocr_signals, "画面硬字幕")
            warnings.append("已执行本机画面硬字幕 OCR（仅作证据比对，未覆盖口播原文）。")
        else:
            warnings.append("已执行本机画面硬字幕 OCR，未检测到有效画面文字。")
    elif any(t["kind"] == "video" for t in info["streams"]):
        warnings.append("此开发版未执行画面 OCR。")
    validate(rows, duration)
    term_entries = load_local_terms()
    if opts.get("terms"):
        with local_file(opts["terms"]).open(encoding="utf-8-sig", newline="") as f:
            term_entries = list(csv.DictReader(f)) + term_entries
    if term_entries:
        glossary(rows, term_entries)
    doc = dict(rows=rows, label="本机音轨转写", mode="audio", warnings=warnings,
               summary="", duration=duration, extras=extras)
    if opts.get("zh") and opts.get("translate"):
        raise Problem("不能同时指定 --zh 和 --translate")
    if opts.get("zh"):
        attach_chinese(doc, opts["zh"], opts.get("summary"))
    elif opts.get("translate"):
        apply_auto_translation(doc, allow_network=bool(opts.get("allow_network")), terms=term_entries)
    elif opts.get("summary"):
        raise Problem("先提供同时间码的中文稿")
    else:
        warnings.append("尚未提供翻译，当前仅有原文和校对记录。")
    return doc


def prepare(args):
    if args.command == "demo":
        return demo()
    warnings = []
    extras = []
    duration = None
    if args.command == "subtitles":
        if not args.subtitle_only:
            raise Problem("需要明确同意仅字幕初校，请确认后使用 --subtitle-only")
        if args.embedded is not None and args.ocr:
            raise Problem("不能同时指定内嵌字幕轨和画面硬字幕 OCR")
        if is_url(args.file):
            if not getattr(args, "allow_network", False):
                raise Problem("在线链接需要显式传入 --allow-network 才会联网读取")
            if args.embedded is not None:
                raise Problem("在线链接请直接提取平台字幕，或先下载后按内嵌轨处理")
            safe_url(args.file)
            require_ytdlp()
            if args.ocr:
                require_ocr()
            import tempfile
            with tempfile.TemporaryDirectory(prefix="thaicue-url-") as tmp:
                tmp_dir = Path(tmp)
                if args.ocr:
                    media_path, _ = fetch_url_media(args.file, tmp_dir, need_video=True)
                    info = probe(media_path)
                    signals = extract_hard_subtitles(media_path, info, fps=args.ocr_fps, region=args.ocr_region)
                    if not signals:
                        raise Problem("未从画面识别出有效硬字幕")
                    duration = info["duration"]
                    warnings.append("已从在线链接下载视频并提取本机画面硬字幕 OCR，未核验原声。")
                    label = "仅依据画面硬字幕 OCR，未核验原声"
                else:
                    sub_path = fetch_url_subtitles(args.file, tmp_dir)
                    signals = read_sub(sub_path)
                    warnings.append("已从在线链接提取平台泰语字幕，未下载视频、未核验原声。")
                    label = "仅依据在线平台字幕，未核验原声"
        elif args.embedded is not None:
            path = local_file(args.file)
            info = probe(path)
            signals = embedded(path, info, args.embedded)
            duration = info["duration"]
            warnings.append("已提取所选内嵌文本轨，未听写、未检查画面硬字幕。")
            label = "仅依据字幕，未核验原声"
        elif args.ocr:
            path = local_file(args.file)
            info = probe(path)
            signals = extract_hard_subtitles(path, info, fps=args.ocr_fps, region=args.ocr_region)
            if not signals:
                raise Problem("未从画面识别出有效硬字幕")
            duration = info["duration"]
            warnings.append("已提取本机画面硬字幕 OCR，未核验原声。")
            label = "仅依据画面硬字幕 OCR，未核验原声"
        else:
            signals = read_sub(args.file)
            label = "仅依据字幕，未核验原声"
        direction = getattr(args, "direction", "th2zh") or "th2zh"
        if direction == "zh2th":
            rows = [dict(start=s["start"], end=s["end"], raw=clean(s["text"]), th="", zh=clean(s["text"]),
                         source="subtitle", refs=[], issues=[], terms=[], status="未修改") for s in signals]
            label = "中译泰口播字幕（zh2th）"
        else:
            rows = [cue(s["start"], s["end"], s["text"], "subtitle") for s in signals]
        mode = "subtitle_only"
    else:
        path = local_file(args.file)
        info = probe(path)
        track = pick(info, "audio", args.audio)
        rows = infer(path, info, track)
        return finalize_audio_doc(path, info, rows, {
            "embedded": args.embedded, "sub": args.sub, "terms": args.terms,
            "zh": args.zh, "summary": args.summary,
        })
    direction = getattr(args, "direction", "th2zh") or "th2zh"
    validate(rows, duration, direction=direction)
    term_entries = load_local_terms()
    if args.terms:
        with local_file(args.terms).open(encoding="utf-8-sig", newline="") as f:
            term_entries = list(csv.DictReader(f)) + term_entries
    if term_entries:
        glossary(rows, term_entries)
    doc = dict(rows=rows, label=label, mode=mode, direction=direction,
               tone=getattr(args, "tone", "neutral") or "neutral",
               warnings=warnings, summary="", duration=duration, extras=extras)
    if direction == "zh2th":
        if getattr(args, "th", None):
            attach_thai(doc, args.th, args.summary)
        elif args.summary:
            raise Problem("先提供同时间码的泰文稿")
        else:
            warnings.append("尚未提供泰文翻译，当前仅有中文原文。")
        return doc
    if args.zh and getattr(args, "translate", False):
        raise Problem("不能同时指定 --zh 和 --translate")
    if args.zh:
        attach_chinese(doc, args.zh, args.summary)
    elif getattr(args, "translate", False):
        apply_auto_translation(doc, allow_network=bool(getattr(args, "allow_network", False)), terms=term_entries)
    elif args.summary:
        raise Problem("先提供同时间码的中文稿")
    else:
        warnings.append("尚未提供翻译，当前仅有原文和校对记录。")
    return doc


def folder(raw):
    path = Path(raw).expanduser()
    if ".." in path.parts or path.drive.startswith("\\\\"):
        raise Problem("任务目录必须位于本机且不可包含上级跳转")
    root = path.absolute()
    for p in (root, *root.parents):
        if p.is_symlink() or getattr(p, "is_junction", lambda: False)():
            raise Problem("任务目录不可使用链接")
    root.mkdir(parents=True, exist_ok=True)
    return root


def snapshot(db, number=None):
    if number is None:
        rec = db.execute("SELECT rev, body FROM versions ORDER BY rev DESC LIMIT 1").fetchone()
    else:
        rec = db.execute("SELECT rev, body FROM versions WHERE rev=?", (number,)).fetchone()
    if not rec:
        raise Problem("找不到该修订版本")
    return rec[0], json.loads(rec[1])


def review(db, args, rev, doc):
    if args.revision != rev:
        raise Problem("版本已变化，请获取最新 status 后重试")
    if args.command == "finish":
        if doc.get("direction") == "zh2th":
            if any(r["th"] for r in doc["rows"]):
                raise Problem("任务已有译文，不覆盖现有修订")
            if not getattr(args, "th", None):
                raise Problem("中译泰任务请使用 --th 提供同时间码泰文稿")
            attach_thai(doc, args.th, args.summary)
            return doc
        if any(r["zh"] for r in doc["rows"]):
            raise Problem("任务已有译文，不覆盖现有修订")
        if not getattr(args, "zh", None):
            raise Problem("请使用 --zh 提供同时间码中文稿")
        attach_chinese(doc, args.zh, args.summary)
        return doc
    if args.command == "translate":
        if any(r["zh"] for r in doc["rows"]):
            raise Problem("任务已有译文，不覆盖现有修订")
        apply_auto_translation(doc, allow_network=bool(getattr(args, "allow_network", False)))
        return doc
    if args.command == "undo":
        if rev == 1:
            raise Problem("尚无可撤销的修订")
        return snapshot(db, rev-1)[1]
    if not 1 <= args.cue <= len(doc["rows"]):
        raise Problem("片段编号不存在")
    r = doc["rows"][args.cue-1]
    if r["status"] != "待核":
        raise Problem("该片段没有待核项，未改动")
    if args.keep:
        if any(x.startswith(TRANSLATION_ISSUE_PREFIXES) for x in r["issues"]):
            raise Problem("译文存在疑点，需用 --edit 提供核对后的原文和中文")
        r["status"] = "保留原文"
    else:
        correction = json.loads(local_file(args.edit).read_text(encoding="utf-8-sig"))
        for k in ("th", "zh"):
            if not isinstance(correction.get(k), str) or not clean(correction[k]):
                raise Problem("修订文件须包含 th 和 zh 两项文本")
        new_th, new_zh = clean(correction["th"]), clean(correction["zh"])
        align_warn = None
        if new_th != r["th"] and doc["mode"] == "audio":
            meta = load_meta(db)
            span = r.get("audio_span")
            if not meta.get("media_path") or meta.get("audio_track") is None or not span:
                raise Problem("缺少源音频窗口记录，无法对真实口播重对齐")
            media_path = local_file(meta["media_path"])
            if meta.get("media_sig") and file_signature(media_path) != meta["media_sig"]:
                raise Problem("源媒体文件已变更，无法安全重对齐")
            min_start = doc["rows"][args.cue-2]["end"] if args.cue > 1 else 0
            max_end = doc["rows"][args.cue]["start"] if args.cue < len(doc["rows"]) else doc.get("duration")
            new_start, new_end, new_source, align_warn = realign_cue(
                media_path, meta["audio_track"], span, new_th, r["start"], r["end"],
                min_start=min_start, max_end=max_end)
            r.update(start=new_start, end=new_end, source=new_source)
        r["issues"] = []
        if align_warn:
            flag(r, align_warn)
        r.update(th=new_th, zh=new_zh)
        check_translation(r)
        r["status"] = "待核" if r["issues"] else "已手改"
        r.pop("point", None)
        summary = correction.get("summary", "")
        doc["summary"] = clean(summary) if isinstance(summary, str) else ""
        if not doc["summary"]:
            doc["warnings"].append("原摘要已失效，请根据修订稿重新核对。")
    return doc


def run_audio_job(args):
    if args.zh and getattr(args, "translate", False):
        raise Problem("不能同时指定 --zh 和 --translate")
    if args.zh:
        local_file(args.zh)
    elif args.summary:
        raise Problem("先提供同时间码的中文稿")
    if args.sub:
        local_file(args.sub)
    if args.terms:
        local_file(args.terms)
    from_url = is_url(args.file)
    if from_url:
        if not getattr(args, "allow_network", False):
            raise Problem("在线链接需要显式传入 --allow-network 才会联网下载")
        safe_url(args.file)
        require_ytdlp()
    else:
        path = local_file(args.file)
        info = probe(path)
        track = pick(info, "audio", args.audio)
    require_models()
    if args.ocr:
        require_ocr()
    if getattr(args, "translate", False):
        require_translator(allow_network=bool(getattr(args, "allow_network", False)))
    root = folder(args.out) / ("tc-"+secrets.token_hex(5))
    root.mkdir(mode=0o700)
    platform_sub = None
    if from_url:
        path, platform_sub = fetch_url_media(args.file, root/"source", need_video=bool(args.ocr))
        info = probe(path)
        track = pick(info, "audio", args.audio)
    db_path = root/"private.sqlite3"
    opts = {
        "embedded": args.embedded,
        "sub": str(local_file(args.sub)) if args.sub else None,
        "platform_sub": str(platform_sub) if (platform_sub and not args.sub) else None,
        "terms": str(local_file(args.terms)) if args.terms else None,
        "zh": str(local_file(args.zh)) if args.zh else None,
        "summary": str(local_file(args.summary)) if args.summary else None,
        "ocr": bool(args.ocr),
        "ocr_fps": args.ocr_fps,
        "ocr_region": args.ocr_region,
        "translate": bool(getattr(args, "translate", False)),
        "allow_network": bool(getattr(args, "allow_network", False)),
    }
    with contextlib.closing(sqlite3.connect(db_path, timeout=3)) as db:
        db.execute("BEGIN IMMEDIATE")
        init_db(db)
        save_meta(db, {
            "mode": "audio",
            "media_path": str(path),
            "media_sig": file_signature(path),
            "audio_track": track["index"],
            "info": info,
            "opts": opts,
        })
        db.commit()
    rows = infer(path, info, track, checkpoint=JobCheckpoint(db_path))
    doc = finalize_audio_doc(path, info, rows, opts)
    return root, doc


def resume_audio_job(args):
    root = Path(args.job)
    if not root.is_dir():
        raise Problem("任务目录不存在")
    root = folder(args.job)
    db_path = local_file(root/"private.sqlite3")
    with contextlib.closing(sqlite3.connect(db_path, timeout=3)) as db:
        init_db(db)
        if db.execute("SELECT 1 FROM versions LIMIT 1").fetchone():
            raise Problem("任务已完成转写，无需续跑")
        meta = load_meta(db)
    if meta.get("mode") != "audio" or not meta.get("media_path") or meta.get("audio_track") is None:
        raise Problem("该任务不支持断点续跑")
    path = local_file(meta["media_path"])
    if meta.get("media_sig") and file_signature(path) != meta["media_sig"]:
        raise Problem("源媒体文件已变更，无法续跑")
    info = meta["info"]
    track = pick(info, "audio", meta["audio_track"])
    opts = dict(meta.get("opts") or {})
    for k in ("embedded", "sub", "terms", "zh", "summary"):
        val = getattr(args, k, None)
        if val is not None:
            opts[k] = val if k == "embedded" else str(local_file(val))
    if getattr(args, "ocr", False):
        opts["ocr"] = True
    if getattr(args, "ocr_fps", None) is not None:
        opts["ocr_fps"] = args.ocr_fps
    if getattr(args, "ocr_region", None) is not None:
        opts["ocr_region"] = args.ocr_region
    if getattr(args, "translate", False):
        opts["translate"] = True
    if getattr(args, "allow_network", False):
        opts["allow_network"] = True
    if opts.get("ocr"):
        require_ocr()
    if opts.get("translate"):
        require_translator(allow_network=bool(opts.get("allow_network", False)))
    rows = infer(path, info, track, checkpoint=JobCheckpoint(db_path))
    doc = finalize_audio_doc(path, info, rows, opts)
    return root, doc


def _collect_batch_targets(source):
    p = Path(source)
    if ".." in p.parts or p.drive.startswith("\\\\"):
        raise Problem("批量输入必须位于本机且不可包含上级跳转")
    p = p.absolute()
    if any(q.is_symlink() or getattr(q, "is_junction", lambda: False)() for q in (p, *p.parents)):
        raise Problem("批量输入不可使用链接")
    supported = (".srt", ".vtt", ".wav", ".mp3", ".m4a", ".mov", ".mp4", ".mkv", ".flac", ".ogg", ".webm")
    if p.is_dir():
        items = [str(f) for f in sorted(p.iterdir())
                 if f.is_file() and not f.is_symlink() and not f.name.startswith(".")
                 and f.suffix.lower() in supported]
        if not items:
            raise Problem("该目录下没有可处理的字幕或媒体文件")
        return items
    if p.is_file() and p.suffix.lower() == ".txt":
        items = []
        for line in p.read_text(encoding="utf-8-sig").splitlines():
            entry = line.strip()
            if not entry or entry.startswith("#"):
                continue
            items.append(entry)
        if not items:
            raise Problem("批量清单文件为空")
        return items
    raise Problem("批量处理仅支持本地文件夹或 .txt 链接/路径清单")


def run_batch(args):
    targets = _collect_batch_targets(args.target)
    batch_root = folder(args.out) / ("batch-" + secrets.token_hex(4))
    batch_root.mkdir(mode=0o700)
    records = []
    for idx, item in enumerate(targets, 1):
        is_sub_file = (not is_url(item)) and Path(item).suffix.lower() in (".srt", ".vtt")
        if args.mode == "subtitles" or (args.mode == "auto" and (is_sub_file or args.subtitle_only)):
            cmd = ["subtitles", item, "--out", str(batch_root)]
            if args.subtitle_only or is_sub_file:
                cmd.append("--subtitle-only")
            if args.embedded is not None:
                cmd.extend(["--embedded", str(args.embedded)])
            if args.ocr:
                cmd.extend(["--ocr", "--ocr-fps", str(args.ocr_fps), "--ocr-region", args.ocr_region])
        else:
            cmd = ["run", item, "--out", str(batch_root)]
            if args.audio is not None:
                cmd.extend(["--audio", str(args.audio)])
            if args.embedded is not None:
                cmd.extend(["--embedded", str(args.embedded)])
            if args.ocr:
                cmd.extend(["--ocr", "--ocr-fps", str(args.ocr_fps), "--ocr-region", args.ocr_region])
        if args.terms:
            cmd.extend(["--terms", args.terms])
        if args.allow_network:
            cmd.append("--allow-network")
        if args.translate:
            cmd.append("--translate")
        label = "url#" + str(idx) if is_url(item) else Path(item).name
        try:
            sub_res = run(parser().parse_args(cmd))
            records.append({
                "index": idx,
                "label": label,
                "state": sub_res["state"],
                "job": sub_res["job"],
                "result_ref": sub_res.get("result_ref", ""),
                "count": sub_res.get("count", 0),
                "pending": len(sub_res.get("pending", [])),
            })
        except Problem as err:
            records.append({"index": idx, "label": label, "state": "blocked", "error": str(err)})
        except Exception as err:
            records.append({"index": idx, "label": label, "state": "failed", "error": type(err).__name__})

    succeeded = sum(r["state"] in ("completed", "partial", "needs_review") for r in records)
    needs_review = sum(r["state"] == "needs_review" for r in records)
    failed = len(records) - succeeded
    lines = [
        "# ThaiCue · 批量处理汇总",
        "",
        f"共 {len(records)} 项：成功 {succeeded} 项（其中待核 {needs_review} 项），失败/拦截 {failed} 项。",
        "",
        "| 序号 | 对象 | 状态 | 句数 | 待核 | 交付目录 / 说明 |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for r in records:
        detail = r["result_ref"] if r.get("result_ref") else r.get("error", "")
        lines.append(f"| {r['index']:03} | {markdown(r['label'])} | {r['state']} | "
                     f"{r.get('count', 0)} | {r.get('pending', 0)} | {markdown(detail)} |")
    (batch_root / "batch-report.zh.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    summary_payload = {
        "protocol": 1,
        "mode": "batch",
        "batch": batch_root.name,
        "total": len(records),
        "succeeded": succeeded,
        "needs_review": needs_review,
        "failed": failed,
        "report_ref": batch_root.name + "/batch-report.zh.md",
        "items": records,
    }
    (batch_root / "batch-summary.json").write_text(
        json.dumps(summary_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary_payload


def run(args):
    if args.command == "doctor":
        caps = resources(args.verify)
        backend = ocr_backend()
        t_backend = translation_backend()
        return dict(protocol=1, version="0.2.0", demo=True, subtitle_only=True,
                    bidirectional_zh2th=True,
                    embedded_text=not caps["missing_tools"], host_translation="opt-in",
                    media_prerequisites_present=not any(caps.values()), **caps,
                    local_translation=(t_backend == "local"),
                    translation_backend=t_backend,
                    hard_subtitle_ocr=bool(backend),
                    ocr_backend=backend, url_fetch=bool(ytdlp_tool()), cloud=False)
    if args.command == "extract-audio":
        if is_url(args.file):
            if not getattr(args, "allow_network", False):
                raise Problem("在线链接需要显式传入 --allow-network 才会联网读取")
            safe_url(args.file)
            require_ytdlp()
            import tempfile
            with tempfile.TemporaryDirectory(prefix="thaicue-extract-") as tmp:
                media_path, _ = fetch_url_media(args.file, Path(tmp), need_video=False)
                out_mp3 = extract_audio_mp3(media_path, args.out)
        else:
            out_mp3 = extract_audio_mp3(args.file, args.out)
        return dict(protocol=1, command="extract-audio", state="completed", output=out_mp3.name)
    if args.command == "serve":
        from serve import run_serve
        return run_serve(
            port=args.port, out_dir=args.out, token=args.token,
            allow_network=args.allow_network, demo_asr=args.demo_asr,
        )
    if args.command == "batch":
        return run_batch(args)
    if args.command == "inspect":
        if is_url(args.file):
            if not getattr(args, "allow_network", False):
                raise Problem("在线链接需要显式传入 --allow-network 才会联网读取")
            return probe_url(args.file)
        return probe(local_file(args.file))
    if args.command == "run":
        root, doc = run_audio_job(args)
        new = True
    elif args.command == "resume":
        root, doc = resume_audio_job(args)
        new = True
    elif args.command in ("demo", "subtitles"):
        doc = prepare(args)
        validate(doc["rows"], doc["duration"], direction=doc.get("direction", "th2zh"))
        root = folder(args.out) / ("tc-"+secrets.token_hex(5))
        root.mkdir(mode=0o700)
        new = True
    else:
        root = Path(args.job)
        if not root.is_dir():
            raise Problem("任务目录不存在")
        root = folder(args.job)
        local_file(root/"private.sqlite3")
        new = False
    with contextlib.closing(sqlite3.connect(root/"private.sqlite3", timeout=3)) as db:
        db.execute("BEGIN IMMEDIATE")
        init_db(db)
        if new:
            rev = 0
        else:
            rec = db.execute("SELECT rev, body FROM versions ORDER BY rev DESC LIMIT 1").fetchone()
            if not rec:
                if args.command == "status":
                    meta = load_meta(db)
                    segs = meta.get("segments") or []
                    asr_done = db.execute("SELECT COUNT(*) FROM checkpoints WHERE stage='asr'").fetchone()[0]
                    align_done = db.execute("SELECT COUNT(*) FROM checkpoints WHERE stage='align'").fetchone()[0]
                    return dict(protocol=1, mode=meta.get("mode", "audio"), job=root.name, revision=0,
                                state="in_progress",
                                progress={"total_segments": len(segs), "asr_done": asr_done, "align_done": align_done})
                raise Problem("任务尚未完成转写，请先使用 resume 续跑")
            rev, doc = rec[0], json.loads(rec[1])
        change = args.command in ("apply", "undo", "finish", "translate")
        if change:
            doc = review(db, args, rev, doc)
        if new or change:
            rev += 1
            db.execute("INSERT INTO versions VALUES(?,?)", (rev,json.dumps(doc,ensure_ascii=False)))
        pending = [f"{i:03}" for i,r in enumerate(doc["rows"],1) if r["status"] == "待核"]
        if doc.get("direction") == "zh2th":
            partial = not all(r["th"] for r in doc["rows"]) or not doc.get("summary")
        else:
            partial = not all(r["zh"] for r in doc["rows"]) or not doc.get("summary")
        state = "needs_review" if pending else "partial" if partial else "completed"
        result = dict(protocol=1, mode=doc["mode"], job=root.name, revision=rev, state=state,
                      count=len(doc["rows"]), pending=pending, warnings=doc["warnings"])
        if doc["mode"] == "audio":
            result["timing"] = {
                "visai_ctc": sum(r["source"] == "ctc" for r in doc["rows"]),
                "speech_fallback": sum(r["source"] == "speech_fallback" for r in doc["rows"]),
            }
        if args.command == "cards":
            facts = extract_ecommerce_facts(doc)
            suffix = secrets.token_hex(4)
            stage = root / (".writing-" + suffix)
            stage.mkdir()
            (stage / "product-card.json").write_text(
                json.dumps(facts, ensure_ascii=False, indent=2), encoding="utf-8")
            md = [
                "# ThaiCue · 电商选品速览卡",
                "",
                f"- 来源：{markdown(facts['label'])}（共 {facts['cue_count']} 句，待核 {facts['pending_count']} 项）",
                f"- 摘要：{markdown(facts['summary'] or '存在未决项或未完成翻译，暂不出摘要。')}",
                "",
                "## 价格提及",
                "",
            ]
            if facts["prices"]:
                for p in facts["prices"]:
                    md.append(f"- `{p['time']}` · {p['cue']}：**{p['amount_thb']} THB**（{p['status']}）— {markdown(p['zh'] or p['th'])}")
            else:
                md.append("- 未识别到明确泰铢价格。")
            md.extend(["", "## 规格与促销条件", ""])
            if facts["specs"]:
                md.append("- 规格：" + "、".join(markdown(s["spec"]) for s in facts["specs"]))
            for pr in facts["promotions"]:
                md.append(f"- `{pr['time']}` · {pr['cue']}：[{' / '.join(pr['tags'])}] {markdown(pr['zh'] or pr['th'])}")
            if not facts["specs"] and not facts["promotions"]:
                md.append("- 未识别到明确规格或促销条件。")
            (stage / "product-card.zh.md").write_text("\n".join(md) + "\n", encoding="utf-8")
            dest = root / f"cards-r{rev}-{suffix}"
            stage.rename(dest)
            return dict(protocol=1, mode=doc["mode"], job=root.name, revision=rev,
                        card_ref=root.name + "/" + dest.name,
                        prices=len(facts["prices"]), promotions=len(facts["promotions"]),
                        pending_count=facts["pending_count"])
        if args.command == "burn":
            video_path = local_file(args.video)
            fields = {"bilingual": ["th", "zh"], "th": ["th"], "zh": ["zh"]}[args.track]
            if "zh" in fields and not all(r["zh"] for r in doc["rows"]):
                raise Problem("尚未完成中文翻译，无法导出中文或双语字幕视频")
            import tempfile
            with tempfile.TemporaryDirectory(prefix="thaicue-burn-") as tmp:
                srt_path = Path(tmp) / "sub.srt"
                srt_path.write_text(srt(doc["rows"], fields), encoding="utf-8")
                out_video = burn_subtitles(video_path, srt_path, args.out, mode=args.mode)
            return dict(protocol=1, mode=doc["mode"], job=root.name, revision=rev,
                        track=args.track, burn_mode=args.mode, output=out_video.name)
        if args.command != "status":
            tag = "draft" if pending else state
            suffix = secrets.token_hex(4)
            stage = root/(".writing-"+suffix)
            stage.mkdir()
            result["files"] = export(doc, stage)
            dest = root/f"r{rev}-{tag}-{suffix}"
            stage.rename(dest)
            result["result_ref"] = root.name+"/"+dest.name
        db.commit()
        return result


def parser():
    p = argparse.ArgumentParser(prog="thaicue", description="本地泰语字幕工具 · 开发版")
    cmd = p.add_subparsers(dest="command", required=True)
    cmd.add_parser("doctor").add_argument("--verify",action="store_true")
    inspect_p = cmd.add_parser("inspect")
    inspect_p.add_argument("file")
    inspect_p.add_argument("--allow-network",action="store_true")
    extract_p = cmd.add_parser("extract-audio")
    extract_p.add_argument("file")
    extract_p.add_argument("--out", required=True)
    extract_p.add_argument("--allow-network", action="store_true")
    for name in ("demo","subtitles","run"):
        s = cmd.add_parser(name)
        s.add_argument("--out",default="ThaiCue-results")
        if name == "demo":
            continue
        s.add_argument("file")
        s.add_argument("--terms")
        s.add_argument("--zh")
        s.add_argument("--summary")
        s.add_argument("--embedded",type=int)
        s.add_argument("--ocr",action="store_true")
        s.add_argument("--ocr-fps",type=float,default=1.0)
        s.add_argument("--ocr-region",choices=("full","bottom"),default="full")
        s.add_argument("--allow-network",action="store_true")
        s.add_argument("--translate",action="store_true")
        if name == "subtitles":
            s.add_argument("--subtitle-only",action="store_true")
            s.add_argument("--direction",choices=("th2zh","zh2th"),default="th2zh")
            s.add_argument("--th")
            s.add_argument("--tone",choices=("neutral","female","male"),default="neutral")
        else:
            s.add_argument("--audio",type=int)
            s.add_argument("--sub")
    batch_p = cmd.add_parser("batch")
    batch_p.add_argument("target")
    batch_p.add_argument("--out",default="ThaiCue-results")
    batch_p.add_argument("--mode",choices=("auto","subtitles","audio"),default="auto")
    batch_p.add_argument("--subtitle-only",action="store_true")
    batch_p.add_argument("--terms")
    batch_p.add_argument("--audio",type=int)
    batch_p.add_argument("--embedded",type=int)
    batch_p.add_argument("--ocr",action="store_true")
    batch_p.add_argument("--ocr-fps",type=float,default=1.0)
    batch_p.add_argument("--ocr-region",choices=("full","bottom"),default="full")
    batch_p.add_argument("--allow-network",action="store_true")
    batch_p.add_argument("--translate",action="store_true")
    for name in ("apply","undo","status","export","finish","resume","translate","cards","burn"):
        s = cmd.add_parser(name)
        s.add_argument("job")
        if name == "burn":
            s.add_argument("video")
            s.add_argument("--out", required=True)
            s.add_argument("--track", choices=("bilingual", "th", "zh"), default="bilingual")
            s.add_argument("--mode", choices=("soft", "hard"), default="soft")
        if name == "resume":
            s.add_argument("--terms")
            s.add_argument("--zh")
            s.add_argument("--summary")
            s.add_argument("--embedded",type=int)
            s.add_argument("--sub")
            s.add_argument("--ocr",action="store_true")
            s.add_argument("--ocr-fps",type=float)
            s.add_argument("--ocr-region",choices=("full","bottom"))
            s.add_argument("--allow-network",action="store_true")
            s.add_argument("--translate",action="store_true")
        if name in ("apply","undo","finish","translate"):
            s.add_argument("--revision",type=int,required=True)
        if name == "translate":
            s.add_argument("--allow-network",action="store_true")
        if name == "finish":
            s.add_argument("--zh")
            s.add_argument("--th")
            s.add_argument("--summary", required=True)
        if name == "apply":
            s.add_argument("--cue",type=int,required=True)
            choice = s.add_mutually_exclusive_group(required=True)
            choice.add_argument("--keep",action="store_true")
            choice.add_argument("--edit")
    serve_p = cmd.add_parser("serve")
    serve_p.add_argument("--port", type=int, default=18765)
    serve_p.add_argument("--out", default="ThaiCue-live")
    serve_p.add_argument("--token")
    serve_p.add_argument("--allow-network", action="store_true")
    serve_p.add_argument("--demo-asr", action="store_true")
    return p


def interactive_run(argv):
    base = Path(sys.executable).parent/"ThaiCue-results"
    if argv:
        print("ThaiCue · 仅依据所选字幕初校，未核验原声。不会上传或自动翻译。")
        if input("同意继续请键入 Y，直接回车取消。 ").strip().lower() != "y":
            return
        opts = ["subtitles",argv[0],"--subtitle-only","--out",str(base)]
        zh = input("可拖入同时间码的中文 SRT，直接回车跳过。 ").strip().strip('"')
        if zh:
            opts.extend(["--zh",zh])
            summary = input("可拖入纯文本中文摘要，直接回车跳过。 ").strip().strip('"')
            if summary:
                opts.extend(["--summary",summary])
        result = run(parser().parse_args(opts))
    else:
        print("ThaiCue · 泰语电商模拟样例\n本次使用虚构口播，未运行语音模型。")
        result = run(parser().parse_args(["demo","--out",str(base)]))
        print("五份草稿已保存到", base/result["result_ref"])
        print("002 · 00:12.400–00:15.200\n模拟口播 199 泰铢，画面字幕 299 泰铢。")
        if input("键入 A 模拟确认口播金额，直接回车保留待核。 ").strip().upper() == "A":
            job = str(base/result["job"])
            result = run(parser().parse_args(["apply", job, "--cue","002","--keep","--revision","1"]))
            print("已保留两份证据并更新摘要。文件位于", base/result["result_ref"])
            if input("键入 U 撤销本次修订，直接回车完成。 ").strip().upper() == "U":
                result = run(parser().parse_args(["undo",job,"--revision","2"]))
    print("本次导出",result["files"],"份文件，待核",len(result["pending"]),"项。")
    print("结果目录",base/result["result_ref"])
    for msg in result["warnings"]:
        print(msg)
    print("仅分享结果子目录，不要分享任务库。")


def main():
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    interactive = getattr(sys, "frozen", False) and (len(sys.argv) == 1 or
        (len(sys.argv) == 2 and Path(sys.argv[1]).suffix.lower() in (".srt",".vtt")))
    code = 0
    try:
        if interactive:
            interactive_run(sys.argv[1:])
        else:
            result = run(parser().parse_args())
    except (EOFError, KeyboardInterrupt):
        return 1
    except Problem as err:
        result,code = dict(state="blocked",error=str(err)),2
    except Exception as err:
        result,code = dict(state="failed",error=type(err).__name__,hint="检查本地输入、依赖和写入权限"),3
    if interactive:
        if code:
            print(result["error"],result.get("hint",""))
        if sys.stdin.isatty():
            input("按回车退出")
    else:
        print(json.dumps(result, ensure_ascii=False))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
