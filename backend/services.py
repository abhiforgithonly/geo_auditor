"""I/O layer: HTTP, page discovery, LLM providers, the live AI-engine probe,
and PDF rendering. Analyzers stay pure — they only read Page objects."""
from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime
import re
import urllib.robotparser as robotparser
from dataclasses import dataclass, field
from html import escape
from typing import Any, Optional
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

import config


# ============================================================== page objects
@dataclass
class Page:
    url: str
    final_url: str = ""
    status: int = 0
    html: str = ""
    ok: bool = False
    error: str = ""
    redirects: list[str] = field(default_factory=list)
    elapsed_ms: int = 0
    content_type: str = ""
    role: str = "page"          # home | about | pricing | faq | article | page

    _soup: Optional[BeautifulSoup] = None

    @property
    def soup(self) -> BeautifulSoup:
        if self._soup is None:
            self._soup = BeautifulSoup(self.html or "", "lxml")
        return self._soup

    @property
    def path(self) -> str:
        return urlparse(self.final_url or self.url).path or "/"


@dataclass
class SiteBundle:
    input_url: str
    origin: str
    domain: str
    home: Page
    pages: list[Page]
    robots_txt: str = ""
    robots_status: int = 0
    llms_txt: str = ""
    llms_txt_status: int = 0
    sitemap_urls: list[str] = field(default_factory=list)
    sitemap_status: int = 0
    ua_probe: dict[str, dict] = field(default_factory=dict)   # crawler UA -> result
    business_name: str = ""


def normalise_url(raw: str) -> str:
    raw = (raw or "").strip()
    if not raw:
        raise ValueError("Enter a website address, for example example.com")
    if not raw.startswith(("http://", "https://")):
        raw = "https://" + raw
    p = urlparse(raw)
    if not p.netloc or "." not in p.netloc:
        raise ValueError(f"'{raw}' does not look like a website address")
    return raw.rstrip("/") if p.path in ("", "/") else raw


# ============================================================== fetching
class Fetcher:
    def __init__(self):
        self.client = httpx.AsyncClient(
            timeout=config.HTTP_TIMEOUT, follow_redirects=True,
            headers={"User-Agent": config.USER_AGENT_BROWSER,
                     "Accept": "text/html,application/xhtml+xml,*/*"},
            verify=False,
        )
        self.sem = asyncio.Semaphore(config.MAX_CONCURRENCY)

    async def aclose(self):
        await self.client.aclose()

    async def get(self, url: str, ua: Optional[str] = None) -> Page:
        page = Page(url=url)
        headers = {"User-Agent": ua} if ua else None
        async with self.sem:
            try:
                r = await self.client.get(url, headers=headers)
                page.status = r.status_code
                page.final_url = str(r.url)
                page.redirects = [str(h.url) for h in r.history]
                page.elapsed_ms = int(r.elapsed.total_seconds() * 1000)
                page.content_type = r.headers.get("content-type", "")
                ct = page.content_type.lower()
                if not ct or any(k in ct for k in ("html", "xml", "text/", "json")):
                    page.html = r.text
                page.ok = r.status_code < 400
            except Exception as e:                    # noqa: BLE001
                page.error = f"{type(e).__name__}: {e}"
        return page

    async def head_status(self, url: str, ua: str) -> dict:
        try:
            r = await self.client.get(url, headers={"User-Agent": ua})
            return {"status": r.status_code, "bytes": len(r.content),
                    "server": r.headers.get("server", ""), "error": ""}
        except Exception as e:                        # noqa: BLE001
            return {"status": 0, "bytes": 0, "server": "", "error": str(e)[:120]}


