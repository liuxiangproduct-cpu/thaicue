"""ThaiCue's dependency-free subtitle, evidence and export layer. Times are media ms."""
import csv
import html
import re
import unicodedata
from collections import Counter
from difflib import SequenceMatcher
from statistics import median


class Problem(Exception):
    """Only use messages safe to return to a remote caller."""


def clean(text):
    return " ".join(str(text).replace("\x00", "").split())


def timecode(ms, comma=","):
    h, r = divmod(ms, 3600000)
    m, r = divmod(r, 60000)
    s, f = divmod(r, 1000)
    return f"{h:02}:{m:02}:{s:02}{comma}{f:03}"


def millis(ts):
    parts = re.split("[:,.]", ts)
    h, m, s, f = map(int, (["0"] + parts)[-4:])
    if m >= 60 or s >= 60:
        raise Problem("字幕时间格式无效")
    return ((h * 60 + m) * 60 + s) * 1000 + f


TS = r"(?:\d{2,}:)?\d\d:\d\d[.,]\d{3}"


def parse(text):
    signals = []
    for block in re.split(r"\n[ \t]*\n+", text.lstrip("\ufeff").replace("\r", "").strip()):
        lines = block.splitlines()
        if not lines or lines[0].startswith(("NOTE", "STYLE", "REGION")):
            continue
        line = next((i for i, s in enumerate(lines[:2]) if "-->" in s), None)
        if line is None:
            if lines[0].startswith("WEBVTT"):
                continue
            raise Problem("无法解析字幕块，请检查空行和时间码")
        match = re.fullmatch(fr"({TS})\s+-->\s+({TS})(?:\s+.*)?", lines[line].strip())
        if not match:
            raise Problem("字幕时间格式无效")
        a, b = map(millis, match.groups())
        body = clean(html.unescape(re.sub(r"<[^>]*>", "", " ".join(lines[line+1:]))))
        if a >= b or not body:
            raise Problem("存在空字幕或起止时间颠倒")
        signals.append(dict(start=a, end=b, text=body))
    if not signals:
        raise Problem("没有有效字幕")
    return signals


def normalize(text):
    t = unicodedata.normalize("NFC", text).casefold()
    return "".join(str(unicodedata.decimal(c)) if c.isdecimal() else c
                   for c in t if unicodedata.category(c)[0] in "LMN" or c in "%.")


# Only canonicalise complete price phrases ending in บาท. Never rewrite a display string.
_DIGITS = "ศูนย์ หนึ่ง สอง สาม สี่ ห้า หก เจ็ด แปด เก้า".split()
_VALUES = {word: i for i, word in enumerate(_DIGITS)}
_VALUES.update({"เอ็ด": 1, "ยี่": 2})
_PRICE = re.compile(r"(?:(หนึ่ง|สอง|สาม|สี่|ห้า|หก|เจ็ด|แปด|เก้า)?(หมื่น))?"
                    r"(?:(หนึ่ง|สอง|สาม|สี่|ห้า|หก|เจ็ด|แปด|เก้า)?(พัน))?"
                    r"(?:(หนึ่ง|สอง|สาม|สี่|ห้า|หก|เจ็ด|แปด|เก้า)?(ร้อย))?"
                    r"(?:(ยี่|สาม|สี่|ห้า|หก|เจ็ด|แปด|เก้า)?(สิบ))?"
                    r"(ศูนย์|หนึ่ง|เอ็ด|สอง|สาม|สี่|ห้า|หก|เจ็ด|แปด|เก้า)?บาท")


def spoken(text):
    value = normalize(text)

    def price(m):
        tt, ten_thousand, th, thousand, h, hundred, t, ten, one = m.groups()
        prefix = value[:m.start()]
        if (not any(m.groups()) or prefix.endswith(("แสน", "ล้าน", "จุด", *_DIGITS))
                or (one == "เอ็ด" and not (ten or hundred or thousand or ten_thousand))):
            return m[0]
        n = ((_VALUES.get(tt, 1)*10000 if ten_thousand else 0)
             + (_VALUES.get(th, 1)*1000 if thousand else 0)
             + (_VALUES.get(h, 1)*100 if hundred else 0)
             + (_VALUES.get(t, 1)*10 if ten else 0))
        return str(n + _VALUES.get(one, 0)) + "บาท"
    return _PRICE.sub(price, value)


def quantities(text):
    # Keep order so a swap between two products cannot pass as the same set of prices.
    return re.findall(r"\d+(?:\.\d+)?%?", spoken(text))


TRANSLATION_ISSUE_PREFIXES = ("原译", "包邮", "优惠条件", "买赠条件", "限时限量")


