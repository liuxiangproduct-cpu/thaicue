"""Optional local or remote OpenAI-compatible translation and summary adapter.
Zero third-party dependencies. Never logs or stores API keys in config files."""
import csv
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


def local_translator_dir():
    """Return validated local HuggingFace translator model directory if configured."""
    raw = (os.environ.get("THAICUE_LOCAL_TRANSLATOR") or _local_text_setting("local_translator_dir") or "").strip()
    if not raw:
        return None
    p = Path(raw).expanduser()
    if not p.is_absolute() or ".." in p.parts or p.drive.startswith("\\\\"):
        return None
    if any(q.is_symlink() or getattr(q, "is_junction", lambda: False)() for q in (p, *p.parents)):
        return None
    if p.is_dir() and (p / "config.json").is_file():
        return p
    return None


def detect_local_translator_kind(model_dir):
    """Classify a local transformers model directory as 'seq2seq' (e.g. NLLB) or 'causal' (e.g. Qwen/HY-MT)."""
    cfg_path = Path(model_dir) / "config.json"
    try:
        cfg = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
    except (ValueError, OSError):
        raise Problem("本地翻译模型缺少合法的 config.json") from None
    mtype = str(cfg.get("model_type") or "").lower()
    archs = " ".join(str(a) for a in (cfg.get("architectures") or [])).lower()
    if mtype in ("m2m_100", "mbart", "mt5", "t5", "marian", "seamless_m4t", "seamless_m4t_v2") or "seq2seq" in archs or "conditionalgeneration" in archs:
        return "seq2seq"
    return "causal"


