"""Local loopback HTTP service for the ThaiCue browser extension.
Zero third-party dependencies. Binds strictly to 127.0.0.1 with bearer-token auth."""
import array
import contextlib
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
import os
from pathlib import Path
import re
import secrets
import sqlite3
import threading
from urllib.parse import urlparse

from cues import (Problem, check_translation, clean, cue, extract_ecommerce_facts,
                  markdown, srt)
from media import SR, _load_openthai, model_root, require_models, resources
from translate import (LocalTransformersTranslator, call_chat, discover_local_ollama,
                       local_translator_dir, require_translator, translate_rows,
                       translation_backend)

MAX_CHUNK_BYTES = 16000 * 2 * 30  # 30 seconds of 16kHz 16-bit mono PCM
MAX_JSON_BYTES = 1024 * 1024      # 1 MB JSON payload cap
SILENCE_RMS_THRESHOLD = 0.004

_MUSIC_TAG_RE = re.compile(
    r"^\s*(?:[\[\(（【].*?(?:ดนตรี|เพลง|music|bgm|applause|laughter|silence|เสียง).*?[\]\)）】]|[\s♪♫♬♩🎵🎶\.…,\-!?~]+)\s*$",
    re.IGNORECASE,
)
_HALLUCINATION_FILLERS = frozenset({
    "อืม", "อือ", "เอ่อ", "อ่า", "อ้า", "หืม", "ฮ่า", "ฮะ", "เออ", "อุ๊ย", "โอ๊ย",
    "hmm", "hm", "uh", "um", "ah", "oh", "thank you", "thanks for watching",
})
_REPEAT_PHRASE_RE = re.compile(r"(.{2,18}?)(?:\s*\1){3,}")
_REPEAT_CHAR_RE = re.compile(r"(.)\1{6,}")


def _is_hallucinated_asr(text):
    """Filter obvious Whisper pure-BGM hallucinations (music tags, isolated grunts, loops)."""
    t = clean(text or "")
    if not t:
        return True
    if _MUSIC_TAG_RE.match(t):
        return True
    low = re.sub(r"[\s\.…,!?;:\"'~ๆ]+", " ", t).strip().lower()
    if not low or len(low) <= 1 or low in _HALLUCINATION_FILLERS:
        return True
    if _REPEAT_CHAR_RE.search(t) or _REPEAT_PHRASE_RE.search(t):
        return True
    return False


def _looks_like_speech_pcm(audio_np, sr=16000):
    """Ultra-fast (<1ms) acoustic gate rejecting obvious pure-BGM drones/sub-bass before ASR."""
    import numpy as np
    if audio_np is None or len(audio_np) < int(sr * 0.25):
        return False
    # 1. Frame-level RMS modulation: speech has syllable fluctuations; steady chords/drones are flat.
    frame = max(1, int(sr * 0.03))
    n_frames = len(audio_np) // frame
    if n_frames >= 6:
        frames = audio_np[: n_frames * frame].reshape(n_frames, frame)
        rms = np.sqrt(np.mean(frames * frames, axis=1) + 1e-12)
        mean_rms = float(np.mean(rms))
        if mean_rms < SILENCE_RMS_THRESHOLD:
            return False
        cv = float(np.std(rms) / (mean_rms + 1e-9))
        # Steady flat tone / pad with almost zero amplitude modulation
        if cv < 0.08:
            return False
    # 2. Speech-band (300-3400 Hz) energy ratio: reject pure sub-bass (<250 Hz) thumps/drones.
    spec = np.abs(np.fft.rfft(audio_np)) ** 2
    total_energy = float(np.sum(spec)) + 1e-12
    freqs = np.fft.rfftfreq(len(audio_np), d=1.0 / sr)
    speech_mask = (freqs >= 300.0) & (freqs <= 3400.0)
    speech_ratio = float(np.sum(spec[speech_mask]) / total_energy)
    if speech_ratio < 0.12:
        return False
    return True


def _now_iso():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _fmt_ms(ms):
    total = max(0, int(ms))
    s, rem = divmod(total, 1000)
    m, s = divmod(s, 60)
    h, m = divmod(m, 60)
    return f"{h:02d}:{m:02d}:{s:02d}.{rem:03d}"


