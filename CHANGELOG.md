# Changelog

All notable changes to this project are documented here. This project adheres to
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## HoardCore v0.18.2

Spotless unified-structure refactor plus correctness/security hardening from
the three cold review sweeps — no new CLI actions, flags, config keys or
default values (FROZEN amendment `spec/spec.md` revision 7, D1–D39).

- **Single-file engine (`hoardcore.py`):** sequential 1..12 section spine with
  module TOC, uniform banners, docstrings, comment hygiene (opaque review tags
  and changelog-in-comments removed), and deduplicated helpers
  (`_DOCUMENTS_DDL`, `_write_vector_rows`, `_fetched_at_by_url`,
  `_parse_sitemap_xml`, exit-code helpers).
- **Unified docs:** re-outlined `skill.md` (top-level Output contract, 15
  per-action headings, agent-side depth-preset conventions), `README.md`
  (`Hardcore Research Loop`, exact exit codes, flags/config parity) and
  `AGENTS.md`, with one invocation convention and terminology.
- **Correctness/security (CC1–CC13 + AC1–AC4):** refused binaries no longer
  persisted, NFKC/typography-proof verify candidate shortlisting, flag-first
  argv normalization, task-local solver session routing and pending-destroy
  queue, explicit HTTP-error status handling, FTS pool scaling with SQL
  variable batching, empty vault-name refusal, `--json` error documents,
  explicit-zero anchor config, lint backtick offsets, migration pool page
  size, and no-redirect solver POSTs (async + finalizer). Each defect has a
  focused regression in `tests/test_spotless_regressions.py`.
- **Ops/gates:** least-privilege CI/release permissions, `release.needs:
  [test, bench]`, `SHA256SUMS`, CC-regression map gate, 77% coverage floor,
  prerelease-tag and required-badge version checks, `make discover QUERY=...`,
  and local config header/override annotations.
- **Verification:** `make check` green (491 tests, 78.69% coverage, ruff,
  bandit, pyright, version sync, CC-regression map, vector bench).

## HoardCore v0.18.1

Security-hardening and FlareSolverr session-lifecycle fix round from the
2026-12-11 read-only swarm audits (NET-01–08; HC-LC-01–12), each finding
reproduced before fixing and pinned by a regression test; a second
verification swarm's refutations (AF-01–07, RG-01–24) are folded in.

### Fixed
- **SSRF gate is fail-closed.** Unresolvable hosts are refused (classified
  as fetch failures — exit 1 with ledger — not SSRF hard errors); trailing-
  dot FQDNs (`metadata.google.`) are normalized before the blocklist, and
  embedded-IPv4 encodings (NAT64, IPv4-compatible/translated, 6to4, Teredo,
  ISATAP) are refused when the embedded address is private.
- **Auth cookies scoped to host AND scheme.** An https→http same-host
  redirect hop no longer carries the cookie string in cleartext (aiohttp
  and curl_cffi legs; curl cookies are recomputed per hop).
- **Archive decompression caps.** DOCX declared XML sizes and EPUB member
  sizes (now cumulative, total-archive budget for ebooklib) are checked
  against `network.max_body_bytes` before inflating; an over-cap DOCX
  fails extraction rather than truncating.
- **Streaming body caps.** The curl_cffi child and the FlareSolverr reply
  envelope stream under the cap (oversize aborts the drip immediately)
  instead of materializing the body before measuring it.
- **Plugin bounds.** Plugin fetchers/providers are timeout-bounded and
  body/result-capped like built-in legs; sync plugins run on daemon
  threads so a hung plugin cannot hang the chain or process exit.
- **Solver sessions have an owning endpoint and a verified destroy.**
  Session commands route only to the creating solver; ambiguous timeouts
  and HTTP errors never replay create/destroy (a create answered with an
  error status still fails over); `sessions.destroy` is verified —
  unacknowledged destroys warn (sid + endpoint) and retry on the next
  close instead of being forgotten; rejected sessions are
  destroy-attempted before the stateless retry without clobbering a newer
  session; session ids are collision-resistant across processes; a
  dropped library fetcher gets one best-effort synchronous destroy from a
  weakref finalizer (`aclose()` remains the supported release path).

### Added
- `tests/test_security_hardening.py` (NET/AF regressions),
  HC-LC lifecycle tests in `tests/test_solver_lifecycle.py`, and
  skill-contract assertions for the new manual promises. 473 tests.

## HoardCore v0.18.0

Fix round from the 2026-12-06 TAM-style audit (full findings in
`artifacts/2026-12-06/hoardcore-tam-audit.md`). Versions 0.17.2–0.17.9 were
per-commit bumps that were never tagged; tagged releases resume here, and
`tools/check_version.py` now also gates the CHANGELOG top heading against
the shipped version.

### Fixed
- **Exit codes tell the truth.** Single-URL scrape and zero-content crawl
  failures now publish an ingest report and exit 1 (they exited 0 with
  "✅ Done"); mixed batches exit 0 when at least one source was ingested or
  served from cache (the documented contract); SSRF/preflight refusals
  inside a batch exit 2; auditing an artifact with zero `[V]` claims exits 2
  instead of a vacuous pass. The `[ingest n/N]` retry counter no longer
  overflows past the total.
- **SSRF validation on every leg.** robots.txt/sitemap fetches and the
  curl_cffi leg now follow redirects manually, validating each hop before
  fetching it (previously a public → internal 302 leaked the internal
  body); auth cookies are scoped to the original host across redirects.
  The solver leg's residual risk (browser-internal hops cannot be
  pre-validated; only the final URL is checked) is documented in skill.md.
- **Read-only actions no longer mutate.** search/verify/audit/lint/stats/
  check/export skip vault backfills and artifact day-folder reorganization
  on open; companion vaults are never written (prune now applies to the
  primary vault only).
- **`--json` works everywhere**: lint/check/research/prune/local gained
  JSON output instead of silently ignoring the flag; solve/research
  progress moves to stderr under `--json`; `--log-level error` also quiets
  the banner preamble; help text lists the real support matrix.
- **Sparse demotion resets `dim`** to the configured sparse dimension, so
  sparse blobs can no longer masquerade as dense vectors by length and be
  served to dense queries after recovery.
- **Domain filter applies to the hybrid OR fallback** (off-domain hits
  leaked into domain-scoped recall); search hits carry `and_hit` (a real
  ALL-term match) and the research/solve answer-first gates require it
  alongside set-relative confidence, so a coincidental token overlap can
  no longer silently skip live DISCOVER.
- **`backfill_chunk_urls` completion stamp** (`vault_meta`): vaults with
  duplicate chunks no longer rescan the whole FTS table on every open.
- **Body-size caps** (`network.max_body_bytes`, default 20 MB) across the
  fetch legs, solver responses, local reads, and EPUB members; sitemap
  expansion budgets are enforced during recursion (not after it), and
  server-controlled sitemap XML is parsed with a hardened lxml parser
  (no entity resolution, no network).

### Added
- `tests/test_fix_round.py` plus CLI exit-code/JSON tests pinning the
  above. `make check` now matches CI (version gate + bench perf ceiling
  included). `.github/workflows/release.yml` builds the distribution and
  `SHA256SUMS` on `v*` tags.

### Removed
- Dead code: `CHUNK_BATCH_SIZE`, `NP_AVAILABLE`, the orphaned
  `tools/bench_hoardcore_full.py` (342 lines, zero references), phantom
  test-config keys, and a duplicate trivial test.

## HoardCore v0.17.1

### Fixed
- **FlareSolverr browser sessions are now released on EVERY exit path — the
  container can no longer accumulate memory after a run.** A reused solver
  session holds a headless Chromium context on the solver host and lives
  server-side: it outlives the CLI process indefinitely unless explicitly
  destroyed. `NetworkFetcher.aclose()` is now the single release point — it
  destroys the solver session FIRST (the memory hog), then closes the shared
  aiohttp session — and the CLI's `main()` runs every live fetcher through it
  in a `finally` block, covering normal exits, hard errors, and Ctrl-C alike
  (the per-action cleanups remain as early-release best efforts). Library
  callers get the same guarantee by awaiting `fetcher.aclose()`.

### Added
- `tests/test_solver_lifecycle.py` pins the release contract: destroy-on-aclose
  (and its ordering — solver teardown happens while the HTTP session is still
  open), idempotence, one `sessions.create` per run reused across solves with
  the destroy only at release, the central sweep reaching every registered
  fetcher, and sweep tolerance for dead fetchers / unreachable solvers.

## HoardCore v0.17.0

### Added
- **`--action solve` — the SIEGE Protocol for open-ended / grand-challenge
  tasks.** A plain research pass retrieves; a siege decomposes, hunts on
  every front, and maps the battlefield:
  - **Decompose** the task into attack fronts — explicit via
    `--fronts "f1; f2; f3"` or generated from `solve.facets` (mechanisms,
    state of the art, known barriers, benchmarks, critiques).
  - **Hunt per pass** (`solve.passes`, `solve.sources_per_front`): every
    front is discovered+ingested front-stamped; unsaturated fronts re-hunt
    with `solve.refinements` terms; fronts the task vault already answers
    are skipped answer-first (`solve.answer_first`).
  - **Map the battlefield**, deterministically: **claimed barriers**
    (`solve.barrier_patterns` — impossibility statements quoted verbatim
    from the literature), **cross-front tensions** (chunks from different
    fronts sharing distinctive vocabulary while disagreeing on a same-unit
    measurement — a labeled heuristic), and **bridge candidates** (chunks
    whose embedding sits near two front centroids at once — the
    computational form of cross-domain synthesis).
  - **Emit an Attack Dossier** into `artifacts/`: verbatim front evidence
    with `[V#N]` tags, barriers, tensions, bridges, the honest siege budget,
    and a solver brief. The dossier's evidence chain passes `lint`/`audit`
    by construction; the solution itself stays the calling agent's job.
- **`--fronts` / `--passes` flags**, the `[solve]` config section, `--json`
  siege reports, and exit codes (`0` all fronts saturated, `1` open fronts
  remain, `2` hard error). Documented in README and skill.md (the SIEGE
  Protocol section), enforced by the skill-contract suite.
- **`extra_meta` threading** through `_discover_and_ingest` → `_ingest_many`
  → `_process_document`, so front labels ride on every stored chunk and
  recall can group by front.

## HoardCore v0.16.9

Second audit line, rebased: a four-auditor fix round (correctness ×2,
performance, holistic) plus a live four-topic field test, merged onto the
v0.16.5–v0.16.8 hardening line. Fixes that line already shipped (candidate-scan
soundness, two-direction quote folding, solver session reuse, sitemap
canonicalization, chrome demotion) are not repeated. Regression tests live in
`tests/test_regression_0169.py`.

### Fixed
- **`verify` never folded NON-ASCII case: a verbatim claim containing "Red
  Eléctrica" (or Cyrillic/Greek text) was denied.** The v0.16.7 candidate scan
  runs SQL `lower()/LIKE`, which fold ASCII only, so a stored row differing
  from the claim by non-ASCII case was never a candidate. Candidate selection
  is now the widened-LIKE scan UNION an indexed FTS OR-probe — the unicode61
  tokenizer folds case in every script, and a row containing a fragment
  verbatim always carries its tokens, so the probe is a candidate SUPERSET:
  no narrowing, no `LIMIT`, the v0.16.7 soundness stance intact. The Python
  `normalize_claim` comparison remains the single authority for every verdict.
  Proven live against Spanish grid-operator sources (4/4 VERIFIED).
- **`verify` normalized the same candidate rows once per sliding window**;
  each candidate is now normalized exactly once and tested against the full
  needle (subsuming the windowing for the authoritative check), and the
  duplicated per-fragment scan in v0.16.7 is gone.
- **`max_per_source` was silently ignored on the default retrieval paths.**
  The fts_fast fast path sliced `[:limit]` and the plain-FTS path never
  applied the cap; the cap now walks every path, and plain-FTS hits tag
  `keyword_hit`/`retrieval='fts'` (multi-vault fast-mode confidence can reach
  `high` again).
- **Discovery challenge escalation was dead code.** `SEARCH_BLOCKED` was
  swallowed by the generic retry handler and re-sent against the blocked
  provider with backoff; it escalates immediately now.
- **FlareSolverr cookies were sent as a dict**; the API wants a list of
  `{name, value}` objects — cookie-authenticated solves failed at the solver.
- **fts_fast recency reordering discarded relevance** — the key was
  `(decay, rowid)` with bm25 rank carrying zero weight; rank is the
  tie-breaker now.
- **OR-fallback topicality guard counted occurrences, not distinct tokens** —
  `"zzz marketplace marketplace marketplace"` could fake a keyword-backed
  false-high on one coincidental word.
- **Parallel ingest bypassed the content-addressed vector cache** — duplicate
  text was re-embedded and `chunk_vectors_ca` never populated; the threaded
  pipeline reads and writes the cache (parity with the sequential path) and
  emits `chunk.embedded` now.