def clear_translation_issues(r):
    r["issues"] = [x for x in r["issues"] if not x.startswith(TRANSLATION_ISSUE_PREFIXES)]


def check_translation(r):
    original, zh = r["th"], r["zh"]
    amounts = quantities(original)
    if amounts and amounts != quantities(zh):
        flag(r, "原译数字不一致")
    if "ไม่รวม" in original and not any(w in zh for w in ("不含","不包括","不包","另计","未含","另付","不包含")):
        flag(r, "原译否定条件待核")
    if "ส่งฟรี" in original and "ถึงจะ" in original and not any(w in zh for w in ("才","方可","满","起","限")):
        flag(r, "包邮条件可能遗漏")
    if ("คูปอง" in original or "โค้ด" in original) and not any(w in zh for w in ("券","码")):
        flag(r, "优惠条件可能遗漏")
    if "แถม" in original and not any(w in zh for w in ("赠", "送", "附赠", "满赠")):
        flag(r, "买赠条件可能遗漏")
    if any(k in original for k in ("จำนวนจำกัด", "เฉพาะวันนี้", "หมดเขต")) and not any(
            w in zh for w in ("限", "仅", "今日", "今天", "截止", "有限")):
        flag(r, "限时限量条件待核")


def sim(a, b):
    return SequenceMatcher(None, spoken(a), spoken(b), autojunk=False).ratio()


def cue(a, b, text, origin="speech", zh=""):
    return dict(start=a, end=b, raw=clean(text), th=clean(text), zh=clean(zh),
                source=origin, refs=[], issues=[], terms=[], status="未修改")


def _local_shift(ts, anchor_points, fallback_shift):
    """Piecewise-linear local drift interpolation across sorted (sub_start, offset) anchors."""
    if len(anchor_points) < 2:
        return fallback_shift
    offsets = [o for _, o in anchor_points]
    if max(offsets) - min(offsets) <= 300:
        return fallback_shift
    if ts <= anchor_points[0][0]:
        return anchor_points[0][1]
    if ts >= anchor_points[-1][0]:
        return anchor_points[-1][1]
    for (t0, o0), (t1, o1) in zip(anchor_points, anchor_points[1:]):
        if t0 <= ts <= t1:
            if t1 == t0:
                return round((o0 + o1) / 2)
            ratio = (ts - t0) / (t1 - t0)
            return round(o0 + (o1 - o0) * ratio)
    return fallback_shift


def bind(rows, signals, source):
    """Estimate global or piecewise-linear local drift from unique anchors, then match by overlap."""
    anchors = {}
    for r in rows:
        anchors.setdefault(spoken(r["raw"]), []).append(r)
    anchor_points = []
    frequency = Counter(spoken(s["text"]) for s in signals)
    for s in signals:
        k = spoken(s["text"])
        match = anchors.get(k, [])
        if len(k) >= 5 and len(match) == 1 and frequency[k] == 1:
            anchor_points.append((s["start"], match[0]["start"] - s["start"]))
    anchor_points.sort(key=lambda item: item[0])
    offsets = [o for _, o in anchor_points]
    global_shift = round(median(offsets)) if len(offsets) >= 2 else 0
    extras = []
    for s in signals:
        shift = _local_shift(s["start"], anchor_points, global_shift)
        a, b = s["start"] + shift, s["end"] + shift
        ranked = []
        for i, r in enumerate(rows):
            overlap = min(b, r["end"]) - max(a, r["start"])
            if overlap <= 0:
                continue
            score = .6 * sim(r["raw"], s["text"]) + .4 * overlap / (max(b, r["end"]) - min(a, r["start"]))
            ranked.append((score, i))
        if not ranked:
            extras.append(dict(s, source=source))
            continue
        _, i = max(ranked)
        r = rows[i]
        r["refs"].append(dict(s, source=source, shift_ms=shift))
        left, right = spoken(r["raw"]), spoken(s["text"])
        if left == right:
            continue
        if quantities(left) != quantities(right) and ("บาท" in left or "บาท" in right):
            reason = "价格表述不同"
        elif quantities(left) != quantities(right):
            reason = "数字或规格不同"
        elif ("แถม" in left) != ("แถม" in right):
            reason = "买赠条件不同"
        elif any((x in left) != (x in right) for x in ("ไม่", "เฉพาะ", "เท่านั้น", "ยกเว้น")):
            reason = "否定或条件不同"
        else:
            reason = "原声与字幕不同"
        flag(r, reason)
    return extras


def flag(row, reason):
    if reason not in row["issues"]:
        row["issues"].append(reason)
    row["status"] = "待核"