def _pcm16_rms(raw_bytes):
    if not raw_bytes or len(raw_bytes) < 2:
        return 0.0
    usable = len(raw_bytes) - (len(raw_bytes) % 2)
    samples = array.array("h")
    samples.frombytes(raw_bytes[:usable])
    if not samples:
        return 0.0
    acc = 0.0
    for s in samples:
        acc += s * s
    return math.sqrt(acc / len(samples)) / 32768.0


def _sort_cues_per_video(cue_rows):
    """Sort cues chronologically within each single video while preserving video watch order."""
    order = []
    buckets = {}
    for row in cue_rows or []:
        vkey = row.get("video_key") or "default"
        if vkey not in buckets:
            buckets[vkey] = []
            order.append(vkey)
        buckets[vkey].append(row)
    result = []
    for vkey in order:
        buckets[vkey].sort(
            key=lambda r: (int(r.get("start", 0)), int(r.get("end", 0)), int(r.get("id", 0)))
        )
        result.extend(buckets[vkey])
    return result


def _allowed_origin(origin):
    if not origin:
        return False
    low = origin.strip().lower()
    return low.startswith(("chrome-extension://", "moz-extension://", "extension://"))


def _summarize_zh_title(rows, facts, fallback=""):
    """Distill a concise Chinese core title (price/promo tags + key selling point) for easy distinction."""
    zh_lines = [clean(r.get("zh", "")) for r in (rows or []) if clean(r.get("zh", ""))]
    if not zh_lines:
        return clean(fallback or "未命名网页视频")[:48]
    tags = []
    prices = [p.get("amount_thb") for p in (facts or {}).get("prices", []) if p.get("amount_thb")]
    if prices:
        tags.append(f"{prices[0]}฿")
    for pm in (facts or {}).get("promotions", []):
        for t in pm.get("tags", []):
            short = t.split("/")[0].split("(")[0]
            if short and short not in tags:
                tags.append(short)
            if len(tags) >= 3:
                break
        if len(tags) >= 3:
            break
    # Pick the most informative Chinese line (prefer lines with product/price info over greetings)
    best = ""
    for line in zh_lines:
        trimmed = re.sub(r"^[，。！？、\s]*(大家好|哈喽|欢迎来到直播间|姐妹们|宝宝们|各位)[，。！？、\s]*", "", line)
        trimmed = trimmed.strip("，。！？、 ")
        if len(trimmed) >= 6:
            best = trimmed
            if any(k in trimmed for k in ("泰铢", "买", "送", "包邮", "色号", "号色", "适合", "成分", "优惠", "折扣")):
                break
    if not best:
        best = zh_lines[0]
    snippet = best[:18] + ("…" if len(best) > 18 else "")
    prefix = " ".join(tags)
    return f"[{prefix}] {snippet}" if prefix else snippet


