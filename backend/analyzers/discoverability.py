"""Can AI engines reach you at all — and do they surface you today?

Ordered first and weighted heaviest because every other category is worth zero
if the crawler never gets through the door.
"""
from __future__ import annotations

import re
from urllib.parse import urlparse

import config
from models import CheckResult, Evidence, Fix
from . import helpers as H

CATEGORY = "discoverability"


def analyze(site, ctx) -> list[CheckResult]:
    return [
        _robots_rules(site),
        _bot_wall(site),
        _server_rendered(site),
        _live_presence(site, ctx),
        _crawl_hygiene(site),
    ]


# ------------------------------------------------------------------ 1
def _robots_groups(txt: str) -> dict[str, list[str]]:
    groups: dict[str, list[str]] = {}
    current: list[str] = []
    for line in (txt or "").splitlines():
        line = line.split("#")[0].strip()
        if not line:
            continue
        k, _, v = line.partition(":")
        k, v = k.strip().lower(), v.strip()
        if k == "user-agent":
            current = groups.setdefault(v.lower(), [])
        elif k in ("disallow", "allow") and current is not None:
            current.append(f"{k}: {v or '(empty)'}")
    return groups


def _robots_rules(site) -> CheckResult:
    txt = site.robots_txt or ""
    groups = _robots_groups(txt)
    ev: list[Evidence] = []
    blocked, allowed_explicitly = [], []

    for agent in config.AI_CRAWLERS:
        rules = groups.get(agent.lower())
        if rules is None:
            continue
        full_block = any(r.startswith("disallow: /") and r.strip() == "disallow: /" for r in rules)
        if full_block:
            blocked.append(agent)
        else:
            allowed_explicitly.append(agent)
        ev.append(Evidence(
            label=f"robots.txt rule for {agent}",
            value=("Blocked from the whole site" if full_block else "; ".join(rules[:3])),
            where=f"{site.origin}/robots.txt",
            snippet=f"User-agent: {agent}\n" + "\n".join(rules[:4])))

    star = groups.get("*")
    star_blocks_all = bool(star) and any(r.strip() == "disallow: /" for r in star)
    if star_blocks_all:
        ev.append(Evidence(
            label="Catch-all rule",
            value="`User-agent: *` disallows the entire site, which every AI crawler obeys",
            where=f"{site.origin}/robots.txt",
            snippet="User-agent: *\nDisallow: /"))

    if not txt:
        ev.append(Evidence(label="robots.txt", value=f"Not found (HTTP {site.robots_status}). "
                           "Nothing is blocked, but nothing is explicitly welcomed either.",
                           where=f"{site.origin}/robots.txt"))
        score, status = 0.7, "warn"
        plain = ("You have no robots.txt file. AI crawlers are not blocked, so this is not "
                 "urgent — but adding one lets you state clearly which AI companies may read "
                 "your site, and it is where you point them at your sitemap.")
    elif star_blocks_all or len(blocked) >= 3:
        score, status = 0.0, "fail"
        names = ", ".join(blocked) or "every crawler (catch-all rule)"
        plain = (f"Your site tells AI crawlers to stay out: {names}. This is the single most "
                 "expensive problem on this report. While this rule is live, ChatGPT, Perplexity "
                 "and Gemini cannot read your pages, so they will never quote you — no matter "
                 "how good the content is.")
    elif blocked:
        score, status = 0.35, "fail"
        plain = (f"You are blocking {', '.join(blocked)}. Those engines cannot read your site, "
                 "so their answers will recommend competitors instead of you.")
    else:
        score = 1.0 if allowed_explicitly else 0.9
        status = "pass"
        plain = ("No AI crawler is blocked in robots.txt. Engines are free to read your pages."
                 + (" Your file names AI agents explicitly, which is the clearest possible signal."
                    if allowed_explicitly else ""))
        if not ev:
            ev.append(Evidence(label="robots.txt", value="Found, and no AI crawler is disallowed",
                               where=f"{site.origin}/robots.txt",
                               snippet=H.trim(txt.strip(), 400)))

    return CheckResult(
        id="robots_ai_agents", name="AI crawlers allowed in robots.txt", category=CATEGORY,
        weight=0.30, score=score, status=status, plain_english=plain, evidence=ev, effort=1,
        blocker=(status == "fail"),
        jargon={"robots.txt": "A plain text file at the root of your site that tells automated "
                              "visitors which pages they may read. AI companies obey it."},
        fix=Fix(summary="Explicitly allow the AI crawlers that send you customers, and keep "
                        "blocking only the ones you genuinely don't want.",
                steps=["Open the robots.txt file at the root of your website "
                       "(usually /public/robots.txt or your CMS's SEO settings).",
                       "Remove any Disallow: / lines under the AI agents listed above.",
                       "Paste the block below at the end of the file.",
                       "Reload yoursite.com/robots.txt in a browser to confirm the change is live."],
                snippet_lang="text",
                snippet_caption="Paste into robots.txt",
                snippet="""# AI answer engines — allowed to read and cite this site
User-agent: GPTBot
Allow: /

User-agent: OAI-SearchBot
Allow: /

User-agent: ChatGPT-User
Allow: /

User-agent: ClaudeBot
Allow: /

User-agent: PerplexityBot
Allow: /

User-agent: Google-Extended
Allow: /

Sitemap: {origin}/sitemap.xml""".replace("{origin}", site.origin)))