BUILTIN_ECOMMERCE_TERMS = (
    ("กันแดด", "防晒霜"),
    ("มอยส์เจอร์ไรเซอร์", "保湿霜"),
    ("เซรั่ม", "精华液"),
    ("คอนซีลเลอร์", "遮瑕膏"),
    ("รองพื้น", "粉底液"),
    ("คุชชั่น", "气垫"),
    ("แป้งพัฟ", "粉饼"),
    ("ลิปสติก", "口红"),
    ("ลิปกลอส", "唇釉"),
    ("บลัชออน", "腮红"),
    ("มาสคาร่า", "睫毛膏"),
    ("คลีนซิ่ง", "卸妆水"),
    ("โฟมล้างหน้า", "洗面奶"),
    ("คุมมัน", "控油"),
    ("กันน้ำ", "防水"),
    ("กันเหงื่อ", "防汗"),
    ("ผิวแพ้ง่าย", "敏感肌"),
    ("ผิวมัน", "油皮"),
    ("ผิวแห้ง", "干皮"),
    ("ผิวผสม", "混合肌"),
    ("รูขุมขน", "毛孔"),
    ("ส่งฟรี", "包邮"),
    ("เก็บเงินปลายทาง", "货到付款"),
    ("ซื้อ 1 แถม 1", "买一送一"),
    ("ซื้อ1แถม1", "买一送一"),
    ("โปรโมชั่น", "优惠活动"),
    ("ปักตะกร้า", "挂小黄车"),
    ("ตะกร้า", "小黄车"),
    ("ไลฟ์สด", "直播间"),
    ("คูปอง", "优惠券"),
    ("จำนวนจำกัด", "限量"),
    ("เฉพาะวันนี้", "仅限今天"),
    ("สีเบอร์", "色号"),
    ("ของแท้", "正品"),
    # Haircare & Personal Care
    ("ดรายแชมพู", "干发喷雾（Dry Shampoo）"),
    ("ไดร์ดแชมพู", "干发喷雾（Dry Shampoo）"),
    ("รายแชมพู", "干发喷雾（Dry Shampoo）"),
    ("แชมพู", "洗发水"),
    ("ครีมนวดผม", "护发素"),
    ("ทรีทเม้นท์", "发膜"),
    ("ออยล์ใส่ผม", "护发精油"),
    ("โคนผม", "发根"),
    ("ปลายผม", "发尾"),
    ("ผมลีบแบน", "头发扁塌"),
    ("เพิ่มวอลลุ่ม", "增加蓬松感"),
    ("ผมร่วง", "掉发"),
    ("รังแค", "头皮屑"),
    ("โลชั่น", "身体乳"),
    ("ครีมอาบน้ำ", "沐浴露"),
    ("สครับผิว", "磨砂膏"),
    ("โรลออน", "止汗露"),
    ("น้ำหอม", "香水"),
    # Skincare & Ingredients
    ("ไนอะซินาไมด์", "烟酰胺"),
    ("ไฮยาลูรอน", "玻尿酸"),
    ("เรตินอล", "视黄醇"),
    ("วิตามินซี", "维C"),
    ("เซราไมด์", "神经酰胺"),
    ("คอลลาเจน", "胶原蛋白"),
    ("ใบบัวบก", "积雪草"),
    ("โทนเนอร์", "爽肤水"),
    ("คลีนซิ่งบาล์ม", "卸妆膏"),
    ("สิวอุดตัน", "闭口粉刺"),
    ("สิวอักเสบ", "炎性痘痘"),
    ("รอยสิว", "痘印"),
    ("ฝ้ากระ", "色斑雀斑"),
    ("ผิวกระจ่างใส", "提亮肤色"),
    ("ไม่อุดตัน", "不闷痘"),
    # Makeup
    ("ไพรเมอร์", "妆前乳"),
    ("แป้งฝุ่น", "散粉"),
    ("แป้งโปร่งแสง", "透明散粉"),
    ("อายแชโดว์", "眼影"),
    ("อายไลเนอร์", "眼线笔"),
    ("ดินสอเขียนคิ้ว", "眉笔"),
    ("ลิปแมท", "哑光口红"),
    ("ลิปทินท์", "唇釉"),
    ("ลิปบาล์ม", "润唇膏"),
    ("คอนทัวร์", "修容"),
    ("ไฮไลท์", "高光"),
    ("สเปรย์ล็อกเมคอัพ", "定妆喷雾"),
    ("ไม่เป็นคราบ", "不卡粉"),
    ("ติดทนนาน", "持妆持久"),
    ("เกลี่ยง่าย", "易推开"),
    ("ไม่ดรอป", "不暗沉"),
    # Thai TikTok E-commerce Spoken Colloquialisms
    ("ตัวนี้", "这款"),
    ("ตัวนั้น", "那款"),
    ("ขวดนี้", "这瓶"),
    ("กระปุกนี้", "这罐"),
    ("หลอดนี้", "这支"),
    ("ซองนี้", "这袋"),
    ("ไม่เวิร์ค", "不好用"),
    ("เวิร์คมาก", "超好用"),
    ("ไม่รอด", "撑不住/翻车"),
    ("รอดมาก", "很稳不翻车"),
    ("เอาจริงนะ", "说真的"),
    ("เอาจริง", "说真的"),
    ("โคตรดี", "超级好用"),
    ("ปังมาก", "超赞"),
    ("จึ้งมาก", "超惊艳"),
    ("โดนป้ายยา", "被种草"),
    ("ป้ายยา", "种草"),
    ("รีฟิล", "替换装"),
    ("ไซส์จริง", "正装"),
    ("ไซส์พกพา", "便携装"),
    ("คุ้มมาก", "超划算"),
    ("กดสั่งเลย", "直接下单"),
    ("กดตะกร้า", "点小黄车"),
    ("จิ้มตะกร้า", "点小黄车"),
    ("หมดไวมาก", "很快售罄"),
    ("ใช้ดีบอกต่อ", "好用才推荐"),
    ("ไม่จกตา", "不踩雷"),
    ("ตรงปก", "实物与宣传一致"),
    ("ฉ่ำมาก", "很水润"),
    ("เนียนมาก", "很服帖细腻"),
)