class LiveSessionStore:
    """SQLite-backed storage for browser live-translation and review sessions."""

    def __init__(self, root_dir):
        self.root = Path(root_dir).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.db_path = self.root / "live_sessions.sqlite"
        self._lock = threading.Lock()
        self._init_db()

    def _connect(self):
        return contextlib.closing(sqlite3.connect(self.db_path, timeout=5))

    def _init_db(self):
        with self._lock, self._connect() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS sessions("
                "id TEXT PRIMARY KEY, title TEXT NOT NULL, url TEXT NOT NULL, "
                "created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS cues("
                "session_id TEXT NOT NULL, seq INTEGER NOT NULL, body TEXT NOT NULL, "
                "PRIMARY KEY(session_id, seq))"
            )
            db.commit()

    def create_session(self, title="", url=""):
        sid = "live_" + secrets.token_hex(6)
        now = _now_iso()
        clean_title = clean(title or "未命名网页视频")[:120]
        clean_url = str(url or "").strip()[:500]
        with self._lock, self._connect() as db:
            db.execute(
                "INSERT INTO sessions(id, title, url, created_at, updated_at) VALUES(?,?,?,?,?)",
                (sid, clean_title, clean_url, now, now),
            )
            db.commit()
        return {"id": sid, "title": clean_title, "url": clean_url,
                "created_at": now, "updated_at": now, "cue_count": 0}

    def list_sessions(self, limit=30):
        with self._lock, self._connect() as db:
            rows = db.execute(
                "SELECT s.id, s.title, s.url, s.created_at, s.updated_at, "
                "(SELECT COUNT(*) FROM cues c WHERE c.session_id = s.id) "
                "FROM sessions s ORDER BY s.updated_at DESC LIMIT ?",
                (max(1, min(int(limit), 100)),),
            ).fetchall()
        return [
            {"id": r[0], "title": r[1], "url": r[2],
             "created_at": r[3], "updated_at": r[4], "cue_count": r[5]}
            for r in rows
        ]

    def get_session(self, sid):
        with self._lock, self._connect() as db:
            meta = db.execute(
                "SELECT id, title, url, created_at, updated_at FROM sessions WHERE id=?",
                (sid,),
            ).fetchone()
            if not meta:
                return None
            cue_rows = _sort_cues_per_video([
                json.loads(body) for (body,) in db.execute(
                    "SELECT body FROM cues WHERE session_id=? ORDER BY seq", (sid,)
                ).fetchall()
            ])
        doc = {"rows": cue_rows, "summary": "", "warnings": [], "extras": [],
               "mode": "audio", "label": "浏览器实时翻译"}
        facts = extract_ecommerce_facts(doc)
        facts["prices_thb"] = list(dict.fromkeys(p["amount_thb"] for p in facts.get("prices", [])))
        facts["promo_mentions"] = facts.get("promotions", [])
        return {
            "id": meta[0], "title": meta[1], "url": meta[2],
            "created_at": meta[3], "updated_at": meta[4],
            "cues": cue_rows, "facts": facts,
        }

    def append_cues(self, sid, new_rows):
        now = _now_iso()
        with self._lock, self._connect() as db:
            exists = db.execute("SELECT 1 FROM sessions WHERE id=?", (sid,)).fetchone()
            if not exists:
                return None
            max_seq = db.execute(
                "SELECT COALESCE(MAX(seq), 0) FROM cues WHERE session_id=?", (sid,)
            ).fetchone()[0]
            saved = []
            for row in new_rows:
                max_seq += 1
                item = dict(row)
                item["id"] = max_seq
                db.execute(
                    "INSERT INTO cues(session_id, seq, body) VALUES(?,?,?)",
                    (sid, max_seq, json.dumps(item, ensure_ascii=False)),
                )
                saved.append(item)
            db.execute("UPDATE sessions SET updated_at=? WHERE id=?", (now, sid))
            db.commit()
        self._refresh_session_title(sid)
        return saved

    def _refresh_session_title(self, sid):
        session = self.get_session(sid)
        if not session or not session["cues"]:
            return
        new_title = _summarize_zh_title(session["cues"], session["facts"], session["title"])
        if new_title and new_title != session["title"]:
            with self._lock, self._connect() as db:
                db.execute("UPDATE sessions SET title=? WHERE id=?", (new_title, sid))
                db.commit()

    def update_cue_translation(self, sid, seq, zh_text):
        now = _now_iso()
        zh_clean = clean(zh_text or "")
        with self._lock, self._connect() as db:
            row = db.execute(
                "SELECT body FROM cues WHERE session_id=? AND seq=?", (sid, int(seq))
            ).fetchone()
            if not row:
                return None
            item = json.loads(row[0])
            item["zh"] = zh_clean
            check_translation(item)
            db.execute(
                "UPDATE cues SET body=? WHERE session_id=? AND seq=?",
                (json.dumps(item, ensure_ascii=False), sid, int(seq)),
            )
            db.execute("UPDATE sessions SET updated_at=? WHERE id=?", (now, sid))
            db.commit()
        self._refresh_session_title(sid)
        return item

    def delete_session(self, sid):
        with self._lock, self._connect() as db:
            cur = db.execute("DELETE FROM sessions WHERE id=?", (sid,))
            db.execute("DELETE FROM cues WHERE session_id=?", (sid,))
            db.commit()
            return cur.rowcount > 0

    def export_session(self, sid):
        session = self.get_session(sid)
        if not session:
            return None
        rows = session["cues"]
        facts = session["facts"]
        th_srt = srt(rows, ("th",))
        has_zh = any(r.get("zh") for r in rows)
        zh_srt = srt(rows, ("zh",)) if has_zh else th_srt
        bi_srt = srt(rows, ("th", "zh")) if has_zh else th_srt
        lines = [
            f"# ThaiCue 字幕回顾 · {markdown(session['title'])}",
            "",
            f"- 创建时间：{session['created_at']}",
            f"- 字幕条数：{len(rows)}",
        ]
        if session["url"]:
            lines.append(f"- 来源页面：{session['url']}")
        if facts.get("prices_thb"):
            lines.append("- 提及价格（泰铢）：" + "、".join(str(p) for p in facts["prices_thb"]))
        if facts.get("promo_mentions"):
            lines.append(f"- 促销/买赠/限时提及：{len(facts['promo_mentions'])} 处")
        lines.extend(["", "## 双语时间轴", ""])
        for r in rows:
            ts = _fmt_ms(r["start"])
            lines.append(f"- **[{ts}]** {markdown(r['th'])}")
            if r.get("zh"):
                lines.append(f"  - {markdown(r['zh'])}")
            if r.get("issues"):
                lines.append("  - 提示：" + "；".join(markdown(i) for i in r["issues"]))
        review_md = "\n".join(lines) + "\n"
        return {
            "session_id": sid,
            "title": session["title"],
            "bilingual_srt": bi_srt,
            "th_srt": th_srt,
            "zh_srt": zh_srt,
            "review_md": review_md,
            "facts": facts,
        }