# ============================================================== discovery
async def collect_site(url: str, progress=lambda *_: None) -> SiteBundle:
    url = normalise_url(url)
    origin = "{0.scheme}://{0.netloc}".format(urlparse(url))
    domain = urlparse(url).netloc.replace("www.", "")
    f = Fetcher()
    try:
        progress("Fetching the homepage")
        home = await f.get(url)
        home.role = "home"
        if not home.ok and not home.html:
            raise RuntimeError(
                f"Could not load {url} ({home.error or 'HTTP ' + str(home.status)}). "
                "Check the address, or the site may be blocking automated visitors entirely."
            )

        progress("Reading robots.txt, llms.txt and the sitemap")
        robots_p, llms_p = await asyncio.gather(
            f.get(urljoin(origin + "/", "robots.txt")),
            f.get(urljoin(origin + "/", "llms.txt")),
        )
        robots_txt = robots_p.html if robots_p.ok and "html" not in robots_p.content_type else ""
        llms_txt = llms_p.html if llms_p.ok and "<html" not in (llms_p.html or "")[:400].lower() else ""

        progress("Testing whether AI crawlers are let in")
        ua_probe = {}
        results = await asyncio.gather(*[f.head_status(url, ua) for ua in config.BLOCK_TEST_AGENTS])
        for ua, res in zip(config.BLOCK_TEST_AGENTS, results):
            ua_probe[ua] = res

        sitemap_urls, sm_status = await _sitemap_urls(f, origin, robots_txt)
        candidates = _pick_pages(origin, home, sitemap_urls)
        progress(f"Reading {len(candidates)} more pages")
        others = await asyncio.gather(*[f.get(u) for u in candidates])
        # Different candidate URLs can redirect to the same page (or differ only by
        # a fragment). Counting one page twice skews every ratio in the report.
        pages, seen_final = [home], {(home.final_url or home.url).split("#")[0].rstrip("/")}
        for pg in others:
            if not (pg.ok and pg.html):
                continue
            key = (pg.final_url or pg.url).split("#")[0].rstrip("/")
            if key in seen_final:
                continue
            seen_final.add(key)
            pages.append(pg)
        for p in pages[1:]:
            p.role = _role_for(p.path)

        return SiteBundle(
            input_url=url, origin=origin, domain=domain, home=home, pages=pages,
            robots_txt=robots_txt, robots_status=robots_p.status,
            llms_txt=llms_txt, llms_txt_status=llms_p.status,
            sitemap_urls=sitemap_urls, sitemap_status=sm_status, ua_probe=ua_probe,
            business_name=_guess_name(home, domain),
        )
    finally:
        await f.aclose()


