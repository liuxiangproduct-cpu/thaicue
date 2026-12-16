"""Build a clean, reproducible ThaiCue Skill ZIP containing only verified PARTS."""
import argparse
import hashlib
import json
from pathlib import Path
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills" / "thaicue" / "scripts"))
from install import PARTS, SKILL


def build_zip(output_path):
    output_path = Path(output_path).absolute()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for part in PARTS:
            src = SKILL / part
            if not src.is_file() or src.is_symlink():
                raise ValueError(f"缺少或无效的打包文件: {part}")
            info = zipfile.ZipInfo(f"thaicue/{part}", date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            data = src.read_bytes()
            if part.endswith(".sh"):
                data = data.replace(b"\r\n", b"\n")
                info.external_attr = 0o100755 << 16
            else:
                info.external_attr = 0o100644 << 16
            zf.writestr(info, data)
    sha = hashlib.sha256(output_path.read_bytes()).hexdigest()
    return {"state": "built", "output": str(output_path), "files": len(PARTS), "sha256": sha}


def main():
    parser = argparse.ArgumentParser(description="打包干净的 ThaiCue Skill ZIP（不含本机配置和缓存）")
    parser.add_argument("--out", type=Path, default=ROOT / "dist" / "thaicue-skill.zip")
    args = parser.parse_args()
    try:
        res = build_zip(args.out)
    except (ValueError, OSError) as exc:
        print(json.dumps({"state": "blocked", "error": str(exc)}, ensure_ascii=False))
        return 2
    print(json.dumps(res, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
