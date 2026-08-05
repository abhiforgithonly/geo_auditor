"""Would an engine trust you enough to name you?

AI engines rarely recommend a business on the strength of its own website alone.
They corroborate: is this entity visible somewhere they already trust, is the
content attributed to a named human, and does it cite its own sources?
"""
from __future__ import annotations

import re
from urllib.parse import urlparse

from models import CheckResult, Evidence, Fix
from . import helpers as H

CATEGORY = "trust_signals"

# Places AI engines lean on when confirming a business exists and is real.
CORROBORATORS = {
    "wikipedia.org": "Wikipedia", "wikidata.org": "Wikidata",
    "linkedin.com": "LinkedIn", "crunchbase.com": "Crunchbase",
    "g2.com": "G2", "capterra.com": "Capterra", "trustpilot.com": "Trustpilot",
    "glassdoor": "Glassdoor", "youtube.com": "YouTube", "github.com": "GitHub",
    "producthunt.com": "Product Hunt", "yelp.com": "Yelp",
    "google.com/maps": "Google Business Profile", "maps.app.goo.gl": "Google Business Profile",
    "justdial.com": "Justdial", "indiamart.com": "IndiaMART",
    "facebook.com": "Facebook", "instagram.com": "Instagram", "x.com": "X",
    "twitter.com": "X", "reddit.com": "Reddit", "medium.com": "Medium",
}
AUTHORITATIVE = re.compile(
    r"\.(gov|edu|ac\.\w+)(/|$)|(who\.int|nih\.gov|arxiv\.org|nature\.com|ieee\.org|"
    r"statista\.com|gartner\.com|mckinsey\.com|oecd\.org|worldbank\.org)", re.I)


def analyze(site, ctx) -> list[CheckResult]:
    return [
        _corroboration(site, ctx),
        _named_authors(site),
        _sourced_claims(site),
        _social_proof(site),
    ]


# ------------------------------------------------------------------ 1
def _corroboration(site, ctx) -> CheckResult:
    found: dict[str, str] = {}
    for p in site.pages:
        for _, href in H.external_links(p, site.domain):
            for dom, label in CORROBORATORS.items():
                if dom in href.lower():
                    found.setdefault(label, href)
    same_as = []
    for p in site.pages[:3]:
        for node in H.jsonld_nodes(p):
            sa = node.get("sameAs")
            if isinstance(sa, str):
                same_as.append(sa)
            elif isinstance(sa, list):
                same_as += [str(x) for x in sa]
    for href in same_as:
        for dom, label in CORROBORATORS.items():
            if dom in href.lower():
                found.setdefault(label, href)

    ev = [Evidence(label="Third-party profiles you link to",
                   value=", ".join(sorted(found)) or "None found",
                   where=site.home.final_url or site.input_url,
                   snippet="\n".join(f"{k}: {v}" for k, v in list(found.items())[:6]) or None),
          Evidence(label="sameAs entries in your structured data",
                   value=f"{len(set(same_as))} listed"
                         + (" — this is the link that tells an engine your website and your "
                            "profiles are the same entity" if same_as else
                            " — nothing connects your site to your profiles"),
                   where=site.home.final_url or site.input_url,
                   snippet="\n".join(sorted(set(same_as))[:6]) or None)]

    probes = [p for p in (ctx.get("probes") or []) if not p.is_mock and not p.error]
    cited_domains: dict[str, int] = {}
    for p in probes:
        for s in p.sources:
            d = urlparse(s.get("url", "")).netloc.replace("www.", "")
            if d and site.domain not in d and "vertexaisearch" not in d:
                cited_domains[d] = cited_domains.get(d, 0) + 1
    if cited_domains:
        top = sorted(cited_domains.items(), key=lambda x: -x[1])[:8]
        ev.append(Evidence(
            label="Sources the engines actually used for your category",
            value=f"{len(cited_domains)} distinct sites",
            where=site.input_url,
            snippet="\n".join(f"{d}  (cited {n}×)" for d, n in top)))

    score = min(1.0, len(found) / 4) * 0.6 + (0.4 if same_as else 0.0)
    score = round(min(1.0, score), 3)
    status = "pass" if score >= 0.7 else ("warn" if score >= 0.35 else "fail")
    plain = ("An AI engine checks whether a business exists somewhere other than its own website "
             "before recommending it. "
             + (f"You are connected to {len(found)} outside profile(s): {', '.join(sorted(found))}."
                if found else "We found no links from your site to any outside profile.")
             + (" Nothing in your structured data declares these are you, so an engine has to "
                "guess that the LinkedIn page and the website are the same business."
                if not same_as else "")
             + (" The list above shows which sites the engines are citing for questions in your "
                "category — those are the places worth existing on."
                if cited_domains else ""))
    return CheckResult(
        id="third_party_corroboration", name="Confirmed by sources outside your own site",
        category=CATEGORY, weight=0.35, score=score, status=status,
        plain_english=plain, evidence=ev, effort=3,
        jargon={"sameAs": "A field in your structured data listing your other official pages. "
                          "It is how an engine links your website to your LinkedIn, your Google "
                          "listing and your review profiles as one business."},
        fix=Fix(summary="Claim the profiles the engines already cite, then declare them as yours "
                        "with sameAs.",
                steps=["Claim and fully complete: Google Business Profile, LinkedIn company "
                       "page, and the main review site in your industry.",
                       "Use the exact same business name, address and phone on every one. "
                       "Mismatches read as different businesses.",
                       "Add every profile URL to the sameAs array in your Organization schema "
                       "(snippet below).",
                       "Look at the domains the engines cited above — getting listed or "
                       "reviewed on those is higher-leverage than anything on your own site."],
                snippet_lang="html",
                snippet_caption="Add to your Organization JSON-LD",
                snippet="""  "sameAs": [
    "https://www.linkedin.com/company/[your-handle]",
    "https://www.google.com/maps/place/[your-listing]",
    "https://www.crunchbase.com/organization/[you]",
    "https://www.trustpilot.com/review/[yourdomain.com]",
    "https://www.youtube.com/@[your-channel]"
  ]"""))


