"""Does a machine reading your site know what you are?

The headline check here feeds an LLM *only* your server-rendered homepage text
and asks it to fill in a customer's basic questions. Whatever it cannot answer
is the gap an AI engine will also have — and gaps are why engines describe you
vaguely or not at all.
"""
from __future__ import annotations

import re

from models import CheckResult, Evidence, Fix
from . import helpers as H

CATEGORY = "ai_understanding"

ENTITY_FIELDS = [
    ("what", "What the business actually sells or does"),
    ("who", "Who the customer is"),
    ("where", "Where it operates or is based"),
    ("price", "What it costs, or the pricing model"),
    ("proof", "Any concrete proof — numbers, named customers, credentials"),
    ("action", "How to buy or get in touch"),
]

ENTITY_PROMPT = """Below is ALL the text an AI crawler can read from a company's website.
Do not use any outside knowledge about this company, even if you recognise it.

---
{text}
---

Answer strictly from the text above. For each field give a short answer, or the exact
string "NOT STATED" if the text does not say.

Return JSON only:
{{"what": "...", "who": "...", "where": "...", "price": "...", "proof": "...",
  "action": "...", "one_line_summary": "...", "confidence": 0-100}}"""


async def prepare(site, llm) -> dict:
    """Runs the LLM entity extraction once; results are shared with the probe.

    Free models have small context windows and frequently ignore response_format,
    so this retries on a shorter prompt before giving up, and records why it failed
    rather than letting the report claim no key was configured.
    """
    from services import parse_json
    full = " ".join(H.main_text(p) for p in site.pages[:4]).strip()
    ctx = {"entity_text_words": H.word_count(full), "entity": None, "entity_mock": True}
    if not full:
        ctx["entity_error"] = "no readable text on the site to analyse"
        return ctx
    if not llm.any_available:
        ctx["entity_error"] = "no API key configured"
        return ctx

    attempts = [
        (ENTITY_PROMPT.format(text=full[:6000]), True),
        # some free models refuse json mode outright; ask in plain text and parse loosely
        (ENTITY_PROMPT.format(text=full[:2500])
         + "\n\nOutput the raw JSON object only. No prose, no code fences.", False),
    ]
    errors = []
    for prompt, json_out in attempts:
        try:
            raw = await llm.reason(prompt, json_out=json_out)
            data = parse_json(raw)
            # a partial object still tells us which fields the site does not state
            if isinstance(data, dict) and any(k in data for k in
                                              ("what", "who", "where", "price", "proof")):
                ctx["entity"] = data
                ctx["entity_mock"] = False
                ctx["entity_text_words"] = H.word_count(full[:6000 if json_out else 2500])
                return ctx
            errors.append("model replied but not with usable JSON: "
                          + (raw or "")[:120].replace("\n", " "))
        except Exception as e:                         # noqa: BLE001
            errors.append(f"{type(e).__name__}: {str(e)[:160]}")
    ctx["entity_error"] = " | ".join(errors[:2])
    print(f"[readback] machine-readback test failed — {ctx['entity_error']}")
    return ctx


def _plausible_answer(key: str, val: str, brand: str) -> tuple[bool, str]:
    """A model that echoes the brand name under 'who is the customer' has not
    answered. Counting that as a pass is how this check reported 100% on a site
    whose audience is nowhere stated."""
    v = val.strip().lower().rstrip(".")
    if not v or "not stated" in v or v in {"n/a", "none", "unknown", "unclear"}:
        return False, "empty"
    if brand and len(brand) > 3 and v.replace(brand, "").strip(" ,.-") == "":
        return False, "it just repeats the business name"
    if key in ("who", "what", "where") and len(v.split()) < 2:
        return False, "too vague to be useful"
    return True, ""


def analyze(site, ctx) -> list[CheckResult]:
    return [
        _entity_test(site, ctx),
        _organization_schema(site),
        _homepage_clarity(site),
        _contact_facts(site),
    ]


