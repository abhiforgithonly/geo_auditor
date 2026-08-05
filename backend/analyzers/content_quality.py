"""Is there substance underneath the structure?

Structure makes a page liftable; substance makes it worth lifting. These checks
look for the three things that make an engine drop a source: it is undated, it
is thin, or it is the same generic paragraph every competitor also published.
"""
from __future__ import annotations

import re
from collections import Counter
from datetime import datetime, timezone

import config
from models import CheckResult, Evidence, Fix
from . import helpers as H

CATEGORY = "content_quality"


def analyze(site, ctx) -> list[CheckResult]:
    return [
        _freshness(site),
        _depth(site),
        _specificity(site),
        _boilerplate(site),
    ]


# ------------------------------------------------------------------ 1
def _freshness(site) -> CheckResult:
    now = datetime.now(timezone.utc)
    dated, undated = [], []
    for p in site.pages:
        d = H.newest_date(p)
        (dated if d else undated).append((p, d))

    ev = [Evidence(label="Pages carrying a visible or coded date",
                   value=f"{len(dated)} of {len(site.pages)}",
                   where=site.input_url)]
    if dated:
        newest = max(d for _, d in dated)
        oldest = min(d for _, d in dated)
        age_days = (now - newest).days
        ev.append(Evidence(label="Most recent date found on the site",
                           value=f"{newest:%d %b %Y} ({age_days} days ago)",
                           where=max(dated, key=lambda x: x[1])[0].final_url))
        ev.append(Evidence(label="Oldest dated page we read",
                           value=f"{oldest:%d %b %Y}",
                           where=min(dated, key=lambda x: x[1])[0].final_url))
    else:
        age_days = 9999
    if undated:
        ev.append(Evidence(
            label="Pages with no date at all",
            value=f"{len(undated)} — an engine cannot tell if these are current",
            where=undated[0][0].final_url or undated[0][0].url,
            snippet="\n".join((p.final_url or p.url) for p, _ in undated[:5])))

    coverage = len(dated) / max(len(site.pages), 1)
    recency = 1.0 if age_days <= 180 else 0.7 if age_days <= 365 else \
        0.4 if age_days <= config.STALE_CONTENT_DAYS else 0.1
    score = round(coverage * 0.5 + recency * 0.5, 3)
    status = "pass" if score >= 0.7 else ("warn" if score >= 0.4 else "fail")
    plain = ("AI engines strongly prefer sources they can date, because a stale answer is a "
             "wrong answer. "
             + (f"Only {len(dated)} of your {len(site.pages)} pages carry a date. "
                if coverage < 0.8 else "")
             + (f"Your most recent content is {age_days} days old. "
                if age_days < 9000 else "We could not find a single date on your site. ")
             + ("Undated pages get quietly ranked below dated competitors, even when yours "
                "is better." if score < 0.7 else "That reads as an actively maintained site."))
    return CheckResult(
        id="content_freshness", name="Content is dated and current", category=CATEGORY,
        weight=0.30, score=score, status=status, plain_english=plain, evidence=ev, effort=1,
        fix=Fix(summary="Show a 'last updated' date on every substantive page, and refresh the "
                        "oldest ones.",
                steps=["Add a visible line near the top: 'Last updated: 12 March 2026'.",
                       "Add the matching dateModified to your structured data (snippet below).",
                       "Update genuinely — change a number, add a paragraph. Engines compare "
                       "the claimed date against the content they've seen before.",
                       "Put the year in the title of anything time-sensitive: 'Pricing (2026)'."],
                snippet_lang="html",
                snippet_caption="Visible date plus the machine-readable version",
                snippet="""<p class="updated">
  Last updated: <time datetime="2026-03-12">12 March 2026</time>
</p>

<script type="application/ld+json">
{
  "@context": "https://schema.org",
  "@type": "WebPage",
  "name": "[Page title]",
  "datePublished": "2025-06-01",
  "dateModified": "2026-03-12"
}
</script>"""))