# ------------------------------------------------------------------ 2
BYLINE_RE = re.compile(r"\b(by|written by|author|reviewed by)[:\s]+([A-Z][a-z]+ [A-Z][a-z]+)")


def _named_authors(site) -> CheckResult:
    articles = [p for p in site.pages if p.role in ("article", "blog")] or site.pages[1:]
    authors, pages_with = set(), 0
    person_nodes = 0
    for p in site.pages:
        found = False
        for node in H.jsonld_nodes(p):
            a = node.get("author")
            if isinstance(a, dict) and a.get("name"):
                authors.add(str(a["name"])[:60]); found = True; person_nodes += 1
            elif isinstance(a, str) and a.strip():
                authors.add(a[:60]); found = True
        for m in BYLINE_RE.finditer(H.main_text(p)[:4000]):
            authors.add(m.group(2)); found = True
        if p.soup.select_one("[rel=author], .author, .byline"):
            found = True
        if found:
            pages_with += 1

    has_about = any("about" in (p.final_url or p.url).lower() for p in site.pages)
    has_team = any(re.search(r"(team|people|leadership|founders?)", (p.final_url or p.url), re.I)
                   for p in site.pages)
    ev = [
        Evidence(label="Named authors found", value=", ".join(sorted(authors)[:5]) or "None",
                 where=site.input_url),
        Evidence(label="Pages with an attributed author",
                 value=f"{pages_with} of {len(site.pages)}", where=site.input_url),
        Evidence(label="Author declared in structured data",
                 value=f"{person_nodes} page(s)" if person_nodes else "No — engines have to "
                       "scrape the name out of the visible text and hope",
                 where=site.input_url),
        Evidence(label="About / team page",
                 value=("Both found" if has_about and has_team else
                        "About page found" if has_about else "Neither found"),
                 where=next((p.final_url for p in site.pages
                             if "about" in (p.final_url or "").lower()), site.input_url)),
    ]
    score = (min(1.0, pages_with / max(len(articles), 1)) * 0.5
             + (0.2 if authors else 0) + (0.15 if person_nodes else 0)
             + (0.1 if has_about else 0) + (0.05 if has_team else 0))
    score = round(min(1.0, score), 3)
    status = "pass" if score >= 0.7 else ("warn" if score >= 0.35 else "fail")
    plain = ("Content signed by a named person with stated experience is treated as more "
             "reliable than content signed by a company. "
             + (f"We found {len(authors)} named author(s) across your pages."
                if authors else
                "Nothing on your site is attributed to a named person. To an engine weighing two "
                "similar sources, an anonymous page is the weaker one."))
    return CheckResult(
        id="named_authors", name="Content attributed to real people", category=CATEGORY,
        weight=0.25, score=score, status=status, plain_english=plain, evidence=ev, effort=2,
        fix=Fix(summary="Put a named author with a real credential on every substantive page.",
                steps=["Add a byline with the person's name and what qualifies them: "
                       "'By Anita Rao, licensed structural engineer, 12 years in retrofit work.'",
                       "Give each author a bio page and link the byline to it.",
                       "Add the Person markup below so the attribution is machine-readable.",
                       "If one person wrote the site, that is fine — say so on the About page "
                       "with their background."],
                snippet_lang="html",
                snippet_caption="Author markup for an article or guide",
                snippet="""<script type="application/ld+json">
{
  "@context": "https://schema.org",
  "@type": "Article",
  "headline": "[Page title]",
  "dateModified": "2026-03-12",
  "author": {
    "@type": "Person",
    "name": "[Full name]",
    "jobTitle": "[Role]",
    "url": "https://[yourdomain]/team/[name]",
    "knowsAbout": ["[topic]", "[topic]"]
  },
  "publisher": { "@type": "Organization", "name": "[Business name]" }
}
</script>"""))