# ------------------------------------------------------------------ 1
def _entity_test(site, ctx) -> CheckResult:
    entity = ctx.get("entity")
    if not entity:
        return CheckResult(
            id="entity_readback", name="What a machine can tell about you", category=CATEGORY,
            weight=0.35, score=0, status="skipped",
            note="Could not run, so it is excluded from the score rather than guessed at. "
                 f"Reason: {ctx.get('entity_error', 'unknown')}. If this keeps happening on the "
                 "free tier, pin a larger model with REASONING_MODEL in .env.")

    missing, ev = [], []
    brand = site.business_name.strip().lower()
    for key, label in ENTITY_FIELDS:
        val = str(entity.get(key, "") or "").strip()
        stated, why = _plausible_answer(key, val, brand)
        if not stated:
            missing.append(label)
        ev.append(Evidence(
            label=label,
            value=(H.trim(val, 180) if stated else
                   (f"Model returned \u201c{H.trim(val, 60)}\u201d, which is not an answer "
                    f"({why})" if val else "NOT STATED anywhere a crawler can read")),
            where=site.home.final_url or site.input_url))
    if entity.get("one_line_summary"):
        ev.insert(0, Evidence(
            label="How an AI engine would describe you, using only your site",
            value=H.trim(str(entity["one_line_summary"]), 260),
            where=site.home.final_url or site.input_url,
            snippet=f"Model read {ctx.get('entity_text_words', 0):,} words of your "
                    f"server-rendered text and had no other information."))

    filled = len(ENTITY_FIELDS) - len(missing)
    score = filled / len(ENTITY_FIELDS)
    status = "pass" if score >= 0.85 else ("warn" if score >= 0.5 else "fail")
    if missing:
        plain = (f"We gave an AI model nothing but the text of your site and asked it the "
                 f"questions a customer asks. It could not answer {len(missing)} of "
                 f"{len(ENTITY_FIELDS)}: {', '.join(m.lower() for m in missing)}. When an engine "
                 "cannot answer these from your pages, it either skips you or fills the gap from "
                 "a directory listing you don't control.")
    else:
        plain = ("An AI model reading only your website could answer every basic customer "
                 "question. That is exactly the state you want — the engine has no reason to "
                 "guess or to prefer a third-party description of you.")

    return CheckResult(
        id="entity_readback", name="What a machine can tell about you", category=CATEGORY,
        weight=0.35, score=score, status=status, plain_english=plain, evidence=ev, effort=2,
        fix=Fix(summary="Put the missing facts in plain sentences on your homepage and About "
                        "page — not in an image, a video, or a slogan.",
                steps=[f"Add a sentence that states: {m.lower()}." for m in missing]
                      or ["Nothing to fix here."],
                snippet_lang="html",
                snippet_caption="A pattern that answers all six at once — adapt the wording",
                snippet=f"""<section>
  <h1>{site.business_name} — [what you sell] for [who you sell it to]</h1>
  <p>
    {site.business_name} is a [category] based in [city, country], serving
    [customer type] since [year]. We [describe the service in one plain sentence].
    Plans start at [₹/$ amount] per [unit].
  </p>
  <ul>
    <li><strong>Who it's for:</strong> [customer type and their situation]</li>
    <li><strong>What it costs:</strong> [price or "from X"]</li>
    <li><strong>Proof:</strong> [number of customers, years, certification, named client]</li>
    <li><strong>Get started:</strong> <a href="/contact">[the actual next step]</a></li>
  </ul>
</section>"""))


# ------------------------------------------------------------------ 2
def _organization_schema(site) -> CheckResult:
    nodes = []
    for p in site.pages[:5]:
        nodes += H.jsonld_nodes(p)
    types = H.schema_types(nodes)
    org = H.node_of_type(nodes, "Organization", "LocalBusiness", "Corporation", "Store")
    ev = [Evidence(label="Structured data found across your pages",
                   value=", ".join(sorted(types)) or "None",
                   where=site.home.final_url or site.input_url)]
    wanted = ["name", "url", "description", "sameAs", "address", "telephone", "logo"]
    present = [k for k in wanted if org and org.get(k)] if org else []
    if org:
        ev.append(Evidence(
            label="Your Organization record", value=f"Contains: {', '.join(present) or 'name only'}",
            where=site.home.final_url or site.input_url,
            snippet=H.as_snippet({k: org[k] for k in present[:6]})[:600]))
        missing = [k for k in wanted if k not in present]
        if missing:
            ev.append(Evidence(label="Missing from that record", value=", ".join(missing),
                               where=site.home.final_url or site.input_url))
        score = len(present) / len(wanted)
    else:
        score = 0.0
        ev.append(Evidence(label="Organization / LocalBusiness record", value="Not present",
                           where=site.home.final_url or site.input_url))

    status = "pass" if score >= 0.8 else ("warn" if score >= 0.4 else "fail")
    plain = ("Structured data is a small block of hidden code that states your business facts in "
             "a format machines read without guessing — name, location, phone, and the links to "
             "your other profiles. "
             + ("Yours is complete." if score >= 0.8 else
                "Without it, an engine has to infer these from your page copy, and it often gets "
                "them wrong or attributes them to a directory site instead of to you."))
    return CheckResult(
        id="organization_schema", name="Business facts in structured data", category=CATEGORY,
        weight=0.25, score=score, status=status, plain_english=plain, evidence=ev, effort=1,
        jargon={"structured data (JSON-LD)": "A hidden block of code in your page that lists "
                                             "facts about your business in a standard format. "
                                             "Invisible to visitors, read by search and AI engines."},
        fix=Fix(summary="Add one Organization block to every page, in the <head>.",
                steps=["Fill in the values below — every field matters, especially sameAs.",
                       "sameAs is the list of other places you exist online. It is how an engine "
                       "confirms you are the same business it saw on LinkedIn or Google Maps.",
                       "Paste it inside <head> on every page (usually your site-wide layout file).",
                       "Validate at validator.schema.org before you ship."],
                snippet_lang="html",
                snippet_caption="Paste inside <head>",
                snippet=f"""<script type="application/ld+json">
{{
  "@context": "https://schema.org",
  "@type": "Organization",
  "name": "{site.business_name}",
  "url": "{site.origin}",
  "logo": "{site.origin}/logo.png",
  "description": "[One sentence: what you do, for whom, where.]",
  "telephone": "[+91 ...]",
  "email": "[hello@{site.domain}]",
  "address": {{
    "@type": "PostalAddress",
    "streetAddress": "[street]", "addressLocality": "[city]",
    "addressRegion": "[state]", "postalCode": "[pin]", "addressCountry": "[IN]"
  }},
  "sameAs": [
    "https://www.linkedin.com/company/[handle]",
    "https://www.google.com/maps/place/[your listing]",
    "https://[your other profiles]"
  ]
}}
</script>"""))