class LiveTranscriber:
    """Lazy-loaded persistent Thai ASR engine for low-latency audio chunks."""

    def __init__(self, demo_mode=False):
        self.demo_mode = bool(demo_mode)
        self._lock = threading.Lock()
        self._loaded = False
        self._proc = None
        self._model = None
        self._device = "demo" if demo_mode else None
        self._dtype = None
        self._demo_seq = 0

    def status(self):
        if self.demo_mode:
            return {"ready": True, "mode": "demo", "device": "demo"}
        res = resources()
        ready = (not res.get("missing_files")) and (not res.get("missing_packages"))
        return {
            "ready": ready,
            "loaded": self._loaded,
            "mode": "openthai",
            "device": self._device or "unloaded",
        }

    def _ensure_loaded(self):
        if self._loaded:
            return
        require_models()
        os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1")
        root = Path(model_root()).resolve()
        self._proc, self._model, self._device, self._dtype = _load_openthai(root)
        nospeech_id = self._proc.tokenizer.convert_tokens_to_ids("<|nospeech|>")
        if (
            getattr(self._model.generation_config, "no_speech_id", None) is None
            and nospeech_id is not None
        ):
            self._model.generation_config.no_speech_id = nospeech_id
        self._loaded = True

    def transcribe_pcm16(self, raw_bytes):
        if not raw_bytes or len(raw_bytes) < 3200:  # < 100ms
            return ""
        if _pcm16_rms(raw_bytes) < SILENCE_RMS_THRESHOLD:
            return ""
        if self.demo_mode:
            samples = [
                "โปรวันนี้ลดเหลือ 199 บาท ซื้อ 1 แถม 1 เฉพาะวันนี้เท่านั้น",
                "สีเบอร์ 01 เหมาะกับผิวขาวเหลือง ส่งฟรีทั่วไทยเลยค่ะ",
                "จำนวนจำกัดนะคะ รีบกดตะกร้าได้เลย 299 บาทได้สองชิ้น",
            ]
            with self._lock:
                text = samples[self._demo_seq % len(samples)]
                self._demo_seq += 1
            return text
        with self._lock:
            self._ensure_loaded()
            import numpy as np
            import torch
            usable = len(raw_bytes) - (len(raw_bytes) % 2)
            audio = np.frombuffer(raw_bytes[:usable], dtype="<i2").astype(np.float32) / 32768.0
            if not _looks_like_speech_pcm(audio, sr=SR):
                return ""
            with torch.inference_mode():
                inputs = self._proc(
                    audio, sampling_rate=SR, return_tensors="pt", return_attention_mask=True
                )
                prediction = self._model.generate(
                    inputs.input_features.to(device=self._device, dtype=self._dtype),
                    attention_mask=inputs.attention_mask.to(self._device),
                    use_cache=True,
                    language="th",
                    task="transcribe",
                    num_beams=2,
                    no_repeat_ngram_size=12,
                    do_sample=False,
                    temperature=0.0,
                    no_speech_threshold=0.6,
                    logprob_threshold=-1.0,
                    compression_ratio_threshold=2.2,
                )
                text = clean(self._proc.batch_decode(prediction, skip_special_tokens=True)[0])
                return "" if _is_hallucinated_asr(text) else text


