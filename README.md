# GEO Auditor

Tells a business whether AI engines can read its website, whether they understand it, and
whether they actually recommend it — then hands back the fixes in the order worth doing them.

The output is the product. Every number in the report can be recomputed by hand from the
report itself, and every finding names the page it came from.

---

## Run it

Needs Python 3.10+.

```bash
cd backend
python -m venv .venv && source .venv/bin/activate    # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                                  # Windows: copy .env.example .env
# paste OPENROUTER_API_KEY into .env  (optional — see "Real vs mocked")
python app.py
```

Open <http://127.0.0.1:8000>. Enter a domain, wait 30–90 seconds.

The frontend is a single static file (`frontend/index.html`) served by the API. You can also
open it directly from disk — it falls back to `http://127.0.0.1:8000` for API calls, and CORS
is open. A Next.js frontend can consume the same JSON: `POST /api/audit` returns a `job_id`,
`GET /api/audit/{job_id}` returns `{state, progress, report}`.

Every run also writes `backend/reports/{job}.json` and `{job}.pdf`.

| Endpoint | Purpose |
|---|---|
| `POST /api/audit` `{"url": "..."}` | start an audit, returns `job_id` |
| `GET /api/audit/{job_id}` | poll progress, then the full report |
| `GET /api/report/{file}` | download the PDF or JSON |
| `GET /api/health` | whether an API key is configured |

---

## What it checks, and why

The premise: **AI answer engines do not rank pages, they assemble answers out of passages.**
So the questions worth asking are different from SEO's. Not "does this page rank" but: can the
crawler get the text at all, does a machine reading it know what this business is, is there a
passage here worth lifting, and is there anything outside this website confirming it's real.

Five categories, 21 checks. Weights in `config.py`, reproduced in every report.

### 1. Can AI engines reach you — 30%

Weighted heaviest because it's a gate. Everything else scores zero if the crawler never
gets in, so failures here are pinned to the top of the fix list regardless of effort.

- **AI crawlers allowed in robots.txt** *(30% of category)* — parses per-agent groups for the
  twelve agents in `config.AI_CRAWLERS` (GPTBot, OAI-SearchBot, ClaudeBot, PerplexityBot,
  Google-Extended, CCBot…). Distinguishes a full-site block from a partial one, and catches a
  catch-all `User-agent: * / Disallow: /`.
- **Server actually serves AI crawlers** *(20%)* — a **differential live request**: the same URL
  fetched with each AI crawler's real user-agent and with a browser user-agent, comparing status
  codes. This catches the failure robots.txt cannot: Cloudflare's "Block AI Scrapers" toggle,
  WAF rules, and bot-management defaults nobody chose. On a test run, npmjs.com returned
  200 to GPTBot and **403 to PerplexityBot and ClaudeBot** — invisible in two of three engines,
  and nothing in robots.txt says so. This is the check I'd argue hardest for keeping.
- **Content survives without JavaScript** *(25%)* — measures words of readable text in the raw
  server response, plus SPA shell markers and script byte ratio. Google renders JS; the AI
  crawlers largely don't. A React site with 80 words of server-rendered text is a blank page to
  ChatGPT while looking perfect to its owner.
- **Mentioned in live AI answers** *(15%)* — see "the probe" below.
- **Sitemap, llms.txt and page health** *(10%)* — cheap hygiene. `llms.txt` is included as a
  cheap-and-emerging convention, not a proven ranking factor; it's weighted accordingly.

### 2. Do they understand what you are — 20%

- **What a machine can tell about you** *(35%)* — the check I'd defend first. We feed an LLM
  **only the server-rendered text of the site**, with an explicit instruction to ignore outside
  knowledge, and ask it the six questions a customer asks: what do you sell, who for, where,
  what does it cost, what's the proof, how do I buy. Anything it answers `NOT STATED` is a gap
  the real engines have too. The report prints the model's one-line description of the business
  back to the owner, which is usually the moment the point lands.
- **Business facts in structured data** *(25%)* — Organization/LocalBusiness JSON-LD,
  field-by-field, scored on completeness rather than presence.
