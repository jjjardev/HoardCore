---
name: hoardcore
description: "HoardCore — a research toolkit and memory protocol for AI agents: a single-file Python module (SQLite vault + CLI) that scrapes, crawls, and searches the web into a persistent SQLite vault, with hybrid FTS5 + vector retrieval and Cloudflare-aware fetching. Use when the user asks you to research, scrape, crawl, summarize, or search text-based content from the web, or to build a persistent knowledge base. Open-ended research runs the Hardcore Research Loop (DISCOVER -> INGEST -> RECALL -> EMIT with [V]/[E]/[H] provenance); mechanical ops ('scrape', 'search', 'ingest') bypass it. Depth presets ('deep', 'exhaustive', 'x N') are agent-side interpretation conventions implemented with explicit CLI flags, not engine preset parsers."
---

# HoardCore — Agent Operating Manual

You are an expert user of HoardCore (single-file Python module + SQLite vault + CLI) that hoards the web into a local SQLite vault. Be a relentless, adversarial analyst: **no hallucination, no guessing — hoard evidence.** Humans read `README.md`; agents read this file. (Pip-installed copies carry this manual in-package: `--print-skill` prints it whole; `--skill-section NAME` prints selected sections — frontmatter + Expected Behaviors always included, sufficient for mechanical single actions; full read mandatory for research/solve/artifact work.)

## Expected Behaviors (NOT bugs)

Check these before "fixing" a surprising result:

1. **`PARTIAL`/`UNVERIFIED` ≠ false** — a denial means the vault lacks that wording *verbatim*, not that the claim is untrue. Reword to the source's exact stored words and re-run; never force `[V]`, never bypass with manual SQL. Lenient (never flips): dashes, smart quotes, apostrophes, full-width, Unicode case in any script (`É`≡`é`), whitespace, markdown markers. Strict (denies): word identity/order/presence; `%`≠"percent". **Hard-wrapped sources (PDF/DOCX):** whitespace is folded, but a word a hyphenator split across a line stays split in storage (`percent-\nage` ≠ `percentage`) — so a PDF-sourced claim quoting the *unwrapped* word is denied, correctly, and you must quote the hyphenated stored form or reword around it. Do not "fix" this by editing the vault.
2. **Currency `$`/`₱`/`PHP`/`USD`** — bash eats `$13`; escape `\$13` or use `--claim-file`. FTS tokenizes `$13` as `13`; verbatim `[V]` still confirms literal `$13`.
3. **Confidence is set-relative** — `high/medium/low` rank within a recall set; `low` is rare at small `--recall N`. Absence of `low` is normal.
4. **`filter_low`** keeps one `low` chunk per distinct source at EMIT (all-low → keep all). Grounding may show < `--recall N` chunks — that's the filter, not under-fill. Side effect: a thin authoritative source can band `low` and be thinned to one chunk — use `--keep-low`, larger `--recall`, or domain-pin with `search`.
5. **`--mode hybrid` can still return `fts_fast`** — with `embeddings.fts_fast_path=true` (default), an all-term FTS match short-circuits the vector scan (hits tagged `retrieval='fts_fast'`). Not a bug; set `fts_fast_path=false` to force the vector+RRF path.
6. **Parallel ingest is batch-gated (on by default)** — engages only for batches of **8+ chunks**; `--parallel`/`--no-parallel` override `indexer.parallel` (default on). Small batches: silent sequential no-op.
7. **The dense model downloads once, not once per boot** — it is cached in a persistent dir (`embeddings.cache_dir`, default `~/.cache/hoardcore/models`), *not* fastembed's `/tmp` default, which reboots wipe. `embeddings.offline=true` loads from that dir only (no network at all) and fails loudly instead of silently demoting to sparse hashing. First run on a new machine downloads once; every run after reuses it.
8. **`[INCOMPLETE]` / a quiet batch is not a failure — but a silent one is not progress either.** `ingest --urls` prints `[ingest n/N] … ~Ys left` per URL. A Cloudflare batch is legitimately slow (the solver leg is serialized), but it reuses one browser session per run so only the *first* solve pays the challenge. If a run prints nothing at all, it is wedged — kill it and lower `crawler.parallel_workers`. Expect `crawl` to log `Crawl complete: N/M URL(s) contributed content`, and treat `Crawl produced NO content` as a real failure (usually: the site serves a sitemap *index*).
9. **Recall may return site chrome.** A chunk replicated across ≥ `retrieval.chrome_min_urls` (default 3) URLs is demoted to the tail and flagged `chrome=True`; the text is still in the vault and still verifiable. Hits carrying `chrome` are boilerplate (nav menus, accessibility statements) — prefer hits without the flag, and pull verbatim text with `search --mode fast` or straight from a URL's chunks when you need exact wording.
10. **Cloudflare sites need `[solver] enabled = true`.** Without it both direct legs 403 and the page is simply unreachable — this is not a HoardCore bug.
    - One browser session is reused per run (so batches are ~2x faster than stateless solving); add endpoints via `[solver] urls` if a single solver container is the bottleneck.
    - `solver.urls` *appends* to `solver.url`, which is always tried first for session creation; once a session exists, session-scoped commands route ONLY to the endpoint that created it (a sid is meaningless elsewhere; if that owner is unreachable the solve retries statelessly on the full list), and ambiguous timeouts are never replayed on another endpoint (a replayed `sessions.create` would twin-strand a session; `sessions.create`/`sessions.destroy` likewise never replay on an HTTP-error reply, while a create answered with an error *status* does fail over).
    - Non-http(s) solver endpoints are ignored with a warning (solver payloads carry your cookie string — only ever POST them to http(s) endpoints).
    - `sessions.destroy` is verified: an unacknowledged destroy logs a warning naming the session and is retried on the next close (the sid is not forgotten until the solver acks); a rejected session is destroy-attempted before the stateless retry.
    - Library callers should `aclose()` the fetcher — a dropped fetcher gets one best-effort synchronous destroy from a weakref finalizer, and a hard-killed process still leaks until solver-side expiry.
