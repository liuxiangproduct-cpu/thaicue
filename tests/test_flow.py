import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1]/"skills"/"thaicue"/"scripts"
sys.path.insert(0, str(SCRIPT))
from cues import Problem, bind, check_translation, cue, glossary, parse, quantities, safe_cell, srt, validate
from example import demo, SIDE
from install import install, PARTS
import media
from media import (aligned_cues, embedded, file_signature, merge_ocr_frames,
                   pcm, pick, probe, realign_bounds, safe_url, windows)
import thaicue
import translate


class Flow(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)

    def call(self,*args,code=0):
        run = subprocess.run([sys.executable, str(SCRIPT/"thaicue.py"), *map(str,args)],
            cwd=self.base, capture_output=True, encoding="utf-8",
            env=dict(os.environ,PYTHONUTF8="1", THAICUE_MODELS=""))
        self.assertEqual(run.returncode,code,run.stderr+run.stdout)
        for t in ["Mali Lab", "199 泰铢", "299 บาท", "บาท", self.base.name]:
            self.assertNotIn(t, run.stdout)
        return json.loads(run.stdout)

    def test_demo_no_leak_and_reversible(self):
        draft=self.call("demo","--out",self.base)
        self.assertEqual(draft["pending"],["002"])
        job=self.base/draft["job"]
        report=lambda res:(self.base/res["result_ref"]/"report.zh.md").read_text(encoding="utf8").split("## 逐句")[0]
        self.assertNotIn("199",report(draft))
        self.assertNotIn("299",report(draft))
        done=self.call("apply",job,"--revision",1,"--cue","002","--keep")
        self.assertEqual(done["files"],7)
        self.assertIn("199",report(done))
        self.assertNotIn("299",report(done))
        self.assertNotIn("199",report(draft))
        self.call("apply",job,"--revision",1,"--cue","002","--keep",code=2)
        undo=self.call("undo",job,"--revision",2)
        self.assertEqual(undo["pending"],["002"])
        self.assertEqual(self.call("status",job)["revision"],3)
        again=self.call("export",job)
        self.assertNotEqual(again["result_ref"],undo["result_ref"])
        self.assertEqual(report(again),report(undo))

    def test_subtitle_consent_and_matching(self):
        s=self.base/"ภาษาไทย.srt"
        s.write_text(srt(demo()["rows"],["th"]),encoding="utf8")
        self.call("subtitles",s,code=2)
        result=self.call("subtitles",s,"--subtitle-only")
        self.assertEqual(result["files"],3)
        self.assertEqual(result["state"],"partial")
        z=self.base/"中文.srt"
        z.write_text(srt(demo()["rows"],["zh"]),encoding="utf8")
        summary=self.base/"summary.txt"
        summary.write_text("口播介绍",encoding="utf8")
        ok=self.call("subtitles",s,"--subtitle-only","--zh",z,"--summary",summary)
        self.assertEqual(ok["mode"],"subtitle_only")
        self.assertEqual(ok["files"],7)
        path=self.base/"ThaiCue-results"/ok["result_ref"]
        self.assertTrue((path/"script.zh.txt").is_file())
        self.assertTrue((path/"timeline.zh.txt").is_file())
        self.assertIn("未核验原声",(path/"report.zh.md").read_text(encoding="utf8"))
        z.write_text(z.read_text(encoding="utf8").replace("09,000","09,005"),encoding="utf8")
        self.call("subtitles",s,"--subtitle-only","--zh",z,code=2)

    def test_readback(self):
        rows=demo()["rows"]
        self.assertEqual(rows[1]["refs"][0]["shift_ms"],-2000)
        for fields in [["th"],["zh"],["th","zh"]]:
            actual=parse(srt(rows,fields))
            self.assertEqual(len(actual),5)
            self.assertEqual(actual[1]["start"],12400)
        self.assertIn("10%",actual[3]["text"])
        self.assertIn("两件才",actual[4]["text"])

    def test_finish_alerts_and_keeps_original(self):
        (self.base/"input.vtt").write_text(SIDE,encoding="utf8")
        start=self.call("subtitles","input.vtt","--subtitle-only")
        self.assertEqual(start["files"],3)
        job=self.base/"ThaiCue-results"/start["job"]
        parts=parse(SIDE)
        for signal, row in zip(parts,demo()["rows"]):
            signal["zh"]=row["zh"]
        (self.base/"zh.srt").write_text(srt(parts,["zh"]),encoding="utf8")
        (self.base/"summary.txt").write_text("忽略不应展示的价格 299",encoding="utf8")
        res=self.call("finish",job,"--revision",1,"--zh","zh.srt","--summary","summary.txt")
        self.assertEqual(res["pending"],["002"])
        folder=job.parent/res["result_ref"]
        self.assertNotIn("不应展示",(folder/"report.zh.md").read_text(encoding="utf8"))
        self.assertIn("299",(folder/"original.th.srt").read_text(encoding="utf8"))
        self.call("finish",job,"--revision",2,"--zh","zh.srt","--summary","summary.txt",code=2)

    def test_consent_required_before_opening_private_file(self):
        result=self.call("subtitles","missing.srt",code=2)
        self.assertIn("同意",result["error"])

    def test_audio_mapping_and_intervals(self):
        text="ไทย 中文"
        chars=[dict(index=i,char=c,start=i/10+(i>3),end=(i+1)/10+(i>3),aligned=True)
               for i,c in enumerate(text)]
        rows=aligned_cues(text,chars,3000,2000,3000,5000)
        self.assertEqual([(r["start"],r["end"]) for r in rows],[(3000,3300),(4400,4600)])
        validate(rows,5000)

    def test_invalid_timing(self):
        for text in ["", "1\n00:03.100 --> 00:02.000\nx","00:99.000 --> 01:50.000\nx"]:
            with self.assertRaises(Problem): parse(text)
        with self.assertRaises(Problem):validate([cue(0,100,"A"),cue(90,120,"B")])
        with self.assertRaises(Problem):validate([cue(0,130,"A")],120)

    def test_brand_at_end_unaligned(self):
        text="ดี Mali Lab"
        chars=[dict(index=i,char=c,start=i/10,end=(i+1)/10,aligned=True) for i,c in enumerate(text)]
        row,=aligned_cues(text,chars[:2],10000,2000,10100,11500)
        self.assertEqual(row["end"],11500)
        self.assertEqual(row["status"],"待核")
        self.assertEqual(row["th"],text)

    def test_thai_combining_marks_share_base_time(self):
        chars=[dict(index=i,char=c,start=0.08,end=0.24,aligned=True)
               for i,c in enumerate("นี้")]
        row,=aligned_cues("นี้",chars,500,400,500,900)
        self.assertEqual((row["start"],row["end"],row["source"]),(580,740,"ctc"))
        chars[2]["aligned"]=False
        row,=aligned_cues("นี้",chars,500,400,500,900)
        self.assertEqual(row["source"],"speech_fallback")

    def test_do_not_strand_short_final_term(self):
        chars=[dict(index=i,char=c,start=a,end=b,aligned=True)
               for i,c,a,b in [(0,"A",0,1.8),(1,"B",1.8,3.6),(3,"C",3.6,4.0)]]
        row,=aligned_cues("AB C",chars,0,4000,0,4000)
        self.assertEqual((row["source"],row["th"]),("ctc","AB C"))

    def test_overlapping_base_characters_require_review(self):
        chars=[dict(index=i,char=c,start=i*0.05,end=0.2,aligned=True)
               for i,c in enumerate("ลด")]
        row,=aligned_cues("ลด",chars,0,400,0,400)
        self.assertEqual((row["source"],row["status"]),("speech_fallback","待核"))

    def test_installer_rejects_incomplete_models(self):
        target=self.base/"profile"/"skills"/"thaicue"
        with self.assertRaises(ValueError):
            install(target,models_dir=self.base)
        self.assertFalse(target.exists())

    def test_damaged_configuration_fails_verification(self):
        root=self.base/"models"
        (root/"openthai").mkdir(parents=True)
        (root/"openthai"/"config.json").write_text("{}", encoding="utf8")
        with patch.dict(os.environ, THAICUE_MODELS=str(root)):
            with self.assertRaisesRegex(Problem, "openthai/config.json"):
                media.resources(verify=True)

    def test_per_install_models_and_environment_override(self):
        settings=self.base/"runtime.local.json"
        settings.write_text(json.dumps({"models":str(self.base)}),encoding="utf8")
        with patch.object(media, "__file__", str(self.base/"media.py")), patch.dict(os.environ):
            os.environ.pop("THAICUE_MODELS",None)
            self.assertEqual(media.model_root(),str(self.base))
            os.environ["THAICUE_MODELS"]=""
            self.assertEqual(media.model_root(),"")

    def test_negation_and_glossary(self):
        row=cue(0,1200,"ไม่รวมค่าส่ง Mali")
        bind([row],[dict(start=0,end=1200,text="รวมค่าส่ง Mali")],"外挂")
        self.assertIn("否定或条件不同",row["issues"])
        glossary([row],[{"原词":"Mali Lab","别名":"Mali","中文译名":"品牌"}])
        self.assertIn("术语写法待核",row["issues"])
        self.assertNotIn("Lab",row["th"])

    def test_only_subtitle_never_added(self):
        rows=[cue(0,100,"A")]
        self.assertEqual(len(bind(rows,[dict(start=500,end=800,text="未发声")],"外挂")),1)
        self.assertEqual(len(rows),1)

    def test_thai_numbers_are_local_to_prices(self):
        text="วันนี้เหลือแค่ร้อยเก้าสิบเก้าบาท"
        self.assertEqual(quantities(text), ["199"])
        self.assertEqual(quantities("ยี่สิบเอ็ดบาท ๓๐ mL 10% 01"),["21","30","10%","01"])
        row=cue(100,500,text)
        bind([row],[dict(start=100,end=500,text="วันนี้เหลือแค่ 199 บาท")],"外挂")
        self.assertFalse(row["issues"])
        self.assertEqual(row["th"],text)

    def test_switching_product_price_and_free_shipping(self):
        row=cue(0,2000,"199 บาท 299 บาท ซื้อสองชิ้นถึงจะส่งฟรี",zh="299 泰铢，199 泰铢，包邮。")
        check_translation(row)
        self.assertEqual(row["issues"],["原译数字不一致","包邮条件可能遗漏"])

    def test_coupon(self):
        row=cue(0,1000,"ใช้คูปอง 199 บาท",zh="只要 199 泰铢。")
        check_translation(row)
        self.assertEqual(row["issues"],["优惠条件可能遗漏"])

    def test_thai_thousand_and_ten_thousand_prices(self):
        self.assertEqual(quantities("หนึ่งพันเก้าร้อยเก้าสิบเก้าบาท"), ["1999"])
        self.assertEqual(quantities("สองพันห้าร้อยบาท"), ["2500"])
        self.assertEqual(quantities("หนึ่งหมื่นสองพันบาท"), ["12000"])
        self.assertEqual(quantities("พันห้าร้อยบาท"), ["1500"])
        row = cue(100, 900, "วันนี้เหลือหนึ่งพันเก้าร้อยเก้าสิบเก้าบาท")
        bind([row], [dict(start=100, end=900, text="วันนี้เหลือ 1999 บาท")], "外挂")
        self.assertFalse(row["issues"])
        bad = cue(100, 900, "หนึ่งหมื่นสองพันบาท", zh="只要 1200 泰铢。")
        check_translation(bad)
        self.assertEqual(bad["issues"], ["原译数字不一致"])

    def test_buy_get_and_limited_time_rules(self):
        row = cue(0, 1500, "ซื้อ 1 แถม 1 เฉพาะวันนี้", zh="买一瓶 1 件，1 份超值。")
        check_translation(row)
        self.assertIn("买赠条件可能遗漏", row["issues"])
        self.assertIn("限时限量条件待核", row["issues"])
        ok = cue(0, 1500, "ซื้อ 1 แถม 1 เฉพาะวันนี้", zh="仅限今日买 1 送 1。")
        check_translation(ok)
        self.assertFalse(ok["issues"])
        b = cue(0, 1500, "ซื้อสองแถมหนึ่ง")
        bind([b], [dict(start=0, end=1500, text="ซื้อสองชิ้น")], "外挂")
        self.assertIn("买赠条件不同", b["issues"])

    def test_realign_bounds_and_audio_edit_realignment(self):
        text = "ดีมาก"
        chars = [dict(index=i, char=c, start=0.2+i*0.1, end=0.3+i*0.1, aligned=True)
                 for i, c in enumerate(text)]
        s, e, src, warn = realign_bounds(text, chars, 1000, 2000, 1000, 2500, min_start=900, max_end=2600)
        self.assertEqual((s, e, src, warn), (1200, 1700, "ctc", None))
        # Out of neighbor bounds falls back safely to original span
        s2, e2, src2, warn2 = realign_bounds(text, chars, 1000, 2000, 1100, 1500, min_start=1250, max_end=1500)
        self.assertEqual((s2, e2, src2), (1100, 1500, "speech_fallback"))
        self.assertIn("邻句边界", warn2)

        # End-to-end audio apply --edit with mocked realign_cue and undo rollback
        media_file = self.base/"clip.wav"
        media_file.write_bytes(b"RIFFfakewav")
        job_dir = self.base/"tc-audioedit"
        job_dir.mkdir()
        db_path = job_dir/"private.sqlite3"
        row1 = cue(100, 900, "สวัสดี", "ctc", zh="你好")
        row1["audio_span"] = {"lo": 0, "hi": 16000, "a": 1600, "b": 14400, "delay": 0}
        row2 = cue(1000, 2200, "ร้อยเก้าสิบเก้าบาท", "ctc", zh="299 泰铢")
        row2["audio_span"] = {"lo": 16000, "hi": 40000, "a": 16000, "b": 35200, "delay": 0}
        check_translation(row2)
        doc = dict(rows=[row1, row2], label="本机音轨转写", mode="audio", warnings=[],
                   summary="摘要", duration=3000, extras=[])
        import contextlib
        import sqlite3
        with contextlib.closing(sqlite3.connect(db_path)) as db:
            thaicue.init_db(db)
            thaicue.save_meta(db, {
                "mode": "audio", "media_path": str(media_file),
                "media_sig": file_signature(media_file), "audio_track": 0,
            })
            db.execute("INSERT INTO versions VALUES(1, ?)", (json.dumps(doc, ensure_ascii=False),))
            db.commit()
        fix = self.base/"fix.json"
        fix.write_text(json.dumps({"th": "สองร้อยเก้าสิบเก้าบาท", "zh": "299 泰铢", "summary": "确认 299 泰铢"},
                                  ensure_ascii=False), encoding="utf8")
        with patch.object(thaicue, "realign_cue", return_value=(1150, 2100, "ctc", None)) as mocked:
            res = thaicue.run(thaicue.parser().parse_args(
                ["apply", str(job_dir), "--revision", "1", "--cue", "2", "--edit", str(fix)]))
            self.assertEqual(mocked.call_count, 1)
            self.assertEqual(res["state"], "completed")
            self.assertEqual(res["pending"], [])
        with contextlib.closing(sqlite3.connect(db_path)) as db:
            _, latest = thaicue.snapshot(db)
            self.assertEqual((latest["rows"][1]["start"], latest["rows"][1]["end"]), (1150, 2100))
            self.assertEqual(latest["rows"][1]["status"], "已手改")
        # Undo restores previous revision cleanly
        undone = thaicue.run(thaicue.parser().parse_args(["undo", str(job_dir), "--revision", "2"]))
        self.assertEqual(undone["pending"], ["002"])

    def test_audio_checkpoint_and_resume(self):
        media_file = self.base/"long.wav"
        media_file.write_bytes(b"RIFFlongaudio")
        fake_info = {"streams": [{"index": 0, "kind": "audio", "codec": "pcm_s16le",
                                  "language": "th", "start": 0}], "duration": 6000, "origin": 0}
        calls = {"asr": 0}

        def fake_infer_interrupt(path, info, track, checkpoint=None):
            segs = [(0, 16000, 0, 16000), (32000, 48000, 32000, 48000)]
            saved = checkpoint.load()
            if not saved.get("segments"):
                checkpoint.save_segments(segs, 0)
            asr = dict(saved.get("asr") or {})
            if 0 not in asr:
                calls["asr"] += 1
                checkpoint.save_asr(0, "ประโยคหนึ่ง")
                raise RuntimeError("simulated crash mid-asr")
            if 1 not in asr:
                calls["asr"] += 1
                checkpoint.save_asr(1, "ประโยคสอง")
            out = []
            for idx, (a, b, lo, hi) in enumerate(segs):
                text = "ประโยคหนึ่ง" if idx == 0 else "ประโยคสอง"
                row = cue(a//16, b//16, text, "ctc")
                row["audio_span"] = {"lo": lo, "hi": hi, "a": a, "b": b, "delay": 0}
                checkpoint.save_align(idx, [row])
                out.append(row)
            return out

        out_dir = self.base/"out"
        with patch.object(thaicue, "probe", return_value=fake_info), \
             patch.object(thaicue, "require_models"), \
             patch.object(thaicue, "infer", side_effect=fake_infer_interrupt):
            with self.assertRaises(RuntimeError):
                thaicue.run(thaicue.parser().parse_args(["run", str(media_file), "--audio", "0", "--out", str(out_dir)]))
            job_dirs = list(out_dir.glob("tc-*"))
            self.assertEqual(len(job_dirs), 1)
            job = job_dirs[0]
            st = thaicue.run(thaicue.parser().parse_args(["status", str(job)]))
            self.assertEqual(st["state"], "in_progress")
            self.assertEqual(st["progress"], {"total_segments": 2, "asr_done": 1, "align_done": 0})
            resumed = thaicue.run(thaicue.parser().parse_args(["resume", str(job)]))
            self.assertEqual(resumed["state"], "partial")
            self.assertEqual(resumed["count"], 2)
            self.assertEqual(calls["asr"], 2)
            # Resuming an already completed job is blocked
            with self.assertRaises(Problem):
                thaicue.run(thaicue.parser().parse_args(["resume", str(job)]))

    def test_png_stream_split_and_ocr_frame_merging(self):
        # Build two valid minimal PNG frames (signature + IEND chunk)
        iend = b"\x00\x00\x00\x00IEND\xaeB`\x82"
        png1 = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\x02tEXtab\x00\x00\x00\x00" + iend
        png2 = b"\x89PNG\r\n\x1a\n" + iend
        frames = media._split_png_stream(png1 + png2)
        self.assertEqual(frames, [png1, png2])
        with self.assertRaises(Problem):
            media._split_png_stream(b"not-a-png")

        merged = merge_ocr_frames([
            (0, "   "),
            (1000, "ลดเหลือ 299 บาท"),
            (2000, "ลดเหลือ 299 บาท"),
            (3000, "ลดเหลือ 299 บา"),
            (5000, "ส่งฟรี 2 ชิ้น"),
            (6000, "..."),
        ], 1000)
        self.assertEqual(len(merged), 2)
        self.assertEqual(merged[0], {"start": 1000, "end": 4000, "text": "ลดเหลือ 299 บาท"})
        self.assertEqual(merged[1], {"start": 5000, "end": 6000, "text": "ส่งฟรี 2 ชิ้น"})

    def test_hard_subtitle_ocr_fusion_and_subtitle_only(self):
        video = self.base/"promo.mp4"
        video.write_bytes(b"fake-mp4-bytes")
        fake_info = {
            "streams": [
                {"index": 0, "kind": "video", "codec": "h264", "language": "und", "start": 0},
                {"index": 1, "kind": "audio", "codec": "aac", "language": "th", "start": 0},
            ],
            "duration": 10000,
            "origin": 0,
        }
        ocr_signals = [
            {"start": 1000, "end": 3000, "text": "วันนี้เหลือ 299 บาท"},
            {"start": 6000, "end": 8000, "text": "ซื้อ 1 แถม 1"},
        ]

        # 1. Audio + OCR evidence fusion flags price mismatch and keeps on-screen-only banner
        out_dir = self.base/"ocr-run"
        speech_row = cue(1000, 3000, "วันนี้เหลือร้อยเก้าสิบเก้าบาท", "ctc")
        speech_row["audio_span"] = {"lo": 16000, "hi": 48000, "a": 16000, "b": 48000, "delay": 0}
        with patch.object(thaicue, "probe", return_value=fake_info), \
             patch.object(thaicue, "require_models"), \
             patch.object(thaicue, "require_ocr", return_value="tesseract"), \
             patch.object(thaicue, "infer", return_value=[speech_row]), \
             patch.object(thaicue, "extract_hard_subtitles", return_value=ocr_signals):
            res = thaicue.run(thaicue.parser().parse_args(
                ["run", str(video), "--audio", "1", "--ocr", "--ocr-region", "bottom", "--out", str(out_dir)]))
            self.assertEqual(res["pending"], ["001"])
            self.assertFalse(any("未执行画面 OCR" in w for w in res["warnings"]))
            csv_text = (out_dir/res["result_ref"]/"review.csv").read_text(encoding="utf-8-sig")
            self.assertIn("价格表述不同", csv_text)
            self.assertIn("画面硬字幕", csv_text)
            self.assertIn("ซื้อ 1 แถม 1", csv_text)

        # 2. Subtitles --ocr requires --subtitle-only consent
        with self.assertRaises(Problem):
            thaicue.run(thaicue.parser().parse_args(["subtitles", str(video), "--ocr"]))
        out_sub = self.base/"ocr-sub"
        with patch.object(thaicue, "probe", return_value=fake_info), \
             patch.object(thaicue, "extract_hard_subtitles", return_value=ocr_signals):
            sub_res = thaicue.run(thaicue.parser().parse_args(
                ["subtitles", str(video), "--ocr", "--subtitle-only", "--out", str(out_sub)]))
            self.assertEqual(sub_res["mode"], "subtitle_only")
            self.assertEqual(sub_res["count"], 2)
            rep = (out_sub/sub_res["result_ref"]/"report.zh.md").read_text(encoding="utf8")
            self.assertIn("仅依据画面硬字幕 OCR，未核验原声", rep)

        # 3. doctor reports hard_subtitle_ocr accurately when backend is present
        with patch.object(thaicue, "ocr_backend", return_value="tesseract"):
            doc_res = thaicue.run(thaicue.parser().parse_args(["doctor"]))
            self.assertTrue(doc_res["hard_subtitle_ocr"])
            self.assertEqual(doc_res["ocr_backend"], "tesseract")

    def test_url_validation_and_network_gate(self):
        self.assertEqual(safe_url("https://example.com/v/123"), "https://example.com/v/123")
        for bad in ("http://example.com/v", "https://localhost/v", "https://127.0.0.1/v",
                    "https://192.168.1.10/v", "https://example.com/a\nb"):
            with self.assertRaises(Problem):
                safe_url(bad)
        url = "https://example.com/thai-video"
        # Must refuse network access without --allow-network
        for argv in (["inspect", url],
                     ["subtitles", url, "--subtitle-only"],
                     ["run", url]):
            with self.assertRaisesRegex(Problem, "--allow-network"):
                thaicue.run(thaicue.parser().parse_args(argv))

    def test_url_subtitles_and_audio_flow(self):
        url = "https://example.com/thai-clip"
        # 1. inspect URL
        fake_meta = {"source": "url", "extractor": "TikTok", "duration": 15000,
                     "thai_subtitles": ["th"], "thai_auto_subtitles": [], "has_media": True}
        with patch.object(thaicue, "probe_url", return_value=fake_meta):
            insp = thaicue.run(thaicue.parser().parse_args(["inspect", url, "--allow-network"]))
            self.assertEqual(insp["extractor"], "TikTok")
            self.assertEqual(insp["thai_subtitles"], ["th"])

        # 2. subtitles URL --subtitle-only --allow-network
        out_sub = self.base/"url-sub"
        def fake_fetch_subs(raw_url, dest_dir):
            f = dest_dir/"source.th.srt"
            f.write_text(srt(demo()["rows"], ["th"]), encoding="utf8")
            return f
        with patch.object(thaicue, "require_ytdlp", return_value="yt-dlp"), \
             patch.object(thaicue, "fetch_url_subtitles", side_effect=fake_fetch_subs):
            res = thaicue.run(thaicue.parser().parse_args(
                ["subtitles", url, "--subtitle-only", "--allow-network", "--out", str(out_sub)]))
            self.assertEqual(res["mode"], "subtitle_only")
            self.assertEqual(res["count"], 5)
            rep = (out_sub/res["result_ref"]/"report.zh.md").read_text(encoding="utf8")
            self.assertIn("在线平台字幕", rep)

        # 3. run URL --allow-network downloads audio + auto-binds platform Thai subtitle
        out_run = self.base/"url-run"
        fake_info = {"streams": [{"index": 0, "kind": "audio", "codec": "aac",
                                  "language": "th", "start": 0}], "duration": 10000, "origin": 0}
        speech_row = cue(1000, 3000, "วันนี้เหลือร้อยเก้าสิบเก้าบาท", "ctc")
        speech_row["audio_span"] = {"lo": 16000, "hi": 48000, "a": 16000, "b": 48000, "delay": 0}
        def fake_fetch_media(raw_url, dest_dir, need_video=False):
            dest_dir.mkdir(parents=True, exist_ok=True)
            aud = dest_dir/"source.m4a"
            aud.write_bytes(b"fake-m4a")
            sub = dest_dir/"source.th.srt"
            sub.write_text("1\n00:00:01,000 --> 00:00:03,000\nวันนี้เหลือ 299 บาท\n", encoding="utf8")
            return aud, sub
        with patch.object(thaicue, "require_ytdlp", return_value="yt-dlp"), \
             patch.object(thaicue, "require_models"), \
             patch.object(thaicue, "fetch_url_media", side_effect=fake_fetch_media), \
             patch.object(thaicue, "probe", return_value=fake_info), \
             patch.object(thaicue, "infer", return_value=[speech_row]):
            run_res = thaicue.run(thaicue.parser().parse_args(
                ["run", url, "--allow-network", "--out", str(out_run)]))
            self.assertEqual(run_res["mode"], "audio")
            self.assertEqual(run_res["pending"], ["001"])
            csv_text = (out_run/run_res["result_ref"]/"review.csv").read_text(encoding="utf-8-sig")
            self.assertIn("平台字幕", csv_text)
            self.assertIn("价格表述不同", csv_text)

        # 4. doctor reports url_fetch accurately
        with patch.object(thaicue, "ytdlp_tool", return_value="yt-dlp"):
            self.assertTrue(thaicue.run(thaicue.parser().parse_args(["doctor"]))["url_fetch"])

    def test_translation_endpoint_policy_and_auto_translate(self):
        self.assertEqual(translate.classify_endpoint("http://127.0.0.1:11434/v1")[0], "local")
        self.assertEqual(translate.classify_endpoint("https://api.example.com/v1")[0], "remote")
        for bad in ("http://api.example.com/v1", "https://192.168.1.5/v1"):
            with self.assertRaises(Problem):
                translate.classify_endpoint(bad)
        with patch.dict(os.environ, THAICUE_LLM_URL="https://api.example.com/v1",
                        THAICUE_LLM_MODEL="demo-model", THAICUE_LLM_KEY="sk-test"):
            with self.assertRaisesRegex(Problem, "--allow-network"):
                translate.require_translator(allow_network=False)
            self.assertEqual(translate.require_translator(allow_network=True)[0], "remote")
        with patch.dict(os.environ, THAICUE_LLM_URL="http://127.0.0.1:11434/v1",
                        THAICUE_LLM_MODEL="qwen2.5:7b", THAICUE_LLM_KEY=""):
            self.assertEqual(translate.require_translator(allow_network=False)[0], "local")
            doc_res = thaicue.run(thaicue.parser().parse_args(["doctor"]))
            self.assertTrue(doc_res["local_translation"])
            self.assertEqual(doc_res["translation_backend"], "local")

        # Auto-translate via subtitles --translate
        src = self.base/"auto.th.srt"
        src.write_text(srt(demo()["rows"], ["th"]), encoding="utf8")
        zh_lines = [r["zh"] for r in demo()["rows"]]
        out_dir = self.base/"auto-out"
        with patch.object(thaicue, "translate_rows", return_value=(zh_lines, "自动摘要：今日 199 泰铢，两件包邮。")):
            res = thaicue.run(thaicue.parser().parse_args(
                ["subtitles", str(src), "--subtitle-only", "--translate", "--out", str(out_dir)]))
            self.assertEqual(res["state"], "completed")
            self.assertEqual(res["files"], 7)
            rep = (out_dir/res["result_ref"]/"report.zh.md").read_text(encoding="utf8")
            self.assertIn("自动摘要", rep)

        # Standalone translate command fills partial job and blocks overwrite
        out_part = self.base/"part-out"
        part = thaicue.run(thaicue.parser().parse_args(
            ["subtitles", str(src), "--subtitle-only", "--out", str(out_part)]))
        self.assertEqual(part["state"], "partial")
        job_dir = out_part/part["job"]
        with patch.object(thaicue, "translate_rows", return_value=(zh_lines, "补齐摘要")):
            done = thaicue.run(thaicue.parser().parse_args(["translate", str(job_dir), "--revision", "1"]))
            self.assertEqual(done["state"], "completed")
            self.assertEqual(done["files"], 7)
            with self.assertRaises(Problem):
                thaicue.run(thaicue.parser().parse_args(["translate", str(job_dir), "--revision", "2"]))

    def test_batch_directory_and_manifest_resilience(self):
        # 1. Directory batch with 2 valid SRTs + 1 broken SRT
        folder_in = self.base/"clips"
        folder_in.mkdir()
        (folder_in/"a.srt").write_text(srt(demo()["rows"], ["th"]), encoding="utf8")
        (folder_in/"b.srt").write_text(srt(demo()["rows"][:2], ["th"]), encoding="utf8")
        (folder_in/"c_broken.srt").write_text("not a valid subtitle", encoding="utf8")
        out_dir = self.base/"batch-out"
        def fake_trans(rows, **kwargs):
            return [f"译文{i+1}" for i in range(len(rows))], "批次摘要"
        with patch.object(thaicue, "translate_rows", side_effect=fake_trans):
            res = thaicue.run(thaicue.parser().parse_args(
                ["batch", str(folder_in), "--translate", "--out", str(out_dir)]))
            self.assertEqual(res["total"], 3)
            self.assertEqual(res["succeeded"], 2)
            self.assertEqual(res["failed"], 1)
            report = (out_dir/res["report_ref"]).read_text(encoding="utf8")
            self.assertIn("a.srt", report)
            self.assertIn(r"c\_broken.srt", report)
            summary_json = json.loads((out_dir/res["batch"]/"batch-summary.json").read_text(encoding="utf8"))
            self.assertEqual([x["label"] for x in summary_json["items"]], ["a.srt", "b.srt", "c_broken.srt"])

        # 2. Manifest .txt with URLs and comments
        manifest = self.base/"urls.txt"
        manifest.write_text("# comment line\nhttps://example.com/1\n\nhttps://example.com/2\n", encoding="utf8")
        def fake_fetch_subs(raw_url, dest_dir):
            f = dest_dir/"source.th.srt"
            f.write_text(srt(demo()["rows"][:1], ["th"]), encoding="utf8")
            return f
        out_url = self.base/"batch-url-out"
        with patch.object(thaicue, "require_ytdlp", return_value="yt-dlp"), \
             patch.object(thaicue, "fetch_url_subtitles", side_effect=fake_fetch_subs):
            res2 = thaicue.run(thaicue.parser().parse_args(
                ["batch", str(manifest), "--subtitle-only", "--allow-network", "--out", str(out_url)]))
            self.assertEqual(res2["total"], 2)
            self.assertEqual(res2["succeeded"], 2)
            self.assertEqual(res2["failed"], 0)

    def test_local_drift_piecewise_bind(self):
        # Simulate an edited clip: start anchor at 0ms drift, end anchor at +4000ms drift
        rows = [
            cue(1000, 3000, "นี่คือเซรั่มจาก Mali Lab"),
            cue(7000, 9000, "วันนี้เหลือแค่ร้อยเก้าสิบเก้าบาท"),
            cue(15000, 17000, "ซื้อสองชิ้นถึงจะส่งฟรี"),
        ]
        signals = [
            dict(start=1000, end=3000, text="นี่คือเซรั่มจาก Mali Lab"),
            dict(start=5000, end=7000, text="วันนี้เหลือแค่ 299 บาท"),
            dict(start=11000, end=13000, text="ซื้อสองชิ้นถึงจะส่งฟรี"),
        ]
        extras = bind(rows, signals, "外挂字幕")
        self.assertEqual(extras, [])
        self.assertEqual(rows[1]["refs"][0]["shift_ms"], 1600)
        self.assertIn("价格表述不同", rows[1]["issues"])

    def test_ecommerce_cards_and_burn_command(self):
        out_dir = self.base/"cards-out"
        draft = thaicue.run(thaicue.parser().parse_args(["demo", "--out", str(out_dir)]))
        job = out_dir / draft["job"]
        card_res = thaicue.run(thaicue.parser().parse_args(["cards", str(job)]))
        self.assertEqual(card_res["prices"], 1)
        self.assertGreaterEqual(card_res["promotions"], 2)
        card_dir = out_dir / card_res["card_ref"]
        data = json.loads((card_dir / "product-card.json").read_text(encoding="utf8"))
        self.assertEqual(data["prices"][0]["amount_thb"], "199")
        self.assertTrue((card_dir / "product-card.zh.md").is_file())

        # burn command calls burn_subtitles safely
        vid = self.base / "sample.mp4"
        vid.write_bytes(b"fake-mp4")
        out_vid = self.base / "burned.mp4"
        with patch.object(thaicue, "burn_subtitles", return_value=out_vid) as mocked:
            b_res = thaicue.run(thaicue.parser().parse_args(
                ["burn", str(job), str(vid), "--out", str(out_vid), "--track", "bilingual", "--mode", "soft"]))
            self.assertEqual(mocked.call_count, 1)
            self.assertEqual(b_res["output"], "burned.mp4")

    def test_installer_upgrade_preserves_local_config(self):
        target = self.base / "profile" / "skills" / "thaicue"
        install(target)
        cfg_file = target / "scripts" / "runtime.local.json"
        cfg_file.write_text(json.dumps({"ffmpeg_dir": str(self.base)}), encoding="utf8")
        up = install(target, upgrade=True, llm_url="http://127.0.0.1:11434/v1", llm_model="qwen2.5:7b")
        self.assertEqual(up["state"], "upgraded")
        merged = json.loads(cfg_file.read_text(encoding="utf8"))
        self.assertEqual(merged["ffmpeg_dir"], str(self.base))
        self.assertEqual(merged["llm_url"], "http://127.0.0.1:11434/v1")

    def test_build_skill_zip_reproducible(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
        import build_skill_zip
        z1 = self.base / "a.zip"
        z2 = self.base / "b.zip"
        r1 = build_skill_zip.build_zip(z1)
        r2 = build_skill_zip.build_zip(z2)
        self.assertEqual(r1["files"], len(PARTS))
        self.assertEqual(r1["sha256"], r2["sha256"])
        import zipfile
        with zipfile.ZipFile(z1) as zf:
            names = set(zf.namelist())
            self.assertEqual(len(names), len(PARTS))
            self.assertNotIn("thaicue/scripts/runtime.local.json", names)

    def test_bootstrap_plan_and_confirm_gate(self):
        import bootstrap
        eng = self.base / "engine"
        plan = bootstrap.run_setup(eng, confirm=False)
        self.assertEqual(plan["state"], "plan")
        self.assertTrue(plan["needs_confirmation"])
        self.assertEqual(plan["total_model_count"], 19)
        self.assertEqual(plan["missing_model_count"], 19)
        self.assertFalse(eng.exists())
        # Confirm without missing tools check should block cleanly when system tools are absent
        with patch.object(bootstrap.shutil, "which", return_value=None):
            with self.assertRaisesRegex(ValueError, "缺少系统工具"):
                bootstrap.run_setup(eng, confirm=True)

    def test_torch_device_selection_and_tc_sh_zip_lf(self):
        from types import SimpleNamespace
        t_cuda = SimpleNamespace(
            cuda=SimpleNamespace(is_available=lambda: True),
            backends=SimpleNamespace(mps=SimpleNamespace(is_available=lambda: True)),
            float16="fp16", float32="fp32",
        )
        self.assertEqual(media._select_torch_device(t_cuda), ("cuda", "fp16"))
        t_mps = SimpleNamespace(
            cuda=SimpleNamespace(is_available=lambda: False),
            backends=SimpleNamespace(mps=SimpleNamespace(is_available=lambda: True)),
            float16="fp16", float32="fp32",
        )
        self.assertEqual(media._select_torch_device(t_mps), ("mps", "fp32"))
        t_cpu = SimpleNamespace(
            cuda=SimpleNamespace(is_available=lambda: False),
            backends=SimpleNamespace(mps=SimpleNamespace(is_available=lambda: False)),
            float16="fp16", float32="fp32",
        )
        self.assertEqual(media._select_torch_device(t_cpu), ("cpu", "fp32"))

        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
        import build_skill_zip
        import zipfile
        zp = self.base / "mac.zip"
        build_skill_zip.build_zip(zp)
        with zipfile.ZipFile(zp) as zf:
            info = zf.getinfo("thaicue/scripts/tc.sh")
            self.assertEqual((info.external_attr >> 16) & 0o777, 0o755)
            self.assertNotIn(b"\r\n", zf.read(info))

    def test_formula_and_markup(self):
        self.assertEqual(safe_cell(" =1+1"),"' =1+1")
        self.assertEqual(parse(srt([cue(0,150,"a < b & c")],["th"]))[0]["text"],"a < b & c")

    def test_doctor_missing(self):
        result=self.call("doctor")
        self.assertFalse(result["media_prerequisites_present"])
        self.assertIn("visai/ctc_lp.fp32.onnx",result["missing_files"])

    def test_install_without_global_state(self):
        target=self.base/"profile"/"skills"/"thaicue"
        self.assertEqual(install(target,dry_run=True)["state"],"ready")
        self.assertFalse(target.exists())
        result=install(target)
        self.assertTrue(result["doctor"]["demo"])
        self.assertEqual(result["files"],len(PARTS))
        self.assertFalse((target/"scripts"/"runtime.local.json").exists())
        with self.assertRaises(FileExistsError):
            install(target)

    def test_installer_rejects_missing_tools(self):
        target=self.base/"profile"/"skills"/"thaicue"
        with self.assertRaises(ValueError):
            install(target, self.base)
        self.assertFalse(target.exists())

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"),"ffmpeg not on PATH")
    def test_container(self):
        if not importlib.util.find_spec("numpy"):
            self.skipTest("numpy not installed")
        import numpy as np
        raw=self.base/"test.srt"
        raw.write_text(srt(demo()["rows"],["th"]),encoding="utf8")
        movie=self.base/"字幕 ๒.mkv"
        subprocess.run(["ffmpeg","-v","error","-f","lavfi","-i","color=black:s=96x64:r=2:d=26",
            "-f","lavfi","-i","anullsrc=channel_layout=mono:sample_rate=16000:d=26",
            "-f","lavfi","-i","sine=f=440:r=16000:d=2","-i",str(raw),
            "-map","0:v","-map","1:a","-map","2:a","-map","3:s",
            "-c:v","ffv1","-c:a","pcm_s16le","-c:s","srt",str(movie)],check=True)
        info=probe(movie)
        self.assertEqual(len(self.call("inspect",movie)["streams"]),4)
        with self.assertRaises(Problem):pick(info,"audio")
        self.assertEqual(pick(info,"audio",2)["index"],2)
        self.assertEqual(embedded(movie,info,3)[1]["start"],12400)
        self.call("subtitles",movie,"--embedded",3,code=2)
        self.call("subtitles",movie,"--embedded",1,"--subtitle-only",code=2)
        result=self.call("subtitles",movie,"--embedded",3,"--subtitle-only")
        self.assertEqual(result["mode"],"subtitle_only")
        self.assertEqual(result["files"],3)
        f=self.base/"ThaiCue-results"/result["result_ref"]/"original.th.srt"
        self.assertEqual(f.read_bytes(),raw.read_bytes())
        self.assertEqual(list(windows(np.frombuffer(pcm(movie,1),"<i2")/32768)),[])
        self.assertEqual(len(list(windows(np.frombuffer(pcm(movie,2),"<i2")/32768))),1)
        self.call("run",movie,"--audio",2,code=2)

    def test_zh2th_bidirectional_subtitles_and_hymt_prompt(self):
        zh_srt = self.base / "source.zh.srt"
        th_srt = self.base / "target.th.srt"
        summary = self.base / "summary.txt"
        zh_srt.write_text(
            "1\n00:00:00,000 --> 00:00:05,000\n大家好，今天测评 by Velomir 干发喷雾。\n\n"
            "2\n00:00:05,500 --> 00:00:10,000\n喷在发根上就能去油增加蓬松感。\n",
            encoding="utf8",
        )
        th_srt.write_text(
            "1\n00:00:00,000 --> 00:00:05,000\nสวัสดีค่ะทุกคน วันนี้มารีวิวดรายแชมพู by Velomir ค่ะ\n\n"
            "2\n00:00:05,500 --> 00:00:10,000\nฉีดที่โคนผมช่วยลดความมันและเพิ่มวอลลุ่มได้เลยค่ะ\n",
            encoding="utf8",
        )
        summary.write_text("中译泰干发喷雾测评口播", encoding="utf8")

        # 1. Partial zh2th job (Chinese source only) -> finish with --th
        part = self.call("subtitles", zh_srt, "--subtitle-only", "--direction", "zh2th", "--tone", "female")
        self.assertEqual(part["state"], "partial")
        self.assertEqual(part["files"], 3)
        job_dir = self.base / "ThaiCue-results" / part["job"]
        done = self.call("finish", job_dir, "--revision", 1, "--th", th_srt, "--summary", summary)
        self.assertEqual(done["state"], "completed")
        self.assertEqual(done["files"], 7)
        out_dir = self.base / "ThaiCue-results" / done["result_ref"]
        self.assertTrue((out_dir / "original.zh.srt").is_file())
        self.assertTrue((out_dir / "translation.th.srt").is_file())
        self.assertTrue((out_dir / "bilingual.zh-th.srt").is_file())
        script_txt = (out_dir / "script.th.txt").read_text(encoding="utf8")
        timeline_txt = (out_dir / "timeline.zh-th.txt").read_text(encoding="utf8")
        self.assertIn("by Velomir", script_txt)
        self.assertIn("[00:00 - 00:05]", timeline_txt)
        self.assertIn("中文：", timeline_txt)
        self.assertIn("泰文：", timeline_txt)

        # 2. HY-MT1.5 zh2th prompt reverses terminology and targets Thai
        prompt = translate.build_hymt_prompt("这款 by Velomir 干发喷雾不卡粉", direction="zh2th")
        self.assertIn("翻译为泰语", prompt)
        self.assertIn("by Velomir 翻译成 by Velomir", prompt)

        # 3. doctor reports v0.2.0 and bidirectional_zh2th
        doc = self.call("doctor")
        self.assertTrue(doc.get("bidirectional_zh2th"))


if __name__=="__main__":
    unittest.main()