# ------------------------------------------------------------------ 2
def _depth(site) -> CheckResult:
    counts = [(p, H.word_count(H.main_text(p))) for p in site.pages]
    thin = [(p, w) for p, w in counts if w < config.THIN_PAGE_WORDS]
    median = sorted(w for _, w in counts)[len(counts) // 2] if counts else 0
    ev = [Evidence(label="Typical page length (readable text)",
                   value=f"{median:,} words", where=site.input_url),
          Evidence(label="Longest page",
                   value=f"{max((w for _, w in counts), default=0):,} words",
                   where=max(counts, key=lambda x: x[1])[0].final_url if counts else None)]
    if thin:
        ev.append(Evidence(
            label=f"Pages under {config.THIN_PAGE_WORDS} words",
            value=f"{len(thin)} of {len(counts)}",
            where=thin[0][0].final_url or thin[0][0].url,
            snippet="\n".join(f"{w:>5} words  {p.final_url or p.url}" for p, w in thin[:6])))

    score = min(1.0, median / 700) * 0.6 + (1 - len(thin) / max(len(counts), 1)) * 0.4
    score = round(min(1.0, score), 3)
    status = "pass" if score >= 0.7 else ("warn" if score >= 0.4 else "fail")
    plain = (f"Your typical page carries {median:,} words that a crawler can read. "
             + (f"{len(thin)} pages are under {config.THIN_PAGE_WORDS} words. "
                if thin else "")
             + ("Short pages rarely contain a passage complete enough to answer a question, so "
                "engines pass over them for a longer competitor page — length is not the goal, "
                "but a full answer usually needs the room."
                if score < 0.7 else
                "That is enough room for complete answers without padding."))
    return CheckResult(
        id="content_depth", name="Pages are substantial enough to answer a question",
        category=CATEGORY, weight=0.25, score=score, status=status,
        plain_english=plain, evidence=ev, effort=3,
        fix=Fix(summary=("Expand the thin pages listed above into complete answers, or merge "
                         "them." if thin else
                         "Nothing to fix — your pages have room to answer properly."),
                steps=[] if not thin else
                      ["For each thin page: add the sections a customer would need — what's "
                       "included, what it costs, how long it takes, what could go wrong.",
                       "If a page has nothing more to say, merge it into a stronger page and "
                       "redirect it. Fewer, fuller pages beat many stubs.",
                       "Aim for completeness, not word count: stop when the question is fully "
                       "answered."]))


# ------------------------------------------------------------------ 3
FILLER = re.compile(
    r"\b(solutions?|innovative|empower\w*|seamless\w*|world[- ]class|cutting[- ]edge|state of the "
    r"art|passionate|dedicated team|one[- ]stop|bespoke|tailored|holistic|synerg\w+|leverag\w+|"
    r"unparalleled|best[- ]in[- ]class|game[- ]chang\w+|robust|scalable|next[- ]level|"
    r"customer[- ]centric|thought leader\w*)\b", re.I)
CONCRETE = re.compile(r"\b\d[\d,.]*\s?(%|percent|years?|hours?|days?|months?|clients?|customers?|"
                      r"projects?|sq ?ft|km|kg|[₹$€£])|\b(19|20)\d{2}\b", re.I)


def _specificity(site) -> CheckResult:
    text = " ".join(H.main_text(p) for p in site.pages)
    words = max(H.word_count(text), 1)
    fillers = [m.group(0).lower() for m in FILLER.finditer(text)]
    concretes = len(CONCRETE.findall(text))
    filler_rate = len(fillers) / words * 1000
    concrete_rate = concretes / words * 1000

    top = Counter(fillers).most_common(6)
    ev = [
        Evidence(label="Marketing filler",
                 value=f"{len(fillers)} instances ({filler_rate:.1f} per 1,000 words)",
                 where=site.input_url,
                 snippet=", ".join(f"{w} ×{n}" for w, n in top) or "(none)"),
        Evidence(label="Concrete, checkable details",
                 value=f"{concretes} instances ({concrete_rate:.1f} per 1,000 words)",
                 where=site.input_url),
    ]
    for p in site.pages:
        t = H.main_text(p)
        hits = FILLER.findall(t)
        if len(hits) >= 4:
            m = FILLER.search(t)
            start = max(0, m.start() - 120)
            ev.append(Evidence(label="Filler-heavy passage",
                               value=f"{len(hits)} filler phrases on this page",
                               where=p.final_url or p.url,
                               snippet=H.trim(t[start:start + 300], 300)))
            break

    score = round(min(1.0, concrete_rate / 8) * 0.7 + max(0.0, 1 - filler_rate / 6) * 0.3, 3)
    status = "pass" if score >= 0.65 else ("warn" if score >= 0.35 else "fail")
    plain = ("Two sites can say the same thing; the engine quotes the one that says something "
             "checkable. Your copy carries "
             f"{concrete_rate:.1f} specific details and {filler_rate:.1f} filler phrases per "
             "1,000 words. "
             + ("Filler is the phrasing that would read identically on any competitor's site — "
                "an engine has no reason to prefer you when the sentence is interchangeable."
                if score < 0.65 else
                "That balance gives an engine something concrete to attribute to you."))
    return CheckResult(
        id="specificity", name="Says something only you could say", category=CATEGORY,
        weight=0.25, score=score, status=status, plain_english=plain, evidence=ev, effort=3,
        fix=Fix(summary="Swap interchangeable claims for facts from your own business.",
                steps=["Take the filler phrases listed above. For each, ask 'compared to what, "
                       "and by how much?' — the answer is the sentence you should publish.",
                       "Add at least one thing no competitor can copy: your own data, your own "
                       "method with a name, a customer outcome with a number, or an honest "
                       "limitation.",
                       "Stating what you're NOT good at is unusually effective here — engines "
                       "favour sources that show a balanced view when a user asks for a comparison."],
                snippet_lang="markdown",
                snippet_caption="The rewrite pattern",
                snippet="""Interchangeable  →  Attributable

"We deliver world-class solutions"
  → "We've completed 340 rooftop installs across Pune since 2019; the median
     system pays back in 4.2 years at current tariffs."

"Our dedicated team offers bespoke service"
  → "You work with one named engineer from survey to handover. No call centre."

"Cutting-edge technology"
  → "We use [specific product/model], because [specific reason]. It's not the
     cheapest option — if budget is the priority, [alternative] is a better fit."
"""))


# ------------------------------------------------------------------ 4
def _boilerplate(site) -> CheckResult:
    if len(site.pages) < 3:
        return CheckResult(id="boilerplate_ratio", name="Each page has its own content",
                           category=CATEGORY, weight=0.20, score=0, status="skipped",
                           note=f"Only {len(site.pages)} readable page(s) — not enough to "
                                "compare pages against each other.")
    shingles = []
    for p in site.pages:
        # deliberately NOT main_text(): that strips nav and footer, which is the
        # exact thing this check exists to measure.
        words = H.clean_text(p.soup).lower().split()
        shingles.append(set(tuple(words[i:i + 6]) for i in range(max(0, len(words) - 5))))
    # Intersecting across ALL pages is too brittle: one outlier page (a legal
    # page with different chrome) empties the set and every site scores 0%.
    # Count instead the shingles that recur on most pages.
    from collections import Counter
    freq = Counter()
    for sh in shingles:
        freq.update(sh)
    threshold = max(2, int(len(shingles) * 0.6))
    common = {g for g, n in freq.items() if n >= threshold}
    ratios = [len(common & sh) / max(len(sh), 1) for sh in shingles if sh]
    avg = sum(ratios) / max(len(ratios), 1)

    ev = [Evidence(label="Text repeated across most pages (nav, footer, boilerplate)",
                   value=f"{avg*100:.0f}% of the average page",
                   where=site.input_url),
          Evidence(label="Pages compared",
                   value=f"{len(site.pages)} (a phrase counts as boilerplate if it appears "
                         f"on at least {threshold} of them)",
                   where=site.input_url)]
    worst = max(zip(site.pages, ratios), key=lambda x: x[1], default=None) if ratios else None
    if worst and worst[1] > 0.4:
        ev.append(Evidence(label="Most boilerplate-heavy page",
                           value=f"{worst[1]*100:.0f}% of its text also appears on every other page",
                           where=worst[0].final_url or worst[0].url,
                           snippet=H.trim(H.clean_text(worst[0].soup), 260)))

    score = round(max(0.0, 1 - (avg - 0.15) / 0.5), 3) if avg > 0.15 else 1.0
    score = min(1.0, score)
    status = "pass" if score >= 0.7 else ("warn" if score >= 0.4 else "fail")
    plain = (f"About {avg*100:.0f}% of each page is text that appears on every other page — menus, "
             "footers, repeated calls to action. "
             + ("When an engine splits your page into passages, a high share of them are "
                "navigation rather than content, which dilutes the page and makes it look "
                "thinner than it is."
                if score < 0.7 else
                "That is a healthy ratio: most of what's on a page is unique to that page."))
    return CheckResult(
        id="boilerplate_ratio", name="Each page has its own content", category=CATEGORY,
        weight=0.20, score=score, status=status, plain_english=plain, evidence=ev, effort=2,
        fix=Fix(summary="Reduce repeated chrome and mark up your real content so it can be told "
                        "apart from the furniture.",
                steps=["Wrap the unique part of each page in <main>, and put navigation in "
                       "<nav>, footer in <footer>. Crawlers use these to separate content "
                       "from chrome.",
                       "Trim mega-menus and repeated promotional blocks on content pages.",
                       "Make sure each page has at least 300 words that appear nowhere else."],
                snippet_lang="html",
                snippet_caption="Page skeleton that separates content from chrome",
                snippet="""<body>
  <header><nav><!-- site navigation --></nav></header>

  <main>
    <article>
      <h1>[The one thing this page is about]</h1>
      <!-- everything unique to this page lives here -->
    </article>
  </main>

  <footer><!-- contact, legal, repeated links --></footer>
</body>"""))