# ------------------------------------------------------------------ 3
def _sourced_claims(site) -> CheckResult:
    outbound, authoritative = [], []
    for p in site.pages:
        for text, href in H.external_links(p, site.domain):
            if any(d in href.lower() for d in ("facebook", "instagram", "twitter", "x.com",
                                               "linkedin", "youtube")):
                continue
            outbound.append((text, href, p.final_url or p.url))
            if AUTHORITATIVE.search(href):
                authoritative.append((text, href, p.final_url or p.url))

    ev = [Evidence(label="Outbound links to other sites (excluding social)",
                   value=f"{len(outbound)} found", where=site.input_url,
                   snippet="\n".join(f"{t or '(no text)'} → {h}" for t, h, _ in outbound[:5])
                   or None),
          Evidence(label="Links to authoritative sources (.gov, .edu, research, industry data)",
                   value=f"{len(authoritative)} found",
                   where=authoritative[0][2] if authoritative else site.input_url,
                   snippet="\n".join(h for _, h, _ in authoritative[:5]) or None)]
    stats = re.findall(r"[^.]*\b\d{1,3}(?:\.\d+)?\s?(?:%|percent)[^.]*\.", 
                       " ".join(H.main_text(p) for p in site.pages))
    if stats:
        ev.append(Evidence(label="Statistics stated on your site",
                           value=f"{len(stats)} percentage claim(s) — each one needs a source "
                                 "next to it" if not authoritative else f"{len(stats)} found",
                           where=site.input_url,
                           snippet="\n".join(H.trim(s.strip(), 130) for s in stats[:4])))

    score = min(1.0, len(authoritative) / 3) * 0.7 + min(1.0, len(outbound) / 5) * 0.3
    score = round(min(1.0, score), 3)
    status = "pass" if score >= 0.6 else ("warn" if score >= 0.3 else "fail")
    plain = ("Pages that cite their sources are treated as more reliable, and engines follow "
             "those links to verify claims. "
             + (f"You link out to {len(authoritative)} authoritative source(s)."
                if authoritative else
                "Your pages make claims without pointing to where the numbers came from. An "
                "unsourced statistic is one an engine cannot verify, so it tends not to repeat it."))
    return CheckResult(
        id="sourced_claims", name="Claims point to their sources", category=CATEGORY,
        weight=0.20, score=score, status=status, plain_english=plain, evidence=ev, effort=2,
        fix=Fix(summary="Cite a source next to every statistic, and link to it.",
                steps=["Go through the percentage claims listed above. For each, add the source "
                       "and the year, as a link.",
                       "Prefer primary sources: government data, industry bodies, published "
                       "research. Linking out does not cost you traffic — it buys credibility.",
                       "Where the source is your own data, say so explicitly and describe the "
                       "sample: 'based on 340 installations we completed in 2024–25'."],
                snippet_lang="html",
                snippet_caption="How to state a sourced claim",
                snippet="""<p>
  Rooftop solar adoption in Maharashtra grew 34% year on year in 2025
  (<a href="https://mnre.gov.in/[actual-report-url]" rel="nofollow">
   Ministry of New and Renewable Energy, annual report 2025</a>).
</p>

<p>
  Our own systems paid back in a median of 4.2 years, based on the 340
  installations we completed between 2024 and 2025.
</p>"""))


