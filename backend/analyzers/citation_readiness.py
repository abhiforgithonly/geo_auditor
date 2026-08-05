"""Is your content shaped like something an AI answer can lift?

Retrieval works on passages, not pages. An engine pulls a heading plus the text
under it, and drops it into an answer. So the unit we grade is the chunk: does
each heading make a claim, and is the claim answered directly beneath it?
"""
from __future__ import annotations

import re

import config
from models import CheckResult, Evidence, Fix
from . import helpers as H

CATEGORY = "citation_readiness"


def analyze(site, ctx) -> list[CheckResult]:
    return [
        _answer_first(site),
        _question_coverage(site, ctx),
        _extractable_facts(site),
        _text_in_images(site),
    ]


# ------------------------------------------------------------------ 1
HEDGE = re.compile(r"^(in (today's|this)|at [A-Z][\w ]+, we|we are (a|an|the)|welcome to|"
                   r"as (a|the) leading|when it comes to|in the world of|it is (important|worth))",
                   re.I)


def _link_density(el) -> float:
    """Share of a block's words that sit inside links. Nav menus run near 1.0."""
    total = H.word_count(el.get_text(" ")) if el else 0
    if not total:
        return 1.0
    linked = sum(H.word_count(a.get_text(" ")) for a in el.select("a"))
    return linked / total


def _answer_first(site) -> CheckResult:
    chunks, nav_blocks = [], 0
    for p in site.pages:
        for c in H.heading_answer_pairs(p, config.ANSWER_GAP_WORDS):
            if c["words"] < 12:
                continue
            # A heading followed by a wall of links is a menu, not a passage. Counting
            # it as a quotable answer is how this check produced false 100% scores.
            if c.get("link_density", 0) > 0.6:
                nav_blocks += 1
                continue
            c["url"] = p.final_url or p.url
            chunks.append(c)
    if not chunks:
        return CheckResult(
            id="answer_first", name="Passages an engine can lift", category=CATEGORY,
            weight=0.30, score=0.0, status="fail",
            plain_english="We found no heading with readable text under it on any page we could "
                          "read. AI engines quote a heading plus the passage beneath it; with no "
                          "such structure there is nothing for them to take.",
            evidence=[Evidence(label="Headings with body text under them", value="0 found",
                               where=site.input_url)],
            effort=3,
            fix=Fix(summary="Break your pages into headed sections, each answering one question.",
                    steps=["Give every section an H2 that states the question or the claim.",
                           "Answer it in the first sentence under that heading."]))

    good, weak = [], []
    for c in chunks:
        fs = c["first_sentence"]
        direct = bool(fs) and not HEDGE.search(fs) and 6 <= H.word_count(fs) <= 60
        (good if direct else weak).append(c)

    ratio = len(good) / len(chunks)
    # A handful of chunks is not evidence of a healthy site — it usually means the
    # pages have almost no headed structure at all. Cap the score and say so.
    small_sample = len(chunks) < 8
    if small_sample:
        ratio = min(ratio, 0.6)
    ev = [Evidence(label="Passages checked",
                   value=f"{len(chunks)} heading-and-answer blocks across "
                         f"{len(site.pages)} pages"
                         + (" — too few to structure an answer from" if small_sample else ""),
                   where=site.input_url)]
    if nav_blocks:
        ev.append(Evidence(
            label="Headings followed by navigation rather than content",
            value=f"{nav_blocks} excluded from this score — a menu is not a quotable passage",
            where=site.input_url))
    for c in good[:2]:
        ev.append(Evidence(label="Working well — quotable as-is",
                           value=H.trim(c["heading"], 90), where=c["url"],
                           snippet=f"{c['heading']}\n→ {H.trim(c['first_sentence'], 260)}"))
    for c in weak[:4]:
        why = ("the first sentence is a warm-up, not an answer" if HEDGE.search(c["first_sentence"] or "")
               else "no clear opening sentence" if not c["first_sentence"]
               else f"the opening sentence runs {H.word_count(c['first_sentence'])} words")
        ev.append(Evidence(label=f"Not quotable — {why}",
                           value=H.trim(c["heading"], 90), where=c["url"],
                           snippet=f"{c['heading']}\n→ {H.trim(c['first_sentence'] or c['body'], 260)}"))

    status = ("warn" if small_sample else
              "pass" if ratio >= 0.6 else "warn" if ratio >= 0.35 else "fail")
    plain = (f"{len(good)} of {len(chunks)} sections ({ratio*100:.0f}%) answer their own heading "
             "in the first sentence. This matters more than page-level quality: an AI engine "
             "grabs one section, not a whole page. Sections that open with a warm-up sentence "
             "get skipped, because the useful line is buried too deep to survive the cut.")
    if small_sample:
        plain = (f"We found only {len(chunks)} real heading-and-answer blocks across your site. "
                 "AI engines assemble answers from passages, and your pages barely have any — "
                 "there is little here to retrieve regardless of how good the writing is. "
                 "Sections need headings that state a question or claim.")
    elif ratio >= 0.6:
        plain = (f"{len(good)} of {len(chunks)} sections ({ratio*100:.0f}%) answer their heading "
                 "in the first sentence, so an engine can lift them straight into an answer.")

    return CheckResult(
        id="answer_first", name="Passages an engine can lift", category=CATEGORY,
        weight=0.30, score=ratio, status=status, plain_english=plain, evidence=ev, effort=2,
        jargon={"passage / chunk": "AI engines split your page into small pieces and store each "
                                   "one separately. When they answer a question they retrieve a "
                                   "piece, not the page — so each piece has to stand alone."},
        fix=Fix(summary="Move the answer to the top of every section. Context goes after.",
                steps=["For each weak section above, delete the opening warm-up sentence.",
                       "Start with a 15–35 word sentence that answers the heading outright, "
                       "including the specific number, price or timeframe.",
                       "Keep the persuasive copy — just put it in sentence two onward.",
                       "Repeat the key noun in the answer instead of using 'we' or 'it', so the "
                       "sentence still makes sense when quoted out of context."],
                snippet_lang="markdown",
                snippet_caption="Before and after",
                snippet="""## How long does installation take?

BEFORE
In today's fast-moving world, our customers value speed above all. That's why
we've invested heavily in our process...

AFTER
A standard installation takes 2 to 4 hours, and most homes are finished the
same day. Larger properties over 3,000 sq ft take a second visit.
[then the persuasive copy, the process, the story — all of it, just underneath]"""))