# ------------------------------------------------------------------ 3
VAGUE = re.compile(r"\b(solutions?|innovat\w+|empower\w*|seamless|world[- ]class|cutting[- ]edge|"
                   r"next[- ]gen\w*|synerg\w+|transform\w+|unlock\w*|elevate|revolution\w*|"
                   r"best[- ]in[- ]class|leverage|holistic)\b", re.I)


def _homepage_clarity(site) -> CheckResult:
    home = site.home
    title = (home.soup.title.string or "").strip() if home.soup.title else ""
    desc = H.meta(home, "description")
    h1s = [h["text"] for h in H.headings(home) if h["level"] == 1]
    h1 = h1s[0] if h1s else ""
    ev = [
        Evidence(label="Page title", value=title or "Missing",
                 where=home.final_url or home.url, snippet=title),
        Evidence(label="Meta description", value=desc or "Missing",
                 where=home.final_url or home.url, snippet=desc),
        Evidence(label="Main heading (H1)",
                 value=h1 or ("Missing" if not h1s else ""),
                 where=home.final_url or home.url, snippet=h1),
    ]
    if len(h1s) > 1:
        ev.append(Evidence(label="Multiple H1 headings", value=f"{len(h1s)} found — "
                           "a crawler cannot tell which is the page's subject",
                           where=home.final_url or home.url, snippet=" | ".join(h1s[:4])))

    score, issues = 1.0, []
    if not title:
        score -= 0.35; issues.append("no page title")
    if not desc:
        score -= 0.2; issues.append("no meta description")
    if not h1:
        score -= 0.25; issues.append("no main heading")
    blob = f"{title} {desc} {h1}"
    buzz = sorted({m.group(0).lower() for m in VAGUE.finditer(blob)})
    if buzz:
        score -= 0.2
        issues.append("buzzwords instead of a plain description")
        ev.append(Evidence(label="Vague marketing language in your key labels",
                           value=", ".join(buzz),
                           where=home.final_url or home.url, snippet=H.trim(blob, 240)))
    if title and len(title.split()) <= 2:
        score -= 0.15; issues.append("title is just your brand name")

    score = max(0.0, score)
    status = "pass" if score >= 0.85 else ("warn" if score >= 0.5 else "fail")
    plain = ("Your title, description and main heading are the first thing every engine reads and "
             "the most likely lines to be quoted back to a customer. "
             + (f"Problems found: {', '.join(issues)}. A heading that says what you do beats a "
                "heading that sounds impressive — engines match on the words a customer typed."
                if issues else "Yours state plainly what you do."))
    return CheckResult(
        id="homepage_clarity", name="Your homepage says what you do", category=CATEGORY,
        weight=0.20, score=score, status=status, plain_english=plain, evidence=ev, effort=1,
        fix=Fix(summary="Rewrite the title, description and H1 so a stranger knows what you sell "
                        "in five seconds.",
                steps=["Title: [What you do] | [Business name] — under 60 characters.",
                       "H1: repeat the offer in customer words, not brand words.",
                       "Meta description: one sentence with the offer, the customer and the "
                       "location. This is often the exact line an engine quotes."],
                snippet_lang="html",
                snippet_caption="Replace in <head> — fill the brackets",
                snippet=f"""<title>[What you do, in customer words] | {site.business_name}</title>
<meta name="description"
      content="{site.business_name} provides [service] for [customer type] in [location].
               [One concrete differentiator with a number.] [Price or how to start.]" />
<h1>[What you do] for [who you do it for]</h1>"""))


