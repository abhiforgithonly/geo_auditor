"""Pure parsing helpers. No network, no scoring — just turning HTML into the
facts the analyzers reason about."""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any, Iterable

from bs4 import BeautifulSoup

BOILERPLATE_TAGS = ["script", "style", "noscript", "svg", "template", "iframe"]
CHROME_TAGS = ["nav", "header", "footer", "aside", "form"]


def clean_text(soup: BeautifulSoup, drop_chrome: bool = False) -> str:
    s = BeautifulSoup(str(soup), "lxml")
    for t in s(BOILERPLATE_TAGS + (CHROME_TAGS if drop_chrome else [])):
        t.decompose()
    return re.sub(r"\s+", " ", s.get_text(" ")).strip()


def main_text(page) -> str:
    """Body text with site chrome removed, preferring <main>/<article>."""
    node = page.soup.select_one("main, article, [role=main], #content, .content") or page.soup
    txt = clean_text(node, drop_chrome=True)
    return txt if len(txt.split()) > 60 else clean_text(page.soup, drop_chrome=True)


def word_count(text: str) -> int:
    return len(re.findall(r"[A-Za-z0-9']+", text or ""))


def headings(page) -> list[dict]:
    out = []
    for h in page.soup.select("h1,h2,h3,h4"):
        t = re.sub(r"\s+", " ", h.get_text(" ")).strip()
        if t:
            out.append({"level": int(h.name[1]), "text": t, "el": h})
    return out


def heading_answer_pairs(page, max_gap_words: int = 60) -> list[dict]:
    """For each heading, the text that immediately follows it. This is the unit
    an AI retriever actually lifts, so it is the unit we grade."""
    pairs = []
    for h in headings(page):
        buf, el, linked, total = [], h["el"], 0, 0
        for sib in el.next_siblings:
            if getattr(sib, "name", None) in ("h1", "h2", "h3", "h4"):
                break
            if getattr(sib, "name", None) in BOILERPLATE_TAGS:
                continue
            txt = getattr(sib, "get_text", lambda *_: str(sib))(" ")
            txt = re.sub(r"\s+", " ", txt).strip()
            if txt:
                buf.append(txt)
                total += word_count(txt)
                if hasattr(sib, "select"):
                    linked += sum(word_count(a.get_text(" ")) for a in sib.select("a"))
            if word_count(" ".join(buf)) > max_gap_words * 3:
                break
        body = " ".join(buf).strip()
        pairs.append({"heading": h["text"], "level": h["level"], "body": body,
                      "words": word_count(body),
                      "link_density": (linked / total) if total else 1.0,
                      "first_sentence": first_sentence(body)})
    return pairs


def first_sentence(text: str) -> str:
    m = re.split(r"(?<=[.!?])\s+", (text or "").strip())
    return m[0][:320] if m and m[0] else ""


QUESTION_RE = re.compile(
    r"^(how|what|why|when|where|who|which|can|do|does|is|are|should|will)\b|\?$", re.I)


def is_question_shaped(heading: str) -> bool:
    return bool(QUESTION_RE.search(heading.strip()))


def jsonld_nodes(page) -> list[dict]:
    nodes: list[dict] = []
    for blob in page.soup.select('script[type="application/ld+json"]'):
        raw = blob.string or blob.get_text() or ""
        try:
            data = json.loads(raw)
        except Exception:                              # noqa: BLE001
            try:
                data = json.loads(re.sub(r",\s*([}\]])", r"\1", raw))
            except Exception:                          # noqa: BLE001
                continue
        stack = [data]
        while stack:
            cur = stack.pop()
            if isinstance(cur, list):
                stack.extend(cur)
            elif isinstance(cur, dict):
                nodes.append(cur)
                if "@graph" in cur:
                    stack.append(cur["@graph"])
    return nodes


def schema_types(nodes: Iterable[dict]) -> set[str]:
    out: set[str] = set()
    for n in nodes:
        t = n.get("@type")
        if isinstance(t, str):
            out.add(t)
        elif isinstance(t, list):
            out.update(str(x) for x in t)
    return out


def node_of_type(nodes: Iterable[dict], *wanted: str) -> dict | None:
    for n in nodes:
        t = n.get("@type")
        types = [t] if isinstance(t, str) else list(t or [])
        if any(w.lower() in str(x).lower() for x in types for w in wanted):
            return n
    return None