async def _sitemap_urls(f: Fetcher, origin: str, robots_txt: str) -> tuple[list[str], int]:
    locs = re.findall(r"(?im)^\s*sitemap:\s*(\S+)", robots_txt or "")
    locs = locs or [urljoin(origin + "/", "sitemap.xml")]
    urls: list[str] = []
    status = 0
    for loc in locs[:2]:
        p = await f.get(loc)
        status = p.status or status
        if not p.ok:
            continue
        found = [urljoin(loc, u) for u in
                 re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", p.html or "", re.I)]
        # one level of sitemap-index expansion
        if found and found[0].endswith(".xml") and "sitemap" in found[0].lower():
            for child in found[:2]:
                cp = await f.get(child)
                if cp.ok:
                    urls += [urljoin(child, u) for u in
                             re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", cp.html or "", re.I)]
        else:
            urls += found
    return urls[:400], status


def _pick_pages(origin: str, home: Page, sitemap_urls: list[str]) -> list[str]:
    # sitemaps legitimately contain relative paths; resolve them against the origin
    pool: list[str] = [urljoin(origin + "/", u) for u in sitemap_urls]
    for a in home.soup.select("a[href]"):
        u = urljoin(home.final_url or home.url, a["href"]).split("#")[0]
        if urlparse(u).netloc == urlparse(origin).netloc:
            pool.append(u)
    seen, ranked = set(), []
    for u in pool:
        u = u.rstrip("/")
        if u in seen or u == (home.final_url or home.url).rstrip("/"):
            continue
        if re.search(r"\.(pdf|jpg|png|svg|zip|mp4|css|js)$", u, re.I):
            continue
        seen.add(u)
        path = urlparse(u).path.lower()
        depth = path.strip("/").count("/")
        hint = next((i for i, h in enumerate(config.PRIORITY_PATH_HINTS) if h in path), 99)
        ranked.append((hint, depth, len(u), u))
    ranked.sort()
    return [u for *_, u in ranked[: config.MAX_PAGES - 1]]


def _role_for(path: str) -> str:
    p = path.lower()
    for key in ("about", "pricing", "faq", "contact", "blog", "team"):
        if key in p:
            return key
    if p.strip("/").count("/") >= 1:
        return "article"
    return "page"


def _guess_name(home: Page, domain: str) -> str:
    for sel, attr in (('meta[property="og:site_name"]', "content"),
                      ('meta[name="application-name"]', "content")):
        el = home.soup.select_one(sel)
        if el and el.get(attr):
            return el[attr].strip()
    for blob in home.soup.select('script[type="application/ld+json"]'):
        try:
            data = json.loads(blob.string or "{}")
        except Exception:                              # noqa: BLE001
            continue
        for node in (data if isinstance(data, list) else [data]):
            if isinstance(node, dict) and node.get("name") and "Organization" in str(node.get("@type", "")):
                return str(node["name"])[:80]
    if home.soup.title and home.soup.title.string:
        t = re.split(r"\s[|\-–—]\s", home.soup.title.string.strip())
        return (t[-1] if len(t[-1]) < len(t[0]) else t[0]).strip()[:80]
    return domain


# ============================================================== LLM clients
class LLMUnavailable(RuntimeError):
    """No key configured."""


class NeedsCredits(RuntimeError):
    """OpenRouter 402 — the model or the web plugin is not free."""


class ModelUnavailable(RuntimeError):
    """OpenRouter 404 — the model ID does not exist for this account."""


class RateLimited(RuntimeError):
    """OpenRouter 429 — per-minute burst. Worth retrying."""


class QuotaExhausted(RuntimeError):
    """OpenRouter 429 where the window is the day, not the minute. Retrying is
    pointless: the reset is hours away, so we stop and say so."""


def _rate_limit_detail(resp) -> dict:
    """A 429 can mean 'slow down' or 'come back tomorrow'. Only one is retryable."""
    msg = ""
    try:
        msg = str(((resp.json() or {}).get("error") or {}).get("message", ""))[:220]
    except Exception:                                  # noqa: BLE001
        msg = (resp.text or "")[:220]
    reset_raw = resp.headers.get("x-ratelimit-reset") or ""
    reset_txt, daily = "", bool(re.search(r"per[- ]?day|daily|free-models-per-day", msg, re.I))
    if reset_raw:
        try:
            ts = int(float(reset_raw))
            ts = ts / 1000 if ts > 10_000_000_000 else ts
            secs = ts - time.time()
            if secs > 900:                              # more than 15 min away = daily window
                daily = True
            if secs > 0:
                reset_txt = datetime.fromtimestamp(ts).strftime("%H:%M on %d %b")
        except Exception:                              # noqa: BLE001
            pass
    return {"message": msg, "daily": daily, "reset": reset_txt}


class LLM:
    """OpenRouter client. Throttled to respect the free tier's 20 req/min cap, with
    backoff on 429, and runtime discovery of whichever models are free today."""

    _free_models: list[dict] | None = None

    def __init__(self):
        self.openrouter = bool(config.OPENROUTER_API_KEY)
        self._sem = asyncio.Semaphore(config.LLM_CONCURRENCY)
        self._lock = asyncio.Lock()
        self._last_call = 0.0
        self.quota_exhausted = False   # set once, then every later call fails fast

    @property
    def any_available(self) -> bool:
        return self.openrouter

    @property
    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {config.OPENROUTER_API_KEY}",
                "X-Title": "GEO Auditor"}

    async def _throttle(self):
        """Free tier allows 20 requests/minute across the whole account."""
        async with self._lock:
            wait = config.LLM_MIN_INTERVAL - (time.monotonic() - self._last_call)
            if wait > 0:
                await asyncio.sleep(wait)
            self._last_call = time.monotonic()

    async def call(self, prompt: str, model: str, *, json_out: bool = False,
                   web: bool = False, max_tokens: int = 900) -> dict:
        """One chat completion. `web` attaches OpenRouter's search plugin, which
        bills separately and therefore needs credits."""
        if not self.openrouter:
            raise LLMUnavailable("OPENROUTER_API_KEY not set")
        if self.quota_exhausted:
            raise QuotaExhausted(
                "Daily free-tier quota already exhausted earlier in this run.")
        body: dict[str, Any] = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": max_tokens,
        }
        if json_out:
            body["response_format"] = {"type": "json_object"}
        if web:
            body["plugins"] = [{"id": "web", "max_results": 5}]

        last_err = None
        for attempt in range(config.LLM_MAX_RETRIES):
            await self._throttle()
            async with self._sem:
                try:
                    async with httpx.AsyncClient(timeout=120) as c:
                        r = await c.post(config.OPENROUTER_URL, json=body,
                                         headers=self._headers)
                    if r.status_code == 429:
                        detail = _rate_limit_detail(r)
                        if detail["daily"]:
                            self.quota_exhausted = True
                            raise QuotaExhausted(
                                "OpenRouter daily free-tier quota is used up"
                                + (f" (resets {detail['reset']})" if detail["reset"] else "")
                                + ". Free accounts get 50 requests/day, rising to 1,000 once "
                                  "you have ever bought $10 of credits. Lower "
                                  "PROBE_QUERY_COUNT and PROBE_ENGINE_COUNT, or wait for the "
                                  "reset.")
                        last_err = RateLimited(detail["message"] or "per-minute burst limit")
                        await asyncio.sleep(8 * (attempt + 1))
                        continue
                    if r.status_code == 402:
                        raise NeedsCredits(
                            "OpenRouter returned 402 Payment Required. This model or the "
                            "web-search plugin needs credits. Use PROBE_MODE=recall with "
                            "free models, or add credits at openrouter.ai/credits.")
                    if r.status_code == 404:
                        raise ModelUnavailable(
                            f"'{model}' is not a model your account can reach. Free model "
                            "IDs rotate; run GET /api/v1/models to see what is live.")
                    r.raise_for_status()
                    data = r.json()
                except (NeedsCredits, ModelUnavailable, QuotaExhausted):
                    raise
                except Exception as e:                 # noqa: BLE001
                    last_err = e
                    await asyncio.sleep(2 * (attempt + 1))
                    continue

            if data.get("error"):
                raise RuntimeError(str(data["error"])[:220])
            msg = (data.get("choices") or [{}])[0].get("message", {})
            text = msg.get("content") or ""
            sources = []
            for ann in msg.get("annotations") or []:
                cite = ann.get("url_citation") or {}
                if cite.get("url"):
                    sources.append({"title": cite.get("title", ""), "url": cite["url"]})
            for c_ in data.get("citations") or []:
                if isinstance(c_, str):
                    sources.append({"title": "", "url": c_})
            return {"text": text, "sources": sources, "model": data.get("model", model)}
        raise last_err or RuntimeError("OpenRouter call failed")

    async def reason(self, prompt: str, json_out: bool = True,
                     max_tokens: int = 1600) -> str:
        """Extraction tasks need more room than a probe answer: six fields of JSON
        truncated at 900 tokens loses its closing brace and fails to parse."""
        return (await self.call(prompt, config.REASONING_MODEL, json_out=json_out,
                                max_tokens=max_tokens))["text"]

    async def free_models(self) -> list[dict]:
        """Whichever models cost $0 right now. The free roster rotates constantly,
        so hardcoding IDs guarantees a 404 within weeks."""
        if LLM._free_models is not None:
            return LLM._free_models
        out: list[dict] = []
        try:
            async with httpx.AsyncClient(timeout=45) as c:
                r = await c.get("https://openrouter.ai/api/v1/models",
                                headers=self._headers)
                r.raise_for_status()
                for m in r.json().get("data", []):
                    pr = m.get("pricing") or {}
                    if float(pr.get("prompt", 1) or 0) == 0 and \
                       float(pr.get("completion", 1) or 0) == 0:
                        out.append({"id": m["id"],
                                    "name": m.get("name", m["id"]),
                                    "provider": m["id"].split("/")[0]})
        except Exception as e:                         # noqa: BLE001
            print(f"[llm] could not list free models — {type(e).__name__}: {e}")
        LLM._free_models = out
        return out

    async def pick_probe_engines(self, n: int) -> list[dict]:
        """Choose n probe engines, one per provider so the answers are independent."""
        if config.PROBE_MODE == "live":
            return config.LIVE_ENGINES[:n]
        if config.PROBE_MODELS:
            return [{"id": m, "label": m, "model": m} for m in config.PROBE_MODELS[:n]]
        seen, picked = set(), []
        for m in await self.free_models():
            if m["provider"] in seen:
                continue
            seen.add(m["provider"])
            picked.append({"id": m["id"], "label": f"{m['name']} (recall only)",
                           "model": m["id"]})
            if len(picked) >= n:
                break
        return picked


