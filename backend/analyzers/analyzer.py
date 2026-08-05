"""GEOAnalyzer — runs the whole audit and hands a finished report to the caller.

Order matters: we collect the site once, run the live probe, then let every
category read the same evidence. No analyzer makes its own network calls.
"""
from __future__ import annotations

import traceback

import config
import services
from models import AuditReport, CategoryResult, utcnow
from scorer import score_report

from . import (ai_understanding, citation_readiness, content_quality,
               discoverability, trust_signals)
from . import helpers as H

MODULES = [
    ("discoverability", discoverability),
    ("ai_understanding", ai_understanding),
    ("citation_readiness", citation_readiness),
    ("content_quality", content_quality),
    ("trust_signals", trust_signals),
]


class GEOAnalyzer:
    def __init__(self, url: str, progress=lambda *_: None):
        self.url = url
        self.progress = progress
        self.llm = services.LLM()

    async def run(self) -> AuditReport:
        site = await services.collect_site(self.url, self.progress)

        self.progress("Reading your site the way a machine would")
        ctx = await ai_understanding.prepare(site, self.llm)

        summary = (ctx.get("entity", {}) or {}).get("one_line_summary") or \
            H.trim(H.main_text(site.home), 900)
        self.progress("Writing the questions your customers would ask")
        queries, mocked = await services.generate_queries(
            self.llm, site.business_name, site.domain, summary, config.PROBE_QUERY_COUNT)
        ctx["queries"] = queries
        ctx["queries_mocked"] = mocked

        self.progress("Asking live AI engines those questions")
        ctx["probes"] = await services.run_probe(self.llm, site, queries, mocked, self.progress)

        categories: list[CategoryResult] = []
        for key, mod in MODULES:
            self.progress(f"Scoring: {config.CATEGORY_META[key][0].lower()}")
            name, blurb = config.CATEGORY_META[key]
            cat = CategoryResult(key=key, name=name, blurb=blurb,
                                 weight=config.CATEGORY_WEIGHTS[key])
            try:
                cat.checks = mod.analyze(site, ctx)
            except Exception:                          # noqa: BLE001
                traceback.print_exc()
                cat.checks = []
            categories.append(cat)

        self.progress("Building the report")
        return score_report(site, categories, ctx, self.llm)
