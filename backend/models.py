"""Data contract for the whole audit.

Rule enforced by this module: a check cannot exist without evidence and a fix.
`CheckResult.__post_init__` raises if you try — that is what stops the tool
from ever emitting generic advice.
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from typing import Any, Optional


@dataclass
class Evidence:
    """One observed fact. `where` must point at something the owner can open."""
    label: str
    value: str
    where: Optional[str] = None      # URL or file the fact came from
    snippet: Optional[str] = None    # verbatim excerpt, trimmed


@dataclass
class Fix:
    summary: str
    steps: list[str] = field(default_factory=list)
    snippet: Optional[str] = None            # copy-pasteable
    snippet_lang: str = "html"
    snippet_caption: Optional[str] = None


@dataclass
class CheckResult:
    id: str
    name: str
    category: str
    weight: float                  # share of its category, 0-1
    score: float                   # 0-1
    status: str                    # pass | warn | fail | skipped
    plain_english: str = ""        # what this means for the business, no jargon
    jargon: dict[str, str] = field(default_factory=dict)  # term -> inline definition
    evidence: list[Evidence] = field(default_factory=list)
    fix: Optional[Fix] = None
    effort: int = 2                # 1 = ten minutes, 5 = a project
    note: str = ""                 # why skipped, or caveat
    blocker: bool = False          # nothing else matters until this is fixed

    def __post_init__(self):
        self.score = max(0.0, min(1.0, float(self.score)))
        if self.status != "skipped":
            if not self.evidence:
                raise ValueError(f"check '{self.id}' has no evidence attached")
            if self.score < 1.0 and self.fix is None:
                raise ValueError(f"check '{self.id}' fails but ships no fix")

    @property
    def impact(self) -> float:
        """Points recoverable on the 0-100 overall score by fixing this."""
        from config import CATEGORY_WEIGHTS
        if self.status == "skipped":
            return 0.0
        return round((1 - self.score) * self.weight * CATEGORY_WEIGHTS[self.category] * 100, 1)


@dataclass
class CategoryResult:
    key: str
    name: str
    blurb: str
    weight: float
    checks: list[CheckResult] = field(default_factory=list)

    @property
    def score(self) -> float:
        scored = [c for c in self.checks if c.status != "skipped"]
        if not scored:
            return 0.0
        total_w = sum(c.weight for c in scored)
        return sum(c.score * c.weight for c in scored) / total_w if total_w else 0.0

    @property
    def points(self) -> float:
        return round(self.score * self.weight * 100, 1)

    @property
    def max_points(self) -> float:
        return round(self.weight * 100, 1)


@dataclass
class ProbeResult:
    """One live question asked of one AI engine."""
    engine: str
    engine_label: str
    query: str
    mentioned: bool
    cited: bool                       # our domain appeared in the engine's sources
    answer_excerpt: str
    sources: list[dict[str, str]] = field(default_factory=list)   # {title,url}
    competitors: list[str] = field(default_factory=list)
    is_mock: bool = False        # no engine was asked at all
    query_mocked: bool = False   # engine was real, the question was a keyword fallback
    web_search: bool = False     # engine had live web access (vs answering from memory)
    error: str = ""


@dataclass
class AuditReport:
    url: str
    final_url: str
    business_name: str
    generated_at: str
    overall_score: float
    grade: str
    grade_label: str
    categories: list[CategoryResult]
    priorities: list[dict[str, Any]]
    probes: list[ProbeResult]
    probe_summary: dict[str, Any]
    pages_crawled: list[dict[str, Any]]
    headline: str
    run_meta: dict[str, Any]

    def to_dict(self) -> dict:
        d = asdict(self)
        d["categories"] = [
            {**asdict(c), "score": round(c.score * 100, 1),
             "points": c.points, "max_points": c.max_points,
             "checks": [{**asdict(ch), "score": round(ch.score * 100, 1),
                         "impact": ch.impact} for ch in c.checks]}
            for c in self.categories
        ]
        return d


def utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