class LiveTranslator:
    """Real-time translator supporting: explicit LLM -> local transformers model -> local Ollama -> browser fallback."""

    def __init__(self, allow_network=False, demo_mode=False):
        self.allow_network = bool(allow_network)
        self.demo_mode = bool(demo_mode)
        self._lock = threading.Lock()
        self._local_engine = None
        self._local_model_dir = None
        self._auto_url = None
        self._auto_model = None

    def _resolve_local_model(self):
        mdir = local_translator_dir()
        if not mdir:
            return None
        if self._local_engine is None or self._local_model_dir != mdir:
            self._local_engine = LocalTransformersTranslator(mdir)
            self._local_model_dir = mdir
        return self._local_engine

    def _resolve_local_ollama(self):
        if self._auto_url and self._auto_model:
            return self._auto_url, self._auto_model
        url, model = discover_local_ollama()
        if url and model:
            self._auto_url, self._auto_model = url, model
        return url, model

    def status(self):
        if self.demo_mode:
            return {"configured": True, "usable": True, "backend": "demo",
                    "model": "demo", "allow_network": self.allow_network}
        backend = translation_backend()
        if backend in ("local", "remote"):
            usable = backend == "local" or (backend == "remote" and self.allow_network)
            return {"configured": True, "usable": usable, "backend": backend,
                    "allow_network": self.allow_network}
        if backend == "local-model":
            mdir = local_translator_dir()
            return {"configured": True, "usable": True, "backend": "local-model",
                    "model": mdir.name if mdir else "local-model",
                    "allow_network": self.allow_network}
        url, model = self._resolve_local_ollama()
        if url and model:
            return {"configured": True, "usable": True, "backend": "ollama-auto",
                    "model": model, "allow_network": self.allow_network}
        return {"configured": False, "usable": False, "backend": "browser-fallback",
                "hint": "本机未配翻译模型：扩展将尝试 Chrome 内置本地翻译兜底；或运行 bootstrap --with-local-translator nllb-600m --confirm-setup 免 Ollama 安装本机翻译模型。",
                "allow_network": self.allow_network}

    def translate_rows(self, rows, context_lines=None):
        if not rows:
            return [], None
        if self.demo_mode:
            demo_map = {
                "โปรวันนี้ลดเหลือ 199 บาท ซื้อ 1 แถม 1 เฉพาะวันนี้เท่านั้น":
                    "今日活动价低至 199 泰铢，买 1 送 1，仅限今天。",
                "สีเบอร์ 01 เหมาะกับผิวขาวเหลือง ส่งฟรีทั่วไทยเลยค่ะ":
                    "01 号色适合自然偏黄肤色，全泰包邮。",
                "จำนวนจำกัดนะคะ รีบกดตะกร้าได้เลย 299 บาทได้สองชิ้น":
                    "数量有限，快点进购物车下单，299 泰铢到手两件。",
            }
            return [demo_map.get(r["th"], f"[演示译文] {r['th']}") for r in rows], None
        backend = translation_backend()
        if backend in ("local", "remote"):
            try:
                require_translator(allow_network=self.allow_network)
                zh_list, _ = translate_rows(
                    rows, allow_network=self.allow_network, batch_size=10, generate_summary=False
                )
                return zh_list, None
            except Problem as err:
                return [""] * len(rows), str(err)
        if backend == "local-model":
            try:
                with self._lock:
                    engine = self._resolve_local_model()
                    zh_list = engine.translate_texts(
                        [r["th"] for r in rows], context_lines=context_lines
                    )
                return zh_list, None
            except Exception as err:
                return [""] * len(rows), f"本机轻量翻译模型调用失败（{type(err).__name__}）"
        url, model = self._resolve_local_ollama()
        if url and model:
            try:
                zh_list, _ = translate_rows(
                    rows,
                    allow_network=False,
                    batch_size=10,
                    generate_summary=False,
                    caller=lambda msgs: call_chat(url, model, "", msgs, timeout=45),
                )
                return zh_list, None
            except Problem as err:
                self._auto_url = self._auto_model = None
                return [""] * len(rows), str(err)
        return [""] * len(rows), None