- **Your homepage says what you do** *(20%)* — title, meta description, H1, plus a buzzword
  detector. Flags "innovative solutions" over a plain category noun.
- **Contact details a machine can read** *(20%)* — phone, email, address as text and in schema.

### 3. Is your content quotable — 20%

- **Passages an engine can lift** *(30%)* — the unit graded here is the **chunk**, not the page:
  each heading plus the text under it. A chunk passes if its first sentence answers its own
  heading directly (6–60 words, no warm-up opener). Retrieval pulls one chunk into an answer,
  so a page that buries its answer in paragraph three loses even when it's the better page.
- **Covers the questions buyers actually ask** *(25%)* — six buying intents (price, comparison,
  process, FAQ, proof, fit) matched across URLs, headings and body text; plus a count of
  question-shaped headings; plus the specific live-probe questions the site lost.
- **Contains facts worth quoting** *(25%)* — density of numbers with units, currency, tables,
  lists. Engines attribute checkable claims; they paraphrase away adjectives.
- **Nothing important trapped in images** *(20%)* — missing/degenerate alt text, and filenames
  suggesting a pricing table or menu exists only as a picture.

### 4. Is there substance to cite — 15%

Freshness *(30%)* — date coverage and recency across JSON-LD, meta, `<time>` and body text.
Depth *(25%)*. Specificity *(25%)* — filler-phrase rate vs concrete-detail rate per 1,000 words.
Boilerplate ratio *(20%)* — 6-word shingle overlap across pages; a page that's 70% nav and footer
gets chunked into mostly furniture.

### 5. Would an engine trust you — 15%

Third-party corroboration *(35%)* — links and `sameAs` to the places engines verify against, plus
**the domains the engines actually cited for your category during the probe**, which is a
better target list than anything generic. Named authors *(25%)*. Sourced claims *(20%)*.
Verifiable social proof *(20%)* — testimonials attributed to a real person, review markup.

## The probe — and why it runs in two modes

An LLM reads the site, writes buyer questions **without naming the business**, and those
questions go to AI models. We record whether the brand was named, whether its domain
appeared in the model's citations, and which competitors came up instead.

Building this forced a distinction I did not expect to make, and it is the decision I would
defend hardest:

| | **Recall mode** (default, free) | **Live mode** (needs credits) |
|---|---|---|
| What the model gets | the question, no web access | the question + live web search |
| What it measures | does AI *know you exist*, from training data | do engines *retrieve and cite you* today |
| Evidence returned | the answer text | the answer plus real citation URLs |
| How fast it moves | 6–12 months | weeks |
| What fixes it | third-party presence, public discussion, being written about | your own pages, structure, schema |

These are different failures with different cures, and most GEO tools conflate them into one
"visibility score". Splitting them changes the advice: a business that fails recall but passes
live retrieval has a *marketing* problem, not a website problem, and telling it to add FAQ
schema would waste its time.

