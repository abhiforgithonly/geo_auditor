"""Analyzer package. Each module exposes `analyze(site, ctx) -> list[CheckResult]`."""
from .analyzer import GEOAnalyzer  # noqa: F401

__all__ = ["GEOAnalyzer"]