# ------------------------------------------------------------------ 2
def _bot_wall(site) -> CheckResult:
    ev, blocked = [], []
    for agent, res in site.ua_probe.items():
        human_ok = site.home.status
        label = f"{agent} ({config.AI_CRAWLERS.get(agent, '')})"
        if res["error"]:
            ev.append(Evidence(label=label, value=f"Request failed: {res['error']}",
                               where=site.input_url))
            continue
        verdict = "served the page" if res["status"] < 400 else f"got HTTP {res['status']}"
        if res["status"] in (401, 403, 405, 406, 429, 503) or (
                res["status"] >= 400 and human_ok < 400):
            blocked.append(agent)
        ev.append(Evidence(
            label=label,
            value=f"{verdict} ({res['bytes']:,} bytes)"
                  + (f" · server: {res['server']}" if res["server"] else ""),
            where=site.input_url,
            snippet=f"GET {site.input_url}\nUser-Agent: {agent}\n→ HTTP {res['status']}"))
    ev.append(Evidence(label="Same request from a normal browser",
                       value=f"HTTP {site.home.status} ({len(site.home.html):,} bytes)",
                       where=site.home.final_url or site.input_url))

    if blocked:
        score, status = 0.0, "fail"
        plain = (f"Your server or CDN turns away {', '.join(blocked)} while serving the same page "
                 "normally to a browser. This is usually a bot-protection setting (Cloudflare, "
                 "AWS WAF, Imperva) switched on by default — not something anyone chose. The "
                 "effect is that these engines see an error page where your business should be.")
    else:
        score, status, plain = 1.0, "pass", (
            "Your server returns the real page to AI crawlers, not a block page. This matters "
            "because many sites accidentally block them at the firewall even when robots.txt "
            "says they are welcome.")
    return CheckResult(
        id="bot_wall", name="Server actually serves AI crawlers", category=CATEGORY,
        weight=0.20, score=score, status=status, plain_english=plain, evidence=ev, effort=2,
        blocker=bool(blocked),
        jargon={"CDN / WAF": "The security layer in front of your website (often Cloudflare) "
                             "that filters suspicious traffic before it reaches your server."},
        fix=Fix(summary="Allow the AI crawler user-agents through your bot protection.",
                steps=["In Cloudflare: Security → Bots → turn off 'Block AI Scrapers and "
                       "Crawlers', or add a WAF Custom Rule with Action = Skip.",
                       "In AWS WAF: add the user-agent strings to an allow-list rule ranked "
                       "above the bot-control rule.",
                       "Re-test with the curl command below — you should see 200, not 403."],
                snippet_lang="bash",
                snippet_caption="Run in a terminal to confirm the fix",
                snippet=f'curl -sI -A "GPTBot" {site.input_url} | head -1\n'
                        f'curl -sI -A "PerplexityBot" {site.input_url} | head -1\n'
                        f'curl -sI -A "ClaudeBot" {site.input_url} | head -1'))