# ------------------------------------------------------------------ 2
BUYER_INTENTS = {
    "price": (r"\b(price|pricing|cost|fee|rate|how much|charges|plans?)\b",
              "what it costs"),
    "comparison": (r"\b(vs\.?|versus|compare|comparison|alternative|instead of)\b",
                   "how you compare to alternatives"),
    "process": (r"\b(how (it|we) works?|process|steps|what to expect|timeline)\b",
                "how the service actually works"),
    "faq": (r"\b(faq|frequently asked|common questions|questions)\b",
            "the questions customers ask before buying"),
    "proof": (r"\b(case stud\w+|results|testimonial|review|success stor\w+|clients?)\b",
              "evidence that it works"),
    "who": (r"\b(who (we|it'?s) for|ideal for|suited|not for|right for)\b",
            "who it is and isn't for"),
}


def _question_coverage(site, ctx) -> CheckResult:
    corpus = " ".join(
        [(p.final_url or p.url) for p in site.pages]
        + [h["text"] for p in site.pages for h in H.headings(p)]
        + [H.main_text(p)[:3000] for p in site.pages]
    )
    ev, covered, missing = [], [], []
    for key, (pat, label) in BUYER_INTENTS.items():
        hits = re.findall(pat, corpus, re.I)
        where = None
        for p in site.pages:
            hay = (p.final_url or p.url) + " " + " ".join(h["text"] for h in H.headings(p))
            if re.search(pat, hay, re.I):
                where = p.final_url or p.url
                break
        if len(hits) >= 2:
            covered.append(label)
            ev.append(Evidence(label=f"Covered — {label}",
                               value=f"{len(hits)} mentions" + (" (has its own page/section)"
                                                                if where else ""),
                               where=where or site.input_url))
        else:
            missing.append(label)
            ev.append(Evidence(label=f"Not covered — {label}",
                               value="No page, heading or section addresses this",
                               where=site.input_url))

    q_headings = [h["text"] for p in site.pages for h in H.headings(p)
                  if H.is_question_shaped(h["text"])]
    ev.append(Evidence(label="Headings written as questions",
                       value=f"{len(q_headings)} found",
                       where=site.input_url,
                       snippet="\n".join(q_headings[:6]) or "(none)"))

    probes = [p for p in (ctx.get("probes") or []) if not p.is_mock and not p.error]
    lost = [p.query for p in probes if not p.mentioned][:4]
    if lost:
        ev.append(Evidence(
            label="Real questions you lost in the live test",
            value=f"{len(lost)} question(s) where an engine recommended someone else",
            where=site.input_url, snippet="\n".join(lost)))

    base = len(covered) / len(BUYER_INTENTS)
    bonus = 0.15 if len(q_headings) >= 3 else 0.0
    score = min(1.0, base * 0.85 + bonus)
    status = "pass" if score >= 0.75 else ("warn" if score >= 0.45 else "fail")
    plain = ("People ask AI engines full questions — about price, fit, process and alternatives. "
             "Your site answers " + (", ".join(covered) if covered else "none of these") + ". "
             + (f"It says nothing about {', '.join(missing)}. When your site is silent on a "
                "question, the engine answers it using a competitor's page — and recommends "
                "that competitor in the same breath." if missing else
                "That covers the full buying question set."))
    return CheckResult(
        id="question_coverage", name="Covers the questions buyers actually ask", category=CATEGORY,
        weight=0.25, score=score, status=status, plain_english=plain, evidence=ev, effort=3,
        fix=Fix(summary="Publish one page per unanswered question, titled as the question.",
                steps=[f"Write a page or section that answers: {m}." for m in missing]
                      or ["Add three more question-shaped headings to existing pages."],
                snippet_lang="html",
                snippet_caption="FAQ markup — this is what produces the answer boxes",
                snippet="""<script type="application/ld+json">
{
  "@context": "https://schema.org",
  "@type": "FAQPage",
  "mainEntity": [
    {
      "@type": "Question",
      "name": "How much does [your service] cost?",
      "acceptedAnswer": {
        "@type": "Answer",
        "text": "[Answer in 1-3 sentences with a real number. Do not say 'it depends' — say what it depends on and give a range.]"
      }
    },
    {
      "@type": "Question",
      "name": "How is [you] different from [the obvious alternative]?",
      "acceptedAnswer": {
        "@type": "Answer",
        "text": "[Name the alternative. State the honest trade-off. Engines reward pages that admit what they are not good at.]"
      }
    }
  ]
}
</script>"""))


