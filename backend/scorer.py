"""Turns checks into a score, a grade, and an ordered list of what to do Monday.

Everything here is arithmetic on numbers that appear in the report, so the
reader can recompute the total by hand. There is no hidden adjustment.
"""
from __future__ import annotations

import config
from models import AuditReport, CategoryResult, utcnow

EFFORT_LABELS = {
    1: "10 minutes",
    2: "An hour",
    3: "Half a day",
    4: "A few days",
    5: "Ongoing work",
}
EFFORT_HOURS = {1: 0.2, 2: 1, 3: 4, 4: 16, 5: 40}


def grade_for(score: float) -> tuple[str, str]:
    for cutoff, letter, label in config.GRADES:
        if score >= cutoff:
            return letter, label
    return "F", "Invisible"


def build_priorities(categories: list[CategoryResult]) -> list[dict]:
    rows = []
    for cat in categories:
        for ch in cat.checks:
            if ch.status == "skipped" or ch.score >= 0.98 or not ch.fix:
                continue
            impact = ch.impact
            if impact < 0.2:
                continue
            rows.append({
                "check_id": ch.id,
                "title": ch.fix.summary,
                "check_name": ch.name,
                "category": cat.key,
                "category_name": cat.name,
                "summary": ch.plain_english.split(". ")[0][:220] + ".",
                "impact": impact,
                "effort": ch.effort,
                "effort_label": EFFORT_LABELS[ch.effort],
                "ratio": round(impact / EFFORT_HOURS[ch.effort], 2),
                "steps": ch.fix.steps,
                "snippet": ch.fix.snippet,
                "snippet_lang": ch.fix.snippet_lang,
                "snippet_caption": ch.fix.snippet_caption,
                "status": ch.status,
                "blocker": ch.blocker,
            })
    # Blockers first — a fix that costs a week still outranks a ten-minute fix
    # when nothing else on the report can work until it lands. Everything after
    # that is ordered by return on effort, so the quick wins float up.
    rows.sort(key=lambda r: (not r["blocker"], -r["ratio"], -r["impact"]))
    for i, r in enumerate(rows):
        r["rank"] = i + 1
        r["when"] = "This week" if i < 3 else ("This month" if i < 7 else "Next quarter")
        if r["blocker"]:
            r["when"] = "Before anything else"
    return rows


def probe_summary(ctx) -> dict:
    probes = ctx.get("probes") or []
    real = [p for p in probes if not p.error and not p.is_mock]  # engine actually answered
    pool = real or probes
    return {
        "total": len(pool),
        "engines": len({p.engine for p in pool}),
        "appearances": sum(1 for p in pool if p.mentioned),
        "citations": sum(1 for p in pool if p.cited),
        "is_mock": not real,
        "mode": "live" if (real and all(p.web_search for p in real)) else "recall",
        "web_search": bool(real) and all(p.web_search for p in real),
        "queries": ctx.get("queries", []),
        "queries_mocked": ctx.get("queries_mocked", True),
        "errors": [p.error for p in probes if p.error][:3],
    }


def headline_for(site, categories, ps, overall) -> str:
    """The one sentence the business owner reads first. It names the real
    problem rather than restating the score."""
    worst = min((c for c in categories if c.checks), key=lambda c: c.score, default=None)
    blockers = [ch for c in categories for ch in c.checks
                if ch.category == "discoverability" and ch.status == "fail"
                and ch.id in ("robots_ai_agents", "bot_wall", "server_rendered_text")]
    if blockers:
        return (f"AI engines cannot properly read {site.domain}. "
                f"{blockers[0].name} is failing, and until that is fixed nothing else on this "
                "report can help — the engines never see the content you are optimising.")
    if ps["total"] and ps["appearances"] == 0 and not ps["is_mock"]:
        who = "live AI engines" if ps.get("web_search") else "AI models, from memory alone"
        return (f"We asked {who} {ps['total']} questions your customers would ask. "
                f"{site.business_name} was not mentioned in any of them. Your site is readable — "
                "it just isn't giving the engines a reason to pick you.")
    if ps["appearances"] and ps.get("web_search") and not ps["citations"]:
        return (f"{site.business_name} is mentioned in AI answers, but never as a cited source. "
                "The engines are describing you using other people's pages, so you don't control "
                "the description and you get no link.")
    if ps["appearances"] and not ps.get("web_search"):
        return (f"AI models already know {site.business_name} exists — it came up in "
                f"{ps['appearances']} of {ps['total']} answers without being named in the "
                "question. That is the hard half. The gaps below are about whether your own "
                "pages give an engine anything to quote once it arrives.")
    if overall >= 70:
        return (f"{site.business_name} is in reasonable shape for AI search. The gaps below are "
                f"about {worst.name.lower() if worst else 'depth'} rather than anything broken.")
    return (f"{site.business_name} is readable by AI engines but rarely chosen by them. "
            f"The weakest area is {worst.name.lower() if worst else 'content'}, which is where "
            "the fixes below start.")


def _unique_pages(pages) -> list[dict]:
    seen, out = set(), []
    for p in pages:
        key = (p.final_url or p.url).split("#")[0].rstrip("/")
        if key in seen:
            continue
        seen.add(key)
        out.append({"url": p.final_url or p.url, "status": p.status, "role": p.role})
    return out


def score_report(site, categories: list[CategoryResult], ctx, llm) -> AuditReport:
    overall = round(sum(c.points for c in categories), 1)
    letter, label = grade_for(overall)
    ps = probe_summary(ctx)
    return AuditReport(
        url=site.input_url,
        final_url=site.home.final_url or site.input_url,
        business_name=site.business_name,
        generated_at=utcnow(),
        overall_score=overall,
        grade=letter,
        grade_label=label,
        categories=categories,
        priorities=build_priorities(categories),
        probes=ctx.get("probes") or [],
        probe_summary=ps,
        pages_crawled=_unique_pages(site.pages),
        headline=headline_for(site, categories, ps, overall),
        run_meta={
            "pages_read": len(site.pages),
            "robots_found": bool(site.robots_txt),
            "sitemap_urls": len(site.sitemap_urls),
            "llm_openrouter": llm.openrouter,
            "checks_run": sum(len(c.checks) for c in categories),
            "checks_skipped": sum(1 for c in categories for ch in c.checks
                                  if ch.status == "skipped"),
            "probe_mode": ps.get("mode", "recall"),
            "web_search": ps.get("web_search", False),
            "has_key": llm.openrouter,
            "mocked": [k for k, v in {
                "buyer questions": ctx.get("queries_mocked"),
                "live engine probe": ps["is_mock"],
                "machine-readback test": ctx.get("entity") is None,
            }.items() if v],
            "mock_reason": ("no API key was configured" if not llm.openrouter
                            else "the model call failed or returned unusable output — "
                                 "see the check's own note for the exact error"),
        },
    )