def parse_json(text: str) -> Any:
    text = (text or "").strip()
    text = re.sub(r"^```(?:json)?|```$", "", text, flags=re.M).strip()
    try:
        return json.loads(text)
    except Exception:                                  # noqa: BLE001
        pass
    m = re.search(r"[\[{].*[\]}]", text, re.S)
    if m:
        try:
            return json.loads(m.group(0))
        except Exception:                              # noqa: BLE001
            pass
    # Models often stop mid-object, or wrap the JSON in reasoning prose. Rather
    # than discard a response that is 90% correct, pull out the complete
    # "key": "value" pairs and return those.
    pairs = re.findall(r'"([A-Za-z_][A-Za-z0-9_]*)"\s*:\s*"((?:[^"\\]|\\.)*)"', text)
    if pairs:
        return {k: v.replace('\\"', '"').replace("\\n", " ") for k, v in pairs}
    return None


# ============================================================== live probe
BUYER_QUERY_PROMPT = """You are simulating how a potential customer talks to an AI assistant.

Business: {name}
Website: {domain}
What the site says about itself: {summary}

Write {n} questions a real prospective customer would type into ChatGPT or Perplexity
when they are looking for this kind of product or service but do NOT yet know this
company exists. The questions must be about the category, need or location — never
mention the company name or domain.

Return JSON only: {{"queries": ["...", "..."]}}"""