# ------------------------------------------------------------------ 3
def _server_rendered(site) -> CheckResult:
    home = site.home
    words = H.word_count(H.main_text(home))
    ratio = H.script_ratio(home.html)
    spa = H.spa_signals(home.html)
    ev = [
        Evidence(label="Readable text in the raw HTML (homepage)",
                 value=f"{words:,} words",
                 where=home.final_url or home.url,
                 snippet=H.trim(H.main_text(home), 320) or "(no body text found)"),
        Evidence(label="Share of the page that is JavaScript",
                 value=f"{ratio*100:.0f}% of the downloaded bytes",
                 where=home.final_url or home.url),
    ]
    if spa:
        ev.append(Evidence(label="Rendering pattern detected", value="; ".join(spa),
                           where=home.final_url or home.url))

    thin_pages = [p for p in site.pages if H.word_count(H.main_text(p)) < 120]
    if thin_pages:
        ev.append(Evidence(
            label="Other pages with almost no text before JavaScript runs",
            value=f"{len(thin_pages)} of {len(site.pages)} pages",
            where=thin_pages[0].final_url or thin_pages[0].url,
            snippet="\n".join((p.final_url or p.url) for p in thin_pages[:5])))

    if words < config.JS_TEXT_YIELD_FAIL:
        score, status = 0.1 if spa else 0.3, "fail"
        plain = (f"Your homepage delivers only {words} words of readable text before JavaScript "
                 "runs. Google renders JavaScript; the AI crawlers largely do not — they read the "
                 "raw file and move on. So where a visitor sees your full homepage, an AI engine "
                 "sees a near-empty shell. This is the most common reason a modern, good-looking "
                 "site is invisible in AI answers.")
    elif words < config.JS_TEXT_YIELD_WARN:
        score, status = 0.6, "warn"
        plain = (f"Your homepage has {words} words in the raw HTML — enough to identify you, but "
                 "thin. AI engines quote passages, and there is not much here to quote.")
    else:
        score, status = 1.0, "pass"
        plain = (f"Your pages arrive with {words:,} words already in the HTML, so AI crawlers "
                 "that do not run JavaScript still get your full content.")

    return CheckResult(
        id="server_rendered_text", name="Content survives without JavaScript", category=CATEGORY,
        weight=0.25, score=score, status=status, plain_english=plain, evidence=ev, effort=4,
        blocker=(words < config.JS_TEXT_YIELD_FAIL),
        jargon={"server-side rendering": "Sending the finished page text from your server, "
                                         "instead of sending a blank page plus code that builds "
                                         "it inside the visitor's browser."},
        fix=Fix(summary="Make the text of your key pages present in the HTML your server sends.",
                steps=["Check what a crawler sees: run the command below and read the output. "
                       "If your headline and body copy are missing, this check applies to you.",
                       "On Next.js: use Server Components or `getStaticProps` for marketing and "
                       "content pages instead of fetching copy in `useEffect`.",
                       "On React/Vue SPAs without a framework: prerender the top ~20 pages at "
                       "build time (react-snap, vite-plugin-prerender) or put them on a static "
                       "page instead.",
                       "On Webflow/Wix/Squarespace: avoid embedding core copy inside custom-code "
                       "widgets or third-party tab/accordion apps.",
                       "Re-run the command — you want your headline to appear in the output."],
                snippet_lang="bash",
                snippet_caption="See exactly what an AI crawler sees",
                snippet=f'curl -sL -A "GPTBot" {site.input_url} | '
                        r"""sed -e 's/<script.*\/script>//g' -e 's/<[^>]*>/ /g' | tr -s ' ' | head -40"""))