def glossary(rows, entries):
    for e in entries:
        if not e.get("原词") or not e.get("中文译名"):
            raise Problem("词表至少需要原词和中文译名两列")
        variants = [e["原词"], *e.get("别名", "").split("|")]
        for r in rows:
            hit = next((t for t in variants if t and t.casefold() in r["raw"].casefold()), None)
            if hit:
                r["terms"].append([hit, e["原词"], e["中文译名"]])
                if hit != e["原词"]:
                    flag(r, "术语写法待核")


def validate(rows, duration=None, direction="th2zh"):
    last = 0
    src_key = "zh" if direction == "zh2th" else "th"
    for i, r in enumerate(rows, 1):
        if not (last <= r["start"] < r["end"]) or (duration is not None and r["end"] > duration):
            raise Problem(f"片段 {i:03} 时间交叠、倒置或越界")
        if not r.get(src_key):
            raise Problem(f"片段 {i:03} 原文为空")
        last = r["end"]


def srt(rows, fields):
    parts = []
    for n, r in enumerate(rows, 1):
        lines = [html.escape(r[k], quote=False) for k in fields]
        parts.append("\n".join([str(n), timecode(r["start"])+" --> "+timecode(r["end"]), *lines]))
    result = "\n\n".join(parts)+"\n"
    back = parse(result)
    expected = [(r["start"], r["end"], " ".join(r[k] for k in fields)) for r in rows]
    if [(r["start"], r["end"], r["text"]) for r in back] != expected:
        raise Problem("字幕回读校验失败")
    return result


def safe_cell(s):
    return "'" + s if s.lstrip().startswith(("=", "+", "-", "@")) else s


def markdown(t):
    return re.sub(r"([\\\[\]*_!])", r"\\\1", html.escape(t, quote=False))


def spoken_script_txt(rows):
    """Format translated Chinese cues into a clean, line-broken spoken-copy TXT."""
    lines = ["【口播】"]
    for r in rows:
        zh = clean(r.get("zh", ""))
        if not zh:
            continue
        # Split long cues naturally after sentence-ending punctuation for script readability.
        parts = re.split(r"(?<=[。！？；])\s*", zh)
        for p in parts:
            p = p.strip()
            if p:
                lines.append(p)
    return "\n".join(lines) + "\n"