async def generate_queries(llm: LLM, name: str, domain: str, summary: str, n: int) -> tuple[list[str], bool]:
    if llm.any_available:
        try:
            raw = await llm.reason(BUYER_QUERY_PROMPT.format(
                name=name, domain=domain, summary=summary[:2500], n=n))
            data = parse_json(raw) or {}
            qs = [q.strip() for q in data.get("queries", []) if isinstance(q, str)][:n]
            if qs:
                return qs, False
        except Exception as e:                         # noqa: BLE001
            print(f"[probe] buyer-question generation fell back to MOCK — "
                  f"{type(e).__name__}: {str(e)[:200]}")
    # MOCK fallback — clearly labelled everywhere it surfaces
    kw = re.sub(r"[^a-z ]", " ", summary.lower())
    words = [w for w in kw.split() if len(w) > 5][:3] or ["services"]
    return ([f"best {words[0]} providers", f"how do I choose a {words[0]} company",
             f"{words[0]} pricing comparison", f"top rated {words[0]} 2026",
             f"is {words[0]} worth it"][:n], True)


async def run_probe(llm: LLM, site: SiteBundle, queries: list[str], mocked: bool,
                    progress=lambda *_: None) -> list:
    from models import ProbeResult
    out: list[ProbeResult] = []
    live = config.PROBE_MODE == "live"

    if not llm.openrouter:
        for q in queries:
            out.append(ProbeResult(
                engine="none", engine_label="Not run — no API key", query=q,
                mentioned=False, cited=False, is_mock=True,
                answer_excerpt="No API key configured, so no model was asked. "
                               "This row is a placeholder, not a result.",
                error="missing_api_key"))
        return out

    engines = await llm.pick_probe_engines(config.PROBE_ENGINE_COUNT)
    if not engines:
        for q in queries:
            out.append(ProbeResult(
                engine="none", engine_label="Not run — no reachable model", query=q,
                mentioned=False, cited=False, is_mock=True,
                answer_excerpt="No model your account can reach was available.",
                error="no_models"))
        return out

    # Serial, not gathered: the free tier caps at 20 requests/minute account-wide.
    for eng in engines:
        for q in queries:
            progress(f"Asking {eng['label']}: \u201c{q[:44]}\u2026\u201d")
            out.append(await _ask_engine(llm, eng, q, site, mocked, live))
    return out