class ThaiCueLiveApp:
    """Coordinator holding store, ASR engine, translator, and auth token."""

    def __init__(self, out_dir, token=None, allow_network=False,
                 demo_asr=False, transcriber=None, translator=None):
        self.store = LiveSessionStore(out_dir)
        self.token = token or secrets.token_urlsafe(24)
        self.allow_network = bool(allow_network)
        self.transcriber = transcriber or LiveTranscriber(demo_mode=demo_asr)
        self.translator = translator or LiveTranslator(
            allow_network=allow_network, demo_mode=demo_asr
        )

    def health(self):
        return {
            "ok": True,
            "service": "thaicue-live",
            "asr": self.transcriber.status(),
            "translator": self.translator.status(),
        }

    def process_chunk(self, sid, raw_pcm, start_ms, end_ms, video_key="", video_title=""):
        if len(raw_pcm) > MAX_CHUNK_BYTES:
            raise Problem("单次音频片段过长（上限 30 秒）")
        session = self.store.get_session(sid)
        if not session:
            raise Problem("会话不存在")
        text = self.transcriber.transcribe_pcm16(raw_pcm)
        if not text:
            return {"added": [], "skipped": "silence", "facts": session["facts"]}
        return self.ingest_texts(sid, [{
            "start": start_ms,
            "end": end_ms,
            "text": text,
            "video_key": video_key,
            "video_title": video_title,
        }])

    def ingest_texts(self, sid, items):
        session = self.store.get_session(sid)
        if not session:
            raise Problem("会话不存在")
        rows = []
        for item in items:
            text = clean(item.get("text", ""))
            if not text:
                continue
            start = max(0, int(item.get("start", 0)))
            end = max(start + 200, int(item.get("end", start + 2000)))
            row = cue(start, end, text, item.get("origin") or "live_asr")
            if item.get("video_key"):
                row["video_key"] = str(item["video_key"])[:240]
            if item.get("video_title"):
                row["video_title"] = clean(str(item["video_title"]))[:120]
            rows.append(row)
        if not rows:
            return {"added": [], "facts": session["facts"]}
        target_vkey = rows[0].get("video_key") or "default"
        recent_ctx = [
            c.get("th", "")
            for c in session.get("cues", [])
            if (c.get("video_key") or "default") == target_vkey and c.get("th")
        ][-3:]
        zh_list, warning = self.translator.translate_rows(rows, context_lines=recent_ctx)
        for row, zh in zip(rows, zh_list):
            if zh:
                row["zh"] = zh
                check_translation(row)
        saved = self.store.append_cues(sid, rows)
        updated = self.store.get_session(sid)
        result = {"added": saved, "facts": updated["facts"]}
        if warning:
            result["warning"] = warning
        return result