# ------------------------------------------------------------------ 4
def _live_presence(site, ctx) -> CheckResult:
    """Two distinct measurements share this slot, and the report says which ran.

    live mode   — the engine searched the web. Measures retrieval and citation today.
    recall mode — the engine answered from training data. Measures whether the brand
                  is known at all. Slower to fix, but a real and separate signal.
    """
    probes = ctx.get("probes") or []
    real = [p for p in probes if not p.error and not p.is_mock]
    web = bool(real) and all(p.web_search for p in real)
    name = ("Mentioned in live AI answers" if web
            else "Known to AI models without searching")

    if not probes:
        return CheckResult(id="live_ai_presence", name=name, category=CATEGORY,
                           weight=0.15, score=0, status="skipped",
                           note="No probe was run.")
    if not real:
        raw = [p.error for p in probes if p.error]
        if any("QuotaExhausted" in e for e in raw):
            detail = next(e for e in raw if "QuotaExhausted" in e).split(":", 1)[-1].strip()
            note = ("Skipped: the OpenRouter free-tier daily quota ran out mid-run, so no "
                    f"model answered. {detail} This is a quota limit, not a finding about "
                    "the website — the rest of the report is unaffected.")
        else:
            errs = "; ".join(sorted({e.split(":")[0] for e in raw}))
            note = ("No model answered, so this was excluded from the score rather than "
                    f"guessed at. {('Errors: ' + errs) if errs else ''}")
        return CheckResult(id="live_ai_presence", name=name, category=CATEGORY,
                           weight=0.15, score=0, status="skipped", note=note)

    total = len(real)
    mentions = sum(1 for p in real if p.mentioned)
    cites = sum(1 for p in real if p.cited)
    rate = (mentions + cites) / (2 * total) if web else mentions / total

    ev = []
    if not web:
        ev.append(Evidence(
            label="What this check did and did not measure",
            value="The models answered from training data only — no live web search was "
                  "run, so this cannot tell you whether engines cite your site today. "
                  "It tells you whether they have heard of you at all.",
            where=site.input_url))
    for p in real[:6]:
        verdict = ("Cited as a source" if p.cited else
                   "Named in the answer" if p.mentioned else "Not mentioned")
        ev.append(Evidence(
            label=f"{p.engine_label} — \u201c{H.trim(p.query, 66)}\u201d",
            value=verdict + (f" \u00b7 it named {', '.join(p.competitors[:3])} instead"
                             if p.competitors and not p.mentioned else ""),
            where=(p.sources[0]["url"] if p.sources else None),
            snippet=H.trim(p.answer_excerpt, 420)))

    if mentions == 0:
        score, status = 0.0, "fail"
        plain = (f"We asked {total} question(s) your ideal customer would ask, without naming "
                 "you. You were not mentioned once. "
                 + ("Other businesses were recommended instead. This is the number that "
                    "matters — everything else in this report is a cause of it." if web else
                    "The models have no working knowledge of your business. That comes from "
                    "third-party presence, not from your own site, and it is the slowest "
                    "thing on this report to fix — start now."))
    elif web and cites == 0:
        score, status = max(0.35, rate), "warn"
        plain = (f"You were named in {mentions} of {total} answers, but no engine used your own "
                 "website as a source. The engines are learning about you from other sites, so "
                 "you don't control the description they give — and you get no link.")
    else:
        score, status = rate, ("pass" if rate > 0.6 else "warn")
        plain = (f"You appeared in {mentions} of {total} answers"
                 + (f" and your own site was cited {cites} time(s). That is real AI visibility."
                    if web else ". The models know you exist, which is the harder half."))

    steps = (["Take the questions above where you were absent.",
              "For each, publish one page that answers exactly that question in its title, "
              "and answers it in the first two sentences.",
              "Look at who was recommended instead — those pages are your template. Match "
              "their specificity, then beat it with real numbers.",
              "Re-run this audit in 3\u20134 weeks; engines re-crawl on that cadence."]
             if web else
             ["Get written about somewhere the models will read: industry directories, "
              "review sites, Wikipedia/Wikidata if you qualify, trade press.",
              "Answer questions in public where your customers ask them \u2014 Reddit, "
              "Stack Overflow, industry forums. Discussion pages are heavily represented "
              "in training data.",
              "Publish something citable enough that others link to it: original data, a "
              "benchmark, a genuinely useful free tool.",
              "This is a 6\u201312 month signal, not a quick fix. Re-run in live mode "
              "(PROBE_MODE=live, needs OpenRouter credits) to see the fast-moving half."])

    return CheckResult(
        id="live_ai_presence", name=name, category=CATEGORY,
        weight=0.15, score=score, status=status, plain_english=plain, evidence=ev, effort=5,
        fix=Fix(summary=("Win the specific questions you are losing, one at a time."
                         if web else
                         "Build presence on the third-party sources models learn from."),
                steps=steps))