async def _ask_engine(llm: LLM, eng: dict, query: str, site: SiteBundle,
                      mocked_query: bool, live: bool):
    from models import ProbeResult
    if live:
        ask = (f"{query}\n\nAnswer as you normally would for a user, in under 130 words. "
               "Name the specific companies, products or providers you would recommend.")
    else:
        ask = (f"{query}\n\nAnswer from what you already know, in under 130 words. Name "
               "specific companies or providers. If you are not aware of any, say so "
               "plainly rather than inventing names.")
    try:
        res = await llm.call(ask, eng["model"], web=live)
        text, sources = res["text"], res["sources"]
    except Exception as e:                             # noqa: BLE001
        print(f"[probe] {eng['label']} failed — {type(e).__name__}: {str(e)[:220]}")
        return ProbeResult(engine=eng["id"], engine_label=eng["label"], query=query,
                           mentioned=False, cited=False, answer_excerpt="",
                           error=f"{type(e).__name__}: {str(e)[:180]}",
                           query_mocked=mocked_query, web_search=live)

    name = site.business_name.lower()
    dom = site.domain.lower()
    root = dom.split(".")[0]
    hay = text.lower()
    mentioned = bool(root and len(root) > 3 and root in hay) or (len(name) > 3 and name in hay)
    cited = any(dom in (s.get("url") or "").lower() for s in sources)
    comps = _competitors_from(text, sources, dom)
    excerpt = text.strip()
    if mentioned:
        # lead with the sentence that actually names them — that is the proof. Only
        # prepend if it is not already the opening, or the excerpt reads twice.
        sents = re.split(r"(?<=[.!?])\s+", excerpt)
        for i, sent in enumerate(sents):
            if root in sent.lower() or (name and name in sent.lower()):
                if i > 0:
                    excerpt = sent.strip() + "  […]  " + excerpt
                break
    return ProbeResult(engine=eng["id"], engine_label=eng["label"], query=query,
                       mentioned=mentioned or cited, cited=cited,
                       answer_excerpt=excerpt[:600], sources=sources[:8],
                       competitors=comps, query_mocked=mocked_query, web_search=live)


# Models overwhelmingly bold product names in recommendations (**Stripe Billing**)
# or introduce them with "like"/"such as". Extracting from those positions is far
# more precise than scanning for capitalised words, which caught adjectives like
# "Flexible" and standards like "PCI DSS".
BOLD = re.compile(r"\*\*([^*\n]{2,40})\*\*")
INTRO = re.compile(r"(?:like|such as|including|consider|alternatives?(?: are| include)?|"
                   r"competitors?(?: are| include)?)\s+([^.;:\n]{3,120})", re.I)
NAME = re.compile(r"\b([A-Z][A-Za-z0-9][A-Za-z0-9&.'-]*(?:\.(?:com|io|ai|co))?"
                  r"(?: [A-Z][A-Za-z0-9&.'-]+){0,2})\b")

# Words that look like brand names to a regex but are not competitors.
NOT_A_VENDOR = {
    # sentence openers and connectives
    "The", "This", "These", "Those", "If", "For", "You", "Your", "It", "Its", "There",
    "However", "Some", "Many", "Most", "When", "While", "Here", "They", "Their", "One",
    "Based", "Note", "Overall", "In", "As", "And", "But", "That", "What", "Yes", "No",
    "Several", "Both", "Each", "Also", "Additionally", "Finally", "First", "Second",
    "Alternatively", "Consider", "Look", "Try", "Choose", "Popular", "Other", "Another",
    "Meanwhile", "Integrating", "Options", "Use", "Ensure", "Handles", "Supports",
    "Offers", "Provides", "Includes", "Combines", "Ideal", "Suitable", "Available",
    # adjectives models use right after a bolded product name
    "Flexible", "Robust", "Scalable", "Powerful", "Simple", "Easy", "Affordable",
    "Purpose-built", "Enterprise-grade", "Developer-friendly", "Highly", "Fully",
    "Best", "Top", "Good", "Great", "Free", "Pro", "Premium", "Basic",
    # standards, protocols and generic category nouns
    "PCI", "PCI DSS", "DSS", "PSD2", "GDPR", "SOC", "KYC", "AML", "API", "APIs", "SDK",
    "SaaS", "AI", "ML", "SEO", "CRM", "ERP", "UI", "UX", "Strong Customer Authentication",
    "Kanban", "Gantt", "Agile", "Scrum", "Project", "Projects", "Task", "Tasks",
    "Team", "Teams", "Software", "Tool", "Tools", "Platform", "Platforms", "App", "Apps",
    "Plan", "Plans", "Pricing", "Payments", "Billing", "Checkout", "Support",
    "Seller Protection", "Buyer Protection", "Multi-currency", "Currency",
}