- **Ghost simhash rows could permanently block re-ingest** — the near-dedup
  filter committed simhash rows in its own transaction before the writer;
  they now persist only inside the writer's transaction.
- **Local-ingest sandbox is symlink-tight** (`realpath`, not `abspath`), so a
  symlink inside `local_inputs/` pointing outside it is refused instead of
  read through.
- **Junk detector no longer refuses short-but-real pages** on a single
  boilerplate substring (two markers, or a <200-char shell, required).
- **`application/xhtml+xml` routes through the HTML cleaner** instead of
  being indexed as raw markup via `binary_as_text`.
- **Retry sweep reports one error entry per URL** (an `error_chunk` is
  materialized after retries settle — a twice-failing URL no longer yields
  duplicate error chunks, and a retry that succeeds leaves no stale error).
- **Whitespace-only documents no longer index an empty chunk.**
- **`normalize_claim` keeps in-word markers as content** (`2*3` stays `2*3`);
  boundary-adjacent emphasis markers still strip.
- **`NetworkFetcher`'s literal `ssrf_protection` default matches
  DEFAULT_CONFIG** (`true`) — a directly-constructed fetcher used to silently
  disable the guard.
- **Field-test finds:** every run ended with an "Unclosed client session"
  warning (the shared aiohttp session now closes via `aclose()` plus a
  `main()` `finally` sweep), and DuckDuckGo was searched for a query starting
  with a literal `q=` (the provider URL double-prefixed the parameter).
- Dead code removed (`_embed_chunk`); `_search_hybrid` parses hit metadata
  once instead of twice; `verify_vault` streams its scan phases instead of
  `fetchall()`.

### Performance
- **The dense ONNX model loads lazily** — the model-load tax is gone from
  every CLI action that never embeds (`check`, `stats`, `verify`,
  `search --mode fast`); known models get their dimension from a static table
  so fingerprints stay stable without loading, exotic models keep the eager
  probe, and `embeddings.offline` failure semantics are preserved (the raise
  moves to first use). One engine is shared across companion vaults.
  Measured: `--action check` ~5–6 s → ~1.7 s.
- **aiohttp sessions are shared across fetches** (one per event loop,
  keep-alive + DNS cache) instead of a new `TCPConnector(force_close=True)`
  per URL — a 500-URL crawl no longer pays 500 TLS handshakes. robots.txt is
  fetched once per origin (it used to be downloaded twice per crawl).
- **`backfill_vectors` is keyset-paginated** and no longer INSERTs into
  `chunk_vectors` while a cursor over a JOIN on it is open (undefined scan
  behavior could skip/double rows on long model-migration rebuilds); vector
  writes use `executemany`; the CA lookup slices to SQLite's bound-variable
  limit instead of silently degrading on huge documents.
- **numpy int8 quantization** on the ingest path (~100× vs the pure-Python
  loop, bit-identical output).
- The vector-scan matrix cache key includes `MAX(chunk_rowid)`, closing a
  stale-matrix hole for 1:1 same-size vector replacement.

### Added
- **`--json`** for `search`/`stats`/`verify`/`audit` — machine-readable
  output for the tool's actual audience (agents); the JSON is the only stdout
  content, exit codes unchanged.
- **`--action export`** — stream every chunk of the selected vault(s) as JSONL
  (`--out PATH` or stdout) for diffable backups and portable handoffs.
- **Structured exit codes for `scrape`/`crawl`/`ingest`/`discover`:** `0` when
  at least one source was ingested or served from cache, `1` when everything
  failed or nothing was retrievable (discover: no results), `2` on hard
  errors. Documented in README under "Exit codes (CI-wireable)".
- **`corroborated` metadata on search hits** — how many distinct source URLs
  hold the exact same chunk text, so an agent can read corroboration before
  citing (distinct-URL ≠ independence; syndication caveat applies).
- Dead `tomli` dependency removed from `pyproject.toml` and the Makefile
  (requires-python ≥ 3.11 uses stdlib `tomllib`).

## HoardCore v0.16.8

### Added
- **`tests/test_skill_contract.py` — the agent operating manual is now enforced
  as a contract.** skill.md states behaviour an agent acts on, and it drifted
  twice: v0.16.5 shipped a provenance regression while the manual still
  described the old behaviour, and v0.16.6 fixed an audit blind spot the manual
  never mentioned. Both were caught by *using* the tool, not reading it. The
  suite parses skill.md and asserts that every action, CLI flag and config key
  it names exists (in both directions), and re-asserts its behavioural promises
  executably: chrome demotion at >=3 URLs that never deletes, the 8+ chunk
  parallel gate, two-direction quote folding, hyphen-split words not being
  silently rejoined, `[V#N]` being audited wherever it appears, the Source
  Links heading rule, `solver.urls` appending to `url`, sitemap-index recursion,
  and content-hash skips on local re-ingest. Validated by deliberate breakage.

### Fixed
- **`skill.md` no longer documents behaviour that v0.16.5/0.16.6 invalidated.**
  The agent operating manual still told an agent to treat a `PARTIAL` on a
  PDF-sourced quote as ordinary reword material, to expect typography folding in
  one direction only, and to treat an all-common-words `verify` as fast. It also
  omitted two authoring rules that silently weaken the provenance gate: claim
  scanning stops at a heading that *is* the Source Links block (a mid-document
  section titled exactly "Citations" ends auditing while accuracy is still
  reported over the tags checked), and `[V#N]` is audited as a verbatim claim
  wherever it appears, so it cannot be used as a cross-reference in a summary.
  Adds the hard-wrap rule for extracted documents, the `--out` path caveat, and
  PDF/DOCX support through `--action local`. Every claim added was re-verified
  against the current build.

## HoardCore v0.16.7

### Fixed
- **`verify` denied claims that were present verbatim (regression from v0.16.5).**
  The candidate prefilter introduced in v0.16.5 built a *whitespace-spanning* run
  of the needle and AND-ed it into the SQL. Extracted PDF text is hard-wrapped,
  so a span containing spaces can never match the raw row — a claim present
  verbatim in a PDF was denied. It surfaced as `PARTIAL` on an arXiv abstract
  whose stored text wraps mid-sentence. In a provenance gate a denial is worse
  than a slowdown: it pushes an author to demote a true claim to `[E]`.
  Candidate selection is now the single authoritative scan with no narrowing.
  Two faster variants were measured and **rejected**: AND-ing the filter into SQL
  added full table scans (11.3 s vs 5.5 s for no filter at all), and a per-row
  pre-check gave no selectivity on common-word claims. A `LIMIT` remains ruled
  out, since truncating candidates could deny a real match.
- **`audit` and `lint` stopped checking claims after any heading containing the
  word "citation".** The Source Links block was detected by substring, so an
  artifact *about* citations had every claim after the first such heading
  silently skipped — while still reporting 100% accuracy over the handful it did
  check. An artifact in this repository's own research on grounding was audited
  as 6/6 when it carried 29 tags. The detector now requires a heading that *is*
  the links block ("Source Links", "Citations", "Sources", or the pair with a
  slash), so 20/20 were genuinely verified.

## HoardCore v0.16.5

### Fixed
- **Sitemap URLs are canonicalized before fetching.** WordPress emits malformed
  locs with a literal `/./` path segment (`https://host/./projects/ulat/`) whose
  canonical form is `https://host/projects/ulat/`. Left alone, the real page is
  never discovered — a crawl silently misses the content and stores a URL nothing
  links to — and a page listed under both spellings is fetched twice, which on a
  Cloudflare site is two serialized solver round-trips. Dot segments, duplicate
  slashes, fragments and default ports are now resolved *before* dedupe, so both
  spellings collapse onto one fetch.
- **FlareSolverr reuses one browser session per run.** Every `request.get`
  without a session spins up a fresh browser context, so each URL re-paid the
  Cloudflare challenge from scratch — the ~50 s/URL cost that made a large crawl
  impractical. HoardCore now creates one session per run and reuses it, so only
  the first solve is slow; a session rejected mid-batch (expired or dropped) is
  abandoned and that URL retried statelessly once, and the session is destroyed
  at the end of the run so no browser context is leaked. Measured against the
  live solver: **8.6 s → 4.5 s for three solves**, per-URL 3.4/2.2/3.0 s →
  2.2/1.1/1.0 s. `solver.session_reuse = false` restores stateless solving.
- **`solver.urls` appends to `solver.url` instead of replacing it.** An extra
  endpoint list was meant to add failover/throughput candidates, but it
  overwrote the primary, orphaning an existing single-endpoint config. Commands
  are now tried in order (`url` first), so one dead container degrades throughput
  rather than failing every fetch.
- **Cross-vault chrome demotion is batched.** The per-vault ledger lookup issued
  one query *per chunk* (dozens of pool acquires for a two-vault recall); it now
  issues one query per vault for the whole group.
- **The CLI warns when an artifact lands outside `artifacts/`.** Such a path is
  deliberately honoured as asked, but it is not day-foldered and a later run's
  `organize_artifacts_by_day` re-homes it, silently invalidating the path the
  caller is holding. The warning names the path and says why it may move.
- **`verify` never folded straight/curly quotes, so typography-blind matching
  silently did not work.** `normalize_claim` folds curly quotes to ASCII, but
  the SQL candidate prefilter widened only the *Unicode* quote characters. The
  normalized needle therefore carried a straight `"` while the raw stored text
  still held `“`, so such a row was never even a candidate and could only ever
  return `PARTIAL` — despite `verify` being documented as typography-blind.
  Dashes were unaffected (both forms were already in the class), which is why
  the en-dash case worked and hid the defect. The widening class now carries the
  ASCII fold targets as well, and matching is symmetric: straight-in-stored vs
  curly-in-claim verifies, and so does the reverse.
