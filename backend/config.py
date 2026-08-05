"""Central configuration. Every tunable number in the audit lives here so the
scoring is auditable — nothing is hardcoded deep inside a check."""
import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
REPORTS_DIR = BASE_DIR / "reports"
REPORTS_DIR.mkdir(exist_ok=True)
load_dotenv(BASE_DIR / ".env")

# ---------------------------------------------------------------- providers
# OpenRouter is the only LLM provider. The direct Gemini integration was removed:
# it failed silently on a bad key while the code still reported itself as "available",
# which is worse than not having it. Gemini models are still reachable below, via
# OpenRouter, so nothing is lost except one dependency and one failure mode.
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY", "").strip()
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"

# ---------------------------------------------------------------- probe mode
# The probe can run in two modes, and they measure genuinely different things:
#
#   "recall" (free tier)  — ask a model the question with NO web access. Measures
#                           whether the business exists in the model's training data.
#                           Fixing this is slow: it needs third-party presence that
#                           survives into the next training run.
#   "live"   (paid)       — attach OpenRouter's web plugin. Measures whether engines
#                           retrieve and cite your site TODAY. Fixing this is fast.
#
# Live mode needs credits: the web plugin bills ~$0.005/request separately from the
# model, so it is unavailable on a $0 balance. We do not silently fall back — the
# report states which mode ran and what it can and cannot tell you.
PROBE_MODE = os.getenv("PROBE_MODE", "recall").strip().lower()   # recall | live

# Free-tier model IDs rotate constantly, so we discover them at runtime from
# /api/v1/models rather than hardcoding slugs that 404 next month. Set
# PROBE_MODELS in .env to pin specific ones instead.
PROBE_MODELS = [m.strip() for m in os.getenv("PROBE_MODELS", "").split(",") if m.strip()]
PROBE_ENGINE_COUNT = int(os.getenv("PROBE_ENGINE_COUNT", 2))

# "openrouter/free" is OpenRouter's own auto-router across whatever is free today.
REASONING_MODEL = os.getenv("REASONING_MODEL", "openrouter/free")

# Live-mode engines, only used when PROBE_MODE=live and credits are available.
LIVE_ENGINES = [
    {"id": "perplexity", "label": "Perplexity Sonar", "model": "perplexity/sonar"},
    {"id": "gpt_online", "label": "ChatGPT (GPT-4o mini + web)",
     "model": "openai/gpt-4o-mini:online"},
]

# Free tier is capped at 20 requests/minute and a low daily quota, so LLM calls are
# throttled to one at a time with a fixed gap. Raise these once you have credits.
LLM_MIN_INTERVAL = float(os.getenv("LLM_MIN_INTERVAL", 3.2))   # seconds between calls
LLM_CONCURRENCY = int(os.getenv("LLM_CONCURRENCY", 1))
LLM_MAX_RETRIES = 3

# ---------------------------------------------------------------- crawling
USER_AGENT_BROWSER = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)
# Real UA strings the engines publish. Used for the differential block test.
AI_CRAWLERS = {
    "GPTBot": "OpenAI — training + ChatGPT answers",
    "OAI-SearchBot": "OpenAI — ChatGPT Search index",
    "ChatGPT-User": "OpenAI — live fetch when a user asks about you",
    "ClaudeBot": "Anthropic — Claude training + citations",
    "Claude-Web": "Anthropic — live fetch",
    "PerplexityBot": "Perplexity — index",
    "Perplexity-User": "Perplexity — live fetch",
    "Google-Extended": "Google — Gemini / AI Overviews grounding",
    "Applebot-Extended": "Apple Intelligence",
    "meta-externalagent": "Meta AI",
    "Bytespider": "TikTok / Doubao",
    "CCBot": "Common Crawl — feeds most open training sets",
}
BLOCK_TEST_AGENTS = ["GPTBot", "PerplexityBot", "ClaudeBot"]

HTTP_TIMEOUT = float(os.getenv("HTTP_TIMEOUT", 20))
MAX_PAGES = int(os.getenv("MAX_PAGES", 8))
MAX_CONCURRENCY = 5
PRIORITY_PATH_HINTS = [
    "about", "pricing", "plans", "cost", "faq", "services", "products",
    "solutions", "contact", "how-it-works", "case-stud", "compare", "vs",
]

# ---------------------------------------------------------------- scoring
CATEGORY_WEIGHTS = {
    "discoverability": 0.30,
    "ai_understanding": 0.20,
    "citation_readiness": 0.20,
    "content_quality": 0.15,
    "trust_signals": 0.15,
}
CATEGORY_META = {
    "discoverability": ("Can AI engines reach you",
                        "Whether AI crawlers are allowed in, whether your content survives without "
                        "JavaScript, and whether engines actually surface you today."),
    "ai_understanding": ("Do they understand what you are",
                         "Whether a machine reading your site can state what you sell, to whom, "
                         "where, and for how much."),
    "citation_readiness": ("Is your content quotable",
                           "AI answers are assembled from short passages. This measures whether "
                           "your pages contain passages worth lifting."),
    "content_quality": ("Is there substance to cite",
                        "Depth, freshness and specificity. Generic filler never gets quoted."),
    "trust_signals": ("Would an engine trust you",
                      "Named authors, corroboration from third-party sites, and sourced claims."),
}

# Thresholds (documented in README so every number is defensible)
JS_TEXT_YIELD_FAIL = 250       # words of server-rendered body text below this = invisible
JS_TEXT_YIELD_WARN = 600
THIN_PAGE_WORDS = 300
ANSWER_GAP_WORDS = 60          # words allowed between a heading and its answer
STALE_CONTENT_DAYS = 545       # ~18 months
PROBE_QUERY_COUNT = int(os.getenv("PROBE_QUERY_COUNT", 3))

GRADES = [(85, "A", "Strong"), (70, "B", "Workable"), (55, "C", "At risk"),
          (35, "D", "Mostly invisible"), (0, "F", "Invisible")]