# High-frequency international & Thai beauty/skincare/haircare/retail brand phonetic mappings.
# Private entries in skills/thaicue/terms.local.csv always take precedence over this built-in table.
BUILTIN_BRAND_TERMS = (
    # Featured Brand
    ("บาย เวโลเมียร์", "by Velomir"),
    ("บายเวโลเมียร์", "by Velomir"),
    ("บาย วาโลเนีย", "by Velomir"),
    ("เวโลเมียร์", "by Velomir"),
    ("วาโลเมียร์", "by Velomir"),
    ("วาโลเนีย", "by Velomir"),
    ("Valonia", "by Velomir"),
    ("Velomir", "by Velomir"),
    # International Skincare, Dermocosmetics & Makeup
    ("ลอรีอัล ปารีส", "L'Oréal Paris"),
    ("ลอรีอัล", "L'Oréal"),
    ("ลาโรช โพเซย์", "La Roche-Posay"),
    ("ลาโรชโพเซย์", "La Roche-Posay"),
    ("ลาโรชโพเซ่", "La Roche-Posay"),
    ("ลาโรช", "La Roche-Posay"),
    ("เซราวี", "CeraVe"),
    ("เซตาฟิล", "Cetaphil"),
    ("ยูเซอริน", "Eucerin"),
    ("ไบโอเดอร์ม่า", "Bioderma"),
    ("ไบโอเดอร์มา", "Bioderma"),
    ("อาเวน", "Avène"),
    ("วิชี่", "Vichy"),
    ("การ์นิเย่", "Garnier"),
    ("การ์นิเยร์", "Garnier"),
    ("นีเวีย", "NIVEA"),
    ("วาสลีน", "Vaseline"),
    ("พอนด์ส", "Pond's"),
    ("พอนส์", "Pond's"),
    ("โอเลย์", "Olay"),
    ("นูโทรจีน่า", "Neutrogena"),
    ("นูโทรจีนา", "Neutrogena"),
    ("เอสเต้ ลอเดอร์", "Estée Lauder"),
    ("เอสเต้ลอเดอร์", "Estée Lauder"),
    ("ลังโคม", "Lancôme"),
    ("คริสเตียน ดิออร์", "Christian Dior"),
    ("ดิออร์", "Dior"),
    ("ชาแนล", "Chanel"),
    ("ชาเนล", "Chanel"),
    ("วายเอสแอล", "YSL"),
    ("อาร์มานี่", "Giorgio Armani"),
    ("เกอร์แลง", "Guerlain"),
    ("จีวองชี่", "Givenchy"),
    ("คลาแรงส์", "Clarins"),
    ("คลีนิกข์", "Clinique"),
    ("คลินิกข์", "Clinique"),
    ("คีลส์", "Kiehl's"),
    ("ลาแมร์", "La Mer"),
    ("ชาร์ลอตต์ ทิลเบอรี่", "Charlotte Tilbury"),
    ("ชาร์ล็อตต์ ทิลเบอรี่", "Charlotte Tilbury"),
    ("นาร์ส", "NARS"),
    ("บ็อบบี้ บราวน์", "Bobbi Brown"),
    ("บ๊อบบี้ บราวน์", "Bobbi Brown"),
    ("เมคอัพ ฟอร์เอเวอร์", "Make Up For Ever"),
    ("เบเนฟิต", "Benefit"),
    ("แรร์ บิวตี้", "Rare Beauty"),
    ("เฟนตี้ บิวตี้", "Fenty Beauty"),
    ("เมย์เบลลีน", "Maybelline"),
    ("เมเบอลีน", "Maybelline"),
    ("เรฟลอน", "Revlon"),
    ("ดิ ออร์ดินารี่", "The Ordinary"),
    ("ดิออร์ดินารี่", "The Ordinary"),
    ("พอลล่าส์ ช้อยส์", "Paula's Choice"),
    ("พอลล่า ช้อยส์", "Paula's Choice"),
    ("เอสเคทู", "SK-II"),
    ("เอสเค ทู", "SK-II"),
    ("ชิเซโด้", "Shiseido"),
    ("ชิเซโด", "Shiseido"),
    ("แอนเนสซ่า", "Anessa"),
    ("อะเนสซ่า", "Anessa"),
    ("บิโอเร", "Bioré"),
    ("ฮาดะ ลาโบะ", "Hada Labo"),
    ("ฮาดะลาโบะ", "Hada Labo"),
    ("เซนกะ", "Senka"),
    ("โคเซ่", "Kosé"),
    ("แคนเมค", "Canmake"),
    ("ชู อูเอมูระ", "Shu Uemura"),
    ("คิวเรล", "Curél"),
    ("ลาเนจ", "Laneige"),
    ("โซลวาซู", "Sulwhasoo"),
    ("อินนิสฟรี", "Innisfree"),
    ("อีทูดี้", "Etude"),
    ("ทรีซีอี", "3CE"),
    ("โรมแอนด์", "Rom&nd"),
    ("รอมแอนด์", "Rom&nd"),
    ("เพอริเพอร่า", "Peripera"),
    ("คลีโอ", "CLIO"),
    ("คอสอาร์เอ็กซ์", "COSRX"),
    ("อานัว", "Anua"),
    ("ทอร์ริเดน", "Torriden"),
    ("สกิน 1004", "SKIN1004"),
    ("บิวตี้ ออฟ โชซอน", "Beauty of Joseon"),
    ("ราวด์ แล็บ", "Round Lab"),
    ("บานิลา โค", "Banila Co"),
    ("เมดิฮีล", "Mediheal"),
    ("สกินทิฟิก", "Skintific"),
    ("สกินทิฟิค", "Skintific"),
    ("แกลดทูโกลว์", "Glad2Glow"),
    ("ดิ ออริจิโนต", "The Originote"),
    # International & Regional Haircare / Personal Care
    ("บาทิสต์", "Batiste"),
    ("บาติสต์", "Batiste"),
    ("เคเรสตาส", "Kérastase"),
    ("เคราสตาส", "Kérastase"),
    ("โอลาเพล็กซ์", "Olaplex"),
    ("แพนทีน", "Pantene"),
    ("โดฟ", "Dove"),
    ("ซันซิลค์", "Sunsilk"),
    ("ซันซิล", "Sunsilk"),
    ("เทรซาเม่", "TRESemmé"),
    ("เฮดแอนด์โชว์เดอร์ส", "Head & Shoulders"),
    ("เฮดแอนด์โชเดอร์", "Head & Shoulders"),
    ("รีจอยส์", "Rejoice"),
    ("เฮอร์บัล เอสเซ้นส์", "Herbal Essences"),
    ("ซึบากิ", "Tsubaki"),
    ("สึบากิ", "Tsubaki"),
    ("มิสอองแซน", "Mise En Scène"),
    ("ล็อกซิทาน", "L'Occitane"),
    ("อเวดา", "Aveda"),
    ("ชวาร์สคอฟ", "Schwarzkopf"),
    ("โลแลน", "Lolane"),
    # Well-Known Thai Beauty, Skincare, Personal Care & Retail Brands
    ("มิสทีน", "Mistine"),
    ("ศรีจันทร์", "Srichand"),
    ("โฟร์ยูทู", "4U2"),
    ("ฟอร์ยูทู", "4U2"),
    ("คิวท์เพรส", "Cute Press"),
    ("คิวท์ เพรส", "Cute Press"),
    ("เคที่ ดอลล์", "Cathy Doll"),
    ("เคที่ดอลล์", "Cathy Doll"),
    ("เบบี้ ไบร์ท", "Baby Bright"),
    ("เบบี้ไบร์ท", "Baby Bright"),
    ("คาร์มาร์ท", "Karmart"),
    ("มิซึมิ", "MizuMi"),
    ("มิซูมิ", "MizuMi"),
    ("อินทูอิท", "In2It"),
    ("บราวอิท", "Browit"),
    ("ฉัตร คอสเมติกส์", "Chat Cosmetics"),
    ("เมลินดา", "Meilinda"),
    ("ชาร์มิส", "Charmiss"),
    ("ลากลาส", "LA GLACE"),
    ("ลา กลาส", "LA GLACE"),
    ("กาล่า คามิลล์", "Gala Camille"),
    ("ทูพี ออริจินอล", "2P Original"),
    ("สมูทโตะ", "Smooto"),
    ("เคลียร์โนส", "Clear Nose"),
    ("เคลียร์ โนส", "Clear Nose"),
    ("แพลนท์เนอรี่", "Plantnery"),
    ("แพลนเนอรี่", "Plantnery"),
    ("เฮอร์ ไฮเนส", "Her Hyness"),
    ("เฮอร์ไฮเนส", "Her Hyness"),
    ("อิงกุ", "INGU"),
    ("กราวิช", "Gravich"),
    ("โมเลกุลโลจี้", "Moleculogy"),
    ("โมเลคูโลจี้", "Moleculogy"),
    ("จุฬาเฮิร์บ", "Jula's Herb"),
    ("สเนลไวท์", "SnailWhite"),
    ("สมูทอี", "Smooth E"),
    ("สมูท อี", "Smooth E"),
    ("โปรวาเมด", "Provamed"),
    ("เบบี้มายด์", "Babi Mild"),
    ("ซิตร้า", "Citra"),
    ("เขาค้อทะเลภู", "Khaokho Talaypu"),
    ("อภัยภูเบศร", "Abhaibhubejhr"),
    ("โอเรียนทอล พริ้นเซส", "Oriental Princess"),
    ("บิวตี้ บุฟเฟต์", "Beauty Buffet"),
    ("ปัญญ์ปุริ", "PAÑPURI"),
    ("เยอพอล", "Yerpall"),
    ("สุภาภรณ์", "Supaporn"),
    ("โรจูคิส", "Rojukiss"),
    ("บีเค แอคเน่", "BK Acne"),
    ("มิลเล่", "Mille"),
    ("รัน คอสเมติก", "RAN Cosmetic"),
    ("ซุปเปอร์มัม", "Supermom"),
    ("โอดีบีโอ", "odbo"),
    ("ซีเวนน่า", "Sivanna"),
    ("วัตสัน", "Watsons"),
    ("อีฟแอนด์บอย", "EVEANDBOY"),
    ("บิวเทรี่ยม", "BEAUTRIUM"),
    ("คอนวี่", "Konvy"),
    ("บู๊ทส์", "Boots"),
)