def _mmss(ms):
    total_sec = max(0, int(ms) // 1000)
    h, rem = divmod(total_sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02}:{m:02}:{s:02}" if h else f"{m:02}:{s:02}"


def timeline_script_txt(rows):
    """Format translated Chinese cues with audio timestamps as a readable TXT."""
    lines = ["【带音轨时间戳 · 中文口播】"]
    for r in rows:
        zh = clean(r.get("zh", ""))
        if not zh:
            continue
        lines.append(f"[{_mmss(r['start'])} - {_mmss(r['end'])}] {zh}")
    return "\n".join(lines) + "\n"


def thai_spoken_script_txt(rows):
    """Format translated Thai cues into a clean spoken-copy TXT."""
    lines = ["【บทพูดภาษาไทย】"]
    for r in rows:
        th = clean(r.get("th", ""))
        if th:
            lines.append(th)
    return "\n".join(lines) + "\n"


def bilingual_timeline_txt(rows):
    """Format Chinese-to-Thai cues with audio timestamps as a bilingual TXT."""
    lines = ["【带音轨时间戳 · 中泰双语对照】", ""]
    for r in rows:
        zh = clean(r.get("zh", ""))
        th = clean(r.get("th", ""))
        if not (zh or th):
            continue
        lines.append(f"[{_mmss(r['start'])} - {_mmss(r['end'])}]")
        if zh:
            lines.append(f"中文：{zh}")
        if th:
            lines.append(f"泰文：{th}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def export(doc, directory):
    rows = doc["rows"]
    direction = doc.get("direction", "th2zh")
    validate(rows, doc.get("duration"), direction=direction)
    pending = sum(r["status"] == "待核" for r in rows)
    if direction == "zh2th":
        full = all(r["th"] for r in rows)
        files = {"original.zh.srt": srt(rows, ["zh"])}
        if full:
            files["translation.th.srt"] = srt(rows, ["th"])
            files["bilingual.zh-th.srt"] = srt(rows, ["zh", "th"])
            files["script.th.txt"] = thai_spoken_script_txt(rows)
            files["timeline.zh-th.txt"] = bilingual_timeline_txt(rows)
    else:
        full = all(r["zh"] for r in rows)
        files = {"original.th.srt": srt(rows, ["th"])}
        if full:
            files["translation.zh.srt"] = srt(rows, ["zh"])
            files["bilingual.th-zh.srt"] = srt(rows, ["th", "zh"])
            files["script.zh.txt"] = spoken_script_txt(rows)
            files["timeline.zh.txt"] = timeline_script_txt(rows)
    head = ["# ThaiCue · " + doc["label"], "", f"共 {len(rows)} 句，待核 {pending} 项。", ""]
    head += [markdown(w) for w in doc.get("warnings", [])] + ["", "## 中文摘要", ""]
    points, transcript = [], []
    with (directory / "review.csv").open("w", encoding="utf-8-sig", newline="") as out:
        writer = csv.writer(out)
        writer.writerow("片段编号 开始时间 结束时间 类别 听写 字幕 建议 中文 依据 状态 最终采用值".split())
        for i, r in enumerate(rows, 1):
            start, end = (timecode(r[k], ".") for k in ("start", "end"))
            key = f"{i:03}"
            tip = "内容待核，详见校对表" if r["status"] == "待核" else r.get("point") or r["zh"]
            if tip:
                points.append(f"- [{start} · {key}](#cue-{key})　{markdown(tip)}")
            transcript.extend([f"### cue-{key}", "", f"{start}–{end}　{markdown(r['th'])}", "",
                               markdown(r["zh"] or "未翻译"), ""])
            sources = " | ".join(x["source"]+" "+timecode(x["start"], ".")+" "+x["text"] for x in r["refs"])
            if r["source"] == "subtitle":
                sources = r["raw"]
            prefix = [key, start, end]
            for issue in r["issues"]:
                writer.writerow(list(map(safe_cell, prefix+[issue, r["raw"] if r["source"] != "subtitle" else "",
                    sources, "复听核对" if r["source"] != "subtitle" else "核对字幕", r["zh"], r["source"], r["status"],
                    "" if r["status"] == "待核" else r["th"]])))
            for actual, term, zh in r["terms"]:
                writer.writerow(list(map(safe_cell, prefix+["术语", actual if r["source"] != "subtitle" else "",
                    sources or actual, term, zh, "用户词表", r["status"], term if term in r["th"] else ""])))
        for item in doc.get("extras", []):
            writer.writerow(["", timecode(item["start"], "."), timecode(item["end"], "."), "仅字幕",
                             "", safe_cell(item["text"]), "", "", item["source"], "未核音", ""])
    summary = doc.get("summary") if not pending and full else ""
    head.append(markdown(summary or ("存在未决内容，摘要暂不列出争议事实。" if full else "未完成中文翻译，暂无摘要。")))
    files["report.zh.md"] = "\n".join(head+[""]+points+["", "## 逐句对照", ""]+transcript)
    for name, body in files.items():
        (directory / name).write_text(body, encoding="utf-8")
    return len(files)+1


def extract_ecommerce_facts(doc):
    """Build structured e-commerce product facts card from reviewed cues."""
    prices, specs, promos, terms_seen, pending = [], [], [], [], []
    seen_terms = set()
    for i, r in enumerate(doc["rows"], 1):
        key = f"{i:03}"
        th, zh = r["th"], r["zh"]
        norm = spoken(th)
        for p in re.findall(r"(\d+(?:\.\d+)?)บาท", norm):
            prices.append({"cue": key, "time": timecode(r["start"], "."), "amount_thb": p,
                           "status": r["status"], "th": th, "zh": zh})
        for sp in re.findall(r"\b\d+(?:\.\d+)?\s*(?:%|ml|mL|g|mg|kg|oz|pcs|ชิ้น)\b", th, re.IGNORECASE):
            specs.append({"cue": key, "spec": sp})
        tags = []
        if "ส่งฟรี" in th:
            tags.append("包邮" + ("(有门槛)" if "ถึงจะ" in th else ""))
        if "ไม่รวม" in th:
            tags.append("不含运费/另计")
        if "แถม" in th:
            tags.append("买赠")
        if "คูปอง" in th or "โค้ด" in th:
            tags.append("优惠券/折扣码")
        if any(k in th for k in ("จำนวนจำกัด", "เฉพาะวันนี้", "หมดเขต")):
            tags.append("限时/限量")
        if tags:
            promos.append({"cue": key, "time": timecode(r["start"], "."), "tags": tags, "th": th, "zh": zh})
        for _, term, term_zh in r.get("terms", []):
            if (term, term_zh) not in seen_terms:
                seen_terms.add((term, term_zh))
                terms_seen.append({"term": term, "zh": term_zh})
        if r["status"] == "待核":
            pending.append({"cue": key, "issues": list(r["issues"])})
    return {
        "mode": doc["mode"],
        "label": doc["label"],
        "summary": doc.get("summary", "") if not pending else "",
        "cue_count": len(doc["rows"]),
        "pending_count": len(pending),
        "terms": terms_seen,
        "prices": prices,
        "specs": specs,
        "promotions": promos,
        "pending": pending,
    }
