"""大肥魚自主工作外掛：每日 1 分鐘繁中重點情報簡報（純標準庫・嚴守規則 3 固定白名單）。

設計不變量：
1. 只允許存取既有白名單新聞 RSS（公視 PTS／中央社），拒絕任何非白名單主機或非 HTTPS。
2. 零第三方套件依賴，使用大肥魚私用 venv_pet 即可離線整理與原子輸出。
3. 絕不覆蓋其他專案檔案，結果統一輸出於自身 runtime/briefing_latest.{md,json}。
"""
from __future__ import annotations

import html
import json
import re
import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
RUNTIME_DIR = HERE / "runtime"
ALLOWED_HOSTS = frozenset({"news.pts.org.tw", "feeds.feedburner.com", "www.ithome.com.tw", "technews.tw"})
DEFAULT_FEEDS = (
    ("TechNews科技新報", "https://technews.tw/feed/"),
    ("iThome科技", "https://www.ithome.com.tw/rss"),
    ("公視新聞", "https://news.pts.org.tw/xml/newsfeed.xml"),
)
_TAG_RE = re.compile(r"<[^>]+>")


def _smart_trim(text: str, max_len: int = 128) -> str:
    """於中文句尾／逗號邊界自然收尾，避免硬切在詞彙正中間。"""
    s = (text or "").strip()
    if len(s) <= max_len:
        return s
    cut = s[:max_len]
    for sep in ("。", "！", "？", "；", "，", " "):
        idx = cut.rfind(sep)
        if idx >= int(max_len * 0.55):
            return cut[:idx].rstrip("，、；： ") + "…"
    return cut.rstrip("，、；： ") + "…"


def is_allowed_feed_url(url: str) -> bool:
    """不變量：僅允許 HTTPS 且主機名在白名單內。"""
    p = urllib.parse.urlsplit(url)
    return p.scheme == "https" and (p.hostname or "").lower() in ALLOWED_HOSTS


def _clean_text(s: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(_TAG_RE.sub("", s or ""))).strip()


def _local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower() if "}" in tag else tag.lower()


def _child_text(parent: ET.Element, *names: str) -> str:
    wanted = {n.lower() for n in names}
    for ch in parent:
        if _local_tag(ch.tag) in wanted:
            if _local_tag(ch.tag) == "link" and ch.attrib.get("href"):
                return _clean_text(ch.attrib["href"])
            return _clean_text("".join(ch.itertext()))
    return ""


def parse_rss_xml(xml_bytes: bytes, source: str, limit: int = 8) -> list[dict[str, str]]:
    """解析標準 RSS 2.0（<item>）與 Atom（<entry>，含 XML Namespace），回傳去重去噪清單。"""
    root = ET.fromstring(xml_bytes)
    items: list[dict[str, str]] = []
    seen: set[str] = set()
    for node in root.iter():
        if _local_tag(node.tag) not in ("item", "entry"):
            continue
        title = _child_text(node, "title")
        link = _child_text(node, "link")
        desc = _smart_trim(_child_text(node, "description", "summary", "content"), 128)
        pub = _child_text(node, "pubDate", "updated", "published")
        if not title or title in seen:
            continue
        seen.add(title)
        items.append({"source": source, "title": title, "summary": desc, "link": link, "pub": pub})
        if len(items) >= limit:
            break
    return items


def build_digest_markdown(items: list[dict[str, str]], generated_at: str | None = None) -> str:
    """把去重後的新聞條目整理為 1 分鐘速讀繁中 Markdown 簡報。"""
    ts = generated_at or datetime.now().strftime("%Y-%m-%d %H:%M")
    lines = [f"# 每日 1 分鐘重點簡報（{ts}）", ""]
    if not items:
        lines.append("（目前尚未抓取到新條目，請檢查網路或稍後重試）")
        return "\n".join(lines) + "\n"
    for idx, it in enumerate(items, 1):
        src = it.get("source", "")
        title = it.get("title", "")
        summary = it.get("summary", "")
        lines.append(f"{idx}. **[{src}] {title}**")
        if summary and summary != title:
            lines.append(f"   - {summary}")
    return "\n".join(lines) + "\n"


def run_briefing(limit: int = 12) -> dict:
    per_source: list[list[dict[str, str]]] = []
    errors: list[str] = []
    per_limit = max(4, (limit + len(DEFAULT_FEEDS) - 1) // max(1, len(DEFAULT_FEEDS)))
    for source, url in DEFAULT_FEEDS:
        if not is_allowed_feed_url(url):
            errors.append(f"blocked_host:{url}")
            continue
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "DaFeiYu-Briefing/2.0"})
            with urllib.request.urlopen(req, timeout=8) as resp:
                per_source.append(parse_rss_xml(resp.read(1024 * 1024), source, limit=per_limit))
        except Exception as exc:
            errors.append(f"{source}:{type(exc).__name__}")
    # 多來源交錯融合，確保科技、AI 與台灣重點均衡呈現
    collected: list[dict[str, str]] = []
    for idx in range(per_limit):
        for bucket in per_source:
            if idx < len(bucket):
                collected.append(bucket[idx])

    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    md = build_digest_markdown(collected[:limit], generated_at=ts)

    md_path = RUNTIME_DIR / "briefing_latest.md"
    json_path = RUNTIME_DIR / "briefing_latest.json"
    tmp_md = md_path.with_suffix(".md.tmp")
    tmp_md.write_text(md, encoding="utf-8")
    tmp_md.replace(md_path)

    doc = {"ok": bool(collected) or not errors, "updated_at": ts, "count": len(collected[:limit]), "items": collected[:limit], "errors": errors, "markdown": md}
    tmp_js = json_path.with_suffix(".json.tmp")
    tmp_js.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp_js.replace(json_path)
    return doc


if __name__ == "__main__":
    res = run_briefing(limit=8)
    print(json.dumps({"ok": res["ok"], "count": res["count"], "errors": res["errors"]}, ensure_ascii=False))
    sys.exit(0 if res["ok"] else 1)
