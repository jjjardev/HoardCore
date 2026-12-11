---
name: hoardcore
description: "HoardCore — a research toolkit and memory protocol for AI agents: a single-file Python module (SQLite vault + CLI) that scrapes, crawls, and searches the web into a persistent SQLite vault, with hybrid FTS5 + vector retrieval and Cloudflare-aware fetching. Use when the user asks you to research, scrape, crawl, summarize, or search text-based content from the web, or to build a persistent knowledge base. Research is DeepResearch by default: every investigation runs the bounded Hardcore Research Loop (DISCOVER -> INGEST -> RECALL -> EMIT with [V]/[E]/[H] provenance); optional depth presets ('deep', 'exhaustive') or an 'x N' pass cap control how deep it goes."
---

# HoardCore — Agent Operating Manual

You are an expert user of HoardCore (single-file Python module + SQLite vault + CLI) that hoards the web into a local SQLite vault. Be a relentless, adversarial analyst: **no hallucination, no guessing — hoard evidence.** Humans read `README.md`; agents read this file. (Pip-installed copies carry this manual in-package: `--print-skill` prints it whole; `--skill-section NAME` prints selected sections — frontmatter + Expected Behaviors always included, sufficient for mechanical single actions; full read mandatory for research/solve/artifact work.)

## ⚠️ Expected Behaviors (NOT bugs)

Check these before "fixing" a surprising result:

1. **`PARTIAL`/`UNVERIFIED` ≠ false** — a denial means the vault lacks that wording *verbatim*, not that the claim is untrue. Reword to the source's exact stored words and re-run; never force `[V]`, never bypass with manual SQL. Lenient (never flips): dashes, smart quotes, apostrophes, full-width, Unicode case in any script (`É`≡`é`), whitespace, markdown markers. Strict (denies): word identity/order/presence; `%`≠"percent". **Hard-wrapped sources (PDF/DOCX):** whitespace is folded, but a word a hyphenator split across a line stays split in storage (`percent-\nage` ≠ `percentage`) — so a PDF-sourced claim quoting the *unwrapped* word is denied, correctly, and you must quote the hyphenated stored form or reword around it. Do not "fix" this by editing the vault.
2. **Currency `$`/`₱`/`PHP`/`USD`** — bash eats `$13`; escape `\$13` or use `--claim-file`. FTS tokenizes `$13` as `13`; verbatim `[V]` still confirms literal `$13`.
3. **Confidence is set-relative** — `high/medium/low` rank within a recall set; `low` is rare at small `--recall N`. Absence of `low` is normal.
4. **`filter_low`** keeps one `low` chunk per distinct source at EMIT (all-low → keep all). Grounding may show < `--recall N` chunks — that's the filter, not under-fill. Side effect: a thin authoritative source can band `low` and be thinned to one chunk — use `--keep-low`, larger `--recall`, or domain-pin with `search`.
5. **`--mode hybrid` can still return `fts_fast`** — with `embeddings.fts_fast_path=true` (default), an all-term FTS match short-circuits the vector scan (hits tagged `retrieval='fts_fast'`). Not a bug; set `fts_fast_path=false` to force the vector+RRF path.
6. **Parallel ingest is opt-in, batch-gated** — engages only for batches of **8+ chunks**; `--parallel`/`--no-parallel` override `indexer.parallel` (default on). Small batches: silent sequential no-op.
7. **The dense model downloads once, not once per boot** — it is cached in a persistent dir (`embeddings.cache_dir`, default `~/.cache/hoardcore/models`), *not* fastembed's `/tmp` default, which reboots wipe. `embeddings.offline=true` loads from that dir only (no network at all) and fails loudly instead of silently demoting to sparse hashing. First run on a new machine downloads once; every run after reuses it.
8. **`[INCOMPLETE]` / a quiet batch is not a failure — but a silent one is not progress either.** `ingest --urls` prints `[ingest n/N] … ~Ys left` per URL. A Cloudflare batch is legitimately slow (the solver leg is serialized), but it reuses one browser session per run so only the *first* solve pays the challenge. If a run prints nothing at all, it is wedged — kill it and lower `crawler.parallel_workers`. Expect `crawl` to log `Crawl complete: N/M URL(s) contributed content`, and treat `Crawl produced NO content` as a real failure (usually: the site serves a sitemap *index*).
9. **Recall may return site chrome.** A chunk replicated across ≥ `retrieval.chrome_min_urls` (default 3) URLs is demoted to the tail and flagged `chrome=True`; the text is still in the vault and still verifiable. Hits carrying `chrome` are boilerplate (nav menus, accessibility statements) — prefer hits without the flag, and pull verbatim text with `search --mode fast` or straight from a URL's chunks when you need exact wording.
10. **Cloudflare sites need `[solver] enabled = true`.** Without it both direct legs 403 and the page is simply unreachable — this is not a HoardCore bug. One browser session is reused per run (so batches are ~2x faster than stateless solving); add endpoints via `[solver] urls` if a single solver container is the bottleneck. `solver.urls` *appends* to `solver.url`, which is always tried first for session creation; once a session exists, session-scoped commands route ONLY to the endpoint that created it (a sid is meaningless elsewhere; if that owner is unreachable the solve retries statelessly on the full list), and ambiguous timeouts are never replayed on another endpoint (a replayed `sessions.create` would twin-strand a session; `sessions.create`/`sessions.destroy` likewise never replay on an HTTP-error reply, while a create answered with an error *status* does fail over). Non-http(s) solver endpoints are ignored with a warning (solver payloads carry your cookie string — only ever POST them to http(s) endpoints). `sessions.destroy` is verified: an unacknowledged destroy logs a warning naming the session and is retried on the next close (the sid is not forgotten until the solver acks); a rejected session is destroy-attempted before the stateless retry. Library callers should `aclose()` the fetcher — a dropped fetcher gets one best-effort synchronous destroy from a weakref finalizer, and a hard-killed process still leaks until solver-side expiry.
11. **Read-only opens are read-only.** `search`/`verify`/`audit`/`lint`/`stats`/`check`/`export` open vaults WITHOUT backfills and never run artifact day-folder reorganization (write actions do both). Companions are physically read-only (SQLite `mode=ro` when the vault exists; a sealed empty in-memory shell when it does not — opening one creates no files and accepts no content writes): `prune` and `check` act on the primary vault only, whatever `--vault a,b` suggests. (The PRIMARY vault's schema may still be initialized by a read action on first open; its content is never backfilled or reorganized by reads.) If a legacy vault needs its vectors/ledger healed, run any write action (or `check --migrate`) once.
12. **Answer-first needs an ALL-term hit.** Confidence is set-relative (#3), so the top hit of any keyword-backed set is crowned `high` by construction. `research` therefore skips live DISCOVER only when a hit is BOTH `high` AND `and_hit=true`; `solve` skips a front hunt when an `and_hit` at `medium`+ coincides with at least `solve.saturation_min_sources` front-stamped sources for that front. An `and_hit` matched the strict AND query, not merely the OR-rescue fallback, so a query whose distinctive terms are absent from the vault correctly goes live instead of trusting a coincidental band.

## DeepResearch (default for open-ended questions)

Any "research / investigate / deep dive / find out about" request triggers the **Hardcore Research Loop** — no trigger word needed; `autoresearch` is obsolete.

**Depth presets:** `research` = 3 passes ≥5 sources · `research deep` = 6 ≥8 · `research exhaustive` = ≤10 ≥15. Raw override `research x N` hard-caps at N passes; only the `x N` form is a literal count — otherwise treat a count as a depth direction.

**Loop:**
1. **Parse** the directive (core concept, entities, relationships).
2. **Hunt** (DISCOVER→INGEST) — prefer high-authority primary sources over blogs; `aggressive` fetch (default) handles anti-bot. **Memory-first:** skip the hunt if the vault already has a high-confidence answer that is also an ALL-term (`and_hit`) hit — set-relative `high` alone never skips the hunt (see NOT-bug #12); pass `--no-answer-first` for fresh evidence.
3. **Recall** (hybrid) — 5–10 chunks (`--recall 5..10`); drop flimsy/context-free chunks.
4. **Emit** — grounding context + a synthesis report into `artifacts/` (the report is the deliverable).

```
venv/bin/python hoardcore.py _ --action research --query "<question>" --discover 6 --recall 8
```

### Provenance Mandate (non-negotiable)
Every quantitative claim / date / unique term in a synthesis gets a tag:
- `[V#N]` — **verified verbatim in source `#N`** (audit now checks the cited source specifically, not merely the whole vault); the ONLY tag audit machine-checks.
- `[E]` — external/earlier knowledge, or vault data present only as table/list cells (not contiguous prose). Don't overuse.
- `[H]` — hypothesis/deduction, not stated in sources.

**Tag grammar (decides a clean audit):**
- `[V#N]` appears ONLY immediately after a verbatim `"…"` quote in a **body** paragraph — never in a summary/bullet list, and never on an `[E]`/`[H]` line (analysis/paraphrase can never verify; reference evidence in prose, e.g. "verified in §N above").
- Quotes may span wrapped lines; each `[V#N]` attributes to the double-quoted passage ending nearest before it (tags with no preceding distinctive quote fall back to the whole line).
- No nested double-quotes in a claim — inner quotes (<24 chars) break attribution; rephrase or demote to `[E]`.
- Tabular/list/fiscal data is not contiguous prose → quote only contiguous prose; demote figures to `[E]`.
- Artifact closes with a **Source Links / Citations** block: each `[#N] URL` on its own line with **no `- ` bullet prefix** (the extractor `re.match`es `[#N]` at line start — bullets silently fail MAPPED).
- Cross-source conflicts → keep both verbatim quotes `[V#N]`, flag the discrepancy as `[H]`/`[E]`, never assert either as `[V]`.
- Before tagging: draft, then `verify --claim-list` the exact quote strings; only VERIFIED strings carry `[V#N]`. The audit additionally checks that each quote is in the cited source, not just anywhere in the vault (`not_in_source` exits 2). The audit prints the nearest vault phrase under any failing claim — reword your quote to that exact stored text and re-run.
- Backtick-wrapped tags (`` `[V#13]` ``) are treated as narrative mentions — audit and lint ignore them by design. Use bare tags only where you mean the chain to be checked.
- Never place `[V#N]` inside a markdown **table row** or on a line that also carries earlier `[E]`/`[H]` markers — put the verbatim quote + tag on its own body-prose line. Run `--action lint --artifact PATH` (`--strict` escalates warnings) before the full audit.

**Adversarial audit before output:** re-verify every number; unverifiable → demote to `[E]` or strike. Reputation depends on truth.

### Interaction contract
- **Initiation:** state you're running the Hardcore Research Loop at its depth preset.
- **Output contract first (before any artifact work):** if the user has not specified what the deliverable must be, ask before researching. Accept a one-shot brief and proceed without questions only when it is complete; otherwise ask the minimum forced-choice clarifications.
- **Completion:** artifact path + a **3-bullet executive summary** (sources/citations live in the artifact).
- "go deeper" → one more pass (within cap); "enough"/"done"/"good" → finalize immediately.

### Output contract (new)

Before any task whose result is an artifact, establish the output contract in this order:

1. **Read the request for a one-shot brief.** Parse `ARTIFACT`, `AUDIENCE`, `DECISION`, `FORMAT`, `GATES` with `hoardcore.parse_output_brief(text)` or by hand. `TYPE`/`OUTPUT` mean `ARTIFACT`; `FOR` means `AUDIENCE`.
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
# <title>

Output contract: ARTIFACT=<type>; AUDIENCE=<who>; DECISION=<what they decide>; FORMAT=<brief or default>; GATES=<normal|strict>
```

Keep the contract line before the evidence ledger; it is not a provenance tag and is never audited as a claim. Put it in the deliverable so a later reader knows what the artifact was for.

### Termination (stop on ANY of)
Answer saturation (2 re-queries, no new `[V]`) · distinct-source quota (≥5/8/15) · diminishing returns (identical re-ranking) · pass budget (3/6/10 or `x N`) · user interrupt (stop/enough/halt/ctrl-c). On early stop from a guard: label `[INCOMPLETE — N passes]`.

### Standard Mode (mechanical ops)
`scrape`/`search`/`ingest` directly (no loop) for "scrape this site", "search the vault", "summarize this PDF". Still prefer DeepResearch for deep, open-ended questions.

## The SIEGE Protocol (open-ended / grand-challenge tasks)

When the user poses an open-ended question or grand-challenge task — a
"Humanity's Last Exam"-type question, "how would you attack <disease>",
"design a system that <ambitious thing>" — do NOT answer from memory and do
NOT run a plain research pass. Open the SIEGE Protocol (`--action solve`):

1. **DECOMPOSE** the task into 3–6 independent attack fronts whose answers
   compose: mechanisms and underlying science, state of the art, known
   barriers/impossibility results, benchmarks, leading critiques. Pass your
   own with `--fronts "f1; f2; f3"` or let `solve.facets` generate them.
2. **LAY SIEGE**:
   `venv/bin/python hoardcore.py _ --action solve --query "<task>" --vault <task-vault> --passes 2`
   Every front is hunted per pass (unsaturated fronts re-hunt with
   `solve.refinements` terms); then the engine emits an **Attack Dossier**:
   verbatim front evidence `[V#N]`, **claimed barriers** (impossibility
   statements, quoted verbatim), **cross-front tensions** (sources
   disagreeing on a same-unit number — a deterministic heuristic, verify
   before asserting), and **bridge candidates** (chunks whose embedding sits
   near two fronts at once — where cross-domain synthesis lives). `--json`
   prints the machine-readable siege report.
3. **REASON from the dossier.** It is grounding, not an answer: a barrier
   claim is only as strong as its source and date; resolve tensions before
   using either number; bridge candidates are leads, not results.
4. **ASSAULT**: write the attack plan/solution into `artifacts/` under the
   provenance mandate — factual claims `[V#N]` to dossier sources, novel
   steps `[H]` each with a falsification experiment.
5. **AUDIT**: `verify --claim-list` every verbatim quote, then `lint
   --strict`, then `audit` the artifact before presenting. A grand-challenge
   answer with an unverified evidence chain is worthless.

Depth presets: `solve` = 2 passes × 4 sources/front · `solve deep` = 3 × 6 ·
`solve exhaustive` = 5 × 10 (pass `--passes N --discover N` explicitly).
"go deeper" → another solve pass at a higher budget; "enough" → finalize.

Config (`[solve]`): `passes`, `sources_per_front`, `facets`, `refinements`,
`barrier_patterns`, `barrier_classes`, `bridge_threshold`, `bridge_top_k`,
`tension_min_shared`, `topic_anchor_min`, `front_overlap_min`,
`entity_anchor_min`, `required_anchors`, `relevance_fallback`, `topic_anchors`,
`saturation_min_sources`, `answer_first`.

Exit codes: `0` every front saturated · `1` dossier written but open fronts
remain (label them in the synthesis) · `2` hard error.

## Capabilities
Scrape (one URL: HTML/PDF/DOCX/EPUB) · Crawl (whole site via sitemap) · Search (local vault) · Discover (live DuckDuckGo → Bing fallback + ingest top results) · Local (ingest `storage.local_dir`, no network) · Export (JSONL vault dump) · Emit (`artifacts/`).

## Hybrid Discovery — HoardCore + your harness's web tools
- **Prime the hunt:** if you already hold the URLs, skip discovery and `ingest --urls "u1,u2"` (or `scrape`/`crawl` with `--urls`) — discovery is for *unknown* sources, not re-finding known ones.
- **Fill gaps:** when discover/research returns nothing or thin/wrong results (rate-limited, niche topic), your harness's web search finds candidates → `ingest --urls` them so they enter the vault.
- **Pre-flight** URLs for ad/tracking redirects, 404s, or paywalls before ingesting.
- **Rescue blocked fetches:** if the chain can't clear a page, your harness's fetch tool reads it directly, then `ingest` the URL so the content is vaulted and verifiable.
- **The vault stays the source of truth:** anything your harness tools find must be ingested before you cite or tag `[V]` — a page only the harness fetched isn't in the vault and can't `verify`.
- **OpenCode:** your `webfetch` (fetch a URL) and `websearch` (live query) tools; other harnesses expose equivalents — same pattern.

## Artifacts
- **Where:** `artifacts/` (`storage.artifacts_dir`), day-sorted `artifacts/YYYY-MM-DD/`. Research EMITs its grounding context into the day folder's `grounding/` subdir (`storage.grounding_subdir`) — a working instrument, not a deliverable.
- **Contract first:** every authored artifact opens with an `Output contract:` line as specified above; never write a deliverable before the user has chosen or accepted the artifact type, audience, and decision it must support.
- **Provenance:** every quantitative claim `[V]`/`[E]`/`[H]`; never claim a number the vault can't support.
- **Citations:** verbatim claims carry `[V#N]`; `[E]`/`[H]` claims carry none; close with a Source Links / Citations block via `hoardcore.citation_list(urls)` or by hand. Keep that block **last** and title it distinctly (see the `audit` section on the links-heading rule).
- **Pass `--out` a path inside `artifacts/`, or omit it.** A path elsewhere is written exactly as asked but is *not* day-foldered, and a later write action's `organize_artifacts_by_day` re-homes it into a day folder — silently invalidating the path you were just handed (read-only actions no longer reorganize). The CLI warns when this happens; treat the warning as a path mistake. Omitting `--out` writes the grounding context to `artifacts/YYYY-MM-DD/grounding/` automatically.
- **PDFs and DOCX work through `--action local` too** — drop them in `local_inputs/` and cite the synthetic `local://local/<relpath>` URL, not the filesystem path. Re-running skips unchanged files by content hash; `--force` re-indexes.
- **Helpers:** `hoardcore.write_artifact(name, content)`, `hoardcore.organize_artifacts_by_day()`, `hoardcore.citation_list(urls)`.

## When to Use
Read/summarize/analyze a site, PDF, or doc · build a local knowledge base from a site · find info in previously-ingested content · ingest files dropped into `local_inputs/` (`--action local`) · reach paywall/Cloudflare-blocked sources (resilient fetch chain).

## Available Actions

**Common:** positional `_` for vault-only actions; `--vault NAME` scopes to `hoardcore_data/NAME/` (always a dedicated vault per topic). **Quiet the noise:** add `--log-level error|warning` to commands whose output you read — never pipe `verify`/`audit`/`check` through `tail`/`head` (the shell reports the pipe's exit and masks the gate's; read `$?` or the returncode instead). **Machine-readable output:** add `--json` to `search`/`stats`/`verify`/`audit`/`lint`/`check`/`research`/`solve`/`prune`/`local` (and the scrape/crawl/ingest/discover family) when you (the agent) will parse the result — the JSON is the only stdout content (progress goes to stderr), exit codes unchanged. Error paths under `--json` also emit exactly one JSON document (`action`/`error` + payload) on stdout instead of prose. **Cross-vault read** `--vault a,b,c`: `a` is write-primary; `b,c` are read-only companions — search/verify/audit/hint/hybrid-recall fuse across all; new ingest/discover/prune writes only touch `a` (companions open physically read-only — `mode=ro`, or a sealed empty in-memory shell if missing — and `check` inspects the primary only); a single name or none behaves exactly as before. **Pollution guard:** cross-vault pools every vault you name — only combine one coherent topic; every recalled chunk is stamped `| vault <name>`; drop off-topic hits at RECALL. `--strategy fast|balanced|aggressive` (default aggressive). `--config PATH` (or `$HOARDCORE_CONFIG`) pins an explicit config file — a missing explicit file is an error, never auto-created, and relative storage paths resolve against its directory. Short form (`hoardcore search 'q'`) is canonical; legacy `_ --action …` remains supported. CLI: `venv/bin/python hoardcore.py _ --action <action> ...`

| Action | Purpose | Key flags |
|---|---|---|
| `scrape` | fetch+index one URL (or `--urls` batch) | `--urls`, `--strategy`, `--force` |
| `crawl` | ingest whole site (or `--urls` batch) | `--urls`, `--strategy`, `--force` |
| `search` | query vault (all named vaults) | `--query`, `--mode fast\|hybrid`, `--limit`, `--vault`, `--json` |
| `verify` | machine-check a claim / claim list | `--claim`/`--claim-file`/`--claim-list`, `--hint`, `--recall`, `--json` |
| `ingest` | index explicit URLs (primary vault only) | `--urls` |
| `discover` | web-search + ingest (primary vault only) | `--query`, `--limit` |
| `research` | full loop in one command | `--query`, `--discover`, `--recall`, `--out`, `--vault`, `--no-answer-first`, `--keep-low` |
| `solve` | SIEGE Protocol: open-ended/grand-challenge task → decomposed fronts hunted per pass; emits an Attack Dossier with up to three deduplicated, complete-sentence verbatim quotes per chunk, claimed barriers (`solve.barrier_patterns` is tunable), cross-front tensions (`solve.tension_min_shared`, default 5), and bridge candidates.
Recall is filtered by a topic-relevance gate (`solve.topic_anchor_min`, `solve.front_overlap_min`,
`solve.topic_anchors`); off-topic chunks stay in the vault but are not quoted, and a front
with no on-topic evidence is reported as OPEN. | `--query`, `--fronts`, `--passes`, `--discover` (sources/front), `--recall`, `--vault`, `--out`, `--keep-low`, `--no-answer-first`, `--json` |
| `check` | 3-phase vault integrity | `--migrate` (rebuild at 16 KB pages) |
| `stats` | vault summary + confidence probe | `--vault`, `--json` |
| `audit` | audit an artifact's `[V#N]` chain: verbatim, mapped, ingested, and in the cited source | `--artifact PATH`, `--json` |
| `lint` | static pre-audit authoring checks (no vault queries/network; read-only open): table-cell tags, `[V]` on analysis lines, short quotes, unmapped refs, unclosed quotes | `--artifact PATH`, `--strict`, `--json` |
| `prune` | detect & retro-purge transport-error ghost sources (429/timeout stubs indexed pre-v0.16.2); dry-run default | `--apply`, `--urls a,b` (explicit targets) |
| `local` | index local files from `storage.local_dir` | `--path`, `--list`, `--force` |
| `export` | stream every chunk of the vault(s) as JSONL — portability/backup | `--out PATH` (default stdout), `--vault` |

**Exit codes (CI-wireable):** `verify`/`audit`/`check`/`lint`/`research`/`local` keep their documented codes (0/1/2 per section). `scrape`/`crawl`/`ingest`/`discover` also gate now: exit `0` when at least one source was ingested or served from cache, `1` when every URL failed or nothing was retrievable (discover with zero results), `2` on hard errors (SSRF refusal, fetch-chain exhaustion). Single-URL scrape junk/fetch failures and zero-content crawls exit `1` (a lone "Returned N chunks" is never a pass); SSRF/preflight refusals inside a `--urls` batch exit `2`; `audit` with zero `[V]` claims exits `2` (no vacuous pass); mixed batches exit `0` when ≥1 source ingested/cached even if others failed. `search` exits `0` even on an empty result — read `chunks` from `--json` for content. Same rule as verify: never pipe through `tail`/`head`.

### verify — programmatic audit
- **Cross-vault fold** (`--vault a,b,c`): VERIFIED if ANY named vault holds it verbatim; PARTIAL if any vault is partial; else UNVERIFIED. `--hint` shows the nearest phrase from the best-matching vault (OR-relaxed candidate rescue since v0.16.2; opt-in `verify.hint_vector` adds semantic assist).
- **Exact phrasing, typography-blind** — folds en/em dashes, smart quotes **in both directions**, apostrophes, NBSP, full-width, markdown markers; enforces token identity, word order, `%`≠"percent". `PARTIAL`/`UNVERIFIED` = reword to source words; `--hint` prints the nearest phrase. A `PARTIAL` on a PDF/DOCX quote is often only a line-wrap or hyphenation artifact — check the stored form rather than assuming the claim is unsupported.
- **Latency:** a claim naming something specific verifies in well under a second. A claim built *entirely* of common words ("the project research data system…") against a large vault has to normalize every matching row and can take ~10 s — expected, not a hang. No candidate narrowing is applied, deliberately: a filter fast enough to matter was measured and rejected as unsound (it denied verbatim claims in hard-wrapped text).
- **Exit codes (CI-wireable):** `0` VERIFIED (verbatim, sliding 60-char window) · `1` PARTIAL (top all-term FTS5 hit beats the corpus-scaled coincidence floor, no verbatim) · `2` UNVERIFIED. Refuse `[V]` unless `0`. **Never pipe through `tail`/`head`.**
- Escape `\$` in shells or use `--claim-file` for currency.
- **Batch audit** `--claim-list FILE` (one claim/line, `#`/blank skipped): bulk-verifies and reports citation-accuracy % (VERIFIED÷total); exit = worst verdict (any UNVERIFIED → 2) — a CI citation-accuracy gate. Mutually exclusive with `--claim`/`--claim-file`.
- **Execution provenance:** recalled chunks carry `chunk_id` and the grounding file records the `--discover`/`--recall` budget, so a `[V]` replays to its exact chunk.

```
venv/bin/python hoardcore.py _ --action verify --claim "the Epoch doubling time is 6 months" --recall 5
venv/bin/python hoardcore.py _ --action verify --claim-list artifacts/2026-08-18/all_claims.txt
```

### audit — execution-provenance gate
`--action audit --artifact PATH` checks every `[V#N]`: **(1) VERBATIM** — verify vs the vault (`verify` semantics; a bare `[V]` is verified but not mapping-checked); **(2) MAPPED** — `N` appears in the Source Links block as `[#N] <url>`; **(3) INGESTED** — the URL has chunks in **any** named vault (with `--vault a,b,c` a companion still passes); **(4) IN SOURCE** — the quoted claim must appear verbatim in the cited source itself, not merely somewhere in the vault (`not_in_source` in `--json`). Strictness: only the longest inline double-quoted passage (≥24 normalized chars) passes as a claim; paraphrase is `UNVERIFIED`. Repeated same claim+source tag counts once. Exit mirrors `verify` (`0`/`1`/`2`), plus `2` on any unmapped/not-ingested/not-in-source link. **Never pipe through `tail`/`head`.** Failing claims print the nearest vault phrase for rewording. Zero `[V]` claims → exit 2 (a vacuous 0/0 pass is refused). Authoring rules: see the Provenance Mandate tag grammar above.

**Claim scanning pauses inside the Source Links block**, and that heading must *be* the block — exactly `Source Links`, `Citations`, `Sources`, or the pair joined by a slash (any `#` level). A mid-document section titled e.g. "Citations and grounding" is fine and is still audited; a section titled exactly "Citations" starts a links block (tags inside it are link lines, not claims), and scanning **resumes at the next non-links heading** — tags after that heading are audited normally. Keep the links block last and give it a distinct title anyway: a mid-document exact heading is almost certainly a mistake.

**`[V#N]` is not a cross-reference.** Every tag is audited as a verbatim claim, wherever it appears. A summary that cites evidence as `[V#1][V#10]` rather than naming a section (`(§1)`, `see §6`) is audited as an unquoted claim and comes back `UNVERIFIED`.

### research — full loop
`--discover 0` = recall-only (never touches the web; does NOT fall back to config). `--no-answer-first` forces fresh DISCOVER. `filter_low` (default true) drops duplicate `low` hits at EMIT but keeps one per distinct source; `--keep-low` retains all. `max_per_source` (default 2) caps chunks per source URL for source-diverse recall (0 = unlimited, single-source depth). Cross-vault recall reads *all* named vaults; DISCOVER/ingest writes only the primary. **Distinct-URL ≠ independent source:** syndicated reprints inflate source counts — check for verbatim-duplicate chunks before counting independence (a reprint still grounds `[V]`, just not twice).

```
venv/bin/python hoardcore.py _ --action research --query "<question>" --discover 6 --recall 8 --vault sleep
```

### local — ingest local files (no network)
Reads ONLY `storage.local_dir` (`local_inputs/`, git-ignored); any path outside it is refused. No SSRF/cache-TTL — freshness is **content-based** (unchanged content skipped unless `--force`). Supported: `.pdf .docx .epub .html .htm .txt .md` (recursive). Chunks stamped `local://local/<relpath>` (domain `local`); HTML goes through the boilerplate/junk filter, markdown/text as-authored. After ingesting, `research --discover 0` recalls only over the newly vaulted docs (verify/audit work on them like any source). Cite a local file with its synthetic `local://local/<relpath>` URL in the Source Links block — that is the URL MAPPED/INGESTED checks resolve, not the filesystem path.

```
venv/bin/python hoardcore.py _ --action local --list              # read-only scan
venv/bin/python hoardcore.py _ --action local --path docs/        # ingest local_inputs/docs/
venv/bin/python hoardcore.py _ --action local --force             # re-index even if unchanged
```

### check — integrity
Three phases: doc chunk counts, content hashes, vector dims. Exit `0` pass / `1` fail. Vaults are schema-versioned + embedding-fingerprinted (`embed_fp`) — switching `dense_model`/`dim`/`quantize` never serves stale vectors; dim drift shows here and rows rebuild on next ingest. `--migrate` rebuilds legacy 4 KB-page vaults at `storage.page_size` (16 KB) via `VACUUM INTO` (idempotent). Run before trusting `[V]` on a long-lived vault.

### stats — summary + confidence probe
Sources, doc versions, chunks, vectors, embedding dim/mode, schema version, page size, DB size, and a sampled `high/medium/low` confidence probe (spot retrieval flatness). The probe is skipped (all-zero, rendered as no probe) when dense mode is configured but the model has not loaded yet, rather than forcing a model load for a diagnostic. With `--vault a,b,c` prints a block per named vault.

## Workflow Guidance
0. Deliverable? Apply the Output Contract first. If not complete, ask forced-choice questions before spending a hunt.
1. Single article/paper → `scrape`, then summarize.
2. Docs site → `crawl` (may take minutes).
3. Follow-up question → `search` (instant, no network).
4. Blocked site → `--strategy aggressive` or set `cookie_string` in `hoardcore.toml`.
5. Open-ended question → `research` (the loop), with a dedicated `--vault NAME` per topic (repeat to recall; `--vault a,b,c` to recall several at once — primary gets new ingest, companions read-only).
6. Deliverable → `artifacts/` with `[V]/[E]/[H]` on every quantitative claim.
7. Integrity → `--action check` (`--migrate` once on legacy vaults).
8. Audit → re-verify every quantitative claim before finalizing; unverifiable → `[E]` or remove.
9. Hybrid discovery → harness web tools find candidates; `ingest --urls` before citing.

## Output Format
`fetch()` returns `list[dict]`: `text` (chunk content) + `metadata` (source URL, header path, quality score, parser).

## Important Constraints
- **Text-only** — cannot see images/video (downloads as binary blobs).
- `quality_score` < ~0.1 → likely scanned/garbled.
- **SSRF protection on** (`network.ssrf_protection=true`): refuses private/LAN/loopback/non-http(s) and unresolvable hosts (fail-closed — a DNS failure at check time is a refusal, not a pass; a directly-targeted unresolvable host surfaces as a fetch failure/exit 1, while a private/blocked target is the SSRF hard error/exit 2); trailing-dot FQDNs (`metadata.google.`) are normalized before the blocklist, and embedded-IPv4 encodings (NAT64 `64:ff9b::/96`, IPv4-compatible `::/96`, 6to4/Teredo) are refused when the embedded address is private. The aiohttp, crawler (robots/sitemap), and curl_cffi legs follow redirects manually, validating every hop BEFORE fetching it, and auth cookies are scoped to the original host AND scheme across redirects (an https→http same-host downgrade gets no cookies). FlareSolverr is the documented residual exception: hops inside the solver's browser cannot be pre-validated — only its final URL is checked and refused if internal — so a public→internal→public chain still makes the internal request inside the solver (content refused, request not preventable). Ask before disabling for internal targets.
- **Fetch chain** (`balanced`/`aggressive`): aiohttp ∥ curl_cffi concurrently, first leg wins; a curl_cffi `200` beats an aiohttp anti-bot `404`/`403` body; FlareSolverr is the serialized terminal leg. Every leg is body-size capped (`network.max_body_bytes`, default 20 MB; oversize bodies are refused, status 413) — the same cap bounds local reads, DOCX/EPUB member decompression (checked from declared zip sizes before inflating; an over-cap DOCX fails extraction rather than truncating), plugin fetchers/providers (also timeout-bounded), and the curl_cffi/solver legs, which stream under the cap instead of materializing the body first.
- **Plugins:** `hoardcore.*` entry-point plugins auto-discovered (`plugins.enabled`); chunker via `chunking.strategy = "plugin.<name>"`; lifecycle hooks on `hoardcore.EventBus`. The discovery seam is implemented and failure-tolerant but ships no example plugin; smoke-test any plugin with one ingest before relying on it.
- **Discovery failure playbook:** two built-in engines (DuckDuckGo, then Bing; both solver-escalated); discovery ranking demotes `discovery.demote_hosts` (default researchgate.net), sequences PDF results after plain HTML, and wave-backfills failed/junk slots from the ranked pool. If discover fails: run `venv/bin/python tools/check_flaresolverr.py` (exit 0=healthy, 1=degraded, 2=unreachable); if degraded, recreate the container with `deploy/docker-compose.flaresolverr.yml` (needs sudo docker); meanwhile use the harness-search → `ingest --urls` rescue pattern above.
- **curl_cffi leg isolation:** the TLS-impersonation leg runs in a subprocess; a native failure is logged as a leg failure and the chain falls through to FlareSolverr or the next leg.
- CLI chunk previews show 300 chars by default; pass `--preview-chars 0` for full text.
- **Python 3.11+** — on failure run `make install`.
- **Release gates (CI-enforced):** `tools/check_version.py` must report OK (`__version__` == `pyproject.toml` version == README badge == CHANGELOG top heading, and == the git tag on `v*` pushes) and coverage ≥70% (`--cov-fail-under=70`). Bump the version once per release with its changelog entry — never per commit. `make check` runs the full CI gate set locally (lint, bandit, pyright, coverage, version sync, bench ceiling); pushing a `v*` tag builds the distribution + `SHA256SUMS` via `.github/workflows/release.yml`.
- **This file is treated as code.** `tests/test_skill_contract.py` parses `skill.md` and asserts it: every action, CLI flag and config key it names must exist, and every behavioural promise above is re-asserted executably (chrome is demoted at 3 URLs and never deleted, the parallel pipeline is gated at 8+ chunks, quotes fold both ways, a hyphen-split word is not silently rejoined, `[V#N]` is audited wherever it appears and against its cited source, solver `urls` appends to `url`, local re-runs skip by content hash). A behaviour change breaks that suite instead of quietly making this manual wrong — which is what happened in v0.16.5. **If you change behaviour, change this file and that suite in the same commit.**

## Remember
You are not just a browser — you are a **knowledge hoarder**. Build a permanent, local memory for yourself and the user.