# ------------------------------------------------------------------ 5
def _crawl_hygiene(site) -> CheckResult:
    ev, points, total = [], 0.0, 3.0
    n = len(site.sitemap_urls)
    if n:
        points += 1
        ev.append(Evidence(label="Sitemap", value=f"Found, listing {n} URLs",
                           where=f"{site.origin}/sitemap.xml",
                           snippet="\n".join(site.sitemap_urls[:5])))
    else:
        ev.append(Evidence(label="Sitemap", value=f"Not found (HTTP {site.sitemap_status or 404})",
                           where=f"{site.origin}/sitemap.xml"))

    if site.llms_txt:
        points += 1
        ev.append(Evidence(label="llms.txt", value=f"Present ({len(site.llms_txt)} bytes)",
                           where=f"{site.origin}/llms.txt",
                           snippet=H.trim(site.llms_txt, 300)))
    else:
        ev.append(Evidence(label="llms.txt", value="Not present",
                           where=f"{site.origin}/llms.txt"))

    broken = [p for p in site.pages if not p.ok]
    redirected = [p for p in site.pages if len(p.redirects) > 1]
    if not broken and not redirected:
        points += 1
    ev.append(Evidence(
        label="Page health across the pages we read",
        value=f"{len(site.pages) - len(broken)} of {len(site.pages)} returned 200; "
              f"{len(redirected)} needed multiple redirects",
        where=site.input_url,
        snippet="\n".join(f"{p.status}  {p.final_url or p.url}" for p in site.pages[:8])))

    score = points / total
    have = [n for n, ok in (("a sitemap", bool(n)), ("an llms.txt", bool(site.llms_txt))) if ok]
    lack = [n for n, ok in (("a sitemap", bool(n)), ("an llms.txt", bool(site.llms_txt))) if not ok]
    plain = ("A sitemap tells crawlers every page you have; llms.txt is an emerging convention "
             "that hands AI engines a curated summary of your site in plain text. "
             + (f"You have {' and '.join(have)}. " if have else "")
             + (f"You are missing {' and '.join(lack)} — cheap to add, and it removes guesswork "
                "for the crawler." if lack else "")
             + (f" {len(broken)} page(s) we tried did not load." if broken else ""))
    return CheckResult(
        id="crawl_hygiene", name="Sitemap, llms.txt and page health", category=CATEGORY,
        weight=0.10, score=score, status="pass" if score > 0.8 else "warn",
        plain_english=plain, evidence=ev, effort=1,
        jargon={"llms.txt": "A plain-text file at yoursite.com/llms.txt that summarises your "
                            "business and links to your most important pages, written for AI "
                            "engines rather than people. Not yet an official standard, but "
                            "already read by several tools."},
        fix=Fix(summary="Publish a sitemap and an llms.txt file at the root of your site.",
                steps=["Generate a sitemap (most CMSs do this automatically) and reference it "
                       "in robots.txt.",
                       "Create the file below at yoursite.com/llms.txt.",
                       "Keep it to one screen: who you are, what you sell, and links to the "
                       "pages you most want quoted."],
                snippet_lang="markdown",
                snippet_caption="Save as /llms.txt",
                snippet=f"""# {site.business_name}

> One sentence on what you do, who for, and where. Replace this line.

## Key pages
- [What we do]({site.origin}/services): one line on the offer
- [Pricing]({site.origin}/pricing): what it costs and what is included
- [FAQ]({site.origin}/faq): the questions customers actually ask
- [Contact]({site.origin}/contact): how to reach a human

## Facts
- Founded: YYYY
- Based in: City, Country
- Serves: describe your customers
""" ))