def load_local_terms():
    """Load built-in featured brand terms plus optional per-install glossary (skills/thaicue/terms.local.csv)."""
    entries = [
        {
            "原词": "by Velomir",
            "别名": "วาโลเนีย|วาโลเมียร์|เวโลเมียร์|บาย เวโลเมียร์|บายเวโลเมียร์|บาย วาโลเนีย|Valonia|Velomir",
            "中文译名": "by Velomir",
        },
    ]
    path = Path(__file__).resolve().parent.parent / "terms.local.csv"
    if not path.is_file() or path.is_symlink():
        return entries
    try:
        with path.open(encoding="utf-8-sig", newline="") as f:
            return list(csv.DictReader(f)) + entries
    except OSError:
        return entries


def build_hymt_prompt(source_text, context_lines=None, terms=None, direction="th2zh"):
    """Build official HY-MT1.5 ZH<=>TH prompt with optional context and matched terminology."""
    src = clean(source_text or "")
    src_low = src.lower()
    matched = []
    seen = set()
    combined_terms = list(terms or []) + load_local_terms()
    if direction == "zh2th":
        for entry in combined_terms:
            canonical = clean(entry.get("原词", ""))
            zh_name = clean(entry.get("中文译名", ""))
            if not (canonical and zh_name):
                continue
            for cand in (zh_name, canonical):
                key = cand.lower()
                if key and key in src_low and key not in seen:
                    seen.add(key)
                    matched.append((cand, canonical))
        for th_term, zh_term in (*BUILTIN_BRAND_TERMS, *BUILTIN_ECOMMERCE_TERMS):
            key = zh_term.lower()
            if key and key in src_low and key not in seen:
                seen.add(key)
                # Keep English/Latin brand names unchanged; map Chinese terms to Thai.
                target = zh_term if all(ord(c) < 128 for c in zh_term) else th_term
                matched.append((zh_term, target))
        target_lang = "泰语"
    else:
        for entry in combined_terms:
            canonical = clean(entry.get("原词", ""))
            target = clean(entry.get("中文译名", ""))
            if not target:
                continue
            aliases = [clean(a) for a in str(entry.get("别名", "")).split("|") if clean(a)]
            candidates = ([canonical] if canonical else []) + aliases
            for cand in candidates:
                key = cand.lower()
                if key and key in src_low and key not in seen:
                    seen.add(key)
                    matched.append((cand, target))
        for s, t in (*BUILTIN_BRAND_TERMS, *BUILTIN_ECOMMERCE_TERMS):
            key = s.lower()
            if key in src_low and key not in seen:
                seen.add(key)
                matched.append((s, t))
        target_lang = "中文"
    term_block = ""
    if matched:
        term_lines = "\n".join(f"{s} 翻译成 {t}" for s, t in matched[:10])
        term_block = f"参考下面的翻译：\n{term_lines}\n\n"
    ctx = [clean(c) for c in (context_lines or []) if clean(c)][-3:]
    if ctx:
        ctx_text = "\n".join(ctx)
        return (
            f"{term_block}{ctx_text}\n"
            f"参考上面的信息，把下面的文本翻译成{target_lang}，注意不需要翻译上文，也不要额外解释：\n{src}"
        )
    return (
        f"{term_block}将以下文本翻译为{target_lang}，注意只需要输出翻译后的结果，不要额外解释：\n\n{src}"
    )