- **`verify` was quadratic-ish in corpus size.** The sliding 60-char windows ran
  an unbounded `LIKE '%…%'` per window, and on a 20k-chunk vault a claim built
  from common words pulled **~113k candidate rows** into Python across the
  windows — 5.5 s per claim, and `audit` runs this once per `[V#N]` tag (a
  34-tag artifact on a large vault spent minutes per audit). A sound *necessary*
  condition (`_verdict_prefilter`: the longest fold-free, ASCII-only run of the
  needle) is now AND-ed into the same SQL statement, so impossible rows are
  rejected in C. Worst case drops to ~1.5 s, typical claims to ~0.04 s. The
  authoritative `normalize_claim` comparison is unchanged and still decides
  every verdict — a `LIMIT` was deliberately rejected, because truncating
  candidates could deny a real match and corrupt the provenance verdict. The
  prefilter is withheld for non-ASCII claims (SQLite's `lower()` is ASCII-only)
  and for claims with no long enough run.
- **`prune` now clears the cross-URL ledger.** `prune_urls` deleted a URL's
  chunks but left its `chunk_urls` rows behind, so every chrome count stayed
  inflated after a prune and content that had become unique kept being demoted as
  if it were still a site-wide template.
- **Cross-vault recall demotes site chrome too.** The single-vault demotion
  stopped at the vault boundary, so a nav block pooled from two vaults could
  still outrank content. Counts are now resolved per source vault.
- **Crawls no longer fetch images to discover they are images.** WordPress
  sitemaps list every attachment; each one cost a full round-trip — and against
  a Cloudflare site a serialized FlareSolverr solve, ~50 s apiece. URLs whose
  path ends in a known binary extension are dropped at discovery (the
  `binary_as_text` backstop still covers extensionless or mislabelled binaries).
  Measured on `asti.dost.gov.ph`: **2,343 non-text URLs skipped before fetching**,
  and the crawl still reported 12/12 content pages.
- **`crawl` no longer reports a green pass when it captured nothing.** A crawl
  that discovered URLs but indexed zero of them was exiting 0. The crawl now
  tracks a per-URL outcome ledger and logs `Crawl complete: N/M URL(s)
  contributed content`, or an **error** naming the per-URL reasons when the
  yield is zero (most often: the site serves a sitemap index — see below).
- **Sitemap indexes are now recursed.** Sites past 50k pages / 50 MB emit a
  `<sitemapindex>` listing *child sitemaps* instead of pages. HoardCore treated
  those children as pages, fetched them, discarded them as junk XML, and
  reported a successful crawl with an empty vault — a silent no-op. The index is
  now detected by root-element name and followed depth-first
  (`crawler.sitemap_index_depth`, default 3); only leaf URL sets reach the
  fetcher, and `sitemap_limit` is applied to the expanded page budget. Verified
  live on `asti.dost.gov.ph`: 9 URLs discovered → **500**, and a bounded crawl
  went from 0 content pages to 6/6.
- **Decoded binary is never indexed as text.** Images/binaries listed in a
  sitemap decode "successfully" with `errors='ignore'` into mostly control
  characters, and the quality ratio cannot detect it (garbage ÷ garbage ≈ 1.0).
  A document with >10% non-printable characters is now refused as
  `binary_as_text`. On one real crawl this took binary chunks from **93% of the
  vault (146/156) to 0** — the single largest recall-quality defect found in
  live use.
- **Bulk ingest no longer stalls or spins.** `crawler.parallel_workers` (5) ×
  the four-thread embedding pipeline all entering one ONNX session drove a batch
  to **427% CPU with no forward progress**, requiring a manual kill. ONNX forward
  passes are now serialized by an internal lock (a single InferenceSession is
  already internally multi-threaded, so concurrency only oversubscribed cores).
- **Bulk ingest is no longer silent.** `ingest --urls` streams
  `[ingest n/N] <status>: <url> — elapsed Xs, ~Ys left` to stderr per URL. A
  Cloudflare-protected batch is slow by nature (a serialized FlareSolverr round
  trip per URL), which made a working run indistinguishable from a hang; the ETA
  lets a caller decide when to intervene.
- **Site chrome no longer crowds out real content at RECALL.** Template
  boilerplate (nav menus, accessibility statements, footers) is byte-identical
  on every page of a site, so it embedded near-perfectly for generic queries and
  displaced the pages' actual prose. A cross-URL occurrence ledger
  (`chunk_urls`, populated at ingest and backfilled once on upgrade) now demotes
  any chunk stored under ≥ `retrieval.chrome_min_urls` (default 3) distinct URLs
  to the tail of the result set, flagged `chrome=True` / `chrome_urls=N`.
  Nothing is deleted — the text stays in the vault and stays verifiable for
  `[V]` — and an all-chrome set is still returned rather than emptied.
  `chrome_min_urls = 0` disables.
- **Embedding model is downloaded once, not on every reboot.** `TextEmbedding`
  was constructed with no `cache_dir`, so `fastembed` fell back to
  `<tempdir>/fastembed_cache` — a path under `/tmp` that the OS wipes at reboot.
  Every boot therefore re-downloaded the ~65 MB ONNX model. HoardCore now
  passes an explicit **persistent** cache (`embeddings.cache_dir`, default
  `~/.cache/hoardcore/models`, created on demand), so the model is fetched
  exactly once and reused forever. Startup with a warm cache drops from ~17 s to
  ~3 s. The optional `reranker_model` weights now share the same cache instead of
  re-downloading from `/tmp` too. The cache path is intentionally **not** part of
  the embedding fingerprint, so relocating it never invalidates stored vectors.

### Added
- **`embeddings.offline`.** `true` loads the model from the cache directory only
  and never contacts HuggingFace (skips the per-run revision check; works with no
  network). Unlike the online path — which still degrades to sparse hashing when
  the model can't be loaded — an offline load failure now **raises** instead of
  silently demoting, so a missing model can never quietly degrade recall quality.
- **`crawler.sitemap_index_depth`** and **`retrieval.chrome_min_urls`** config
  knobs, documented in the config table and `skill.md`.

## HoardCore v0.16.4

### Fixed
- **Bandit CI gate restored.** `prune_urls` interpolated table names into
  SQL f-strings (B608 ×2, Medium); tables are now compile-time constant
  statements. All 10 `# nosec B608` directives reconciled to their true
  detection lines and stripped of parenthetical prose that bandit 1.9.x
  misparsed as test-ID lists.
- **Test imports sorted** (`ruff I001`): split asyncio/conftest import
  blocks in test_cli.py; stray blank line dropped in test_lint.py.
- **pyright clean.** Hint vector-assist passes `max_per_source` as int;
  CLI `urls` binding no longer declared twice / shadowed by the ingest
  ledger block.

## HoardCore v0.16.3

### Changed
- **Ingest-ledger cache-hits print as info, not warnings.** The `--- INGEST
  LEDGER ---` block flagged healthy cache hits (`· cached: <url>`) with the
  same ⚠ glyph as skips/failures; only skips and failures warn now.

## HoardCore v0.16.2

### Added
- **Per-URL ingest ledger.** Every `ingest`/`discover` batch now ends with an
  `--- INGEST LEDGER ---` summary (`ingested · cached · skipped_junk · failed`)
  plus explicit ⚠ lines naming each dropped URL and reason — silent 0-chunk
  sources are no longer invisible.
- **`--action lint [--strict]`.** Static pre-audit authoring checks (no vault,
  no network): `[V#N]` inside markdown table rows (error), tags sharing a line
  with earlier `[E]`/`[H]` markers (warning; error under `--strict`),
  sub-24-char attributed quotes, unmapped `[#N]` references, unclosed quotes,
  and unquoted tags on bullets.
- **`--action prune [--apply]`.** Detects and retro-purges transport-error
  ghost sources (HTTP-429/timeout stubs indexed before the junk gate existed).
  Dry-run by default; `--urls a,b` targets specific URLs.
- **`--preview-chars N`** CLI flag (default 300; `0` = full chunk text).

### Fixed
- **Transport-error junk detection.** Chromium/proxy stubs rendered at HTTP
  200 ("This page isn't working — HTTP ERROR 429", timed-out shells) defeat
  the quality-ratio heuristics (tiny body / tiny raw ≈ 1.0) and were indexed
  as real sources. A length-bounded marker rule now refuses them
  (`transport_error`), with fixtures from live crawls.
- **Claim-aware hints.** `verify --hint` previously built its candidate pool
  from AND-ranked FTS plus arbitrary oldest rows — long claims produced zero
  AND hits and hints quoted unrelated boilerplate. An OR-relaxed rescue pass
  unions topical candidates (opt-in `verify.hint_vector` adds semantic
  assist), and hint ranking switched from symmetric similarity to
  **needle coverage**, so long-but-topical chunks (full abstracts) outrank
  short headings.
- **Init-order crash on fresh/re-initialized vaults.** `_vec_mat_cache` was
  created *after* `backfill_vectors()`, so any vault with pending vectors at
  construction crashed with `AttributeError`.
- **One bounded retry sweep for failed ingests.** Transient FETCH_FAILED /
  preflight errors get exactly one second chance per batch; recovered URLs are
  flagged in the ledger. Junk verdicts are never retried.
- **FlareSolverr diagnostics never blank.** Solver-endpoint HTTP statuses,
  solve failures (`status`/`message` fields), post-solve site statuses, and
  empty-stringifying exceptions (class name always included) are all logged.

### Docs
- skill.md: lint/prune actions documented; tag-placement rules (no tables,
  own-line discipline); backticked-tag audit exemption stated; ingest-ledger
  and preview-flag notes; hint upgrade note.

## HoardCore v0.16.1

### Fixed
- **CI pyright gate restored** (regression from v0.16.0): the new cache-hit
  fast path in `_vector_scan` accessed `_np` attributes through an
  intermediate boolean that pyright cannot type-narrow; the `_np is not None`
  guard is now folded into the branch condition directly.

## HoardCore v0.16.0

### Fixed
- **~10x warm vector-scan speedup @50K vectors.** `_vector_scan` re-read
  every BLOB from SQLite on each query (~82 MB float32 / ~20 MB int8) merely
  to validate the matrix cache. Validation now probes
  `COUNT(*) + SUM(length(vector))` (metadata pages only) before any blob I/O:
  warm median at 50K vectors dropped from 120.5 ms to 79.4 ms (float32) and
  from 58.1 ms to 25.8 ms (int8).

### Changed
- **int8 is now the faster storage format** on the production scan path
  (~1.9x vs float32 warm), restoring the ecosystem contract; config text
  updated accordingly.
- `tools/bench_vector.py` docstring corrected: it measures the legacy
  per-row fallback path, not the production matmul+cache scan.

### Performance
- **Batched backfill:** `backfill_vectors` now embeds via `vectorize_batch`
  slices with per-item fallback instead of one model call per row.

## HoardCore v0.15.2

### Fixed
- **The version gate now checks the README badge** (it had drifted twice:
  0.14.3, 0.14.4). `check_version.py` fails when the badge disagrees with
  `__version__`.

### Docs
- Badge synced; 'automatic provider fallback' phrasing corrected to
  single-provider reality; dead `extract_pdf_tables` key removed from test
  config.

## HoardCore v0.15.1

### Fixed
- **`research.filter_low` is now honored.** The key was documented but never
  read — low-confidence filtering ran unconditionally. `filter_low = false`
  now retains all low-confidence hits in grounding output (same effect as
  `--keep-low`), with regression coverage for both settings.
- **`parsers.enable_pdf/docx/epub` now gate binary ingestion** at both the
  fetch pipeline and local ingestion; a disabled format is refused as junk /
  reported as an error instead of being parsed anyway.
- **`parsers.enable_pdf_ocr` now gates the OCR fallback** even when
  rapidocr is installed.
- Default User-Agent drift unified to `HoardCore/5.0`.

### Removed
- Dead config keys that no code ever read: `general.max_retries`,
  `discovery.enabled`, `discovery.provider`, `parsers.extract_pdf_tables`
  (table extraction was hardcoded on regardless).

## HoardCore v0.15.0

### Removed
- **Mojeek discovery fallback removed.** Live testing showed Mojeek serves a
  captcha interstitial to flagged IPs *even through FlareSolverr* — the
  "automatic fallback" never returned a result and masked the fact that
  discovery has one working engine. Discovery is now honestly single-provider
  (DuckDuckGo, solver-escalated); alternative engines plug in via
  `hoardcore.providers` entry points, and the documented rescue path when
  blocked is harness-side search + `ingest --urls`. `_parse_mojeek` deleted;
  challenge-page detection retained and now provider-agnostic.

### Docs
- README/skill.md/architecture text updated to single-provider reality;
  troubleshooting rows point at `tools/check_flaresolverr.py` and the
  `ingest --urls` rescue pattern instead of the dead fallback.

## HoardCore v0.14.5

### Fixed
- **Crawler SSRF gap closed.** `robots.txt` and sitemap fetches now go through
  `NetworkFetcher.validate_url_target()` (the same gate as every content fetch)
  and send the configured User-Agent — a `crawl` on an attacker-chosen URL can
  no longer probe LAN/metadata endpoints via its sitemap path.
- **`crawler.respect_robots` now enforces `Disallow`.** New robots.txt rule
  parser (Allow/Disallow, `*` wildcards, `$` anchors, longest-match-wins,
  Allow wins ties) gates every `_crawl_one` target; 4 new tests.
- **Discovery queries are URL-encoded** (`urlencode`) — a query containing
  `&`, `#`, or `%` no longer corrupts the search URL.
- **verify's claim window genuinely overlaps** (`step = 30` for a 60-char
  window): a distinctive phrase straddling a block boundary can no longer be
  missed; comment and README wording now match behavior.
- **Cross-vault confidence honors the keyword-backing gate**: a pure-vector
  fused set across `--vault a,b,c` stays `medium` and can never crown `high`
  (chunks carry a new `keyword_hit` provenance field).
- **audit reads labeled citations correctly**: the Source Links extractor now
  handles `[#N] Label — url`, so `citation_list({label: url})` artifacts no
  longer fail MAPPED/INGESTED on the label token.
- **Preflight failures are diagnosed honestly**: transport errors raise
  `PREFLIGHT_ERROR` ("network fault, not an expired cookie") instead of being
  misreported as `CF_COOKIE_EXPIRED`.
- **`--action local` exits 0 on a cached/no-op run** (2 only on real per-file
  errors) instead of failing CI after a clean skip.

### Added
- **Anti-bot block detection for discovery**: Mojeek captcha pages and
  DuckDuckGo anomaly interstitials are detected from the body, logged as
  "provider BLOCKED us", and skipped without futile same-provider retries.
- **`tools/check_flaresolverr.py`** — solver health check that proves Chrome +
  egress with a real solve (exit 0/1/2), distinguishing DNS failure, Chrome
  launch failure, and timeouts.
- **`deploy/docker-compose.flaresolverr.yml`** — known-good FlareSolverr config
  (explicit public DNS vs the systemd-resolved loopback stub, `shm_size`,
  debug logging) so recreations can't silently regress.

### Removed
- Dead code: unused `NetworkFetcher._max_retries`, `EventBus.handlers()`,
  `SearchResult.snippet`, `stats()['preferred_name']`; redundant audit exit
  expression and duplicate `url_by_rid` build in hybrid search.

### Docs
- README version badge synced (0.14.4 → shipped code), PEP 605 style note
  corrected, `conf_high_abs`/`conf_low_abs` added to the generated default
  config (code default `0.020` is canonical), FlareSolverr troubleshooting row
  points at the compose file + health check. Makefile `install` now includes
  the test toolchain (pytest/ruff/bandit/pyright); `clean` no longer deletes
  your `hoardcore.toml`.

## HoardCore v0.14.4