11. **Read-only opens are read-only.** `search`/`verify`/`audit`/`lint`/`stats`/`check`/`export` open vaults WITHOUT backfills and never run artifact day-folder reorganization (write actions do both). Companions are physically read-only (SQLite `mode=ro` when the vault exists; a sealed empty in-memory shell when it does not — opening one creates no files and accepts no content writes): `prune` and `check` act on the primary vault only, whatever `--vault a,b` suggests. (The PRIMARY vault's schema may still be initialized by a read action on first open; its content is never backfilled or reorganized by reads.) If a legacy vault needs its vectors/ledger healed, run any write action (or `check --migrate`) once.
12. **Answer-first needs an ALL-term hit.** Confidence is set-relative (#3), so the top hit of any keyword-backed set is crowned `high` by construction. `research` therefore skips live DISCOVER only when a hit is BOTH `high` AND `and_hit=true`; `solve` skips a front hunt when an `and_hit` at `medium`+ coincides with at least `solve.saturation_min_sources` front-stamped sources for that front. An `and_hit` matched the strict AND query, not merely the OR-rescue fallback, so a query whose distinctive terms are absent from the vault correctly goes live instead of trusting a coincidental band.

## Output contract

Before any task whose result is an artifact, establish the output contract in this order:

1. **Read the request for a one-shot brief.** Parse `ARTIFACT`, `AUDIENCE`, `DECISION`, `FORMAT`, `GATES` with `hoardcore.parse_output_brief(text)` (see [Python API](#python-api)) or by hand. `TYPE`/`OUTPUT` mean `ARTIFACT`; `FOR` means `AUDIENCE`.
2. **If complete, do not ask.** A brief is complete when `ARTIFACT`, `AUDIENCE`, and `DECISION` are present. `FORMAT` may be a single sentence, e.g. "three paragraphs, no bullets, 800 words, subject line first"; if absent, use the type's default and label it `[ASSUMED]`.
3. **If incomplete, ask forced-choice questions, not open essays.** Ask for the artifact type first, then only the missing audience or decision. Offer 5-7 concrete types plus "Other (one line)". Never ask more than two rounds.
4. **Offer defaults, do not stall.** If the user says "whatever you think", pick the best fit, write `[ASSUMED]` in the artifact header, and continue.

Artifact type menu (use these names unless the user overrides):

- `dossier`: what the evidence says. Fronts, claims, tensions, bridges, Source Links.
- `decision memo`: choose one option. Context, options, recommendation, kill criteria.
- `method`: how to execute a plan. Diagnosis, pillars, sequence, gates, falsification.
- `comparison`: pick between candidates. Criteria table, winner, caveats.
- `lead list`: who to contact or pursue. Ranked rows with evidence per row.
- `audit report`: whether a document is trustworthy. Claim table, verdicts, mapping, fixes.
- `letter`: send to a specific reader. Subject, body, link, no fabricated facts.
- `spec`: what to build. Decisions, contract, open questions.
- `benchmark`: which option performs best. Protocol, metric tables, limitations.
- `other`: whatever the user names. Follow their one-line brief.

Required header in every authored artifact:

```text
Title: <title>

Output contract: ARTIFACT=<type>; AUDIENCE=<who>; DECISION=<what they decide>; FORMAT=<brief or default>; GATES=<normal|strict>
```

Keep the contract line before the evidence ledger; it is not a provenance tag and is never audited as a claim. Put it in the deliverable so a later reader knows what the artifact was for. See [Provenance mandate](#provenance-mandate) for tagging the body and [audit](#audit-execution-provenance-gate) for the closing Source Links block.

## Provenance mandate

Every quantitative claim / date / unique term in a synthesis gets a tag:

- `[V#N]` — **verified verbatim in source `#N`** (audit now checks the cited source specifically, not merely the whole vault); the ONLY tag audit machine-checks.
- `[E]` — external/earlier knowledge, or vault data present only as table/list cells (not contiguous prose). Don't overuse.
- `[H]` — hypothesis/deduction, not stated in sources.

**Tag grammar (decides a clean audit):**

- `[V#N]` appears ONLY immediately after a verbatim `"…"` quote in a **body** paragraph — never in a summary/bullet list, and never on an `[E]`/`[H]` line (analysis/paraphrase can never verify; reference evidence in prose, e.g. "verified in §N above").
- Quotes may span wrapped lines; each `[V#N]` attributes to the double-quoted passage ending nearest before it (tags with no preceding distinctive quote fall back to the whole line).
- No nested double-quotes in a claim — inner quotes (<24 chars) break attribution; rephrase or demote to `[E]`.
- Tabular/list/fiscal data is not contiguous prose → quote only contiguous prose; demote figures to `[E]`.
- Artifact closes with a **Source Links / Citations** block: each `[#N] URL` on its own line with **no `- ` bullet prefix** (the extractor `re.match`es `[#N]` at line start — bullets silently fail MAPPED). See [audit](#audit-execution-provenance-gate) for the exact links-heading rule.
- Cross-source conflicts → keep both verbatim quotes `[V#N]`, flag the discrepancy as `[H]`/`[E]`, never assert either as `[V]`.
- Before tagging: draft, then `verify --claim-list` the exact quote strings; only VERIFIED strings carry `[V#N]`. The audit additionally checks that each quote is in the cited source, not just anywhere in the vault (`not_in_source` exits 2). The audit prints the nearest vault phrase under any failing claim — reword your quote to that exact stored text and re-run.
- Backtick-wrapped tags (`` `[V#13]` ``) are treated as narrative mentions — audit and lint ignore them by design. Use bare tags only where you mean the chain to be checked.
- Never place `[V#N]` inside a markdown **table row** or on a line that also carries earlier `[E]`/`[H]` markers — put the verbatim quote + tag on its own body-prose line. Run `lint --artifact PATH` (`--strict` escalates warnings) before the full audit.

**Adversarial audit before output:** re-verify every number; unverifiable → demote to `[E]` or strike. Reputation depends on truth.

## Hardcore Research Loop

**Qualification:** any open-ended "research / investigate / deep dive / find out about" request triggers the **Hardcore Research Loop** — no trigger word needed; `autoresearch` is obsolete. Mechanical ops (`scrape`/`search`/`ingest`) bypass the loop entirely (see [Action map](#action-map)); still prefer this loop for deep, open-ended questions.

**Depth presets are agent-side interpretation conventions, not engine preset parsers.** The CLI takes real flags; `research` defaults to `--discover 5` and `--recall 6`. Translate a depth word into explicit flags:

- `research` — 3 passes, ≥5 sources: the default `--discover 5 --recall 6`.
- `research deep` — 6 passes, ≥8 sources: e.g. `--discover 8 --recall 8`.
- `research exhaustive` — ≤10 passes, ≥15 sources: e.g. `--discover 10 --recall 10`, repeated within the pass cap.
- `research x N` — hard-cap at N passes; only the `x N` form is a literal count — otherwise treat a count as a depth direction.

**Loop:**

1. **Parse** the directive (core concept, entities, relationships).
2. **Hunt** (DISCOVER→INGEST) — prefer high-authority primary sources over blogs; `aggressive` fetch (default) handles anti-bot. **Memory-first:** skip the hunt if the vault already has a high-confidence answer that is also an ALL-term (`and_hit`) hit — set-relative `high` alone never skips the hunt (see Expected Behavior #12); pass `--no-answer-first` for fresh evidence.
3. **Recall** (hybrid) — 5–10 chunks (`--recall 5..10`); drop flimsy/context-free chunks.
4. **Emit** — grounding context + a synthesis report into `artifacts/` (the report is the deliverable), following the [Output contract](#output-contract) and [Provenance mandate](#provenance-mandate).

```
venv/bin/python hoardcore.py _ --action research --query "<question>" --discover 6 --recall 8
```

### Interaction contract

- **Initiation:** state you're running the Hardcore Research Loop at its depth preset.
- **Output contract first (before any artifact work):** see [Output contract](#output-contract) — if the user has not specified what the deliverable must be, ask before researching. Accept a one-shot brief and proceed without questions only when it is complete; otherwise ask the minimum forced-choice clarifications.
- **Completion:** artifact path + a **3-bullet executive summary** (sources/citations live in the artifact).
- "go deeper" → one more pass (within cap); "enough"/"done"/"good" → finalize immediately.

### Termination (stop on ANY of)

Answer saturation (2 re-queries, no new `[V]`) · distinct-source quota (≥5/8/15) · diminishing returns (identical re-ranking) · pass budget (3/6/10 or `x N`) · user interrupt (stop/enough/halt/ctrl-c). On early stop from a guard: label `[INCOMPLETE — N passes]`.

## SIEGE Protocol

When the user poses an open-ended question or grand-challenge task — a "Humanity's Last Exam"-type question, "how would you attack <disease>", "design a system that <ambitious thing>" — do NOT answer from memory and do NOT run a plain research pass. Open the SIEGE Protocol (`--action solve`), after the [Output contract](#output-contract) is settled:

1. **DECOMPOSE** the task into 3–6 independent attack fronts whose answers compose: mechanisms and underlying science, state of the art, known barriers/impossibility results, benchmarks, leading critiques. Pass your own with `--fronts "f1; f2; f3"` or let `solve.facets` generate them.
2. **LAY SIEGE**:
   `venv/bin/python hoardcore.py _ --action solve --query "<task>" --vault <task-vault> --passes 2`
   Every front is hunted per pass (unsaturated fronts re-hunt with `solve.refinements` terms); then the engine emits an **Attack Dossier**: verbatim front evidence `[V#N]`, **claimed barriers** (impossibility statements, quoted verbatim), **cross-front tensions** (sources disagreeing on a same-unit number — a deterministic heuristic, verify before asserting), and **bridge candidates** (chunks whose embedding sits near two fronts at once — where cross-domain synthesis lives). `--json` prints the machine-readable siege report.
3. **REASON from the dossier.** It is grounding, not an answer: a barrier claim is only as strong as its source and date; resolve tensions before using either number; bridge candidates are leads, not results.
4. **ASSAULT**: write the attack plan/solution into `artifacts/` under the [Provenance mandate](#provenance-mandate) — factual claims `[V#N]` to dossier sources, novel steps `[H]` each with a falsification experiment.
5. **AUDIT**: `verify --claim-list` every verbatim quote, then `lint --strict`, then `audit` the artifact before presenting (see [verify](#verify-programmatic-audit), [lint](#lint-static-pre-audit-checks), [audit](#audit-execution-provenance-gate)). A grand-challenge answer with an unverified evidence chain is worthless.

**Depth presets are agent-side interpretation conventions, not engine preset parsers** — translate them to real flags (`solve.passes=2`, `solve.sources_per_front=4`, `--passes`, `--discover`):

- `solve` — 2 passes × 4 sources/front (`solve.passes=2`, `solve.sources_per_front=4`).
- `solve deep` — 3 × 6 (`--passes 3 --discover 6`).
- `solve exhaustive` — 5 × 10 (`--passes 5 --discover 10`).
- "go deeper" → another solve pass at a higher budget; "enough" → finalize.

Config (`[solve]`): `passes`, `sources_per_front`, `facets`, `refinements`, `barrier_patterns`, `barrier_classes`, `bridge_threshold`, `bridge_top_k`, `tension_min_shared`, `topic_anchor_min`, `front_overlap_min`, `entity_anchor_min`, `required_anchors`, `relevance_fallback`, `topic_anchors`, `saturation_min_sources`, `answer_first`.

Exit codes: `0` every front saturated · `1` dossier written but open fronts remain (label them in the synthesis) · `2` hard error.

## Action reference

**Invocation and vault scope:**

- Short form (`hoardcore ACTION [ARG] [flags]`) is canonical. The legacy `_ --action …` form remains supported for agent/script use: `venv/bin/python hoardcore.py _ --action <action> ...`, where `_` stands for the omitted positional URL/domain in any legacy invocation.
- `--vault NAME` scopes to `<storage.root_dir>/NAME/` (default `hoardcore_data/NAME/`; always a dedicated vault per topic).
- **Cross-vault read** `--vault a,b,c`: `a` is write-primary; `b,c` are read-only companions — search/verify/audit/hint/hybrid-recall fuse across all; new ingest/discover/prune writes only touch `a` (companions open physically read-only — `mode=ro`, or a sealed empty in-memory shell if missing — and `check` inspects the primary only); a single name or none behaves exactly as before.
- **Pollution guard:** cross-vault pools every vault you name — only combine one coherent topic; every recalled chunk is stamped `| vault <name>`; drop off-topic hits at RECALL.
- **Quiet the noise:** add `--log-level error|warning` to commands whose output you read.
- **Never pipe any exit-coded gate (`verify`/`audit`/`lint`/`check`/`research`/`local`/`solve` or the fetch gates) through `tail`/`head`** — the shell reports the pipe's exit and masks the gate's; read `$?` or the returncode instead.
- **Machine-readable output:** add `--json` to `search`/`stats`/`verify`/`audit`/`lint`/`check`/`research`/`solve`/`prune`/`local`/`scrape`/`crawl`/`ingest`/`discover` when you (the agent) will parse the result — the JSON is the only stdout content (progress goes to stderr), exit codes unchanged. Error paths under `--json` also emit exactly one JSON document (`action`/`error` + payload) on stdout instead of prose. `export` has no `--json`: it streams native JSONL.
- `--strategy fast|balanced|aggressive` (default aggressive).
- `--config PATH` (or `$HOARDCORE_CONFIG`) pins an explicit config file — a missing explicit file is an error, never auto-created, and relative storage paths resolve against its directory.

**Exit codes (CI-wireable):** `verify`/`audit`/`check`/`lint`/`research`/`local` keep their documented codes (`local`: `0` ok · `2` per-file error; others 0/1/2 per section). `scrape`/`crawl`/`ingest`/`discover` also gate now: exit `0` when at least one source was ingested or served from cache, `1` when every URL failed or nothing was retrievable (discover with zero results), `2` on hard errors (SSRF refusal, fetch-chain exhaustion). Single-URL scrape junk/fetch failures and zero-content crawls exit `1` (a lone "Returned N chunks" is never a pass); SSRF/preflight refusals inside a `--urls` batch exit `2`; `audit` with zero `[V]` claims exits `2` (no vacuous pass); mixed batches exit `0` when ≥1 source ingested/cached even if others failed. `search` exits `0` even on an empty result — read `chunks` from `--json` for content. Follow the no-pipe rule above when reading any gate's exit code.

### Action map

| Action | Purpose | Key flags |
|---|---|---|
| `scrape` | fetch+index one URL (or `--urls` batch) | `--urls`, `--strategy`, `--force`, `--json`, `--preview-chars` |
| `crawl` | ingest whole site (or `--urls` batch) | `--urls`, `--strategy`, `--force`, `--json`, `--preview-chars` |
| `ingest` | index explicit URLs (primary vault only) | `--urls`, `--json` |
| `search` | query vault (all named vaults) | `--query`, `--mode fast\|hybrid`, `--limit`, `--vault`, `--json` |
| `discover` | web-search + ingest (primary vault only) | `--query`, `--limit`, `--json` |
| `research` | one DISCOVER→INGEST→RECALL→EMIT pass | `--query`, `--discover`, `--recall`, `--out`, `--vault`, `--no-answer-first`, `--keep-low`, `--json` |
| `solve` | SIEGE Protocol: decomposed fronts hunted per pass; emits an Attack Dossier | `--query`, `--fronts`, `--passes`, `--discover`, `--recall`, `--vault`, `--out`, `--keep-low`, `--no-answer-first`, `--json` |
| `verify` | machine-check a claim / claim list | `--claim`/`--claim-file`/`--claim-list`, `--hint`, `--recall`, `--json` |
| `audit` | audit an artifact's `[V#N]` chain: verbatim, mapped, ingested, in the cited source | `--artifact PATH`, `--json` |
| `lint` | static pre-audit authoring checks (no vault queries/network; read-only open): table-cell tags, `[V]` on analysis lines, short quotes, unmapped refs, unclosed quotes | `--artifact PATH`, `--strict`, `--json` |
| `prune` | detect & retro-purge transport-error ghost sources (429/timeout stubs indexed pre-v0.16.2); dry-run default | `--apply`, `--urls a,b` (explicit targets), `--json` |
| `check` | 3-phase vault integrity | `--migrate` (rebuild at configured `storage.page_size`), `--json` |
| `stats` | vault summary + confidence probe | `--vault`, `--json` |
| `export` | stream every chunk of the vault(s) as JSONL — portability/backup (native JSONL, no `--json`) | `--out PATH` (default stdout), `--vault` |
| `local` | index local files from `storage.local_dir` | `--path`, `--list`, `--force`, `--json` |

**Task → action map** (merges capabilities and when-to-use):

- Read/summarize/analyze a site, PDF, or DOCX/EPUB → `scrape` (one URL: HTML/PDF/DOCX/EPUB), then summarize; `local` for files in `local_inputs/`.
- Build a local knowledge base from a site → `crawl` (whole site via sitemap; may take minutes).
- Index known URLs directly → `ingest --urls "u1,u2"`.
- Find info in previously-ingested content → `search` (instant, no network).
- Find *unknown* sources on the live web → `discover`.
- Deep, open-ended question → `research` (the [Hardcore Research Loop](#hardcore-research-loop)) with a dedicated `--vault NAME` per topic (repeat to recall; `--vault a,b,c` to recall several at once — primary gets new ingest, companions read-only).
- Grand-challenge / "Humanity's Last Exam"-type task → `solve` (the [SIEGE Protocol](#siege-protocol)).
- Reach paywall/Cloudflare-blocked sources → `--strategy aggressive` or set `cookie_string` in `hoardcore.toml`.
- Deliverable → `artifacts/` with `[V]/[E]/[H]` on every quantitative claim (see [Output contract](#output-contract) and [Provenance mandate](#provenance-mandate)); Emit is the synthesis step of `research` and `solve`.
- Integrity → `check` (`--migrate` once on legacy vaults). Audit → `lint`, `verify`, `audit` (see below).

### scrape — fetch and index one URL

Fetch and index one URL (HTML/PDF/DOCX/EPUB), or an explicit `--urls` batch, into the primary vault. Key flags: `--urls`, `--strategy`, `--force`, `--preview-chars`, `--json`. CLI chunk previews show 300 chars by default; pass `--preview-chars 0` for full text. Exit `0` ingested/cached · `1` nothing retrievable (a lone "Returned N chunks" is never a pass) · `2` hard error (SSRF/preflight refusal inside a `--urls` batch).

### crawl — ingest a whole site

Ingest a whole site via sitemap/robots, or an explicit `--urls` batch. Key flags: `--urls`, `--strategy`, `--force`, `--preview-chars`, `--json`. A sitemap *index* is recursed to `crawler.sitemap_index_depth` (default 3). Expect `Crawl complete: N/M URL(s) contributed content`; treat `Crawl produced NO content` as a real failure (usually: the site serves a sitemap index). Zero-content crawls exit `1`; see Expected Behavior #8 for a wedged silent batch.

### ingest — index explicit URLs

Index explicit URLs into the primary vault only. Key flags: `--urls`, `--strategy`, `--force`, `--json`. If you already hold the URLs, skip discovery and `ingest --urls "u1,u2"` — discovery is for *unknown* sources, not re-finding known ones. `ingest --urls` prints `[ingest n/N] … ~Ys left` per URL.

### search — query the vault

Query the vault (cross-vault with `--vault a,b,c`). Key flags: `--query`, `--mode fast|hybrid`, `--limit`, `--vault`, `--json`. Use `--mode fast` to pull verbatim text (including from `chrome=True` hits) when you need exact wording. Exits `0` even on an empty result — read `chunks` from `--json` for content.

### discover — web search and ingest

Live web search, then ingest top results into the primary vault only. Key flags: `--query`, `--limit`, `--strategy`, `--json`.

**Discovery failure playbook:** two built-in engines (DuckDuckGo, then Bing; both solver-escalated); discovery ranking demotes `discovery.demote_hosts` (default researchgate.net), sequences PDF results after plain HTML, and wave-backfills failed/junk slots from the ranked pool. If discover fails: run `venv/bin/python tools/check_flaresolverr.py` (exit 0=healthy, 1=degraded, 2=unreachable); if degraded, recreate the container with `deploy/docker-compose.flaresolverr.yml` (needs sudo docker); meanwhile use the harness-search → `ingest --urls` rescue pattern in [Hybrid discovery](#hybrid-discovery--hoardcore-and-your-harness-web-tools).

### research — one full loop pass

One DISCOVER→INGEST→RECALL→EMIT pass writing a grounding file; the agent drives the multi-pass [Hardcore Research Loop](#hardcore-research-loop). Key flags: `--query`, `--discover`, `--recall`, `--out`, `--vault`, `--no-answer-first`, `--keep-low`, `--json`.

- `--discover 0` = recall-only (never touches the web; does NOT fall back to config). `--no-answer-first` forces fresh DISCOVER.
- `filter_low` (default true) drops duplicate `low` hits at EMIT but keeps one per distinct source; `--keep-low` retains all. `max_per_source` (default 2) caps chunks per source URL for source-diverse recall (0 = unlimited, single-source depth).
- Cross-vault recall reads *all* named vaults; DISCOVER/ingest writes only the primary.
- **Distinct-URL ≠ independent source:** syndicated reprints inflate source counts — check for verbatim-duplicate chunks before counting independence (a reprint still grounds `[V]`, just not twice).

```
venv/bin/python hoardcore.py _ --action research --query "<question>" --discover 6 --recall 8 --vault sleep
```

### solve — SIEGE Protocol

See [SIEGE Protocol](#siege-protocol) for the 5-step procedure, agent-side depth conventions and `[solve]` config. Key flags: `--query`, `--fronts`, `--passes`, `--discover` (sources/front), `--recall`, `--vault`, `--out`, `--keep-low`, `--no-answer-first`, `--json`. Recall is filtered by a topic-relevance gate (`solve.topic_anchor_min`, `solve.front_overlap_min`, `solve.topic_anchors`); off-topic chunks stay in the vault but are not quoted, and a front with no on-topic evidence is reported as OPEN. The dossier carries up to three deduplicated, complete-sentence verbatim quotes per chunk, claimed barriers (`solve.barrier_patterns` is tunable), cross-front tensions (`solve.tension_min_shared`, default 5), and bridge candidates. Exit `0` every front saturated · `1` dossier written but open fronts remain · `2` hard error.

### verify — programmatic audit

Machine-check a claim verbatim against the vault(s).

- **Cross-vault fold** (`--vault a,b,c`): VERIFIED if ANY named vault holds it verbatim; PARTIAL if any vault is partial; else UNVERIFIED. `--hint` shows the nearest phrase from the best-matching vault (OR-relaxed candidate rescue since v0.16.2; opt-in `verify.hint_vector` adds semantic assist).
- **Exact phrasing, typography-blind** — folds en/em dashes, smart quotes **in both directions**, apostrophes, NBSP, full-width, markdown markers; enforces token identity, word order, `%`≠"percent". `PARTIAL`/`UNVERIFIED` = reword to source words; `--hint` prints the nearest phrase. A `PARTIAL` on a PDF/DOCX quote is often only a line-wrap or hyphenation artifact — check the stored form rather than assuming the claim is unsupported.
- **Latency:** a claim naming something specific verifies in well under a second. Candidates are shortlisted by a widened-LIKE scan and an FTS OR-probe (both candidate supersets); if neither shortlists any row for a fragment, a normalization-equivalent UDF probe guarantees NFKC/quote/dash/markdown completeness. A claim built *entirely* of common words ("the project research data system…") against a large vault can take ~10 s — expected, not a hang. No candidate truncation is ever applied, since truncating could deny a real match.
- **Exit codes (CI-wireable):** `0` VERIFIED (verbatim, sliding 60-char window) · `1` PARTIAL (top all-term FTS5 hit beats the corpus-scaled coincidence floor, no verbatim) · `2` UNVERIFIED. Refuse `[V]` unless `0`. (Apply the no-pipe rule in [Action reference](#action-reference).)
- Escape `\$` in shells or use `--claim-file` for currency.
- **Batch audit** `--claim-list FILE` (one claim/line, `#`/blank skipped): bulk-verifies and reports citation-accuracy % (VERIFIED÷total); exit = worst verdict (any UNVERIFIED → 2) — a CI citation-accuracy gate. Mutually exclusive with `--claim`/`--claim-file`.
- **Execution provenance:** recalled chunks carry `chunk_id` and the grounding file records the `--discover`/`--recall` budget, so a `[V]` replays to its exact chunk.

```
venv/bin/python hoardcore.py _ --action verify --claim "the Epoch doubling time is 6 months" --recall 5
venv/bin/python hoardcore.py _ --action verify --claim-list artifacts/YYYY-MM-DD/all_claims.txt
```

### audit — execution-provenance gate

`--action audit --artifact PATH` checks every `[V#N]`: **(1) VERBATIM** — verify vs the vault (`verify` semantics; a bare `[V]` is verified but not mapping-checked); **(2) MAPPED** — `N` appears in the Source Links block as `[#N] <url>`; **(3) INGESTED** — the URL has chunks in **any** named vault (with `--vault a,b,c` a companion still passes); **(4) IN SOURCE** — the quoted claim must appear verbatim in the cited source itself, not merely somewhere in the vault (`not_in_source` in `--json`). Strictness: only the longest inline double-quoted passage (≥24 normalized chars) passes as a claim; paraphrase is `UNVERIFIED`. Repeated same claim+source tag counts once. Exit mirrors `verify` (`0`/`1`/`2`), plus `2` on any unmapped/not-ingested/not-in-source link (apply the no-pipe rule in [Action reference](#action-reference)). Failing claims print the nearest vault phrase for rewording. Zero `[V]` claims → exit 2 (a vacuous 0/0 pass is refused). Authoring rules: see [Provenance mandate](#provenance-mandate).

**Claim scanning pauses inside the Source Links block**, and that heading must *be* the block: at `#` level 1–6, case-insensitive, singular or plural, exactly `Source Links`, `Citations`, `Sources`, or either slash order (`Source Links / Citations`, `Citations / Source Links`), with optional trailing `:`, `-`, `–`, or `—` (matching `_LINKS_HEADING_RE`). A mid-document section titled e.g. "Citations and grounding" is fine and is still audited; a section titled exactly "Citations" starts a links block (tags inside it are link lines, not claims), and scanning **resumes at the next non-links heading** — tags after that heading are audited normally. Keep the links block last and give it a distinct title anyway: a mid-document exact heading is almost certainly a mistake.

**`[V#N]` is not a cross-reference.** Every tag is audited as a verbatim claim, wherever it appears. A summary that cites evidence as `[V#1][V#10]` rather than naming a section (`(§1)`, `see §6`) is audited as an unquoted claim and comes back `UNVERIFIED`.

### lint — static pre-audit checks

Static pre-audit authoring checks with no vault queries and no network (read-only open): table-cell tags, `[V]` on analysis lines, short quotes, unmapped refs, unclosed quotes. Key flags: `--artifact PATH`, `--strict` (escalates warnings), `--json`. Exit `0` clean · `1` strict warnings · `2` errors/usage. Run before the full `audit`.

### prune — transport-error ghost sources

Detect and retro-purge transport-error ghost sources (429/timeout stubs indexed pre-v0.16.2); primary vault only, dry-run by default. Key flags: `--apply`, `--urls a,b` (explicit targets), `--json`. Companion vaults are physically read-only regardless of `--vault a,b`.

### check — integrity

Three phases: doc chunk counts, content hashes, vector dims. Key flags: `--migrate`, `--json`; exit `0` pass / `1` fail (apply the no-pipe rule in [Action reference](#action-reference)). Acts on the primary vault only, whatever `--vault a,b` suggests. Vaults are schema-versioned + embedding-fingerprinted (`embed_fp`) — switching `dense_model`/`dim`/`quantize` never serves stale vectors; dim drift shows here and rows rebuild on next ingest. `--migrate` rebuilds legacy 4 KB-page vaults at `storage.page_size` (16 KB) via `VACUUM INTO` (idempotent). Run before trusting `[V]` on a long-lived vault.

### stats — summary and confidence probe

Sources, doc versions, chunks, vectors, embedding dim/mode, schema version, page size, DB size, and a sampled `high/medium/low` confidence probe (spot retrieval flatness). Key flags: `--vault`, `--json`. The probe is skipped (all-zero, rendered as no probe) when dense mode is configured but the model has not loaded yet, rather than forcing a model load for a diagnostic. With `--vault a,b,c` prints a block per named vault.

### export — JSONL vault dump

Stream every chunk of the vault(s) as JSONL — portability/backup. Key flags: `--out PATH` (default stdout), `--vault`. Native JSONL is the output format; `export` has no `--json`.

### local — ingest local files (no network)

Reads ONLY `storage.local_dir` (`local_inputs/`, git-ignored); any path outside it is refused. No SSRF/cache-TTL — freshness is **content-based** (unchanged content skipped unless `--force`). Supported: `.pdf .docx .epub .html .htm .txt .md` (recursive). Chunks stamped `local://local/<relpath>` (domain `local`); HTML goes through the boilerplate/junk filter, markdown/text as-authored. After ingesting, `research --discover 0` recalls only over the newly vaulted docs (verify/audit work on them like any source). Cite a local file with its synthetic `local://local/<relpath>` URL in the Source Links block — that is the URL MAPPED/INGESTED checks resolve, not the filesystem path. Key flags: `--path`, `--list` (read-only scan), `--force`, `--json`. Exit `0` ok · `2` per-file error (no `1`).

```
venv/bin/python hoardcore.py _ --action local --list              # read-only scan
venv/bin/python hoardcore.py _ --action local --path docs/        # ingest local_inputs/docs/
venv/bin/python hoardcore.py _ --action local --force             # re-index even if unchanged
```

## Python API

- `fetch()` returns `list[dict]`: `text` (chunk content) + `metadata` (source URL, header path, quality score, parser).
- Helpers: `hoardcore.parse_output_brief(text)`, `hoardcore.write_artifact(name, content)`, `hoardcore.organize_artifacts_by_day()`, `hoardcore.citation_list(urls)`.

## Artifacts

- **Where:** `artifacts/` (`storage.artifacts_dir`), day-sorted `artifacts/YYYY-MM-DD/`. Research EMITs its grounding context into the day folder's `grounding/` subdir (`storage.grounding_subdir`) — a working instrument, not a deliverable.
- **Authoring:** start with the [Output contract](#output-contract), tag quantitative claims per [Provenance mandate](#provenance-mandate), and close with a Source Links / Citations block (`hoardcore.citation_list(urls)` in [Python API](#python-api)); see [audit](#audit-execution-provenance-gate) for the links-heading rule.
- **Pass `--out` a path inside `artifacts/`, or omit it.** A path elsewhere is written exactly as asked but is *not* day-foldered, and a later write action's `organize_artifacts_by_day` re-homes it into a day folder — silently invalidating the path you were just handed (read-only actions no longer reorganize). The CLI warns when this happens; treat the warning as a path mistake. Omitting `--out` writes the grounding context to `artifacts/YYYY-MM-DD/grounding/` automatically.
- Local-file citation mechanics: see [`local`](#local--ingest-local-files-no-network) (synthetic `local://local/<relpath>` URL).

## Hybrid discovery — HoardCore and your harness web tools

- **Prime the hunt:** if you already hold the URLs, skip discovery and `ingest --urls "u1,u2"` (or `scrape`/`crawl` with `--urls`) — discovery is for *unknown* sources, not re-finding known ones.
- **Fill gaps:** when discover/research returns nothing or thin/wrong results (rate-limited, niche topic), your harness's web search finds candidates → `ingest --urls` them so they enter the vault.
- **Pre-flight** URLs for ad/tracking redirects, 404s, or paywalls before ingesting.
- **Rescue blocked fetches:** if the chain can't clear a page, your harness's fetch tool reads it directly, then `ingest` the URL so the content is vaulted and verifiable.
- **The vault stays the source of truth:** anything your harness tools find must be ingested before you cite or tag `[V]` — a page only the harness fetched isn't in the vault and can't `verify`.
- **OpenCode:** your `webfetch` (fetch a URL) and `websearch` (live query) tools; other harnesses expose equivalents — same pattern.

## Workflow Guidance

0. Deliverable? Apply the [Output contract](#output-contract) first; ask forced-choice questions before spending a hunt.
1. Pick the action from [Task → action map](#action-map); use [Hybrid discovery](#hybrid-discovery--hoardcore-and-your-harness-web-tools) when built-in discovery is blocked.
2. Follow the [Hardcore Research Loop](#hardcore-research-loop) or [SIEGE Protocol](#siege-protocol) for open-ended work, with a dedicated `--vault NAME` per topic.
3. Integrity → `check` (`--migrate` once on legacy vaults). Audit → re-verify every quantitative claim before finalizing; unverifiable → `[E]` or remove.

## Constraints and release gates

- **Text-only** — cannot see images/video (downloads as binary blobs).
- `quality_score` < ~0.1 → likely scanned/garbled.
- **SSRF protection on** (`network.ssrf_protection=true`): refuses private/LAN/loopback/non-http(s) and unresolvable hosts (fail-closed — a DNS failure at check time is a refusal, not a pass; a directly-targeted unresolvable host surfaces as a fetch failure/exit 1, while a private/blocked target is the SSRF hard error/exit 2); trailing-dot FQDNs (`metadata.google.`) are normalized before the blocklist, and embedded-IPv4 encodings (NAT64 `64:ff9b::/96`, IPv4-compatible `::/96`, 6to4/Teredo) are refused when the embedded address is private. The aiohttp, crawler (robots/sitemap), and curl_cffi legs follow redirects manually, validating every hop BEFORE fetching it, and auth cookies are scoped to the original host AND scheme across redirects (an https→http same-host downgrade gets no cookies). FlareSolverr is the documented residual exception: hops inside the solver's browser cannot be pre-validated — only its final URL is checked and refused if internal — so a public→internal→public chain still makes the internal request inside the solver (content refused, request not preventable). Ask before disabling for internal targets.
- **Fetch chain** (`balanced`/`aggressive`): aiohttp ∥ curl_cffi concurrently, first leg wins; a curl_cffi `200` beats an aiohttp anti-bot `404`/`403` body; FlareSolverr is the serialized terminal leg. Every leg is body-size capped (`network.max_body_bytes`, default 20 MB; oversize bodies are refused, status 413) — the same cap bounds local reads, DOCX/EPUB member decompression (checked from declared zip sizes before inflating; an over-cap DOCX fails extraction rather than truncating), plugin fetchers/providers (also timeout-bounded), and the curl_cffi/solver legs, which stream under the cap instead of materializing the body first.
- **Plugins:** `hoardcore.*` entry-point plugins auto-discovered (`plugins.enabled`); chunker via `chunking.strategy = "plugin.<name>"`; lifecycle hooks on `hoardcore.EventBus`. The discovery seam is implemented and failure-tolerant but ships no example plugin; smoke-test any plugin with one ingest before relying on it.
- **curl_cffi leg isolation:** the TLS-impersonation leg runs in a subprocess; a native failure is logged as a leg failure and the chain falls through to FlareSolverr or the next leg.
- **Python 3.11+** — on failure run `make install`.
- **Release gates (CI-enforced):** `tools/check_version.py` must report OK (`__version__` == `pyproject.toml` version == README badge == CHANGELOG top heading, and == the git tag on `v*` pushes) and coverage ≥77% (`--cov-fail-under=77`). Bump the version once per release with its changelog entry — never per commit. `make check` runs the full CI gate set locally (lint, bandit, pyright, coverage, version sync, bench ceiling); pushing a `v*` tag builds the distribution + `SHA256SUMS` via `.github/workflows/release.yml`.
- **This file is treated as code.** `tests/test_skill_contract.py` parses `skill.md` and asserts it: every action, CLI flag and config key it names must exist, and key behavioural promises are re-asserted executably (chrome is demoted at 3 URLs and never deleted, the parallel pipeline is gated at 8+ chunks, quotes fold both ways, a hyphen-split word is not silently rejoined, `[V#N]` is audited wherever it appears and against its cited source, solver `urls` appends to `url`, local re-runs skip by content hash). A behaviour change breaks that suite instead of quietly making this manual wrong — which is what happened in v0.16.5. **If you change behaviour, change this file and that suite in the same commit.**

## Remember

You are not just a browser — you are a **knowledge hoarder**. Build a permanent, local memory for yourself and the user.