# ------------------------------------------------------------------ 4
TESTIMONIAL_HINT = re.compile(r"(testimonial|review|what our (clients|customers)|case stud|"
                              r"trusted by|rated)", re.I)


def _social_proof(site) -> CheckResult:
    nodes = [n for p in site.pages[:6] for n in H.jsonld_nodes(p)]
    review = H.node_of_type(nodes, "Review", "AggregateRating")
    quoted = 0
    named_quotes = []
    for p in site.pages:
        for bq in p.soup.select("blockquote, .testimonial, [class*=review]"):
            t = H.trim(bq.get_text(" "), 200)
            if len(t) > 40:
                quoted += 1
                if re.search(r"[—–-]\s*[A-Z][a-z]+ [A-Z]", t) or re.search(
                        r"\b[A-Z][a-z]+ [A-Z][a-z]+,\s+(CEO|founder|manager|director|owner)", t, re.I):
                    named_quotes.append((t, p.final_url or p.url))
    mentions = sum(1 for p in site.pages if TESTIMONIAL_HINT.search(H.main_text(p)[:5000]))

    ev = [
        Evidence(label="Testimonials or reviews on the page",
                 value=f"{quoted} quoted block(s) found", where=site.input_url,
                 snippet=named_quotes[0][0] if named_quotes else None),
        Evidence(label="Attributed to a named, identifiable person",
                 value=f"{len(named_quotes)} of {quoted}"
                       + (" — anonymous praise carries almost no weight with an engine"
                          if quoted and not named_quotes else ""),
                 where=named_quotes[0][1] if named_quotes else site.input_url),
        Evidence(label="Ratings in structured data",
                 value="Present" if review else "Not present — the star ratings on your page, "
                       "if any, are invisible to a machine",
                 where=site.input_url,
                 snippet=H.as_snippet(review)[:300] if review else None),
        Evidence(label="Pages mentioning proof (case studies, clients, ratings)",
                 value=f"{mentions} of {len(site.pages)}", where=site.input_url),
    ]
    score = (min(1.0, len(named_quotes) / 3) * 0.5 + (0.3 if review else 0)
             + min(1.0, mentions / 2) * 0.2)
    score = round(min(1.0, score), 3)
    status = "pass" if score >= 0.6 else ("warn" if score >= 0.3 else "fail")
    plain = ("Engines look for proof they can point at: a named customer, a rating with a count, "
             "an outcome with a number. "
             + (f"You have {len(named_quotes)} testimonial(s) attributed to a real person."
                if named_quotes else
                "We found no proof attached to a name an engine could verify. Unattributed "
                "praise reads as marketing copy and is discarded."))
    return CheckResult(
        id="social_proof", name="Proof an engine can verify", category=CATEGORY,
        weight=0.20, score=score, status=status, plain_english=plain, evidence=ev, effort=2,
        fix=Fix(summary="Attach a name, a role and a number to every piece of proof.",
                steps=["Rewrite anonymous testimonials with full name, role and company. Get "
                       "permission — it is worth the email.",
                       "Add the outcome: not 'great service' but 'cut our processing time from "
                       "3 days to 6 hours'.",
                       "Publish one case study per customer type, with the before and after "
                       "numbers.",
                       "Add the review markup below so ratings are machine-readable. Only mark "
                       "up ratings you genuinely have — fabricated markup gets sites penalised."],
                snippet_lang="html",
                snippet_caption="Machine-readable review",
                snippet="""<script type="application/ld+json">
{
  "@context": "https://schema.org",
  "@type": "Review",
  "itemReviewed": { "@type": "Organization", "name": "[Your business]" },
  "author": { "@type": "Person", "name": "[Customer full name]" },
  "reviewRating": { "@type": "Rating", "ratingValue": "5", "bestRating": "5" },
  "reviewBody": "[Their words, including the specific outcome and number.]",
  "datePublished": "2026-02-04"
}
</script>"""))
