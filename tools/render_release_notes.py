"""Render standardized GitHub Release notes and verify published release checksums."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys

SEMVER_TAG_RE = re.compile(r"^v[0-9]+\.[0-9]+\.[0-9]+([-.][0-9A-Za-z.]+)?$")


def sha256_file(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def validate_tag(tag):
    if not SEMVER_TAG_RE.match(tag or ""):
        raise ValueError(f"非法发布标签格式（期望 vX.Y.Z）: {tag!r}")
    return tag


def render_notes(tag, zip_path, repo="liuxiangproduct-cpu/thaicue", extra_notes=""):
    validate_tag(tag)
    zip_path = Path(zip_path)
    if not zip_path.is_file():
        raise ValueError(f"找不到待发布的 ZIP 文件: {zip_path}")
    digest = sha256_file(zip_path)
    asset_name = zip_path.name
    ext_doc = f"https://github.com/{repo}/blob/{tag}/extension/README.md"
    lines = [
        f"## ThaiCue {tag}",
        "",
    ]
    extra = (extra_notes or "").strip()
    if extra:
        lines.extend([extra, ""])
    lines.extend([
        "### 安装与升级入口说明",
        f"- **本地 Skill（离线转写 / 双向翻译 / 导出）**：`{asset_name}` **仅包含本地 Skill 文件**。"
        f"已安装用户直接对 AI 智能体说「**更新 ThaiCue 版本**」，即可自动拉取 `{tag}` 原地无损升级"
        "（不重下模型、不丢配置与词表）；或手动下载下方 ZIP 解压后执行：",
        "  ```powershell",
        "  python -B thaicue/scripts/install.py --host codex --upgrade",
        "  ```",
        f"- **Chrome / Edge 实时翻译扩展**：**不包含在 `{asset_name}` 内**，请克隆或拉取本仓库源码后，"
        "在浏览器扩展管理页开启开发者模式，点击「加载已解压的扩展程序」并选择仓库中的 `extension/` 目录"
        f"（详见 [extension/README.md]({ext_doc})）。",
        "",
        "### 校验信息",
        f"- `{asset_name}` SHA-256: `{digest}`",
        "",
    ])
    return "\n".join(lines), digest


def verify_release_payload(payload, expected_sha256, asset_name="thaicue-skill.zip"):
    body = payload.get("body") or ""
    assets = payload.get("assets") or []
    asset = next((item for item in assets if item.get("name") == asset_name), None)
    if asset is None:
        raise ValueError(f"线上 Release 缺少附件: {asset_name}")
    remote_digest = asset.get("digest") or ""
    if remote_digest and remote_digest != f"sha256:{expected_sha256}":
        raise ValueError(
            f"线上附件校验值不一致: remote={remote_digest} expected=sha256:{expected_sha256}"
        )
    if expected_sha256 not in body:
        raise ValueError(f"线上 Release 正文未包含正确的 SHA-256: {expected_sha256}")
    if "extension/" not in body:
        raise ValueError("线上 Release 正文缺少 Chrome/Edge 扩展源码加载说明（extension/）")
    return {"state": "verified", "asset": asset_name, "sha256": expected_sha256}


def cmd_render(args):
    extra = ""
    if args.extra_file and Path(args.extra_file).is_file():
        extra = Path(args.extra_file).read_text(encoding="utf-8")
    notes, digest = render_notes(args.tag, args.zip, repo=args.repo, extra_notes=extra)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(notes, encoding="utf-8")
    if args.sha_out:
        sha_out = Path(args.sha_out)
        sha_out.parent.mkdir(parents=True, exist_ok=True)
        sha_out.write_text(f"{digest}  {Path(args.zip).name}\n", encoding="utf-8")
    print(json.dumps({"state": "rendered", "tag": args.tag, "sha256": digest, "out": str(out)}, ensure_ascii=False))
    return 0


def cmd_verify(args):
    expected = sha256_file(args.zip)
    payload = json.loads(Path(args.release_json).read_text(encoding="utf-8"))
    res = verify_release_payload(payload, expected, asset_name=Path(args.zip).name)
    print(json.dumps(res, ensure_ascii=False))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="生成并校验 ThaiCue GitHub Release 说明")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_render = sub.add_parser("render", help="按 ZIP 真实哈希生成 Release 说明与 .sha256 文件")
    p_render.add_argument("--tag", required=True)
    p_render.add_argument("--zip", required=True)
    p_render.add_argument("--out", required=True)
    p_render.add_argument("--sha-out")
    p_render.add_argument("--repo", default="liuxiangproduct-cpu/thaicue")
    p_render.add_argument("--extra-file")
    p_render.set_defaults(func=cmd_render)

    p_verify = sub.add_parser("verify", help="对照本地 ZIP 校验线上 Release JSON")
    p_verify.add_argument("--zip", required=True)
    p_verify.add_argument("--release-json", required=True)
    p_verify.set_defaults(func=cmd_verify)

    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        print(json.dumps({"state": "blocked", "error": str(exc)}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