# ------------------------------------------------------------------ 3
def _extractable_facts(site) -> CheckResult:
    totals = {"lists": 0, "tables": 0, "numbers_with_units": 0, "currency": 0,
              "definition_lists": 0}
    per_page = []
    for p in site.pages:
        e = H.extractables(p)
        for k in totals:
            totals[k] += e[k]
        per_page.append((p.final_url or p.url, e))

    ev = [
        Evidence(label="Specific figures with units (prices, %, timeframes, quantities)",
                 value=f"{totals['numbers_with_units']} across {len(site.pages)} pages",
                 where=site.input_url),
        Evidence(label="Comparison tables", value=f"{totals['tables']} found",
                 where=next((u for u, e in per_page if e["tables"]), site.input_url)),
        Evidence(label="Bulleted or numbered lists", value=f"{totals['lists']} list items",
                 where=site.input_url),
        Evidence(label="Prices stated as a number", value=f"{totals['currency']} occurrences",
                 where=next((u for u, e in per_page if e["currency"]), site.input_url)),
    ]
    sample = _sample_facts(site)
    if sample:
        ev.append(Evidence(label="Examples of facts an engine could quote",
                           value=f"{len(sample)} found",
                           where=site.input_url, snippet="\n".join(sample[:5])))

    density = totals["numbers_with_units"] / max(len(site.pages), 1)
    score = min(1.0, density / 12) * 0.5 \
        + (0.2 if totals["tables"] else 0) \
        + (0.15 if totals["currency"] else 0) \
        + (0.15 if totals["lists"] >= 10 else 0)
    score = round(min(1.0, score), 3)
    status = "pass" if score >= 0.7 else ("warn" if score >= 0.4 else "fail")
    plain = ("AI engines prefer sources that state checkable facts — a price, a percentage, a "
             "turnaround time, a number of customers. Vague copy gives them nothing to stand on. "
             f"We found {totals['numbers_with_units']} specific figures across your pages"
             + (f", {totals['tables']} table(s)" if totals["tables"] else ", and no tables")
             + ". " + ("That is a strong, quotable base." if score >= 0.7 else
                       "Adding real numbers is the cheapest way to become quotable."))
    return CheckResult(
        id="extractable_facts", name="Contains facts worth quoting", category=CATEGORY,
        weight=0.25, score=score, status=status, plain_english=plain, evidence=ev, effort=2,
        fix=Fix(summary="Replace adjectives with numbers, and put your options in a table.",
                steps=["Find every claim like 'fast', 'affordable', 'trusted by many'.",
                       "Replace each with the number behind it: '2-hour response', '₹4,999 "
                       "per month', '340 clients since 2019'.",
                       "Add one comparison table — plans, packages, or you versus the "
                       "alternatives. Tables are the single most-lifted structure in AI answers.",
                       "Date your figures ('as of March 2026') so an engine can tell they're current."],
                snippet_lang="html",
                snippet_caption="A table structured the way engines parse best",
                snippet="""<table>
  <caption>[Your name] plans and pricing, updated [Month Year]</caption>
  <thead>
    <tr><th>Plan</th><th>Price</th><th>Best for</th><th>Turnaround</th></tr>
  </thead>
  <tbody>
    <tr><td>Starter</td><td>₹[X]/mo</td><td>[who]</td><td>[N days]</td></tr>
    <tr><td>Growth</td><td>₹[Y]/mo</td><td>[who]</td><td>[N days]</td></tr>
  </tbody>
</table>"""))