# ------------------------------------------------------------------ 4
# Deliberately strict. The loose version matched contract clause numbering
# ("11.5. 11.6", "1798.100-1798.199") and reported it as a phone number.
PHONE_RE = re.compile(
    r"(?<![\d.\w])(\+?\d{1,4}(?:[\s.\-()]{1,2}\d{1,5}){1,5})(?![\d.])")


def _plausible_phone(raw: str) -> bool:
    raw = raw.strip().strip(".,;:")
    digits = re.sub(r"\D", "", raw)
    if not 9 <= len(digits) <= 15:      # 9 = shortest real number with area code
        return False
    if not re.search(r"[\s.\-()]", raw):   # a bare run of digits is an ID, not a phone
        return False
    # decimals and version-style numbering are not phone numbers
    if re.search(r"\d\.\d", raw) and "+" not in raw:
        return False
    if raw.count(".") > 1:
        return False
    if re.fullmatch(r"(19|20)\d{2}", digits):          # a year
        return False
    return True
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
ADDR_HINT = re.compile(r"\b(street|st\.|road|rd\.|avenue|ave|suite|floor|block|sector|"
                       r"pin ?code|zip|postal)\b", re.I)


def _contact_facts(site) -> CheckResult:
    text = " ".join(H.main_text(p) for p in site.pages)
    raw = " ".join((p.html or "") for p in site.pages)
    # tel: links are the strongest signal — take them first, then fall back to text
    phones = []
    for pg in site.pages:
        for a in pg.soup.select('a[href^="tel:"]'):
            v = a["href"].replace("tel:", "").strip()
            if v and v not in phones:
                phones.append(v)
    for m in PHONE_RE.finditer(text):
        v = m.group(0).strip()
        if _plausible_phone(v) and v not in phones:
            phones.append(v)
    phones = phones[:4]
    emails = sorted(set(EMAIL_RE.findall(raw)))[:4]
    has_addr = bool(ADDR_HINT.search(text))
    nodes = [n for p in site.pages[:5] for n in H.jsonld_nodes(p)]
    addr_node = H.node_of_type(nodes, "PostalAddress")

    ev = [
        Evidence(label="Phone number in readable text", value=", ".join(phones) or "None found",
                 where=site.input_url),
        Evidence(label="Email address", value=", ".join(emails) or "None found",
                 where=site.input_url),
        Evidence(label="Physical address",
                 value=("In structured data" if addr_node else
                        "Mentioned in page text" if has_addr else "None found"),
                 where=site.input_url,
                 snippet=H.as_snippet(addr_node)[:300] if addr_node else None),
    ]
    got = sum([bool(phones), bool(emails), bool(addr_node or has_addr)])
    score = got / 3
    status = "pass" if score == 1 else ("warn" if score >= 0.5 else "fail")
    plain = ("When someone asks an AI engine for a provider near them, the engine needs a "
             "location, a phone number and an email it can read as text. "
             + ("All three are present." if score == 1 else
                "Missing details push you out of 'near me' style answers entirely, and if these "
                "live only inside an image or a contact form, no crawler can read them."))
    return CheckResult(
        id="contact_facts", name="Contact details a machine can read", category=CATEGORY,
        weight=0.20, score=score, status=status, plain_english=plain, evidence=ev, effort=1,
        fix=Fix(summary="Put your phone, email and postal address in the page footer as real "
                        "text, and mirror them in structured data.",
                steps=["Add them to the footer of every page — text, not an image.",
                       "Use the exact same wording everywhere, including your Google Business "
                       "Profile and LinkedIn. Engines cross-check, and a mismatch reads as two "
                       "different businesses.",
                       "Add the ContactPoint block below to your Organization schema."],
                snippet_lang="html",
                snippet_caption="Add to your existing Organization JSON-LD",
                snippet="""  "contactPoint": {
    "@type": "ContactPoint",
    "telephone": "[+91 20 1234 5678]",
    "email": "[hello@example.com]",
    "contactType": "sales",
    "areaServed": "[IN]",
    "availableLanguage": ["English"]
  }"""))