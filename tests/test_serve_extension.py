"""Tests for the local ThaiCue live server (serve.py) and MV3 browser extension."""
import array
import json
import math
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills" / "thaicue" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import bootstrap  # noqa: E402
import native_host  # noqa: E402
import serve  # noqa: E402
import translate  # noqa: E402
from http.server import BaseHTTPRequestHandler, HTTPServer  # noqa: E402


def _make_tone_pcm(seconds=1.5, freq=440.0, amp=0.35, sr=16000):
    n = int(seconds * sr)
    arr = array.array("h", [
        int(max(-1.0, min(1.0, amp * math.sin(2 * math.pi * freq * i / sr))) * 32767)
        for i in range(n)
    ])
    return arr.tobytes()


def _make_silence_pcm(seconds=1.5, sr=16000):
    return b"\x00\x00" * int(seconds * sr)


class ServeAndExtensionTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.server, self.app = serve.start_server(
            port=0,
            out_dir=self._tmp.name,
            token="test-secret-token",
            allow_network=False,
            demo_asr=True,
        )
        self.port = self.server.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self._thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self._thread.join(timeout=3)
        self._tmp.cleanup()

    def _req(self, path, method="GET", body=None, headers=None, auth=True):
        hdrs = dict(headers or {})
        if auth:
            hdrs["Authorization"] = "Bearer test-secret-token"
        req = Request(self.base + path, data=body, headers=hdrs, method=method)
        try:
            with urlopen(req, timeout=5) as resp:
                raw = resp.read().decode("utf-8")
                return resp.status, dict(resp.headers), json.loads(raw) if raw else {}
        except HTTPError as err:
            raw = err.read().decode("utf-8")
            return err.code, dict(err.headers), json.loads(raw) if raw else {}

    def test_health_and_auth_guard(self):
        code, _, data = self._req("/api/health", auth=False)
        self.assertEqual(code, 200)
        self.assertTrue(data["ok"])
        self.assertEqual(data["asr"]["mode"], "demo")

        code, _, _ = self._req("/api/sessions", auth=False)
        self.assertEqual(code, 401)

        code, _, _ = self._req("/api/sessions", headers={"Authorization": "Bearer wrong"}, auth=False)
        self.assertEqual(code, 401)

    def test_cors_allows_extension_and_blocks_web_origin(self):
        code, hdrs, _ = self._req(
            "/api/sessions", method="OPTIONS",
            headers={"Origin": "chrome-extension://abcdefghijklmnop"}, auth=False
        )
        self.assertEqual(code, 204)
        self.assertEqual(hdrs.get("Access-Control-Allow-Origin"), "chrome-extension://abcdefghijklmnop")

        code, hdrs, _ = self._req(
            "/api/sessions", method="OPTIONS",
            headers={"Origin": "https://evil.example"}, auth=False
        )
        self.assertEqual(code, 403)
        self.assertNotIn("Access-Control-Allow-Origin", hdrs)

    def test_live_session_chunk_ingest_and_export(self):
        code, _, sess = self._req(
            "/api/sessions", method="POST",
            headers={"Content-Type": "application/json"},
            body=json.dumps({"title": "TikTok 泰语口红直播", "url": "https://www.tiktok.com/@shop/live"}).encode("utf-8"),
        )
        self.assertEqual(code, 201)
        sid = sess["id"]

        # Silence chunk should be skipped cleanly
        code, _, res = self._req(
            f"/api/sessions/{sid}/chunk", method="POST",
            headers={
                "Content-Type": "application/octet-stream",
                "X-Video-Start-Ms": "0",
                "X-Video-End-Ms": "1500",
            },
            body=_make_silence_pcm(1.5),
        )
        self.assertEqual(code, 200)
        self.assertEqual(res["added"], [])
        self.assertEqual(res.get("skipped"), "silence")

        # Audible chunk triggers demo ASR + translation + ecommerce facts
        code, _, res = self._req(
            f"/api/sessions/{sid}/chunk", method="POST",
            headers={
                "Content-Type": "application/octet-stream",
                "X-Video-Start-Ms": "2000",
                "X-Video-End-Ms": "4500",
            },
            body=_make_tone_pcm(1.5),
        )
        self.assertEqual(code, 200)
        self.assertEqual(len(res["added"]), 1)
        self.assertIn("199", res["added"][0]["th"])
        self.assertIn("199", res["added"][0]["zh"])
        self.assertIn("199", [str(p) for p in res["facts"]["prices_thb"]])
        self.assertTrue(len(res["facts"]["promo_mentions"]) >= 1)

        # Native page subtitle ingest
        code, _, res2 = self._req(
            f"/api/sessions/{sid}/ingest", method="POST",
            headers={"Content-Type": "application/json"},
            body=json.dumps({
                "items": [{"start": 6000, "end": 8500, "text": "สีเบอร์ 01 เหมาะกับผิวขาวเหลือง ส่งฟรีทั่วไทยเลยค่ะ"}]
            }).encode("utf-8"),
        )
        self.assertEqual(code, 200)
        self.assertEqual(len(res2["added"]), 1)

        # Fetch session & export
        code, _, detail = self._req(f"/api/sessions/{sid}")
        self.assertEqual(code, 200)
        self.assertEqual(len(detail["cues"]), 2)

        code, _, exp = self._req(f"/api/sessions/{sid}/export", method="POST")
        self.assertEqual(code, 200)
        self.assertIn("00:00:02,000 --> 00:00:04,500", exp["bilingual_srt"])
        self.assertIn("ThaiCue 字幕回顾", exp["review_md"])

        # List & delete
        code, _, listing = self._req("/api/sessions")
        self.assertEqual(code, 200)
        self.assertEqual(listing["sessions"][0]["cue_count"], 2)

        code, _, deleted = self._req(f"/api/sessions/{sid}", method="DELETE")
        self.assertEqual(code, 200)
        self.assertTrue(deleted["deleted"])

    def test_extension_manifest_and_assets_complete(self):
        ext_dir = ROOT / "extension"
        manifest = json.loads((ext_dir / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["manifest_version"], 3)
        self.assertIn("http://127.0.0.1/*", manifest["host_permissions"])
        self.assertIn("https://*.tiktok.com/*", manifest["host_permissions"])
        for rel in (
            manifest["background"]["service_worker"],
            manifest["side_panel"]["default_path"],
            "offscreen.html",
            "offscreen.js",
            "pcm-worklet.js",
            "content.js",
            "sidepanel.css",
            "sidepanel.js",
            *manifest["icons"].values(),
        ):
            p = ext_dir / rel
            self.assertTrue(p.is_file(), f"Missing extension asset: {rel}")

    def test_ollama_auto_discovery_and_low_latency_translate(self):
        class FakeOllama(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def do_GET(self):
                if self.path == "/api/tags":
                    body = json.dumps({"models": [
                        {"name": "llama3:8b"},
                        {"name": "qwen2.5:7b"},
                    ]}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

        srv = HTTPServer(("127.0.0.1", 0), FakeOllama)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            url, model = translate.discover_local_ollama(
                timeout=2.0, base_url=f"http://127.0.0.1:{srv.server_address[1]}"
            )
            self.assertEqual(model, "qwen2.5:7b")
            self.assertTrue(url.endswith("/v1"))
        finally:
            srv.shutdown()
            srv.server_close()
            t.join(timeout=2)

        calls = []

        def fake_caller(msgs):
            calls.append(msgs)
            return {"items": [{"id": 1, "zh": "今日特价 199 泰铢"}]}

        zh, summary = translate.translate_rows(
            [{"th": "วันนี้ 199 บาท"}],
            caller=fake_caller,
            generate_summary=False,
        )
        self.assertEqual(len(calls), 1)
        self.assertEqual(zh, ["今日特价 199 泰铢"])
        self.assertEqual(summary, "")

    def test_cue_translation_writeback_and_local_model_bootstrap_plan(self):
        # 1. Test browser-fallback translation writeback endpoint
        code, _, sess = self._req(
            "/api/sessions", method="POST",
            headers={"Content-Type": "application/json"},
            body=json.dumps({"title": "Chrome Translator 兜底测试"}).encode("utf-8"),
        )
        self.assertEqual(code, 201)
        sid = sess["id"]
        code, _, res = self._req(
            f"/api/sessions/{sid}/ingest", method="POST",
            headers={"Content-Type": "application/json"},
            body=json.dumps({"items": [{"start": 1000, "end": 3000, "text": "วันนี้ลดเหลือ 199 บาท แถมฟรี"}]}).encode("utf-8"),
        )
        self.assertEqual(code, 200)
        seq = res["added"][0]["id"]
        code, _, updated = self._req(
            f"/api/sessions/{sid}/cues/{seq}/translate", method="POST",
            headers={"Content-Type": "application/json"},
            body=json.dumps({"zh": "今天特价 299 泰铢免费送"}).encode("utf-8"),
        )
        self.assertEqual(code, 200)
        self.assertEqual(updated["cue"]["zh"], "今天特价 299 泰铢免费送")
        # Mismatched price (199 vs 299) should be flagged automatically by check_translation
        self.assertTrue(any("数字" in i for i in updated["cue"]["issues"]))

        # 2. Test local transformers model kind detection (seq2seq vs causal)
        with tempfile.TemporaryDirectory() as td:
            d1 = Path(td) / "nllb"
            d1.mkdir()
            (d1 / "config.json").write_text(json.dumps({"model_type": "m2m_100"}), encoding="utf-8")
            self.assertEqual(translate.detect_local_translator_kind(d1), "seq2seq")

            d2 = Path(td) / "hymt"
            d2.mkdir()
            (d2 / "config.json").write_text(json.dumps({"model_type": "qwen2"}), encoding="utf-8")
            self.assertEqual(translate.detect_local_translator_kind(d2), "causal")

            # 3. Test bootstrap plan with --with-local-translator (no network)
            plan = bootstrap.plan_setup(Path(td) / "engine", local_translator="hy-mt-1.8b")
            self.assertEqual(plan["state"], "plan")
            self.assertEqual(plan["local_translator"]["preset"], "hy-mt-1.8b")
            self.assertEqual(plan["local_translator"]["repo"], "tencent/HY-MT1.5-1.8B")
            self.assertGreater(plan["estimated_download_gb"], 4.36)

    def test_zero_paste_local_pairing_writes_extension_config(self):
        with tempfile.TemporaryDirectory() as td:
            fake_scripts = Path(td) / "scripts"
            fake_scripts.mkdir()
            ext_dir = Path(td) / "ext"
            ext_dir.mkdir()
            orig_scripts_dir = serve._scripts_dir
            serve._scripts_dir = lambda: fake_scripts
            try:
                tok, cfg_path = serve.ensure_local_pairing(
                    port=18765, token="pair-demo-token-123", extension_dir=ext_dir
                )
            finally:
                serve._scripts_dir = orig_scripts_dir
            self.assertEqual(tok, "pair-demo-token-123")
            self.assertIsNotNone(cfg_path)
            saved = json.loads((ext_dir / "config.local.json").read_text(encoding="utf-8"))
            self.assertEqual(saved, {"port": 18765, "token": "pair-demo-token-123"})

    def test_fixed_extension_key_matches_native_host_id(self):
        manifest = json.loads((ROOT / "extension" / "manifest.json").read_text(encoding="utf-8"))
        self.assertIn("key", manifest)
        derived = native_host.extension_id_from_key(manifest["key"])
        self.assertEqual(derived, native_host.FIXED_EXTENSION_ID)
        self.assertEqual(len(derived), 32)
        self.assertTrue(all("a" <= ch <= "p" for ch in derived))

    def test_single_video_cues_sorted_by_timestamp(self):
        code, _, sess = self._req(
            "/api/sessions", method="POST",
            headers={"Content-Type": "application/json"},
            body=json.dumps({"title": "循环播放乱序测试"}).encode("utf-8"),
        )
        self.assertEqual(code, 201)
        sid = sess["id"]
        # Simulate joining video A mid-way (15s) then looping back to 2s, while video B stays after A
        code, _, _ = self._req(
            f"/api/sessions/{sid}/ingest", method="POST",
            headers={"Content-Type": "application/json"},
            body=json.dumps({
                "items": [
                    {"start": 15000, "end": 18000, "text": "โปรวันนี้ 199 บาท", "video_key": "vidA"},
                    {"start": 5000, "end": 7000, "text": "คลิปสอง 299 บาท", "video_key": "vidB"},
                    {"start": 2000, "end": 4500, "text": "สวัสดีค่ะทุกคน", "video_key": "vidA"},
                ]
            }).encode("utf-8"),
        )
        self.assertEqual(code, 200)
        code, _, detail = self._req(f"/api/sessions/{sid}")
        self.assertEqual(code, 200)
        got = [(c.get("video_key"), c["start"]) for c in detail["cues"]]
        self.assertEqual(got, [("vidA", 2000), ("vidA", 15000), ("vidB", 5000)])

    def test_hymt_official_prompt_context_and_terms(self):
        p1 = translate.build_hymt_prompt("สวัสดีค่ะทุกคน")
        self.assertIn("将以下文本翻译为中文，注意只需要输出翻译后的结果，不要额外解释：", p1)
        self.assertNotIn("参考下面的翻译：", p1)

        p2 = translate.build_hymt_prompt(
            "ตัวนี้กันแดดคุมมัน กดตะกร้าได้เลย ส่งฟรีค่ะ",
            context_lines=["สวัสดีค่ะทุกคน", "วันนี้มารีวิวสกินแคร์ตัวใหม่"],
        )
        self.assertIn("กันแดด 翻译成 防晒霜", p2)
        self.assertIn("คุมมัน 翻译成 控油", p2)
        self.assertIn("ตะกร้า 翻译成 小黄车", p2)
        self.assertIn("参考上面的信息，把下面的文本翻译成中文，注意不需要翻译上文，也不要额外解释：", p2)
        self.assertIn("วันนี้มารีวิวสกินแคร์ตัวใหม่", p2)

    def test_pure_bgm_acoustic_and_hallucination_filters(self):
        # Hallucination / music-tag text filter
        self.assertTrue(serve._is_hallucinated_asr("[ดนตรี]"))
        self.assertTrue(serve._is_hallucinated_asr("♪ ♫"))
        self.assertTrue(serve._is_hallucinated_asr("อืม"))
        self.assertTrue(serve._is_hallucinated_asr("ขอบคุณค่ะ ขอบคุณค่ะ ขอบคุณค่ะ ขอบคุณค่ะ"))
        self.assertFalse(serve._is_hallucinated_asr("โปรวันนี้ลดเหลือ 199 บาท"))

        # Acoustic gate: steady flat tone & pure sub-bass should be rejected; modulated speech-band passes
        try:
            import numpy as np
        except ImportError:
            return
        sr = 16000
        t = np.linspace(0, 1.5, int(sr * 1.5), dtype=np.float32)
        steady_chord = 0.2 * (np.sin(2 * np.pi * 220 * t) + np.sin(2 * np.pi * 440 * t))
        self.assertFalse(serve._looks_like_speech_pcm(steady_chord, sr=sr))
        sub_bass = 0.3 * np.sin(2 * np.pi * 90 * t) * (0.5 + 0.5 * np.sin(2 * np.pi * 4 * t))
        self.assertFalse(serve._looks_like_speech_pcm(sub_bass, sr=sr))
        # Syllable-modulated speech-band signal (4 Hz envelope on 800Hz + 1600Hz)
        speech_like = 0.2 * (np.sin(2 * np.pi * 800 * t) + 0.6 * np.sin(2 * np.pi * 1600 * t)) * np.maximum(0.0, np.sin(2 * np.pi * 4 * t))
        self.assertTrue(serve._looks_like_speech_pcm(speech_like, sr=sr))


if __name__ == "__main__":
    unittest.main()