FACT_RE = re.compile(r"[^.]*?\b\d[\d,.]*\s?(?:%|percent|years?|hours?|days?|clients?|customers?|"
                     r"projects?|countries|[₹$€£]\s?\d[\d,]*)[^.]*\.", re.I)


def _sample_facts(site) -> list[str]:
    out = []
    for p in site.pages:
        for m in FACT_RE.finditer(H.main_text(p)):
            s = H.trim(m.group(0).strip(), 140)
            if 20 < len(s) and s not in out:
                out.append(s)
            if len(out) >= 6:
                return out
    return out


# ------------------------------------------------------------------ 4
def _text_in_images(site) -> CheckResult:
    imgs, no_alt, weak_alt = 0, [], []
    for p in site.pages:
        for img in p.soup.select("img"):
            imgs += 1
            alt = (img.get("alt") or "").strip()
            src = img.get("src") or img.get("data-src") or ""
            if not alt:
                no_alt.append((src, p.final_url or p.url))
            elif len(alt.split()) <= 2 or re.fullmatch(r"[\w\-.]+\.(png|jpe?g|svg|webp)", alt, re.I):
                weak_alt.append((alt, src, p.final_url or p.url))

    infographic = [(src, u) for src, u in no_alt
                   if re.search(r"(infographic|chart|pricing|table|diagram|menu|price)", src, re.I)]
    ev = [Evidence(label="Images checked", value=f"{imgs} across {len(site.pages)} pages",
                   where=site.input_url)]
    if no_alt:
        ev.append(Evidence(label="Images with no alt text",
                           value=f"{len(no_alt)} — invisible to every AI engine",
                           where=no_alt[0][1],
                           snippet="\n".join(s for s, _ in no_alt[:5])))
    if weak_alt:
        ev.append(Evidence(label="Alt text that describes nothing",
                           value=f"{len(weak_alt)} (e.g. \"{weak_alt[0][0]}\")",
                           where=weak_alt[0][2],
                           snippet="\n".join(f'{a}  ←  {s}' for a, s, _ in weak_alt[:5])))
    if infographic:
        ev.append(Evidence(
            label="Likely information locked inside an image",
            value=f"{len(infographic)} image(s) named like pricing tables, menus or charts, "
                  "with no text alternative",
            where=infographic[0][1],
            snippet="\n".join(s for s, _ in infographic[:4])))

    if imgs == 0:
        return CheckResult(id="text_in_images", name="Nothing important trapped in images",
                           category=CATEGORY, weight=0.20, score=1.0, status="pass",
                           plain_english="No images found on the pages we read, so nothing is "
                                         "hidden inside one.",
                           evidence=ev, effort=1)
    bad = len(no_alt) + 0.5 * len(weak_alt)
    score = max(0.0, 1 - bad / max(imgs, 1)) * (0.5 if infographic else 1.0)
    status = "pass" if score >= 0.75 else ("warn" if score >= 0.4 else "fail")
    plain = (f"{len(no_alt)} of your {imgs} images carry no text description. AI engines read "
             "text; an image is a blank space to them. If your prices, your process diagram or "
             "your menu only exist as a picture, the engine cannot answer questions about them "
             "— and will use a competitor who wrote theirs out.")
    if score >= 0.75:
        plain = (f"Almost all of your {imgs} images carry descriptions, so the information in "
                 "them is still readable by an engine.")
    return CheckResult(
        id="text_in_images", name="Nothing important trapped in images", category=CATEGORY,
        weight=0.20, score=score, status=status, plain_english=plain, evidence=ev, effort=2,
        jargon={"alt text": "A short written description attached to an image. Screen readers "
                            "and AI crawlers read it in place of the picture."},
        fix=Fix(summary="Write out in HTML anything an image is currently carrying, and describe "
                        "every image in its alt attribute.",
                steps=["Any pricing table, menu, spec sheet or process diagram that exists only "
                       "as an image: retype it as real HTML text on the page. Keep the image too.",
                       "Give every image an alt attribute that says what it shows, in a sentence.",
                       "Skip alt text only for purely decorative images — use alt=\"\" there."],
                snippet_lang="html",
                snippet_caption="Pattern for an image carrying information",
                snippet="""<figure>
  <img src="/pricing-table.png"
       alt="Pricing table: Starter ₹4,999/month, Growth ₹12,999/month, Enterprise custom." />
  <figcaption>
    Starter — ₹4,999/month, up to 5 users. Growth — ₹12,999/month, up to 25 users
    and priority support. Enterprise — custom pricing, unlimited users.
  </figcaption>
</figure>"""))
