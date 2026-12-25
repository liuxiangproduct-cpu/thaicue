"""Tests for deterministic Skill ZIP build and Release notes/checksum guard."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import build_skill_zip
import render_release_notes


class ReleaseToolsTest(unittest.TestCase):
    def test_render_and_verify_release_notes_match_built_zip(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            zip_path = tmp_dir / "thaicue-skill.zip"
            notes_path = tmp_dir / "release-notes.md"
            sha_path = tmp_dir / "thaicue-skill.zip.sha256"
            release_json = tmp_dir / "release-view.json"

            built = build_skill_zip.build_zip(zip_path)
            rc = render_release_notes.main([
                "render",
                "--tag", "v0.2.1",
                "--zip", str(zip_path),
                "--out", str(notes_path),
                "--sha-out", str(sha_path),
            ])
            self.assertEqual(rc, 0)
            body = notes_path.read_text(encoding="utf-8")
            self.assertIn(built["sha256"], body)
            self.assertIn("extension/", body)
            self.assertIn("仅包含本地 Skill 文件", body)
            self.assertEqual(
                sha_path.read_text(encoding="utf-8").strip(),
                f"{built['sha256']}  thaicue-skill.zip",
            )

            # Simulate GitHub `gh release view --json tagName,body,assets`
            payload = {
                "tagName": "v0.2.1",
                "body": body,
                "assets": [
                    {
                        "name": "thaicue-skill.zip",
                        "digest": f"sha256:{built['sha256']}",
                    }
                ],
            }
            release_json.write_text(json.dumps(payload), encoding="utf-8")
            rc_ok = render_release_notes.main([
                "verify",
                "--zip", str(zip_path),
                "--release-json", str(release_json),
            ])
            self.assertEqual(rc_ok, 0)

            # Tampered body SHA-256 must fail verification
            bad_payload = dict(payload, body=body.replace(built["sha256"], "0" * 64))
            release_json.write_text(json.dumps(bad_payload), encoding="utf-8")
            rc_bad = render_release_notes.main([
                "verify",
                "--zip", str(zip_path),
                "--release-json", str(release_json),
            ])
            self.assertEqual(rc_bad, 2)

            # Tampered remote asset digest must fail verification
            bad_digest = {
                "tagName": "v0.2.1",
                "body": body,
                "assets": [{"name": "thaicue-skill.zip", "digest": "sha256:" + "f" * 64}],
            }
            release_json.write_text(json.dumps(bad_digest), encoding="utf-8")
            rc_bad2 = render_release_notes.main([
                "verify",
                "--zip", str(zip_path),
                "--release-json", str(release_json),
            ])
            self.assertEqual(rc_bad2, 2)


if __name__ == "__main__":
    unittest.main()