class LocalTransformersTranslator:
    """Offline in-process Thai->Simplified Chinese translator using local PyTorch + transformers.
    No Ollama or external server required."""

    def __init__(self, model_dir):
        self.model_dir = Path(model_dir).resolve()
        self.kind = detect_local_translator_kind(self.model_dir)
        self.is_hymt = self._detect_hymt()
        self._loaded = False
        self._tokenizer = None
        self._model = None
        self._device = None
        self._dtype = None

    def _detect_hymt(self):
        try:
            cfg = json.loads((self.model_dir / "config.json").read_text(encoding="utf-8-sig"))
            mtype = str(cfg.get("model_type") or "").lower()
        except (ValueError, OSError):
            mtype = ""
        return "hunyuan" in mtype or "hy-mt" in self.model_dir.name.lower()

    def _ensure_loaded(self):
        if self._loaded:
            return
        os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1")
        import torch
        from transformers import AutoModelForCausalLM, AutoModelForSeq2SeqLM, AutoTokenizer
        if torch.cuda.is_available():
            bf16_ok = hasattr(torch.cuda, "is_bf16_supported") and torch.cuda.is_bf16_supported()
            device, dtype = "cuda", (torch.bfloat16 if bf16_ok else torch.float16)
        elif getattr(getattr(torch, "backends", None), "mps", None) is not None and torch.backends.mps.is_available():
            device, dtype = "mps", torch.float32
        else:
            device, dtype = "cpu", torch.float32
        self._tokenizer = AutoTokenizer.from_pretrained(self.model_dir, local_files_only=True)
        cls = AutoModelForSeq2SeqLM if self.kind == "seq2seq" else AutoModelForCausalLM
        self._model = cls.from_pretrained(
            self.model_dir, local_files_only=True, dtype=dtype
        ).eval().to(device)
        self._device = device
        self._dtype = dtype
        self._loaded = True

    def translate_texts(self, texts, terms=None, context_lines=None):
        if not texts:
            return []
        self._ensure_loaded()
        import torch
        if self.kind == "seq2seq":
            if hasattr(self._tokenizer, "src_lang"):
                self._tokenizer.src_lang = "tha_Thai"
            bos_id = self._tokenizer.convert_tokens_to_ids("zho_Hans")
            if bos_id is None or bos_id == getattr(self._tokenizer, "unk_token_id", -1):
                bos_id = None
            out = []
            with torch.inference_mode():
                for text in texts:
                    inputs = self._tokenizer(text, return_tensors="pt", truncation=True, max_length=256).to(self._device)
                    kwargs = {"max_new_tokens": 256, "num_beams": 2}
                    if bos_id is not None:
                        kwargs["forced_bos_token_id"] = bos_id
                    gen = self._model.generate(**inputs, **kwargs)
                    out.append(clean(self._tokenizer.batch_decode(gen, skip_special_tokens=True)[0]))
            return out

        glossary_note = ""
        if terms and not self.is_hymt:
            pairs = [f"{clean(e.get('原词', ''))}=>{clean(e.get('中文译名', ''))}"
                     for e in terms if clean(e.get("原词", "")) and clean(e.get("中文译名", ""))]
            if pairs:
                glossary_note = " 术语参考：" + "；".join(pairs[:20])
        out = []
        rolling_ctx = [clean(c) for c in (context_lines or []) if clean(c)][-3:]
        pad_id = (
            self._tokenizer.pad_token_id
            if self._tokenizer.pad_token_id is not None
            else self._tokenizer.eos_token_id
        )
        with torch.inference_mode():
            for text in texts:
                if self.is_hymt:
                    prompt = build_hymt_prompt(text, context_lines=rolling_ctx, terms=terms)
                    if hasattr(self._tokenizer, "apply_chat_template"):
                        rendered = self._tokenizer.apply_chat_template(
                            [{"role": "user", "content": prompt}],
                            tokenize=False, add_generation_prompt=False,
                        )
                    else:
                        rendered = prompt + "\n"
                else:
                    ctx_prefix = ("前文参考：" + " ".join(rolling_ctx) + "\n") if rolling_ctx else ""
                    prompt = (
                        ctx_prefix
                        + "将以下泰语电商口播翻译为自然准确的简体中文，严格保留数字、价格、色号、买赠和限时信息，只输出译文："
                        + glossary_note + "\n" + text
                    )
                    if hasattr(self._tokenizer, "apply_chat_template"):
                        rendered = self._tokenizer.apply_chat_template(
                            [{"role": "user", "content": prompt}],
                            tokenize=False, add_generation_prompt=True,
                        )
                    else:
                        rendered = prompt + "\n中文："
                inputs = self._tokenizer(rendered, return_tensors="pt", return_token_type_ids=False)
                inputs.pop("token_type_ids", None)
                inputs = inputs.to(self._device)
                gen_kwargs = {
                    "max_new_tokens": 192,
                    "do_sample": False,
                    "pad_token_id": pad_id,
                }
                if self.is_hymt:
                    gen_kwargs["repetition_penalty"] = 1.05
                gen = self._model.generate(**inputs, **gen_kwargs)
                new_tokens = gen[0][inputs["input_ids"].shape[1]:]
                zh = clean(self._tokenizer.decode(new_tokens, skip_special_tokens=True))
                out.append(zh)
                if clean(text):
                    rolling_ctx = (rolling_ctx + [clean(text)])[-3:]
        return out