def make_handler(app):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            # Never log transcript/request details to stdout/stderr.
            return

        def _send_json(self, code, payload):
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            origin = self.headers.get("Origin", "")
            if _allowed_origin(origin):
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Headers",
                             "Authorization, Content-Type, X-Video-Start-Ms, X-Video-End-Ms, X-Video-Key, X-Video-Title")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _check_auth(self):
            auth = (self.headers.get("Authorization") or "").strip()
            expected = "Bearer " + app.token
            if not secrets.compare_digest(auth, expected):
                self._send_json(401, {"error": "未授权：请检查扩展中的本机连接 Token"})
                return False
            return True

        def _read_body(self, limit):
            raw_len = self.headers.get("Content-Length")
            try:
                length = int(raw_len or "0")
            except ValueError:
                raise Problem("请求长度无效") from None
            if length < 0 or length > limit:
                raise Problem("请求体超出限制")
            return self.rfile.read(length) if length else b""

        def _read_json(self):
            raw = self._read_body(MAX_JSON_BYTES)
            if not raw:
                return {}
            try:
                data = json.loads(raw.decode("utf-8"))
            except ValueError:
                raise Problem("请求体不是合法 JSON") from None
            if not isinstance(data, dict):
                raise Problem("JSON 顶层必须为对象")
            return data

        def do_OPTIONS(self):
            origin = self.headers.get("Origin", "")
            if origin and not _allowed_origin(origin):
                self._send_json(403, {"error": "禁止非浏览器扩展来源访问"})
                return
            self._send_json(204, {})

        def do_GET(self):
            path = urlparse(self.path).path.rstrip("/")
            if path == "/api/health":
                payload = app.health()
                auth = (self.headers.get("Authorization") or "").strip()
                if auth:
                    payload["auth_ok"] = secrets.compare_digest(auth, "Bearer " + app.token)
                self._send_json(200, payload)
                return
            if not self._check_auth():
                return
            if path == "/api/sessions":
                self._send_json(200, {"sessions": app.store.list_sessions()})
                return
            parts = path.split("/")
            if len(parts) == 4 and parts[1:3] == ["api", "sessions"]:
                data = app.store.get_session(parts[3])
                if not data:
                    self._send_json(404, {"error": "会话不存在"})
                    return
                self._send_json(200, data)
                return
            self._send_json(404, {"error": "接口不存在"})

        def do_POST(self):
            if not self._check_auth():
                return
            path = urlparse(self.path).path.rstrip("/")
            try:
                if path == "/api/sessions":
                    body = self._read_json()
                    session = app.store.create_session(body.get("title", ""), body.get("url", ""))
                    self._send_json(201, session)
                    return
                parts = path.split("/")
                if len(parts) == 5 and parts[1:3] == ["api", "sessions"]:
                    sid, action = parts[3], parts[4]
                    if action == "chunk":
                        raw = self._read_body(MAX_CHUNK_BYTES)
                        try:
                            start_ms = int(self.headers.get("X-Video-Start-Ms") or "0")
                            end_ms = int(self.headers.get("X-Video-End-Ms") or str(start_ms + 2000))
                        except ValueError:
                            raise Problem("时间戳请求头格式无效") from None
                        from urllib.parse import unquote
                        vkey = unquote(self.headers.get("X-Video-Key") or "").strip()
                        vtitle = unquote(self.headers.get("X-Video-Title") or "").strip()
                        res = app.process_chunk(sid, raw, start_ms, end_ms,
                                                video_key=vkey, video_title=vtitle)
                        self._send_json(200, res)
                        return
                    if action == "ingest":
                        body = self._read_json()
                        items = body.get("items")
                        if not isinstance(items, list) or len(items) > 100:
                            raise Problem("items 必须为不超过 100 条的数组")
                        res = app.ingest_texts(sid, items)
                        self._send_json(200, res)
                        return
                    if action == "export":
                        exported = app.store.export_session(sid)
                        if not exported:
                            self._send_json(404, {"error": "会话不存在"})
                            return
                        self._send_json(200, exported)
                        return
                if len(parts) == 7 and parts[1:3] == ["api", "sessions"] and parts[4] == "cues" and parts[6] == "translate":
                    sid, seq_str = parts[3], parts[5]
                    try:
                        seq = int(seq_str)
                    except ValueError:
                        raise Problem("字幕序号无效") from None
                    body = self._read_json()
                    updated_cue = app.store.update_cue_translation(sid, seq, body.get("zh", ""))
                    if not updated_cue:
                        self._send_json(404, {"error": "会话或字幕条目不存在"})
                        return
                    session = app.store.get_session(sid)
                    self._send_json(200, {"cue": updated_cue, "facts": session["facts"]})
                    return
                self._send_json(404, {"error": "接口不存在"})
            except Problem as err:
                self._send_json(400, {"error": str(err)})

        def do_DELETE(self):
            if not self._check_auth():
                return
            path = urlparse(self.path).path.rstrip("/")
            parts = path.split("/")
            if len(parts) == 4 and parts[1:3] == ["api", "sessions"]:
                ok = app.store.delete_session(parts[3])
                if not ok:
                    self._send_json(404, {"error": "会话不存在"})
                    return
                self._send_json(200, {"deleted": True, "id": parts[3]})
                return
            self._send_json(404, {"error": "接口不存在"})

    return Handler