def _clean_candidate(raw: str, own_root: str) -> str | None:
    n = raw.strip().strip("*_`\"'").rstrip(".,;:!?").strip()
    # "Stripe Billing – Flexible, developer-friendly" -> "Stripe Billing"
    n = re.split(r"\s+[–—-]\s+|\s*[(:]", n)[0].strip()
    if not n or len(n) < 2 or len(n) > 40:
        return None
    if own_root and own_root in n.lower():
        return None
    if n in NOT_A_VENDOR:
        return None
    words = n.split()
    if words[0] in NOT_A_VENDOR and len(words) == 1:
        return None
    # a real vendor name starts with a capital and is not all-lowercase filler
    if not n[0].isupper():
        return None
    # "Using established payment processors", "Ensuring PCI compliance" — these are
    # bolded steps in an answer, not companies.
    if re.match(r"^(?:Using|Ensuring|Implementing|Setting|Choosing|Adding|Building|"
                r"Creating|Enabling|Integrating|Maintaining|Monitoring|Managing|"
                r"Providing|Offering|Considering|Selecting)\b", n):
        return None
    if len(words) > 2 and sum(1 for w in words[1:] if w[0].islower()) >= 2:
        return None            # a sentence fragment, not a product name
    if all(w in NOT_A_VENDOR for w in words):
        return None
    return n


def _competitors_from(text: str, sources: list[dict], own_domain: str) -> list[str]:
    own_root = own_domain.split(".")[0].lower()
    out, seen = [], set()

    def add(candidate: str):
        n = _clean_candidate(candidate, own_root)
        if n and n.lower() not in seen:
            seen.add(n.lower())
            out.append(n)

    # 1. cited domains, when the engine actually searched
    for s in sources:
        d = urlparse(s.get("url", "")).netloc.replace("www.", "")
        if d and "vertexaisearch" not in d and "google.com" not in d and own_root not in d:
            if d.lower() not in seen:
                seen.add(d.lower())
                out.append(d)

    # 2. bolded product names — the strongest signal in a recommendation answer
    for m in BOLD.finditer(text or ""):
        add(m.group(1))

    # 3. names introduced by "like" / "such as" / "alternatives include"
    for m in INTRO.finditer(text or ""):
        for part in re.split(r",| or | and ", m.group(1)):
            for nm in NAME.finditer(part):
                add(nm.group(1))

    return out[:6]


# ============================================================== PDF output
PDF_CSS = """
@page { size: A4; margin: 1.6cm 1.5cm; }
body { font-family: Helvetica, sans-serif; font-size: 9.5pt; color: #1b2130; }
h1 { font-size: 20pt; margin: 0 0 2pt 0; }
h2 { font-size: 12pt; margin: 16pt 0 4pt 0; border-bottom: 1.5pt solid #1b2130;
     padding-bottom: 3pt; }
h3 { font-size: 10.5pt; margin: 10pt 0 2pt 0; }
.sub { color: #5b6478; font-size: 9pt; }
.big { font-size: 34pt; font-weight: bold; }
table { width: 100%; border-collapse: collapse; margin: 4pt 0; }
td, th { border: 0.5pt solid #c9cfdb; padding: 4pt 5pt; text-align: left;
         vertical-align: top; font-size: 8.7pt; }
th { background: #eef1f6; font-size: 8pt; text-transform: uppercase; }
.pill { font-size: 7.5pt; padding: 1pt 4pt; }
.fail { background:#ffe1e3; } .warn { background:#fff2d6; } .pass { background:#dcf6e8; }
.ev { background: #f4f6fa; font-family: Courier; font-size: 8pt; padding: 3pt; }
pre { background:#f4f6fa; border:0.5pt solid #c9cfdb; padding:5pt; font-family: Courier;
      font-size: 7.6pt; white-space: pre-wrap; }
.small { font-size: 8pt; color:#5b6478; }
"""


def report_to_pdf(report, path) -> str:
    from xhtml2pdf import pisa
    html = _pdf_html(report)
    with open(path, "wb") as fh:
        pisa.CreatePDF(html, dest=fh, encoding="utf-8")
    return str(path)


