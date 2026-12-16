"""Optional local or remote OpenAI-compatible translation and summary adapter.
Zero third-party dependencies. Never logs or stores API keys in config files."""
import ipaddress
import json
import os
from pathlib import Path
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from cues import Problem, clean

SYSTEM_PROMPT = (
    "你是泰语电商带货字幕专业译员。严格遵守以下规则：\n"
    "1. 逐句对应输入编号，将泰语翻译为自然准确的简体中文。\n"
    "2. 保留英文品牌名原拼写、色号前导零（如 01）、容量、浓度与百分比。\n"
    "3. 严格保留数字顺序、划线价/券后价、运费（含/不含）、满赠/买赠、领券、限时限量与否定条件。\n"
    "4. 主播的功效宣称保留“主播称/宣称”等归属语气，不夸大、不补全缺失事实。\n"
    "5. 仅返回合法 JSON 对象，不要包含额外解释或 Markdown 代码块。"
)


def _local_text_setting(key):
    config = Path(__file__).with_name("runtime.local.json")
    if config.is_file() and not config.is_symlink():
        try:
            value = json.loads(config.read_text(encoding="utf-8-sig")).get(key)
        except (ValueError, AttributeError, OSError):
            raise Problem("请检查 ThaiCue 本机配置文件") from None
        if value is not None and not isinstance(value, str):
            raise Problem("本机翻译配置格式无效")
        return value
    return None


def llm_config():
    url = (os.environ.get("THAICUE_LLM_URL") or _local_text_setting("llm_url") or "").strip()
    model = (os.environ.get("THAICUE_LLM_MODEL") or _local_text_setting("llm_model") or "").strip()
    key = (os.environ.get("THAICUE_LLM_KEY") or os.environ.get("OPENAI_API_KEY") or "").strip()
    return url, model, key


def classify_endpoint(raw_url):
    """Return ('local', url) for loopback HTTP/HTTPS, or ('remote', url) for public HTTPS."""
    url = str(raw_url or "").strip().rstrip("/")
    if not url:
        return None, ""
    if any(ch in url for ch in ("\r", "\n", "\x00")):
        raise Problem("翻译接口地址格式无效")
    parsed = urlparse(url)
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").strip().lower()
    if not host or scheme not in ("http", "https"):
        raise Problem("翻译接口地址必须为 http:// 或 https://")
    is_loopback = host == "localhost"
    if not is_loopback:
        try:
            is_loopback = ipaddress.ip_address(host).is_loopback
        except ValueError:
            is_loopback = False
    if is_loopback:
        return "local", url
    if scheme != "https":
        raise Problem("远程翻译接口必须使用 https://")
    if host.endswith((".local", ".internal", ".localhost")):
        raise Problem("不允许将内网地址作为远程翻译接口")
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            raise Problem("不允许将内网地址作为远程翻译接口")
    except ValueError:
        pass
    return "remote", url


def translation_backend():
    url, model, _ = llm_config()
    if not url or not model:
        return None
    try:
        kind, _ = classify_endpoint(url)
        return kind
    except Problem:
        return None


def require_translator(allow_network=False):
    url, model, key = llm_config()
    if not url or not model:
        raise Problem("未配置翻译模型，请设置 THAICUE_LLM_URL 和 THAICUE_LLM_MODEL（远程接口还需 THAICUE_LLM_KEY）。")
    kind, clean_url = classify_endpoint(url)
    if kind == "remote" and not allow_network:
        raise Problem("使用远程翻译接口需要显式传入 --allow-network")
    if kind == "remote" and not key:
        raise Problem("使用远程翻译接口需要通过环境变量设置 THAICUE_LLM_KEY（或 OPENAI_API_KEY）")
    return kind, clean_url, model, key


def _extract_json(text):
    raw = str(text or "").strip()
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", raw)
    if fence:
        raw = fence.group(1).strip()
    start = raw.find("{")
    end = raw.rfind("}")
    if start != -1 and end != -1 and end > start:
        raw = raw[start:end+1]
    try:
        return json.loads(raw)
    except ValueError:
        raise Problem("翻译模型未返回合法 JSON 结构，已停止") from None


def call_chat(endpoint, model, key, messages, timeout=120):
    target = endpoint if endpoint.endswith("/chat/completions") else endpoint + "/chat/completions"
    payload = json.dumps({
        "model": model,
        "temperature": 0.1,
        "messages": messages,
    }, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    req = Request(target, data=payload, headers=headers, method="POST")
    try:
        with urlopen(req, timeout=timeout) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except (HTTPError, URLError, TimeoutError, ValueError) as exc:
        raise Problem(f"翻译接口调用失败（{type(exc).__name__}），请检查模型服务、网络与密钥") from None
    choices = body.get("choices") or []
    if not choices or not isinstance(choices[0], dict):
        raise Problem("翻译接口返回为空")
    content = (choices[0].get("message") or {}).get("content", "")
    return _extract_json(content)


def translate_rows(rows, allow_network=False, terms=None, batch_size=25, caller=None):
    """Translate rows into Simplified Chinese and generate a concise summary.
    Returns (zh_list, summary_str)."""
    if caller is None:
        _, endpoint, model, key = require_translator(allow_network=allow_network)
        def _call(messages):
            return call_chat(endpoint, model, key, messages)
        caller = _call
    glossary_lines = []
    if terms:
        for e in terms:
            src = clean(e.get("原词", ""))
            dst = clean(e.get("中文译名", ""))
            if src and dst:
                glossary_lines.append(f"{src} => {dst}")
    glossary_note = ("\n参考术语表（优先遵守）：\n" + "\n".join(glossary_lines)) if glossary_lines else ""

    zh_out = [""] * len(rows)
    for offset in range(0, len(rows), batch_size):
        chunk = rows[offset:offset+batch_size]
        items = [{"id": offset + i + 1, "th": r["th"]} for i, r in enumerate(chunk)]
        user_prompt = (
            "请将以下泰语字幕逐条翻译为简体中文，返回 JSON："
            '{"items":[{"id":1,"zh":"..."}]}。'
            "id 必须与输入完全一致且不得漏条。"
            + glossary_note + "\n输入：\n"
            + json.dumps(items, ensure_ascii=False)
        )
        data = caller([
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ])
        returned = data.get("items")
        if not isinstance(returned, list):
            raise Problem("翻译结果缺少 items 列表")
        by_id = {}
        for item in returned:
            if isinstance(item, dict) and isinstance(item.get("id"), int) and isinstance(item.get("zh"), str):
                by_id[item["id"]] = clean(item["zh"])
        for i in range(len(chunk)):
            cid = offset + i + 1
            if not by_id.get(cid):
                raise Problem(f"翻译结果缺少第 {cid:03} 句中文，已停止")
            zh_out[offset + i] = by_id[cid]

    summary_input = [{"id": i + 1, "th": r["th"], "zh": zh_out[i]} for i, r in enumerate(rows)]
    summary_prompt = (
        "请基于以下泰中对照字幕，用 1–2 句简洁简体中文总结商品核心卖点、价格与优惠条件。"
        "若存在不确定事实请勿编造。仅返回 JSON：{\"summary\":\"...\"}。\n"
        + json.dumps(summary_input, ensure_ascii=False)
    )
    sdata = caller([
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": summary_prompt},
    ])
    summary = clean(sdata.get("summary", "")) if isinstance(sdata, dict) else ""
    return zh_out, summary