def _scripts_dir():
    return Path(__file__).resolve().parent


def _default_extension_dir():
    repo_ext = _scripts_dir().parents[2] / "extension"
    if repo_ext.is_dir() and not repo_ext.is_symlink():
        return repo_ext
    return None


def ensure_local_pairing(port=18765, token=None, extension_dir=None):
    """Persist a per-machine random live token in runtime.local.json and sync it to
    extension/config.local.json so the browser extension connects with zero copy-paste."""
    cfg_path = _scripts_dir() / "runtime.local.json"
    cfg = {}
    if cfg_path.is_file() and not cfg_path.is_symlink():
        try:
            loaded = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
            if isinstance(loaded, dict):
                cfg = loaded
        except (ValueError, OSError):
            cfg = {}
    chosen = (token or cfg.get("live_token") or "").strip() or secrets.token_urlsafe(24)
    port_int = int(port)
    if not cfg_path.is_symlink():
        if cfg.get("live_token") != chosen or cfg.get("live_port") != port_int:
            cfg["live_token"] = chosen
            cfg["live_port"] = port_int
            try:
                cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
            except OSError:
                pass
    ext_dir = Path(extension_dir) if extension_dir else _default_extension_dir()
    ext_cfg_path = None
    if ext_dir and ext_dir.is_dir() and not ext_dir.is_symlink():
        target = ext_dir / "config.local.json"
        if not target.is_symlink():
            try:
                target.write_text(
                    json.dumps({"port": port_int, "token": chosen}, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
                ext_cfg_path = str(target)
            except OSError:
                pass
    return chosen, ext_cfg_path


class _LoopbackHTTPServer(ThreadingHTTPServer):
    # On Windows, SO_REUSEADDR allows multiple processes to silently bind the same
    # 127.0.0.1:port, routing requests to stale instances. Disable reuse on Windows.
    allow_reuse_address = os.name != "nt"


def start_server(port=18765, out_dir="ThaiCue-live", token=None,
                 allow_network=False, demo_asr=False,
                 transcriber=None, translator=None):
    """Create and bind a 127.0.0.1-only ThreadingHTTPServer."""
    app = ThaiCueLiveApp(
        out_dir=out_dir, token=token, allow_network=allow_network,
        demo_asr=demo_asr, transcriber=transcriber, translator=translator,
    )
    server = _LoopbackHTTPServer(("127.0.0.1", int(port)), make_handler(app))
    return server, app


def run_serve(port=18765, out_dir="ThaiCue-live", token=None,
              allow_network=False, demo_asr=False):
    paired_token, ext_cfg = ensure_local_pairing(port=port, token=token)
    server, app = start_server(
        port=port, out_dir=out_dir, token=paired_token,
        allow_network=allow_network, demo_asr=demo_asr,
    )
    actual_port = server.server_address[1]
    banner = {
        "state": "serving",
        "host": "127.0.0.1",
        "port": actual_port,
        "url": f"http://127.0.0.1:{actual_port}",
        "token": app.token,
        "extension_paired": bool(ext_cfg),
        "demo_asr": bool(demo_asr),
        "allow_network": bool(allow_network),
        "out_dir": str(Path(out_dir).resolve()),
    }
    print(json.dumps(banner, ensure_ascii=False), flush=True)
    if not demo_asr:
        def _warm_models():
            try:
                app.transcriber._ensure_loaded()
            except Exception:
                pass
            try:
                app.translator._ensure_local_model()
            except Exception:
                pass
        threading.Thread(target=_warm_models, daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return {"state": "stopped", "port": actual_port}