def meta(page, name: str, prop: bool = False) -> str:
    sel = f'meta[property="{name}"]' if prop else f'meta[name="{name}"]'
    el = page.soup.select_one(sel)
    return (el.get("content") or "").strip() if el else ""


def script_ratio(html: str) -> float:
    if not html:
        return 0.0
    scripts = sum(len(m) for m in re.findall(r"<script\b.*?</script>", html, re.S | re.I))
    return round(scripts / max(len(html), 1), 3)


SPA_MARKERS = [
    (r'<div[^>]+id=["\'](root|app|__next|__nuxt|q-app)["\']', "empty app container"),
    (r"window\.__NUXT__|__NEXT_DATA__", "client-side framework payload"),
    (r"ng-version=", "Angular app shell"),
]


def spa_signals(html: str) -> list[str]:
    return [label for pat, label in SPA_MARKERS if re.search(pat, html or "", re.I)]


DATE_PATTERNS = [
    r"\b(20[12]\d)-(\d{2})-(\d{2})\b",
    r"\b(\d{1,2})\s+(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+(20[12]\d)\b",
    r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+(\d{1,2}),?\s+(20[12]\d)\b",
]
MONTHS = {m: i + 1 for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])}


def find_dates(text: str) -> list[datetime]:
    out = []
    for pat in DATE_PATTERNS:
        for m in re.finditer(pat, text or "", re.I):
            g = m.groups()
            try:
                if pat is DATE_PATTERNS[0]:
                    dt = datetime(int(g[0]), int(g[1]), int(g[2]))
                elif pat is DATE_PATTERNS[1]:
                    dt = datetime(int(g[2]), MONTHS[g[1][:3].lower()], int(g[0]))
                else:
                    dt = datetime(int(g[2]), MONTHS[g[0][:3].lower()], int(g[1]))
                if 2015 <= dt.year <= datetime.now().year + 1:
                    out.append(dt.replace(tzinfo=timezone.utc))
            except Exception:                          # noqa: BLE001
                continue
    return out


def newest_date(page) -> datetime | None:
    cands: list[datetime] = []
    for node in jsonld_nodes(page):
        for key in ("dateModified", "datePublished", "uploadDate"):
            if node.get(key):
                cands += find_dates(str(node[key]))
    for name in ("article:modified_time", "article:published_time"):
        el = page.soup.select_one(f'meta[property="{name}"]')
        if el and el.get("content"):
            cands += find_dates(el["content"])
    for t in page.soup.select("time"):
        cands += find_dates(t.get("datetime") or t.get_text(" "))
    cands += find_dates(main_text(page)[:4000])
    return max(cands) if cands else None


def extractables(page) -> dict[str, int]:
    """Structures AI retrievers lift cleanly."""
    return {
        "lists": len(page.soup.select("ul li, ol li")),
        "tables": len(page.soup.select("table")),
        "definition_lists": len(page.soup.select("dl")),
        "numbers_with_units": len(re.findall(
            r"\b\d[\d,.]*\s?(%|percent|hours?|days?|weeks?|years?|users?|customers?|"
            r"[₹$€£]\s?\d|kg|km|mins?|minutes?)\b", main_text(page), re.I)),
        "currency": len(re.findall(r"[₹$€£]\s?\d[\d,.]*", main_text(page))),
    }


def internal_links(page, domain: str) -> list[str]:
    out = []
    for a in page.soup.select("a[href]"):
        href = a["href"]
        if href.startswith("/") or domain in href:
            out.append(href)
    return out


def external_links(page, domain: str) -> list[tuple[str, str]]:
    out = []
    for a in page.soup.select("a[href^=http]"):
        href = a["href"]
        if domain not in href:
            out.append((re.sub(r"\s+", " ", a.get_text(" ")).strip()[:80], href))
    return out


def trim(text: str, n: int = 220) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    return text if len(text) <= n else text[: n - 1] + "…"


def pct(part: float, whole: float) -> float:
    return 0.0 if not whole else round(part / whole, 3)


def as_snippet(obj: Any) -> str:
    return json.dumps(obj, indent=2, ensure_ascii=False)