### Changed
- **CI Actions bumped.** Dependabot raised `actions/checkout` `v4` → `v7` and
  `actions/setup-python` `v5` → `v7` across the test and bench jobs (PRs #4/#5),
  keeping the workflow on current runtimes.

### Docs
- `skill.md` condensed ~32% (240 → 164 lines) with the same instructions — fluff
  removed, every rule intact (expected behaviors, provenance/tag grammar,
  audit-clean authoring, verify/audit exits, research/local/check/stats,
  constraints, release gates) for a lighter agent context load.

## HoardCore v0.14.3

### Changed
- **Production hardening.** Bumped the packaged version to `0.14.3` and added a
  CI **version-sync gate** (`tools/check_version.py`): it asserts `__version__`
  equals the `pyproject.toml` version on every run, and equals the git tag on
  `v*` tag pushes — closing the drift where `pyproject.toml`/`__version__` were
  left at `0.14.0` while releases advanced to `v0.14.2`.
- **Coverage gate raised 66% → 70%** and the suite grew with new tests: CLI
  end-to-end smoke for `--action local` (list/ingest/content-hash-skip/search)
  and cross-vault `--vault a,b` (search + verify fold), a parser
  crash-resistance suite feeding random bytes to every parser, corrupt-DOCX
  graceful degradation, a `LOCAL_PARSE_FAILED` branch test, and a junk-HTML
  skip test. Coverage is now 71% (70.9% in the base-deps CI environment).
- **CI dependency cache + Dependabot.** The workflow caches `pip` and a
  `dependabot.yml` tracks weekly `pip` and `github-actions` updates.
- **CI benchmark job.** `tools/bench_vector.py` gained a `--max-ms` regression
  gate; CI runs it (20k vectors, fail above 500 ms/query).
- **`--log-level` CLI flag.** Override log verbosity per run
  (`debug|info|warning|error`).
- **Packaging correctness.** Replaced the deprecated PEP 621 license table with
  the PEP 639 expression (`license = "MIT"`, `license-files`) and expanded
  classifiers.

### Docs
- `README.md` and `CHANGELOG.md` updated for the new gates, flag, and coverage
  level.

## HoardCore v0.14.2

### Fixed
- **CI coverage run clean on base deps.** `test_docx_pdf_epub_ingest`
  unconditionally imported `python-docx`/`PyMuPDF` to generate sample files,
  but those are optional binary parsers that CI does not install (base deps
  only) — so `pytest --cov` failed with `ModuleNotFoundError: No module named
  'docx'`. The test now forces the lazy binary-parser import and skips when
  the parsers are unavailable (matching `test_ocr.py`'s optional-dep
  pattern), so it runs where the deps exist and skips in CI. Coverage remains
  above the 66% gate (71%).

## HoardCore v0.14.1

### Fixed
- **CI pyright gate clean.** `_search_across_vaults` sorted its fused score dict
  with `dict.get` as the key, which pyright rejects (overload not assignable to
  `sorted`'s key); replaced with a `key=lambda k: score[k]`. `HoardCore.__init__`
  is now typed to accept the cross-vault list (`str | list[str] |
  tuple[str, ...] | None`) so passing `--vault a,b,c` passes type-check. The
  earlier v0.14.0 release failed the `pyright hoardcore.py --pythonpath
  $(which python)` CI gate with 3 `reportCallIssue`/`reportArgumentType` errors;
  this closes them (0 errors, 0 warnings).

## HoardCore v0.14.0

### Added
- **Cross-vault read (`--vault a,b,c`).** `--vault` accepts a comma/space list
  of vault names: the first is the write-primary (`self.vault`), the rest are
  read-only companions. `search` (via a new `_search_across_vaults`) fuses the
  per-vault hybrid rankings with RRF (k=60), dedupes exact-duplicate chunk text
  (blake2b over the normalized text, first vault wins while scores accumulate),
  recomputes confidence bands set-relative over the fused set, enforces
  `max_per_source` globally, and stamps every chunk with the vault that sourced
  it (`meta['vault']`, surfaced as a `| vault <name>` column in research
  grounding). A single vault name short-circuits to the original
  `search_vault` path unchanged, so single-vault behavior is byte-identical.
  `verify` folds across vaults (VERIFIED if any vault holds it verbatim,
  PARTIAL if any is partial, else UNVERIFIED), `verify --hint` shows the best
  phrase from any vault, and `audit`'s INGESTED link passes when the cited URL
  has chunks in **any** named vault (so RF-Tech tags split across
  `rftech_career`/`negros_ai_jobs` audit cleanly). `stats` prints a block per
  named vault.
- **Local directory ingestion (`--action local`).** Reads ONLY from
  `storage.local_dir` (default `local_inputs/`, git-ignored); any path
  resolving outside is refused (traversal guard mirroring `write_artifact`).
  No network, no SSRF, no HTTP cache-TTL: freshness is content-based — a file
  whose extracted content is unchanged since the last ingest is skipped unless
  `--force` (the content hash is a blake2b over the joined chunk texts, the
  same basis the rest of the pipeline stores). Supported types:
  `.pdf .docx .epub .html .htm .txt .md` (recursive whole-dir
  or `--path <file|dir>`). Chunks are stamped with a synthetic provenance URL
  `local://local/<relpath>` (host fixed `local`). Markdown/plain text is
  ingested as-authored; HTML goes through the boilerplate/junk filter.
  `--list` is a read-only scan (path, size, mtime) without ingesting.
  `VaultManager.latest_content_hash()` powers the skip-if-unchanged check.

### Docs
- **`skill.md`** gained the `local` action (with `--list`/`--path`/`--force`),
  the cross-vault `--vault a,b,c` semantics for search/verify/audit/stats, the
  "recall several past topics at once" workflow, and the `--discover 0`
  recall-only pattern after a local ingest. `README.md` action/flag tables and
  `[storage]` config docs list `local` and `local_dir`, and `--vault` documents
  the companion-vault read. `AGENTS.md` repo map notes the local input dir.

### Changed
- **Cross-vault pollution guard.** Because `--vault a,b,c` pools recall across
  every named vault (a context-mixing feature by design), the CLI now prints a
  one-line warning whenever multiple vaults are named — "only combine one
  coherent context; drop off-topic hits at recall" — and `skill.md` documents
  the same discipline. Mixing stays opt-in (single vault is untouched),
  relevance-gated (an unrelated companion only surfaces its own top
  query-relevant chunks), and transparent (every chunk is tagged
  `| vault <name>`).

### Tests
- `tests/test_multivault.py` (new, 10): primary+companion construction, comma
  list, cross-vault fusion + dedup + vault stamping, single-name short-circuit
  and backward compat, verify/hint folds, audit INGESTED across vaults, and
  the search action routing through fusion.
- `tests/test_local.py` (new, 9): txt/md/html/docx/pdf/epub ingest under
  `local://local/` URLs, content-hash skip→re-index, `--force`, path-traversal
  refusal, unsupported-extension handling, and the `--list` scan.
- Existing verify tests construct HoardCore via `__new__`; they now set the
  `vaults` invariant (`hc_obj.vaults = [vault]`), and a search fake accepts the
  real `max_per_source` parameter. Suite: 192 passed.

## HoardCore v0.12.5

### Docs
- **`README.md` cleaned up for consistency.** Fixed the stale version badge
  (`0.10.2` → `0.12.4`), added the `audit` action to the Actions table and the
  `--action` flag list (it was documented later but omitted from both reference
  tables), and fixed the missing `audit` example in the "use a positional of
  `_`" note. Resolved the same `[V]`/`[V#N]` tagging ambiguity as skill.md: the
  provenance-tag definition now states that `[V#N]` appears only after a
  verbatim quote, `[E]`/`[H]` claims carry no `[V#N]`, and every `[V#N]`
  resolves against the Source Links block. Documented the new `audit`
  authoring-smell warning.

## HoardCore v0.12.4

### Added
- **`audit` authoring-smell warning.** When a `[V#N]` appears on a line where an
  `[H]`/`[E]` marker precedes it (the recurring live failure mode: analysis
  prose carrying a cite tag), `audit` now prints an informational warning —
  `⚠ line N: [V#N] sits on an [H]/[E] analysis line — move the tag to the
  verbatim quote in the body, or demote the line to [E]`. Detected on the raw
  line (backticks intact) so `` `[H]` ``/`` `[E]` `` markers aren't stripped
  first. The warning is informational only — it never changes the exit code;
  the VERBATIM/MAPPED/INGESTED gate still decides pass/fail. Warnings are also
  returned in the result dict as `warnings`.

### Docs
- **`skill.md` restructured for a fresh agent.** Resolved a genuine
  contradiction in the Provenance Mandate (it previously told authors to tag
  `[E]` with `[V#N]`, which the audit then fails — `[E]`/`[H]` lines now carry
  **no** `[V#N]`). Added explicit tag grammar, and promoted the authoring
  rules into a dedicated early "Write artifacts that audit clean" section so
  the critical rules aren't buried under the `audit` action. Added the
  slash-reflowed-list lesson (demote to `[E]`). Single source of truth — the
  `audit` section now points to the new section.

### Tests
- `tests/test_audit.py` grows 17 → 20: warns on `[H]`-before-`[V#N]`, no
  warning when a verbatim quote precedes the tag, and warns + `UNVERIFIED`
  together on analysis prose.

## HoardCore v0.12.3

### Fixed
- **CI pyright no longer fails on optional parser imports.** The GitHub Actions
  workflow installs only base dependencies (`pip install . ruff pytest
  pytest-cov bandit pyright`), so the four *lazy, optional* parser imports —
  `fitz` (PyMuPDF), `docx` (python-docx), `ebooklib`, and
  `rapidocr_onnxruntime` — were unresolvable to pyright in CI and reported
  `reportMissingImports`. These are deliberately optional (binary parsers load
  only when installed), so each now carries
  `# type: ignore[import-not-found]`, matching the file's existing
  optional-import style. Local pyright (venv has the deps) was never affected;
  verified the ignore token genuinely suppresses a missing import.
  Lint (`ruff`), security (`bandit`), and type-check remain green.

## HoardCore v0.12.2

### Fixed
- **`audit` joins quotes wrapped across physical lines.** The gate previously
  scanned artifacts one physical line at a time, so a double-quoted passage a
  markdown editor wrapped over two lines had no complete `"…"` span on either
  line and fell back to whole-line prose — condemning naturally-written
  artifacts to `UNVERIFIED` (observed live: the Morocco synthesis scored 10%
  purely from ~80-col wrapping; re-formatted single-line quotes scored 100%).
  `audit_artifact` now groups consecutive non-blank lines into logical units
  (continuing a unit while a quote is still open via `_unclosed_quotes`, which
  tracks straight and curly quotes) before claim extraction.
- **`audit` attributes each `[V#N]` to its own quote.** On a line carrying
  several tags, every tag previously inherited the line's *longest* quote, so a
  paraphrased claim could hide behind a co-tagged verbatim quote. Each tag now
  audits the double-quoted passage ending nearest before it
  (`_claim_text_for_tag`); with no preceding distinctive quote it falls back to
  the whole line. Post-fix the Morocco report splits into 20 per-quote claims
  (was 11 under longest-quote collapsing) and the ERCOT stress-test report
  audits 16/16 = 100% with quotes deliberately wrapped across lines.

### Docs
- **`skill.md`:** new "Quote handling (read before writing artifacts)" block
  under the `audit` action — quotes may span physical lines, each tag is
  attributed to its own nearest preceding quote, and the whole-line fallback is
  strict (paraphrased lines usually `UNVERIFIED`).
- **`README.md`:** the `audit` VERBATIM bullet documents wrapped-quote joining
  and per-tag attribution.

### Tests
- `tests/test_audit.py` grows 10 → 17: wrapped quotes across 2 and 3 physical
  lines verify; a wrapped paraphrase stays `UNVERIFIED`; `_logical_lines` and
  `_unclosed_quotes` unit tests; per-tag attribution (a paraphrase can no
  longer hide behind another tag's verbatim quote); nearest-quote precedence.
- Live stress test: fresh `ercot_bess` vault (2026 ERCOT battery storage) ran
  research → check (90 checks PASS) → audit 100%, exercising the fixed path
  end-to-end.

## HoardCore v0.12.1

### Added
- **CLI exception safety net.** `main()` is now a thin wrapper around the
  renamed `_main_impl()`: `KeyboardInterrupt` exits `130`, `SystemExit` is
  re-raised, and any unexpected exception exits `2` with a clean one-line
  message instead of a raw traceback — so the CLI contract (exit codes 0/1/2)
  holds even for unforeseen action bugs.
- **`audit` test coverage (10 unit + 5 CLI tests).** Verbatim-quote pass,
  paraphrase `UNVERIFIED`, whole-line claims, unmapped tag, bare `[V]` not
  mapping-checked, not-ingested URL, tag dedupe, skip source-links block, empty
  vault, `--artifact`/missing-file exit codes, and the safety net above. The
  audit feature itself shipped in v0.12.0; this release proves it.
- **CI quality gates.** `.github/workflows/ci.yml` now runs bandit (security),
  pyright (type check), ruff, and pytest with `--cov-fail-under=66`. Local
  equivalents via `make lint / audit / typecheck / coverage / check`. Test
  deps (`pytest-cov`, `bandit`, `pyright`, `ruff`) live in the `test` extra.

### Fixed
- **Type check clean (40 pyright findings → 0).** Real defects surfaced and
  fixed: `resolve_artifact_out` crashed with `artifacts_by_day=false` and no
  `out_path` (now falls back to a suffixed default name); the probe-query
  builder sliced a `set` (`sorted(seen)`) when no candidates survived; aiohttp
  `timeout=` kwargs are now explicit `ClientTimeout` objects. The rest were
  type-honesty fixes: lazy `_np`/`curl_requests`/binary-parser imports are
  now `None`-typed and guarded, `strategy` resolution is `str()`-coerced in
  `research`/`fetch`, `_normalize_fetch` takes/returns `tuple[Any, ...]`,
  `_try_plugin_fetchers` no longer lies about returning `None`, `yarl.URL`
  is used for redirect joins, and `import lxml.etree` resolves cleanly.
- **Bandit clean.** The 9 `B608` findings were false positives (all `?`
  placeholder-bound); each f-string SQL is now either assigned to a `sql`
  variable with `# nosec B608` or annotated inline, and `curl_requests` gets
  an explicit `None` fallback import instead of a bare `assert`.
- **`_vectorize_dense` no longer crashes on a `None` embedding backend** and
  `embed_jobs` skips rows whose `lastrowid` is `None`.

## HoardCore v0.12.0

### Added
- **`audit` action — the execution-provenance gate.** `--action audit --artifact
  PATH` audits a synthesis artifact's `[V#N]` evidence chain, closing the gap the
  v0.11.1 stress test exposed: a claim-level `verify` alone never proves a tag
  maps to a listed, ingested source. For every `[V#N]` tag it checks three links:
  **VERBATIM** (the claim sentence — or its longest inline double-quoted passage —
  verifies against the vault), **MAPPED** (`N` appears in the artifact's Source
  Links / Citations block as `[#N] <url>`), and **INGESTED** (the cited URL has
  chunks in the vault). A bare `[V]` (no `#N`) is verified but not
  mapping-checked. Reports a per-claim table plus citation-accuracy %, then
  exits `0` verified / `1` partial / `2` (any unverified, unmapped, or
  not-ingested link). Strictness mirrors `verify`: only verbatim-quoted passages
  pass; paraphrased prose is `UNVERIFIED`.
- **Grounding contexts get their own subfolder.** `storage.grounding_subdir`
  (default `grounding`) routes research EMITs to
  `artifacts/YYYY-MM-DD/grounding/grounding_context[_N].md`, so the working
  instrument no longer pollutes the day folder of finished syntheses/audits.
  The `_N` no-clobber suffixing applies inside the subfolder.

### Fixed
- **`audit_artifact` double-counted multi-tag lines.** A line carrying two
  `[V#N]` tags (e.g. two `[V#3]` claims in one paragraph) emitted two identical
  claim rows, skewing `total` and accuracy. Emissions are now deduped by
  (normalized claim, source tag) pair: one line citing `[V#3]` twice counts one
  link, while `[V#1]`/`[V#5]` on the same line stay separate links.

### Docs
- **`README.md`:** added the `audit` action (example, flags, exit codes) and
  the `--artifact PATH` row; documented `grounding_subdir` in the `[storage]`
  config table and the Artifacts section.
- **`skill.md`:** added `audit` to the action table and a full
  "audit — execution-provenance gate" section; noted the grounding subfolder in
  the Artifacts section.

### Tests
- `test_default_grounding_context_is_suffixed_not_clobbered` updated for the
  `grounding/` subfolder path.

## HoardCore v0.11.1

### Added
- **`verify --claim-list FILE` batch audit.** Verify a file of claims (one per
  line; `#`/blank lines skipped) in one run and get a per-claim verdict table
  plus an aggregate **citation-accuracy %** (VERIFIED ÷ total). Exit code is
  the worst verdict (`0` all verified / `1` any partial / `2` any unverified),
  so a CI job can enforce "zero hallucinated citations" as a measured number.
  Mutually exclusive with `--claim`/`--claim-file`.
- **Execution-provenance in recall.** Every recalled chunk now carries its
  exact storage `chunk_id` (`source_url`, `chunk_id`, and `retrieval` mode) in
  its metadata across the FTS-only, `fts_fast`, and hybrid paths, and the
  research grounding artifact lists each chunk's id plus the `--discover` /
  `--recall` run budget — so a `[V]` claim is replayable to the exact chunk
  that grounded it.

## HoardCore v0.11.0

### Added
- **Source-diverse research recall.** The `research` action's hybrid recall now
  caps chunks per source URL (`research.max_per_source`, default `2`, `0` =
  unlimited) so a single rich page can't crowd out every other source. A new
  `VaultManager._diverse_order` rebalances the RRF-ranked list; the top-ranked
  hit is always kept, so relevance stays first while the set spans more distinct
  sources (directly helps hit the DeepResearch distinct-source quota). Wired into
  both the answer-first and post-DISCOVER recall paths; plain `search` is
  unchanged (unlimited by default).

### Changed
- **Markdown-tidy stored chunk text.** Parser-emitted markdown emphasis/code
  markers (`**bold**`, `*italic*`, `` `code` ``) are now stripped when chunks are
  built, so the vault's canonical text reads as clean prose. This mirrors the
  verifier's own marker-strip, so `[V]` fidelity is unchanged; newlines and
  ``` code fences (and their contents) are preserved.
- **Config banner tracks the module version.** The generated `hoardcore.toml`
  header is now `# HoardCore v{__version__}` instead of a hardcoded string, so
  it can no longer drift from the engine version.
- **Grounding label clarified.** The artifact heading is now "Distinct sources
  in recall" (was "ingested") — the count refers to the recall set, not the
  vault's total ingested sources.
- **`pyproject.toml` version aligned** to the engine version (was stale at
  0.9.9 while the module had moved to 0.10.x).

### Docs
- **`README.md`:** added a "Quick Start for Humans" onboarding section
  (AI-agent-assisted and manual paths) with an example query; corrected the
  fetch-chain description to concurrent (aiohttp ∥ curl_cffi) rather than
  serial; documented `filter_low` (keeps one `low` per distinct source) and
  `max_per_source`; added a precise `verify` "lenient vs strict" breakdown with
  an explicit "a denial is not a falsification" callout.
- **`skill.md`:** `filter_low` now described as "keeps one low per source";
  added the `max_per_source` recall note; clarified that `PARTIAL`/`UNVERIFIED`
  ≠ "false".

### Tests
- `tests/test_network.py`: research mock updated to accept the new
  `max_per_source` keyword. Full suite passes (143), ruff clean.

### Notes
- Verified live on a 254-chunk multi-source vault: research recall went from
  10 chunks / 3 distinct sources to 10 chunks / 6 distinct sources with the top
  hit unchanged.

## HoardCore v0.10.2

### Added
- **`--parallel` / `--no-parallel` CLI flag.** Threaded ingest could previously
  only be toggled via the `indexer.parallel` config value. It can now be forced
  per-run from the CLI (`--parallel` on, `--no-parallel` off). The override is
  in-memory only (never written to `hoardcore.toml`) and engages the parallel
  reader→embed→write pipeline for batches of 8+ chunks; smaller batches fall
  through to the sequential path (silent no-op). Uses
  `argparse.BooleanOptionalAction` so both forms are accepted.

### Fixed
- **Anti-bot fetch latency.** The `balanced`/`aggressive` strategy chains ran
  aiohttp → curl_cffi → FlareSolverr *serially*, so when aiohttp was
  anti-bot-blocked you paid a full curl_cffi round-trip before FlareSolverr.
  aiohttp and curl_cffi now run **concurrently** (`asyncio.gather`); the first
  leg that returns content wins, and the anti-bot 404-disguise case is rescued
  (a curl 200 beats an aiohttp 404 body). FlareSolverr remains a serialized
  terminal leg. Both legs still SSRF-validate independently, so no security
  semantics change.

### Changed
- **Docs made factual (`README.md`, `skill.md`, `fetch()` docstring).** The
  `--mode hybrid` behavior is now described accurately: with
  `embeddings.fts_fast_path=true` (default) `hybrid` still short-circuits to the
  FTS fast path when FTS5 alone fills the result set (hits tagged
  `retrieval='fts_fast'`). Added the `--parallel` flag to the README CLI table,
  corrected the `skill.md` "Expected Behaviors" note that previously claimed
  parallel ingest had no CLI flag, and documented the `--parallel`/`--no-parallel`
  forms in the CLI help.

### Tests
- `tests/test_cli.py`: `test_cli_parallel_flag_parses_on_off` (parser yields
  `True`/`False`/`None`) and `test_cli_parallel_flag_runs_check` (flag accepted
  end-to-end through `main()`).
- `tests/test_network.py`: `test_aggressive_picks_curl_when_aiohttp_soft404s`
  (anti-bot 404 rescue) and `test_aggressive_runs_aiohttp_and_curl_concurrently`
  (concurrent legs, neither skipped).

### Notes
- Full suite passes (143), ruff clean. `--parallel` verified live on a 119-chunk
  Wikipedia page (343/343 vectors aligned after ingest).

## HoardCore v0.10.1

### Fixed
- **Parallel ingest deadlocked on large documents.** `ingest_chunks_parallel`
  fed all work into a bounded `work_q` *before* draining the bounded `result_q`.
  When embeddings were non-trivial (real latency, not instant test stubs), the
  workers filled `result_q`, blocked on `result_q.put()`, and stopped consuming
  `work_q`, while the main thread blocked on `work_q.put()` — a deadlock that
  hung the CLI indefinitely. Triggered by any batch larger than the queue budget
  (20) + worker threads (4), e.g. a long Wikipedia article with
  `indexer.parallel=true`. Found by the lunar-programs 2026 live stress test;
  reproduced deterministically with a 120-chunk slow-embed batch.
  `ingest_chunks_parallel` now drains `result_q` concurrently with feeding
  `work_q` via a reader thread started before any feeding, preserving the
  bounded queues and the sentinel shutdown.
- **New regression test.** `test_parallel_ingest_large_batch_slow_embed_does_not_deadlock`
  uses 60 chunks + a deliberately slow (50 ms) `vectorize` so the race is
  deterministic; it hangs on the pre-fix code and passes after. Verified live:
  an 83-chunk Wikipedia page now ingests via the parallel path with vectors
  staying 1:1 with chunks.

### Notes
- Fix + test only; full suite passes (139), ruff clean. Found and fixed during
  the SMR/lunar 2026 engine stress tests.

## HoardCore v0.10.0

### Fixed
- **Parallel-ingest vector misalignment (B1).** The near-duplicate filter ran
  *after* the embed pipeline, so when a chunk was collapsed the vectors written
  back no longer matched the chunk rows; the filter now runs before embedding so
  results stay index-aligned.
- **`verify --recall` was ignored (B2).** The verify action called
  `verify_hint(claim, recall=5)` unconditionally; it now honors `--recall`.
- **`document_exists` treated `ttl_seconds <= 0` as always-expired (B3).**
  Config with a zero/negative TTL (explicit "never expire") was misread; now
  `<= 0` means never expire, matching the README contract.
- **Cached re-ingest dropped cached chunks (B4).** `_ingest_many` on
  `meta['cached']` re-parsed the URL instead of serving the vaulted chunks.
- **Discovery plugins appended *before* the engine's own search (B5).** Custom
  providers shadowed built-in discovery results; they are now a fallback tail.
- **`_near_duplicate_candidates` SQL-bind overflow (B6).** Large chunk batches
  exceeded SQLite's 999-variable limit (OperationalError) on URL/key sets;
  batches now respect `_MAX_SQL_VARIABLES = 900`, falling back to a full-table
  scan for the residual set.
- **robots.txt without a Sitemap line skipped discovery (B7).** A 200 response
  with no `Sitemap:` field was treated as authoritative and discovery stopped;
  it now probes `/sitemap.xml` before giving up.
- **Broken pooled connection leaked (S5).** `ConnectionPool.get()` returned a
  new connection but left the broken one unclosed; it now closes the dead
  connection first (no fd/WAL leak).
- **Repeated manual deletes wiped all versions' chunks (S6).** A leftover
  `documents_after_delete` trigger fired on *any* row delete; replaced with a
  one-shot `DROP TRIGGER IF EXISTS`.
- **PDF file handles leaked on parse errors (S7).** `parse_pdf` now closes the
  document in a `finally` block.
- **`VACUUM INTO` crashed on paths with quotes (S8).** The backup filename is
  now single-quote-escaped.
- **`--parallel 0` deadlocked (S9).** Both `_ingest_many` and `_crawl_domain`
  created `asyncio.Semaphore(parallel_workers)`; now `max(1, parallel_workers)`.
- **Module docstring pinned an old version (S12).** Removed the stale version
  string and the dead `random.seed(0)`/`import random`.

### Security
- **Preflight SSRF refusal is now a hard error (S3/S4).** `fetch()` raises
  `RuntimeError("SSRF_BLOCKED")` instead of returning a partial/odd result, and
  `main()` catches `SSRF_BLOCKED`, `CF_COOKIE_EXPIRED`, and `FETCH_FAILED` to
  exit 2 with a clean message (no traceback) — matching the aiohttp per-hop
  re-validation semantics documented in `README.md`/`skill.md`.

### Changed
- **`search()` plugin providers become a fallback tail (B5)** — see above; sync
  and async callables both supported (`inspect.isawaitable`).

### Tests
- New `tests/test_regressions.py` (8 regression tests covering B1, B2, B3, B4,
  B5, B6, S1, S5).
- `tests/test_cli.py`: isolated-tmp isolation for argument-validation tests via
  `_isolated_toml()`; new tests for `verify` on unverified claims (exit 2) and
  SSRF-blocked `scrape` (exit 2, no traceback).
- `tests/test_vault.py`: fixed a trivial-pass test that used `assert 1 == 1`-style
  querying; dense-model tests now skip cleanly when no dense backend is installed.
- `tests/test_network.py`: `test_default_strategy_is_aggressive` no longer
  depends on ambient config files.

### Docs
- `skill.md` + `README.md`: SSRF re-validation wording corrected (aiohttp
  re-validates every redirect hop; curl_cffi/FlareSolverr re-validate the final
  URL only).
- `peel_anchor/`: doc honesty pass — corrected stale runtime figures
  (`200→0.31ms … 6400→15.7ms`), the active-scales bound (`|active| = k or k+1`,
  not `n_peels`), retracted the unreproducible "widthcap fails ~54%" claim
  (0/2000 at shipped settings, vacuous saturation), fixed the stale `max()`
  glue description in `benchmark.py` exp F, and surfaced the falsified
  anchor-aligned hypothesis (exp D: ratios 0.09–0.23) as an explicit negative
  result.

### Notes
- Engine bugfix + test-hardening release; supersedes the stale
  `README.md` badge (0.9.9 → 0.10.0).

## HoardCore v0.9.10

### Fixed
- **Wrong third author cited for arXiv:2507.22486.** The deterministic
  near-linear LCS approximation is by **Boneh, Golan, and Kraus** (Bar-Ilan);
  the repo cited `Krauthgamer` in six places (`peel_anchor/peel_anchor_lcs.py`,
  `peel_anchor/README.md`, `deterministic_single_pass_edit_distance_sketch.md`,
  root `README.md`) and misspelled it as `Krauthgammer` once. A third-party
  review flagged this; web + vault (`cshard`) cross-check confirmed the correct
  author is Matan Kraus. All six citations corrected; the distinct real author
  `Andoni–Krauthgamer` (FOCS'07) references are untouched.

### Notes
- Documentation/citation fix; no `hoardcore.py` engine behavior changed.

## HoardCore v0.9.9

### Fixed
- **`--urls` ignored by `scrape`/`crawl`.** The CLI placeholder `_` leaked into
  the fetch and got refused as `SSRF_BLOCKED`; `--urls` was dropped because
  `main()` only forwarded it for `ingest`. `fetch()` now routes explicit
  `--urls` through the batch ingester for scrape/crawl/ingest, and `main()`
  forwards them unconditionally.
- **`--discover 0` silently became 5.** `main()` used `discover or 5`, so the
  documented recall-only mode never actually skipped the web. Now uses
  `discover if discover is not None else 5`.
- **`--limit` was a no-op for `search` and `discover`.** `search` always used
  the config `indexer.search_limit`, and the discovery ingest count came from
  `discovery.top_rank` regardless of the CLI. Both now honor `--limit`
  (falling back to config when unset), and the discovery pool is sized to the
  requested count.
- **Crawl cache hits returned nothing.** `_crawl_domain` served an empty list
  on a cache hit while `_scrape_single` served the vaulted chunks; the crawl
  path now returns the cached chunks too.
- **`filter_low` could strip a source entirely.** The EMIT filter dropped every
  `low`-banded chunk, so a low-scoring but authoritative primary source could
  vanish from the deliverable while secondary blogs survived. `_drop_low_confidence`
  now keeps at least one chunk per distinct source, and the grounding file's
  drop note counts only chunks actually removed.
- **Markdown `**bold**` artifacts broke `[V]` verification.** Parser-emitted
  emphasis markers stored in chunk text made verbatim quoting of an artifact
  sentence return `PARTIAL`/`UNVERIFIED`. `normalize_claim` now strips
  `**`/`*`/backtick render markers from both the claim and the stored text, and
  the verify `LIKE` pre-filter widens across them.

### Added
- **Hybrid Discovery guidance in `skill.md`.** New section + workflow bullet
  documenting the harness-agnostic pattern (prime the hunt, fill discovery gaps,
  pre-flight URLs, rescue blocked fetches), with OpenCode's `webfetch`/`websearch`
  as the named example — the vault stays the source of truth.

### Changed
- **Docs integrated with the flag fixes** (`README.md`, `skill.md`): action and
  flag tables now describe batch `--urls`, `--limit`, and `--discover 0`
  correctly; the README test count is no longer hardcoded.
- **`_drop_low_confidence` retained-source accounting** — the grounding file's
  `filter_low` note reports only chunks actually dropped, not all low hits.

### Notes
- 10 new regression tests across `tests/test_network.py` and
  `tests/test_vault.py`; full suite green (128 passing). Both fixes re-verified
  live in a second end-to-end stress run (fresh vault + topic).

## HoardCore v0.9.8

### Fixed
- **CI lint on the committed `peel_anchor/` scripts.** The in-repo research
  files failed `ruff check .` (42 errors: `zip()` without `strict=`, semicolon
  statements, ambiguous `l` names, nested `if`s, unused variables, missing
  trailing newlines). All fixed so the repo lints clean and CI passes.
  Re-verified the scripts still validate (`peel_anchor_hybrid.py`:
  0/2000 certificate violations) and all 118 tests pass.

### Notes
- Research-script lint fixes only; no `hoardcore.py` engine code changed.

## HoardCore v0.9.7

### Changed
- **Changelog header format.** All release headers now read
  `## HoardCore vX.Y.Z` (version name only, dropping the `[X.Y.Z] - date`
  form) for consistent naming across the file.

### Notes
- Documentation-only; no `hoardcore.py` engine code changed.

## HoardCore v0.9.6

### Added
- **In-repo reproducible research (`peel_anchor/`).** The deterministic-LCS
  research that backs the "Stress-tested on frontier problems" claim is now
  committed and tracked at the repo root — `peel_anchor_*.py`,
  `sample_round_lcs.py`, `benchmark.py` + results, the original
  `cs_hard_problem_novel_idea.md`, and the new
  `deterministic_single_pass_edit_distance_sketch.md` (the 6-pass HARDORE-loop
  deliverable: a deterministic single-pass ED sketch with `[V]/[E]/[H]`
  provenance, falsification experiments F1–F4, and a benchmark spec). Every
  script self-validates (`peel_anchor_hybrid.py`: sound-by-construction,
  0/2000 certificate violations), so the claims are provable, not asserted.
- **README** documents the `peel_anchor/` directory, the reproduction commands,
  and the FlareSolverr requirement (now a required dependency for full
  anti-bot coverage, since most sites gate content behind a challenge).

### Notes
- `hoardcore.py` engine code is unchanged in this release; the version bump
  tracks the README rewrite + committed research artifacts.

## HoardCore v0.9.5

### Fixed
- **Stats confidence probe sampled generic headers.** `confidence_distribution`
  (used by `--action stats`) took the first 40 header phrases, which on some
  vaults are generic single-word labels (`Production`, `Farmers`, `History`) —
  those match too broadly to be keyword-backed, so the probe reported a
  misleading all-`medium` distribution even when real topical recalls spread
  normally. The probe now prefers the deepest, longest (multi-word,
  keyword-dense) header segments and skips generic labels, so the histogram
  reflects genuine retrieval health.
- **`--help` crash on `%` in help text.** The `--claim` help contained a
  literal `%`, which argparse's `%-formatting` tried to interpret as a format
  character, raising `ValueError` on `--help`. Escaped as `%%`.

### Added
- **Fresh-agent "Read First" guidance.** A new prominent block at the top of
  `skill.md` documents the by-design behaviors that can look like bugs to a
  new agent session — `PARTIAL`/`UNVERIFIED` means reword, `%` vs "percent"
  are distinct tokens, `$` needs `--claim-file`/escaping in shells,
  set-relative confidence, `filter_low` drops, and grounding counts below
  `--recall N`. The `--claim` CLI help now carries the same warnings, so a
  fresh agent reading either `skill.md` or `--help` is not misled.

### Notes
- Regression coverage for the probe-selection fix. Full suite green.

## HoardCore v0.9.4

### Fixed
- **Currency-token alignment in FTS.** The vault's `porter unicode61` tokenizer
  treats `$` as a separator, so `$13` is indexed as the bare token `13` — but
  `_fts_query` built phrases that kept the `$`, so FTS keyword/OR-fallback
  matching could silently miss currency figures even when their text was
  stored. `_fts_token` now reduces a `$` directly followed by digits
  (e.g. `$13`, `$21.3`, `$1`) to its digit-only form for the FTS phrase, so the
  keyword signal and the OR-fallback guard agree with the index. `verify`'s
  raw-text `LIKE` still confirms the verbatim `$13` for `[V]` (exact phrasing
  preserved).

### Added
- **`--keep-low` for research.** By default `filter_low` still drops
  low-confidence hits at EMIT (the documented hygiene), but exhaustive/deep
  hunts that want the full evidence tail can pass `--keep-low` to retain
  low-confidence chunks in the grounding context.
- **`--claim-file` for verify.** Read the claim from a file instead of
  `--claim`, so characters like `$` survive the shell intact (bash would
  otherwise expand `$13` to empty). Also documented: escape `\$` in `--claim`.

### Notes
- Regression coverage: currency-token alignment, verbatim `$13` verification,
  and `keep_low` retention. Full suite green.

## HoardCore v0.9.3

### Fixed
- **Flat `medium` confidence on homogeneous vaults.** Hybrid-retrieval
  confidence bands no longer key off absolute RRF fused scores (which cluster
  into one band on same-topic vaults and tagged every hit `medium`). The new
  default (`embeddings.conf_mode = "relative"`) ranks *within* the returned
  recall set: top hit(s) clearly above the set's own tail are `high`, the tail
  hugging the coincidence floor is `low`, the middle is `medium`. Only a
  **keyword-backed** set (a genuine FTS match near the top) can crown `high`;
  a pure-vector/off-topic set never does — mirroring `verify`'s
  corpus-scaled coincidence-floor logic. `conf_mode = "absolute"` restores the
  legacy `conf_high_abs`/`conf_low_abs` thresholds.

### Added
- **`--action stats` confidence probe.** `stats` now reports the configured
  `conf_mode` plus a sampled `high`/`medium`/`low` distribution across the
  vault's own header-phrase probes, so retrieval flatness is visible and
  diagnosable instead of silent.

### Notes
- Regression coverage: homogeneous-vault recall now produces a spread (not
  all-`medium`), and a small recall can only crown the top ~20% `high`. 111
  tests green.

## HoardCore v0.9.2

### Added
- **Typography-blind exact-phrasing verification.** `verify` now folds
  *typographic* noise only — en/em/figure/horizontal-bar/minus dashes, smart
  quotes, NBSP, and NFKC full-width variants — so a typesetter's dash never
  flips a verdict. Token identity (`400K` vs `400K+`) and word order are still
  enforced, preserving the exact-phrasing `[V]` contract.
- **`verify --hint` coaching.** On a `PARTIAL`/`UNVERIFIED` denial, prints the
  nearest stored phrase (fuzzy overlap vs. the normalized claim) with a
  "reword your claim to match the source text" nudge — turning a dead-end
  denial into the reformulation loop the exact-phrasing gate is designed for.
- **`--action stats`.** One-command vault summary: distinct sources, document
  versions, chunks, vectors, embedding mode/dim, schema version, page size,
  and DB size — the numbers a promotion/maintenance pass needs.
- **Module-level artifact helpers.** `hoardcore.citation_list(urls)`,
  `hoardcore.write_artifact(...)`, and `hoardcore.organize_artifacts_by_day()`
  now exist at module level exactly as `skill.md` documents them (previously
  only `HoardCore.citation_list` existed as an instance/static method, so the
  documented call raised `AttributeError`).

### Fixed
- **`verify` false negatives from typography** — e.g. `500–2,000` (en-dash) vs
  `500-2,000` (hyphen) previously reported `UNVERIFIED`; now `VERIFIED` (A6).
- **Doc/code drift on artifacts helpers** — the skill-documented module-level
  `citation_list`/`write_artifact`/`organize_artifacts_by_day` imports work.

## HoardCore v0.9.1

### Fixed
- **Docs accuracy audit.** Corrected false/outdated claims in `README.md` and
  added missing v0.9.0 behavior to `skill.md`:
  - `verify` `PARTIAL` semantics: now documented as "measurably beats the
    vault's coincidence floor by a corpus-scaled relative margin" (not `rank < -2.0`).
  - Test count corrected to 101 passing tests.
  - `ConfigManager` singleton: now scoped to the default config path only;
    non-default paths build fresh instances. Removed the stale "shared class
    attribute" wording.
  - Architecture section: vector scan corrected to a cached numpy
    matrix-vector product with `argpartition` for top-k.
  - Dimension migration clarified to the embed-fingerprint (`embed_fp`) model
    with batch in-place backfill; `[parsers]` docs gained `enable_pdf_ocr`
    (default true) which the 0.9.0 changelog claimed but the config table lacked.
  - Makefile/tree listing updated (`bench` target; `bench_hoardcore_full.py`
    matmul benchmark), and `Contributing` dropped already-shipped items
    (CI/CD, config versioning, brute-force bench wording) in favor of the real
    open areas.
  - `skill.md`: documented `embeddings.reranker_model`, the `filter_low`
    EMIT filter, and schema-version/embed-fingerprint guarantees surfaced by
    `--action check`.
- **Repo description** (GitHub `About`): kept factually faithful while
  sharpening the differentiator — citations machine-verified by CLI, not
  prompt-enforced.

## HoardCore v0.9.0

### Added
- **Entry-point plugin system.** `PluginManager` discovers third-party
  extensions via `importlib.metadata` entry points across four groups:
  `hoardcore.parsers`, `hoardcore.fetchers`, `hoardcore.providers`, and
  `hoardcore.chunkers`. Parser plugins are keyed by content type; fetcher and
  provider plugins append to the strategy/discovery fallback chains; chunker
  plugins are selected by `chunking.strategy = "plugin.<name>"` (any plugin
  failure falls back to the built-in pipeline). Gated by `plugins.enabled`.
- **Lifecycle event bus.** `EventBus` publishes `document.ingested`,
  `chunk.embedded`, `discovery.completed`, and `search.completed`; handlers
  register via `bus.on('event', fn)` or `@bus.on('event')`, and an exception in
  one handler never blocks the triggering path.
- **SSRF protection** (`network.ssrf_protection`, default `true`). Fetch
  targets are resolved and checked that every address is public before use,
  non-http(s) and block-listed hosts (cloud-metadata, DNS-special names) are
  refused, and redirect chains are re-validated after each hop (aiohttp
  `allow_redirects=False` manual loop; final-URL check for curl/FlareSolverr).
  Disable only on trusted isolated networks.
- **Schema versioning.** Vaults record `PRAGMA user_version` so future schema
  migrations run deterministically instead of by ad-hoc DDL.
- **Embedding fingerprinting.** `EmbeddingsEngine.fingerprint()` folds the model
  name/dim/quantize into a cache key; `chunk_vectors` gains an `embed_fp`
  column so stale cross-model vectors are never served and backfill knows
  exactly which rows to rebuild.
- **Reranker hook** (`embeddings.reranker_model`). An optional cross-encoder
  re-ranks the final recalled set via fastembed's `TextCrossEncoder`, loaded
  lazily, cached per instance, and degrading to input order on any failure.
- **CJK-aware chunking.** Token estimates count CJK characters as ~1 token each
  and `overlap_tokens` now drives a sliding-window tail overlap so
  boundary-split sentences stay in context.
- **Numpy matrix-vector scan with cache.** `_vector_scan` loads the whole
  vector table into one contiguous float32 buffer and dots it with the query
  (`argpartition` for top-k), caching the matrix keyed on row count/width for
  unchanged vaults; falls back to per-row cosine when numpy is absent.
- **Backfill as batch transactions** (1000 rows per commit) with stale-row
  cleanup when the embedding dimension changes.

### Changed
- **`clean_html` is trafilatura-first.** `trafilatura` is the default extractor;
  `readability-lxml` is used only when trafilatura yields < 100 characters.
- **`parse_binary` error surface.** Unknown binary types report the real decode
  exception under `metadata.error` instead of a silent generic message.
- **`verify_vault` N+1 eliminated.** Two `GROUP BY` passes replace one query per
  chunk row.
- **Config manager is instance-scoped** for non-default paths, fixing state
  bleed between separately-constructed managers.
- **Version bumped to 0.9.0** (pyproject, module `__version__`, config banner).

### Fixed
- **Discovery N+1 on the search path** (config `discovery.*` honored per
  provider attempt).

### Not implemented (deliberately deferred)
- **`sqlite-vec` (vec0) was not adopted.** The
  libsql `vec0` virtual table is a *brute-force exact scan*, not an ANN index —
  its advertised gains are storage/compression wins, not asymptotic search
  speed — and the production-grade HNSW variant is still marked alpha. For the
  single-user CLI threat model, the in-process numpy matrix–vector scan (plus
  the count-keyed cache and FTS fast path) already delivers the same or better
  recall at the vault sizes HoardCore targets, without a new native dependency
  or a second columnar copy of the vectors. Revisit when a stable HNSW
  (e.g. DiskANN) ships in a SQLite-compatible form.
- **Multi-user / multi-server mode was NOT built.** HoardCore remains a
  single-user, single-writer CLI tool: the SQLite vault is not wired for
  concurrent writers, and the WebSearchProvider/EventBus are in-process only.
  Nothing in this release introduces a server surface; `network.ssrf_protection`
  hardens the *fetching* side in case the module is ever embedded in a server
  context, but the vault + CLI remain explicitly single-tenant by design.

## HoardCore v0.8.4

### Added
- **Adaptive answer-first routing for `research`.** The agentic loop now queries
  the existing vault *before* touching the web (`research.answer_first`, default
  true): a high-confidence memory hit for a repeat question skips live DISCOVER
  entirely, and the grounding file is flagged "Answer-first recall". New
  `--no-answer-first` forces fresh DISCOVER regardless. When no high-confidence
  answer exists, the loop is unchanged (`DISCOVER -> INGEST -> RECALL -> EMIT`).
- **Low-confidence filtering at EMIT** (`research.filter_low`, default true).
  Confidence-`low` chunks are dropped from a recall set whenever stronger
  (non-low) chunks remain; a lone low hit is still returned rather than nothing.
- **Matryoshka dimension truncation surfaced in config** (`embeddings.mrl_dims`,
  default 0 = full model dimension). Dense vectors can be stored at a truncated
  dimension; the existing dimension-migration backfill rebuilds stale rows.
- **Near-duplicate chunk filter made configurable** (`indexer.near_dedup`,
  default false, and `indexer.near_dedup_threshold`). Optionally drops simhash
  near-duplicate chunks at ingest; off by default to preserve cross-source
  corroborating text as evidence.
- **New `[research]` TOML section** and config plumbing (`DEFAULT_CONFIG`,
  `_defaults`, `hoardcore.toml`) for the above.
- **Tests** covering answer-first routing (skip path and forced discovery),
  low-confidence filtering, MRL truncation, near-dedup (on/off), and simhash
  SQLite safety.

### Changed
- **README and `skill.md` updated.** The `research` action reference, the
  Hardcore Research Loop, and the CLI/config tables now document answer-first
  routing, `--no-answer-first`, `mrl_dims`, `near_dedup`, and `filter_low`.
- **Two dense-mode tests hardened** to pin `mrl_dims=0` so they no longer depend
  on the machine's `hoardcore.toml`.

### Fixed
- **Simhash overflow broke ingest with near-dedup enabled.** `_simhash()`
  produced a full unsigned 64-bit value; when bit 63 was set it exceeded
  SQLite's signed INTEGER maximum, raising "Python int too large to convert to
  SQLite INTEGER" and failing to ingest ~44% of documents. The top bit is now
  forced clear so values always fit; hamming-distance comparisons are
  unaffected because every value is masked identically.

## HoardCore v0.8.3

### Added
- **Regression test for fast-path confidence (v0.8.2 test gap).** New
  `test_fts_fast_path_confidence_is_medium_not_high` asserts every FTS-only
  fast-path hit is tagged `confidence='medium'` (vector scan skipped, so
  semantic closeness is unverified) — closing the gap that would have let the
  dishonest `'high'` silently return. Test-only release; no behavior change.

## HoardCore v0.8.2

### Changed
- **Honest int8 positioning.** The v0.8.1 numpy rewrite upcasts int8 payloads
  to int32 (required: int16 overflows in just 2–3 dims at 127*127=16129). This
  makes the float32 path the fast scan path and int8 the *storage* optimization
  (~4x smaller vault). Corrected the stale v0.8.0 claim "~3.5x faster scans" and
  the v0.8.1 "50–100x" estimate to the measured ~5–85x.
- **Fast-path confidence no longer hardcoded `'high'`.** FTS-only fast-path hits
  skip the vector scan, so semantic closeness is unverified; they are now tagged
  `confidence='medium'` to match the banding discipline used by hybrid recall.
- **`_decay` closure hoisted** out of the inner conditional in the recency
  rework, so it is defined once per call instead of per-branch (A3 robustness).

## HoardCore v0.8.1

### Added
- **Third-party codebase audit-driven patch** (v0.8.1). Implements the ten
  highest-ROI fixes from the audit (part H1) plus their directly-coupled tests:
- **NumPy cosine rewrite.** `EmbeddingsEngine.cosine` now uses `numpy.dot`
  (with a pure-Python fallback when numpy is absent), giving a ~5–85x
  measured speedup on the brute-force vector scan. int8 payloads are upcast
  to int32 (int16 would overflow in just 2–3 dims) before the dot product to
  avoid silent int8 overflow; int8's value is 4x smaller on-disk storage,
  not scan speed — float32 is the faster scan path.
- **Strict vector dimension checks in cosine.** Mismatched payload lengths
  (mixed int8/float32, corrupted blobs, stale embedding formats) are logged and
  scored 0.0 instead of silently truncated into a plausible-but-wrong cosine
  (A7/A12).
- **`--action check` speedup:** new `idx_documents_url_fetched` index makes
  recency lookups O(log N) instead of full scans (B7).

### Fixed
- **`verify_claim` long-claim verbatim detection (A1).** The 60-char prefix
  fragment is replaced by a sliding 60-char window across the whole normalized
  claim, so a claim whose distinctive portion is not its first 60 chars still
  verifies.
- **`verify_claim` "partial" false positives (A2).** "Partial" now requires the
  top FTS5 hit to be a strong BM25 match (rank < -2.0); co-occurrence of
  generic words in unrelated boilerplate is no longer reported as partial.
- **`verify_claim` LIMIT-100 false negatives (A8).** The verbatim LIKE
  candidate query no longer truncates candidates to the first 100 rows.
- **`backfill_vectors` stale-dim detection (A5).** The dimension probe now
  counts ALL wrong-length rows rather than sampling one — an interrupted
  earlier backfill can no longer leave stale vectors silently in place.
- **FTS fast-path recency weighting (A3).** When `fts_fast_path` fires, recency
  weighting (`recency_half_life_days`) is applied uniformly; a 2-year-old
  keyword match no longer ranks above a fresh page of identical text.
- **Hybrid search with punctuation-only queries (A6).** When the query has no
  FTS tokens, the vector scan still runs instead of returning `[]`.
- **Parallel ingest pipeline deadlock + sentinel race (A11, E2).** Work-queue
  sentinels replace the old result-queue / `join()` dance, and results are
  consumed concurrently so batches larger than the bounded queues can't hang.
- **Fail-closed network preflight (C1).** A preflight error (DNS/TLS/5xx) now
  aborts the fetch instead of proceeding by default.
- **BLAKE2b-64 filename suffixes (C2, C6).** Replaces the 24-bit MD5 suffix
  (50% collision odds near ~4k URLs) and sanitizes illegal filename characters.

### Changed
- **CLI migrated to argparse (D3).** `--help`, type validation, loud rejection
  of unknown/typo'd flags (`--recal` -> error, was silently ignored), no more
  80-line manual `sys.argv` loop. Legacy positional-URL calls are unchanged.
- **`EmbeddingsEngine._vectorize_dense` falls back to pure Python when numpy
  is unavailable** instead of failing the import.
- **README** documents the realistic test count (75) and corrects the "zero
  global mutable state" claim (ConfigManager is a process singleton).

### Tests
- New direct coverage for: cosine dim-mismatch/int8-ordering/zero-norm (E1),
  long-claim verbatim verification (E3), stale-dim mid-vault detection, the
  parallel ingest pipeline (E2), fast-path recency reordering (A3), and a
  subprocess CLI smoke suite (E9).

## HoardCore v0.8.0

### Added
- **16 KB SQLite page size for new vaults (`storage.page_size`, default 16384).**
  A 384-dim float32 vector fits inline in one page with no overflow, making
  vector scans ~1.7x faster than the 4 KB default. Existing vaults are
  untouched; `--action check --migrate` rewrites them via `VACUUM INTO`
  (data-preserving, idempotent).
- **`--action search --mode fast|hybrid`.** CLI ergonomics to force FTS-only
  (`fast`) or guaranteed vector+RRF fusion (`hybrid`) on search, independent of
  config.
- **`[embeddings] quantize = "int8"`.** Dense vectors can be stored as signed
  8-bit instead of float32 — ~4x smaller vault storage with a tiny recall
  cost. Cosine handles both formats; `verify_vault`/backfill track the
  expected byte width.
- **`[embeddings] fts_fast_path` (default true).** Strong-signal fast path: when
  FTS5's all-term AND match alone fills the requested result set, the vector
  scan is skipped and hits are tagged `retrieval='fts_fast'`. Set `false` to
  always fuse.
- **`[embeddings] recency_half_life_days` (default 0 = off).** Optional recency
  weighting in RRF (`rrf *= 0.5 ** (age_days/half_life)`) promotes freshly
  ingested sources over stale ones.
- **Benchmark harness** (`tools/bench_vector.py`, `make bench`): sweeps page
  size × float32/int8 to measure brute-force cosine latency as the vault grows —
  the data behind future HNSW/sqlite-vec scaling decisions.

### Changed
- Version bump to `0.8.0`.
- Dropped the "HCH" moniker from all branding, docs, and env vars
  (`HCH_POOL_SIZE` → `HC_POOL_SIZE`, `HCH_WORKERS` → `HC_WORKERS`) — the
  toolkit is referred to simply as **HoardCore**.

## HoardCore v0.7.0

### Added
- **Per-topic vaults (`--vault NAME`).** A new CLI flag scopes the whole
  session to `hoardcore_data/NAME/`, isolating recall per topic/domain so
  cross-topic "fetch poison" is impossible. Vault name is sanitized against
  path traversal. Default (no flag) keeps the flat `hoardcore_data/vault.db`.

### Changed
- **`network.default_strategy` now defaults to `aggressive`.** Every fetch
  escalates the full aiohttp → curl_cffi → FlareSolverr chain, fixing web
  discovery failing on anti-bot search pages (DuckDuckGo) under the old
  `balanced` default.
- **`verify_claim` verbatim check is whitespace/newline tolerant.** A claim
  whose exact text spans a line break in the stored chunk now returns
  `verified` instead of a false `partial` (SQL pre-filter widens whitespace,
  exact confirmation in Python).

### Fixed
- `documents.parser_used` no longer always reads `"unknown"`; it now falls back
  to the real parser name stored in metadata.
- Parallel ingestion now writes `content_hash` consistently with the sequential
  path (needed for vault integrity checks).

## HoardCore v0.6.0

### Added
- **Embedding model upgraded to `BAAI/bge-small-en-v1.5`** (384-dim, ~62 MTEB,
  0.067 GB ONNX) — a stronger default than the previous `all-MiniLM-L6-v2`.
- **Content-addressed chunk storage.** Chunks are hashed with BLAKE2b-256 into a
  `chunks_ca` canonical table; identical chunk text across documents is stored
  once and embedded only once (`chunk_vectors_ca` cache), enabling cross-document
  deduplication.
- **WORM (write-once-read-many) document semantics.** Re-ingesting the same URL
  appends a new `version` row (`UNIQUE(url, version)`) instead of overwriting the
  previous one — the vault is now append-only. Existing vaults are auto-migrated.
- **SQLite connection pool** (`ConnectionPool`, 8 connections) with WAL + memory
  mmap + page-cache tuning, replacing the open-a-new-connection-per-query path.
- **`--action check`** — a three-phase vault integrity check (document chunk
  counts, content-hash verification, vector-dimension verification), CI-wireable
  via exit code.
- **Optional parallel ingestion** (`[indexer] parallel = true`) — a threaded
  reader→embed→write pipeline for large batches, gated off by default.

### Changed
- Vector storage now deduplicates across documents via the content-addressable
  hash, so re-ingesting similar pages no longer grows storage linearly.

## HoardCore v0.5.0

### Added
- **Dense retrieval is now the default (`[embeddings] mode = "dense"`).** Uses an
  ONNX-quantized sentence-transformers model (`all-MiniLM-L6-v2`, 384-dim) via
  `fastembed` on `onnxruntime` (no PyTorch, no GPU). `fastembed` moved into the
  core dependency set (Makefile + `pyproject.toml`), so semantic retrieval works
  out of the box.
- **Resumable dimension-migration.** `backfill_vectors` now recomputes
  mismatched-dimension rows in place (no destructive DELETE-all), so switching
  `sparse` <-> `dense` is interrupt-safe.
- **`--action verify` programmatic provenance audit.** `hoardcore.py _ --action
  verify --claim "<claim>"` confirms a claim against the vault: returns
  `VERIFIED` (verbatim match), `PARTIAL` (real keyword coverage, not verbatim),
  or `UNVERIFIED` (no vault support), with CI-wireable exit codes 0/1/2. Makes
  the `[V]` honor-system tag machine-checkable.

### Changed
- **Dense ONNX semantic retrieval is now the default experience.** HoardCore keeps
  its single-file, no-PyTorch/no-GPU, easy-setup ethos while making dense
  retrieval the standard path; the sparse FNV-1a hash remains only as an
  automatic fallback when `fastembed` is unavailable. README, config comments,
  and `Makefile` updated to drop the previous "zero-dependency" framing.
- `hoardcore.toml` documents `embeddings.mode` (default `dense`), `dense_model`,
  `conf_high_abs`, `conf_low_abs`.

### Fixed
- **Retrieval-confidence bands now actually discriminate.** The previous
  implementation tagged hits `high`/`medium`/`low` by their score *ratio to the
  top hit* — but RRF scores cluster tightly, so broad/weak queries still read as
  all-`high` (bottom hit ≈ 0.9× top). Confidence now uses a combination of
  (a) whether a hit matched **both** the FTS5 keyword list and the vector list,
  and (b) the **absolute** fused score (`conf_high_abs` / `conf_low_abs`),
  calibrated against the observed RRF scale (strong result sets top out near
  0.032; weak vector-only sets near 0.016). Specific queries now score `high`;
  vague/off-topic queries score `medium`/`low`.

## HoardCore v0.4.0

### Changed
- **Repositioned: HoardCore is a research toolkit and memory protocol for AI
  agents — not an agent harness.** The tool provides the `DISCOVER → INGEST →
  RECALL → EMIT` loop, hybrid retrieval, and provenance tagging, but it does not
  host an LLM or manage context; that is the job of an agent harness (e.g.,
  OpenCode, Claude Code, or any other), which hosts the agent that reads
  `skill.md` and executes HoardCore via its CLI. Removed all "agent harness"
  / "OpenCode harness" phrasing across `README.md`, `AGENTS.md`, `skill.md`,
  `pyproject.toml`, `hoardcore.py`, and `Makefile`, replacing it with "research
  toolkit for AI agents," "agent-driven research layer," and "protocol your
  agent follows." OpenCode is now described as one example of a harness, not the
  only one. Technical details unchanged.

## HoardCore v0.3.1

### Fixed
- **`research` lost the Source Links / Citations block (and could raise).** The
  citation block was written via `f.write(...)` *after* the `with open(...)`
  block had closed the file, so every grounding-context file was missing its
  source-links section and the tail of `research` could raise
  `ValueError: I/O operation on closed file`. Moved the write inside the block.
  Added a regression test (`test_research_emits_citations_block`).

### Changed
- **Dropped the "offline / key-free / no API key / no torch" branding.** HoardCore
  is a web-touching harness (DuckDuckGo/Mojeek discovery, Cloudflare-aware
  fetch) and may be driven against cloud APIs, so the marketing language claimed
  more than the tool does. Updated `README.md`, `skill.md`, `AGENTS.md`,
  `Makefile`, `pyproject.toml`, and `hoardcore.py` docstrings/comments. Kept the
  technically-true "retrieval needs no ML model / no embeddings model" facts.

## HoardCore v0.3.0

### Rebrand: HoardCore-RAG (HCRAG) → HoardCore
- Renamed from **HoardCore-RAG** to **HoardCore** — an *Agent Harness for
  Retrieval & Deep Research*, not a RAG library. The HCRAG acronym is retired;
  the harness is now branded simply **HoardCore** everywhere.
- Branding updated across `README.md` (fully rewritten in a template format,
  Design Decisions section removed), `skill.md`, `AGENTS.md`,
  `Makefile`, `hoardcore.toml`, `pyproject.toml` (package `name = "hoardcore"`,
  v0.3.0), the CLI banner, and the module docstring.
- Added `CHANGELOG` release discipline: **v0.3.0** marks the rebrand and is
  shipped as a git tag + GitHub release.

## HoardCore v0.2.2

### Fixed
- **Sitemap crawler was effectively dead.** In `parse_sitemap` the `<loc>` XML
  extraction sat *after* a `return []` inside the non-200 branch, so a live
  sitemap that responded 200 fell through and returned `None` — crashing
  `discover_urls` with `TypeError` and silently degrading `--action crawl` to a
  single scrape. Rewrote it with a namespace-aware `_extract_locs()` (lxml,
  regex fallback) plus dedupe.
- **`scrape` returned an empty result on a cache hit.** `_scrape_single` now
  serves the already-vaulted chunks via the new `VaultManager.get_chunks_for_url()`
  instead of an empty list.
- **Full-vault O(n) scan on every CLI run.** `backfill_vectors()` now short-
  circuits with a cheap count-equality check when nothing is missing.
- Unrecognized CLI flags are now warned about instead of silently ignored.
- Stale `v0.1` version strings removed; the CLI banner and config template now
  use a module-level `__version__`.

### Quality
- New `tests/test_crawler.py` suite (sitemap, robots, discovery — no network
  I/O) plus cache-hit and backfill regression tests. Suite is now **37 tests**.

## HoardCore v0.2.1

### Changed
- DeepResearch is now the **default research mode**. The bounded Hardcore
  Research Loop (with `[V]`/`[E]`/`[H]` provenance and adversarial audit)
  triggers on any open-ended research request; the former `autoresearch`
  trigger word is redundant and may be omitted. Feature renamed `autoresearch`
  → **DeepResearch** (depth presets are now `research`, `research deep`,
  `research exhaustive`, and the `x N` cap).

## HoardCore v0.2.0

### Added
- Autoresearch ("Hardcore Research Loop"): a bounded agent-research trigger in
  `skill.md` with provenance-tagged `[V]`/`[E]`/`[H]` grounding, adversarial
  audit, termination conditions (saturation, source quota, diminishing returns,
  pass budget, user interrupt), and depth presets (`standard`/`deep`/`exhaustive`)
  with conversational deepening ("go deeper" / "that's enough").
- PDF OCR fallback: scanned / image-only PDF pages are auto-OCRed when
  `rapidocr_onnxruntime` is installed (pip-only, local ONNX, no system deps).
  Embedded-text pages are still extracted by PyMuPDF (unchanged); only pages
  with no extractable text get OCR'd, and metadata reports
  `parser: pymupdf+ocr` plus an `ocr_pages` count. Degrades gracefully to a
  `(ocr: no text extracted)` note when the OCR engine is unavailable.
  Optional extra: `pip install .[ocr]`. Config key `parsers.enable_pdf_ocr`
  (default `true`).

### Fixed
- `research` action now honors the CLI `--strategy` flag (e.g.
  `--strategy aggressive`) for its `DISCOVER -> INGEST` step. Previously the
  strategy was silently ignored and the config default was used, so
  `research --strategy aggressive` still fetched with the `balanced` chain.

## HoardCore v0.1.0

### Added
- Single-file ingestion engine (`hoardcore.py`): scrape, crawl, search, discover,
  and the agentic `research` action (`DISCOVER -> INGEST -> RECALL -> EMIT`).
- Persistent SQLite vault (FTS5 + lexical vectors) with hybrid RRF retrieval and
  safe empty/punctuation-only query handling.
- Key-free web discovery (DuckDuckGo HTML with Mojeek fallback) through the
  resilient fetch chain (aiohttp -> curl_cffi -> optional FlareSolverr).
- Semantic chunking, junk-filtering, and DB-hygiene context manager
  (commit / rollback / close).
- Provenance-tagged artifacts (`[V]`/`[E]`/`[H]`) with path-traversal-safe
  `write_artifact()`.
- Agent integration: `AGENTS.md` trigger + `skill.md` operating manual,
  tested against the OpenCode harness.
- License: MIT.

### Quality
- pytest suite (21 tests): vault, network/fetch chain, junk detection.
- CI via GitHub Actions (lint with `ruff`, tests on Python 3.11 & 3.12).