def translation_backend():
    url, model, _ = llm_config()
    if url and model:
        try:
            kind, _ = classify_endpoint(url)
            return kind
        except Problem:
            return None
    if local_translator_dir() is not None:
        return "local-model"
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


def discover_local_ollama(timeout=1.5, base_url="http://127.0.0.1:11434"):
    """Auto-detect a locally running Ollama instance on loopback without any network access."""
    req = Request(base_url.rstrip("/") + "/api/tags", method="GET")
    try:
        with urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except (HTTPError, URLError, TimeoutError, ValueError, OSError):
        return None, None
    models = [m.get("name", "").strip() for m in (data.get("models") or [])
              if isinstance(m, dict) and m.get("name")]
    if not models:
        return None, None
    # Prefer compact multilingual models strong at Thai->Chinese e-commerce translation.
    preferred = ("qwen2.5:7b", "qwen2.5:3b", "qwen2.5", "qwen3", "qwen", "gemma3", "gemma2", "llama3")
    for prefix in preferred:
        for name in models:
            if name.lower().startswith(prefix):
                return base_url.rstrip("/") + "/v1", name
    return base_url.rstrip("/") + "/v1", models[0]


def translate_rows(rows, allow_network=False, terms=None, batch_size=25, caller=None, generate_summary=True):
    """Translate rows into Simplified Chinese and generate a concise summary.
    Returns (zh_list, summary_str)."""
    if caller is None and translation_backend() == "local-model":
        engine = LocalTransformersTranslator(local_translator_dir())
        zh_out = engine.translate_texts([r["th"] for r in rows], terms=terms)
        return zh_out, ""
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

    if not generate_summary:
        return zh_out, ""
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