The tool never silently degrades between the two. The report states which mode ran, the
check renames itself ("Known to AI models without searching" vs "Mentioned in live AI
answers"), and it ships a different fix list. Switch with `PROBE_MODE=live` in `.env`.

Model IDs are **discovered at runtime** from OpenRouter's `/api/v1/models`, filtered to $0
and picked one per provider. The free roster rotates constantly — hardcoded slugs 404 within
weeks — so this was the only way to make the repo still run for someone cloning it later.

---

## Why free models

Both probe modes are implemented. **This submission runs on free models in recall mode**, and
that was a decision rather than a constraint I failed to notice.

**What live mode would cost.** OpenRouter's web-search plugin bills separately from the model
at roughly $0.005 per request, so `:online` needs credits regardless of how cheap the model is.
At 3 questions x 2 engines that is a few cents an audit — trivial in absolute terms.

**Why I still shipped free.** Three reasons, in the order they mattered:

1. **Anyone can run this repo.** A grader cloning it gets a free OpenRouter key and a working
   tool in five minutes. If the headline check required a paid plugin, the honest default would
   be a broken demo — and "works only if you pay" is a worse product decision than "works, with
   a stated limitation."
2. **Recall is a real signal, not a consolation prize.** Whether a model can name your business
   unprompted measures market presence, and it is the *harder* half to move. Building the free
   path is what forced me to ask what recall actually measures, which is where the two-mode
   split came from. Had I paid on day one I would have shipped one conflated score and believed
   it was the whole picture.
3. **It exposed the honesty problem early.** No credits means no web search, which means the
   probe silently becomes a different measurement. Discovering that forced the labelling work:
   renaming the check, restating what it can and cannot tell you, swapping the fix list. That
   plumbing is the part of the codebase I am most confident in, and it exists only because the
   cheap path broke something.

**What free costs you, concretely.** No citation URLs, so competitors are extracted from prose
rather than from cited domains — good, but not as clean. No answer to "does an engine cite my
site today," which is the faster-moving and more actionable half. And a 50 requests/day account
cap, which is roughly six audits.

**Why model IDs are discovered at runtime.** `pick_probe_engines` calls OpenRouter's
`/api/v1/models`, filters to $0, and takes one per provider so the answers are independent. I
originally pinned specific IDs; one was delisted within 24 hours. The free roster rotates
constantly, and runtime discovery is the only version of this that still works for someone
cloning the repo next month.

## What I deliberately did not check

- **Rank tracking / share-of-voice over time.** Needs scheduled runs and storage. The single
  most valuable next feature, and the reason a database eventually becomes necessary.
- **Core Web Vitals, mobile usability, broken-link crawls.** Classic SEO. Real, but not what
  makes an engine cite you, and every existing tool already does them.
- **Backlink profiles.** Requires a paid index (Ahrefs/Semrush) and correlates weakly with AI
  citation compared to entity corroboration, which I check instead and can check for free.
- **Rendering with a headless browser.** I deliberately fetch without JS, because that's what
  the crawlers do — rendering would have hidden the exact failure I most wanted to detect.
  Cost: sites that are pure SPAs get a thin content analysis. That's the honest result, but
  the report should say so more loudly than it currently does.
- **Reddit/YouTube/forum presence.** Genuinely high-leverage for AI visibility, and I cut it
  for time, not because it's unimportant. First thing I'd add back.

---

---

## What this does well

- **It finds things robots.txt cannot tell you.** The differential user-agent test surfaces
  CDN-level blocks that are invisible in every configuration file the owner controls.
- **It measures what the machine sees, not what the browser sees.** Fetching without JS is the
  whole point, and it is why a good-looking site can score badly for a real reason.
- **Findings are grounded by construction.** `CheckResult.__post_init__` raises if a check has
  no evidence, or fails without shipping a fix. Generic advice cannot physically reach the
  report.
- **The score is auditable.** The report prints its own arithmetic: `93% x 30 = 27.8 + ...`.
  No hidden adjustment, no magic number.
- **Fixes are copy-pasteable and ordered by return on effort**, with gate failures pinned above
  quick wins — a five-day rendering fix outranks a ten-minute schema fix when the schema will
  never be read.
- **It degrades honestly.** Skipped checks leave the denominator rather than scoring zero,
  mocked inputs are labelled, and recall mode announces what it cannot tell you.

## Limitations

**Measurement**

- Recall mode cannot tell you whether engines cite your site today. Only live mode can.
- Two models is a small sample. A business could be absent from both and present in a third.
- Competitor extraction in recall mode reads bolded names and "such as" phrasing out of prose.
  Good, not perfect; live mode uses actual cited domains instead.
- Buyer questions are LLM-generated, so two runs of the same site can be scored against slightly
  different questions. Comparable within a run, not across runs.

**Coverage**

- Reads up to 8 pages, chosen by a path-hint ranking. A large site is sampled, not crawled.
- No JavaScript rendering, by design — so single-page apps get a thin analysis. That reflects
  what a crawler sees, but the report does not distinguish "thin site" from "site whose content
  is behind JS" as loudly as it should.
- Results vary slightly between runs on sites that serve different homepage links per request.

**Operational**

- Free-tier OpenRouter allows 50 requests/day account-wide (1,000 after any $10 purchase). An
  audit costs about 8. The tool detects a daily-quota 429, stops retrying, and labels the check
  as quota-limited rather than reporting it as a finding about the website.
- Jobs are held in memory; a restart loses in-progress audits. Fine for a local tool, and the
  first thing to change if this were deployed for real.
- The weightings are my judgement, informed by reading and by poking at engines — not by
  measured correlation with citation rates. Nobody has that dataset yet. They are defensible,
  not empirical.

## Features

**Audits any public website from a URL alone.** No signup, no API keys for the site being
audited, no configuration per site. Type a domain, get a report in 30–90 seconds.

**21 checks across 5 weighted categories**, each returning a 0–1 score, a plain-English
explanation, the evidence behind it, and a fix. Weights are declared in `config.py` and printed
in every report.

**A live differential crawler test.** The same URL is fetched with GPTBot, PerplexityBot and
ClaudeBot user-agents alongside a browser user-agent, and the status codes compared. This is the
check that catches CDN and WAF blocks that never appear in robots.txt.

**Machine-readback.** An LLM is fed *only* the server-rendered text of the site, told to ignore
anything it already knows about the company, and asked the six questions a customer asks. The
report shows how an AI would describe the business using nothing but its own pages — and flags
every question the pages fail to answer.

**A live engine probe.** An LLM writes buyer-intent questions without naming the business, asks
real AI models, and records whether the brand came up, which competitors were recommended
instead, and — in live mode — which URLs the engine cited. Runs in two clearly-labelled modes
(see above).

**Passage-level analysis.** Pages are split into heading-plus-answer chunks, the unit an AI
retriever actually lifts, and each is graded on whether it answers its own heading in the first
sentence. Link-dense navigation blocks are excluded rather than counted as content.

**Structured-data and entity checks.** JSON-LD parsed field by field for Organization,
LocalBusiness, FAQPage, Review and Person, scored on completeness rather than mere presence,
with `sameAs` treated as the link that ties a website to its third-party profiles.

**Evidence enforced in code.** `CheckResult.__post_init__` raises if a check has no evidence
attached, or fails without shipping a fix. Generic advice cannot physically reach the report.
Findings are further validated before display — `_plausible_phone` rejects legal clause
numbering that looks like a phone number, `_plausible_answer` rejects a readback that just
echoes the company name, and passing checks are excluded from the fix list entirely.

**A transparent score.** The report prints its own arithmetic (`93% × 30 = 27.8 + …`) so the
total can be recomputed by hand. No hidden adjustments.

**Impact × effort prioritisation.** Fixes are ranked by points-recoverable divided by
estimated hours, so cheap wins float up — except the three gate checks, which are flagged as
blockers and pinned to the top when they fail, because a slow fix outranks a fast one when
nothing else can work until it lands.

**Copy-pasteable output.** Every fix that can be handed over as code is: robots.txt blocks,
JSON-LD snippets, llms.txt templates, HTML patterns, and curl commands to verify the fix
worked. The web report has a copy button on each.

**PDF and JSON export.** Every run writes both to `backend/reports/`, so a report can be sent
to a client or diffed against a later run.

**Runtime model discovery.** Free model IDs are fetched from OpenRouter at run time and filtered
to $0, one per provider, so the tool keeps working as the free roster rotates.

**Honest degradation.** Checks that cannot run are skipped and removed from the score's
denominator rather than scored as zero, mocked inputs are labelled in the report banner, rate
limits are reported as quota problems rather than findings about the website, and recall mode
states in the report what it can and cannot tell you.

## How the score works

Each check returns 0–1 and has a weight within its category. Category score is the
weighted mean of its checks, skipping any that couldn't run. Overall is
`Σ (category score × category weight) × 100`. The report prints that arithmetic as a line you
can verify: `93% × 30 = 27.8 + 41% × 20 = 8.2 + …`

Grades: A ≥85, B ≥70, C ≥55, D ≥35, F below.

**Prioritisation.** `impact` = points recoverable on the 0–100 score = `(1 − score) × check
weight × category weight × 100`. Effort is a 1–5 hand-assigned estimate mapped to hours.
Fixes sort by impact ÷ hours, so cheap wins float up — **except** the three gate checks, which
are flagged `blocker` and pinned to the top when they fail. A five-day rendering fix outranks
a ten-minute schema fix when the schema will never be read.

A check cannot be constructed without evidence attached, and cannot fail without shipping a
fix — `CheckResult.__post_init__` raises otherwise. That's what stops generic advice from
reaching the report.

---

## Real vs mocked

**Real, always:** every HTTP fetch, robots.txt parsing, the differential user-agent test,
sitemap and llms.txt discovery, all HTML/JSON-LD parsing, all text statistics, all scoring
and prioritisation, PDF generation.

**Real when an OpenRouter key is present:** the machine-readback test, the generated buyer
questions, and the probe with its answers (plus citation URLs in live mode).

**Mocked / skipped when no key is present:**

| Feature | Behaviour without a key |
|---|---|
| Machine-readback test | **Skipped.** Excluded from the score; the report prints the actual error. |
| Engine probe | **Skipped.** Cards render grey, not as failures. |
| Buyer questions | **Crude keyword fallback**, flagged as MOCK in the report banner. |
| Live web search | Unavailable without credits (the plugin bills separately). Recall mode runs instead, and says so. |

Nothing is presented as a live result when it isn't. The report's own banner lists what was
mocked, and skipped checks are removed from the denominator rather than scored as zero.


---

## With another week

1. **Run both probe modes in one audit** and show the gap. A business that AI *knows* but
   does not *cite* has a completely different problem from one it has never heard of, and
   the two numbers side by side would make that immediately legible. The code paths already
   exist; it needs credits and a second row in the report.
2. **Category ownership.** The probe already records who got recommended instead. Aggregating
   those names across every question would show which four or five brands own your category in
   AI answers — a market-position signal no amount of schema markup fixes. The data is already
   collected and currently thrown away.
3. **Scheduled re-runs and trend lines.** A weekly probe of the same questions, with a chart of
   mention rate over time. This is the thing that turns a one-off report into a subscription,
   and it's the reason to add a database.
4. **Competitor mode.** The probe already collects who the engine recommended instead. Auditing
   those domains side by side would answer "what do they have that I don't" concretely.
5. **Reddit / YouTube / review-site presence**, since a large share of what engines cite in
   commercial queries is third-party discussion, not the vendor's own site.
6. **Per-page rewrites.** Ship the actual rewritten passage, not the pattern — the model already
   has the page text and the chunk analysis.
7. **Headless rendering as a labelled second pass**, to show the owner the delta between what a
   human sees and what a crawler sees on the same page. That contrast is the report's strongest
   argument and it's currently only implied.
8. **Harden the fetcher:** retries with backoff, per-domain rate limiting, and better handling of
   sites that 403 everything automated. And replace frontend polling with SSE.

---

## Layout

```
backend/
  app.py           FastAPI: job queue, polling, PDF download, serves the frontend
  config.py        every weight, threshold and crawler UA — nothing tuned inline
  models.py        Evidence / Fix / CheckResult / CategoryResult / AuditReport
  services.py      HTTP, page discovery, OpenRouter client, probe, PDF
  scorer.py        scoring, grading, impact-vs-effort prioritisation, headline
  analyzers/
    analyzer.py    GEOAnalyzer — collect once, probe once, run five categories
    helpers.py     shared parsing (chunking, JSON-LD, dates, extractables)
    discoverability.py  ai_understanding.py  citation_readiness.py
    content_quality.py  trust_signals.py
  reports/         generated JSON + PDF
frontend/
  index.html       single-file report UI
```

Adding a check is one function returning a `CheckResult` and one line in the module's
`analyze()`. Adding a category is a module plus an entry in `CATEGORY_WEIGHTS` and `MODULES`.