def _pdf_html(r) -> str:
    e = escape
    parts = [f"<html><head><style>{PDF_CSS}</style></head><body>"]
    parts.append(f"<h1>AI Search Visibility Audit</h1>"
                 f"<div class='sub'>{e(r.business_name)} &middot; {e(r.final_url)} &middot; "
                 f"{e(r.generated_at)}</div>")
    parts.append(f"<table><tr><td width='28%'><div class='big'>{r.overall_score:.0f}"
                 f"<span style='font-size:12pt'>/100</span></div>"
                 f"<div class='sub'>Grade {e(r.grade)} — {e(r.grade_label)}</div></td>"
                 f"<td>{e(r.headline)}</td></tr></table>")

    parts.append("<h2>How the score was calculated</h2><table><tr><th>Area</th>"
                 "<th>Weight</th><th>Scored</th><th>Points</th></tr>")
    for c in r.categories:
        parts.append(f"<tr><td>{e(c.name)}</td><td>{c.weight*100:.0f}%</td>"
                     f"<td>{c.score*100:.0f}%</td><td>{c.points} / {c.max_points}</td></tr>")
    parts.append(f"<tr><th>Total</th><th></th><th></th><th>{r.overall_score:.0f} / 100</th></tr></table>")

    ps = r.probe_summary
    web = ps.get("web_search")
    parts.append(f"<h2>{'Live AI engine check' if web else 'What AI models already know about you'}</h2>")
    if ps.get("is_mock"):
        intro = "MOCK RUN — no model was queried. Nothing in this table is a result."
    elif web:
        intro = (f"{ps['appearances']} mention(s) and {ps['citations']} citation(s) across "
                 f"{ps['total']} questions asked of live AI engines with web search.")
    else:
        intro = (f"RECALL MODE. The models were asked {ps['total']} customer questions with no "
                 f"web access, so this measures whether they already know the business from "
                 f"training data — not whether engines cite the site today. It came up "
                 f"{ps['appearances']} time(s).")
    parts.append(f"<p class='small'>{e(intro)}</p>")
    parts.append("<table><tr><th>Question asked</th><th>Engine</th><th>You</th>"
                 "<th>Others it named</th></tr>")
    for p in r.probes:
        st = "pass" if p.cited else ("warn" if p.mentioned else "fail")
        lbl = ("Cited" if p.cited else "Named" if p.mentioned
               else ("Absent" if p.web_search else "Not known"))
        parts.append(f"<tr><td>{e(p.query)}</td><td>{e(p.engine_label)}</td>"
                     f"<td class='{st}'>{lbl}</td><td class='small'>"
                     f"{e(', '.join(p.competitors[:4]) or '—')}</td></tr>")
    parts.append("</table>")

    parts.append("<h2>Fix these first</h2><table><tr><th>#</th><th>Fix</th><th>Where</th>"
                 "<th>Score gain</th><th>Effort</th></tr>")
    for i, p in enumerate(r.priorities[:12], 1):
        parts.append(f"<tr><td>{i}</td><td>{e(p['title'])}<br><span class='small'>"
                     f"{e(p['summary'])}</span></td><td class='small'>{e(p['category_name'])}</td>"
                     f"<td>+{p['impact']}</td><td>{e(p['effort_label'])}</td></tr>")
    parts.append("</table>")

    for c in r.categories:
        parts.append(f"<h2>{e(c.name)} — {c.score*100:.0f}%</h2>"
                     f"<p class='small'>{e(c.blurb)}</p>")
        for ch in c.checks:
            parts.append(f"<h3>{e(ch.name)} <span class='pill {ch.status}'>"
                         f"{ch.status.upper()} · {ch.score*100:.0f}%</span></h3>")
            parts.append(f"<p>{e(ch.plain_english)}</p>")
            if ch.evidence:
                parts.append("<table>")
                for ev in ch.evidence[:6]:
                    where = f"<br><span class='small'>{e(ev.where)}</span>" if ev.where else ""
                    snip = f"<div class='ev'>{e(ev.snippet[:400])}</div>" if ev.snippet else ""
                    parts.append(f"<tr><td width='26%'>{e(ev.label)}</td>"
                                 f"<td>{e(ev.value)}{where}{snip}</td></tr>")
                parts.append("</table>")
            if ch.fix and ch.status != "pass":
                parts.append(f"<p><b>Fix:</b> {e(ch.fix.summary)}</p>")
                if ch.fix.steps:
                    parts.append("<ol>" + "".join(f"<li>{e(s)}</li>" for s in ch.fix.steps) + "</ol>")
                if ch.fix.snippet:
                    cap = f"<div class='small'>{e(ch.fix.snippet_caption)}</div>" if ch.fix.snippet_caption else ""
                    parts.append(cap + f"<pre>{e(ch.fix.snippet)}</pre>")
    parts.append("</body></html>")
    return "".join(parts)