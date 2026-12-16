"""Synthetic outputs at the recognizer and translation boundaries. No recorded speech."""
from cues import bind, glossary, parse
from media import aligned_cues

LINES = [
    (9000,12000,"นี่คือเซรั่มจาก Mali Lab","这是 Mali Lab 的精华液。","介绍 Mali Lab 精华液。"),
    (12400,15200,"วันนี้เหลือแค่ร้อยเก้าสิบเก้าบาท","今天只要 199 泰铢。","今日售价 199 泰铢。"),
    (15600,18000,"ราคานี้ยังไม่รวมค่าส่งนะคะ","这个价格还不含运费。","运费另计。"),
    (18400,22000,"มี Vitamin C 10% ขนาด 30 mL","含 10% 维生素 C，容量 30 mL。","提到浓度 10% 和容量 30 mL。"),
    (22500,25500,"ซื้อสองชิ้นถึงจะส่งฟรี","买两件才包邮。","两件才包邮。"),
]
SIDE = """WEBVTT

00:00:11.000 --> 00:00:14.000
นี่คือเซรั่มจาก Mali Lab

00:00:14.400 --> 00:00:17.200
วันนี้เหลือแค่ 299 บาท

00:00:17.600 --> 00:00:20.000
ราคานี้ยังไม่รวมค่าส่งนะคะ

00:00:20.400 --> 00:00:24.000
มี Vitamin C 10% ขนาด 30 mL

00:00:24.500 --> 00:00:27.500
ซื้อสองชิ้นถึงจะส่งฟรี
"""


def demo():
    rows = []
    for start,end,text,zh,point in LINES:
        # Synthetic, ordered VISAI-shaped observations. Never used on real media.
        t = (end-start)/1000/len(text)
        chars = [dict(index=i, char=c, start=i*t, end=(i+1)*t, aligned=True)
                 for i,c in enumerate(text)]
        r, = aligned_cues(text, chars, start, end-start, start, end)
        r.update(zh=zh, point=point, source="模拟听写")
        rows.append(r)
    extra = bind(rows, parse(SIDE), "模拟字幕")
    glossary(rows,[{"原词":"Mali Lab","中文译名":"Mali Lab"},{"原词":"Vitamin C","中文译名":"维生素 C"}])
    return dict(rows=rows, extras=extra, duration=26000, mode="demo",
                label="模拟样例 · 未运行模型", warnings=["虚构电商口播，模拟时间与译文，仅用于验证文件和校对流程。"],
                summary="口播介绍 Mali Lab 精华液，今日售价 199 泰铢，单件另计运费，两件才包邮。")
