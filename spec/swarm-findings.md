# Swarm Findings (non-normative)

Read-only audit swarm at baseline `c86f367` (v0.18.1). Findings are adjudicated in
`spec/decisions.md`; `fix` / `defer` below are the auditors' initial verdicts,
not automatic approvals. Every finding is checked against the pinned gate set
before a fix is accepted.

## code-structure

| id | class | author | gate | evidence | decision | finding | suggested fix |
|---|---|---|---|---|---|---|---|
| CS1 | Omission | code-structure | grep audit (section-banner/TOC check) | hoardcore.py:2,63,205,212,576,5909,6017,9296 | fix | No module TOC; fractional section numbers, duplicate `9.` banner, mixed `# ---` / `# ===` styles | Add section index; renumber sequentially; unify banners |
| CS2 | Hygiene | code-structure | grep audit | hoardcore.py:479,949,1228,1623,2161,3491,4784,5177,6204,6653,7977,8558,8621,9715 | fix | ~45 opaque historical review tags and version "wired" annotations | Strip ticket/version prefixes, keep rationale |
| CS3 | Hygiene | code-structure | grep audit | hoardcore.py:1442,3488,5731,7985,7988,8225,8830,10090,10561 | fix | Inline changelog narratives ("used to", "previously") | State current invariant |
| CS4 | Complexity | code-structure | tests + ruff | hoardcore.py:3138-3445 | defer | `_search_hybrid` is 308 lines mixing seven concerns | Split into stage helpers |
| CS5 | Complexity | code-structure | tests + ruff | hoardcore.py:7409-7707 | defer | `_write_dossier` combines path resolution and eight emitters | Extract path + section renderers |
| CS6 | Complexity | code-structure | tests + ruff | hoardcore.py:10414,10581,10601,10292 | defer | CLI dispatch split incoherently across `_main_impl` and `_action_fetch` (deferred by D11) | Explicit dispatch dict + preludes |
| CS7 | Complexity | code-structure | tests + ruff | hoardcore.py:1426-1654 | defer | `_init_db` mixes PRAGMAs, migration, DDL, versioning | Extract DDL/migration helpers |
| CS8 | Duplication | code-structure | tests + ruff | hoardcore.py:1933,1982,2179 | fix | Identical `chunk_vectors` executemany repeated 3x | Add `_write_vector_rows` helper |
| CS9 | Duplication | code-structure | tests + ruff | hoardcore.py:3203,3335 | fix | Same `fetched_at` query duplicated in both hybrid paths | Extract `_fetched_at_by_url` |
| CS10 | Duplication | code-structure | tests + ruff | hoardcore.py:1445,1476 | fix | Full `CREATE TABLE documents` DDL duplicated | Single `_DOCUMENTS_DDL` constant |
| CS11 | Duplication | code-structure | tests + ruff | hoardcore.py:10011-10203 | fix | Exit-code expression duplicated in JSON/prose branches | Centralize `_verdict_exit` / `_counts_exit` |
| CS12 | Duplication | code-structure | tests + ruff | hoardcore.py:5454,5488 | fix | Hardened lxml XMLParser setup duplicated | Share `_parse_sitemap_xml` |
| CS13 | Duplication | code-structure | tests + ruff | hoardcore.py:5746,5757 | fix | Identical retry/log/sleep blocks in `_fetch_with_backoff` | Collapse to one `except Exception` |
| CS14 | Inconsistency | code-structure | grep audit | hoardcore.py:9296,9300,8843,8952,9173 | fix | `_summarize_ingest_ledger` banner placement creates forward reference | Move to orchestrator section |
| CS15 | Hygiene | code-structure | ruff + pyright | hoardcore.py:28,55,9640,2801,4699,4700,3518,4693,5928 | fix | Unused unpacks, missing return annotations, redundant `difflib` import (NOTE: `difflib` IS used at L9640) | Prefix unused unpacks, add annotations; keep `import difflib` |

## skill-contract

| id | class | author | gate | evidence | decision | finding | suggested fix |
|---|---|---|---|---|---|---|---|
| SK1 | Drift | skill-contract | hoardcore.py --help; contract tests | skill.md:3,31,101,137 vs hoardcore.py:6620-6624,6682-6693,7709-7728 | fix | Depth presets presented as engine features; no preset parser | Label as agent-side conventions using real flags |
| SK2 | Inconsistency | skill-contract | contract tests | skill.md:3 vs 27,103-104 | fix | Frontmatter says every investigation runs the loop; Standard Mode says mechanical ops bypass | Qualify frontmatter |
| SK3 | Structure | skill-contract | --skill-section output-contract | skill.md:93 vs hoardcore.py:9677-9710 | fix | `# <title>` inside fence parsed as H1, truncating slice | Replace with non-heading line |
| SK4 | Structure | skill-contract | contract tests; GFM | skill.md:186-189 | fix | `solve` table row broken across physical lines | Single-line cells or prose below table |
| SK5 | Duplication | skill-contract | structural read | skill.md:64,68-98,163,244 | fix | Output contract stated 4x with divergent wording; stale `(new)` | One normative section + pointers |
| SK6 | Duplication | skill-contract | grep tail/head | skill.md:175,198,204,215 | defer | "Never pipe through tail/head" repeated 4x | State once and reference |
| SK7 | Duplication | skill-contract | grep [V]/exit 2 | skill.md:44,56,164,198,215,250,252 | defer | Provenance/zero-[V]/not_in_source rules repeated | Centralize + cross-reference |
| SK8 | Structure | skill-contract | paragraph word-count | skill.md:23,175,261,198,215,24 | fix | Six paragraphs >100 words, two >200 (adopted by D12/D29 as SHOULD) | Split item 10 and L175 into bullets |
| SK9 | Coverage | skill-contract | contract tests | skill.md:269 vs tests/test_skill_contract.py:141-411 | fix | Claims every promise is executably re-asserted (~17 tested) | Soften wording or add tests |
| SK10 | Coverage | skill-contract | contract tests | tests/test_skill_contract.py:75-89 | fix | Loose config-key check with ad-hoc exceptions | Tighten config-key assertion |
| SK11 | Coverage | skill-contract | contract tests; --help | tests/test_skill_contract.py:68 vs hoardcore.py:9746,9827 | fix | Exclusion set hides real CLI flags `--parallel`, `--strict` | Reduce to `--cov-fail-under` |
| SK12 | Drift | skill-contract | contract tests | skill.md:217 vs hoardcore.py:8416-8426 | fix | Links-heading rule described as "exactly" though regex accepts variants (D12) | Describe actual acceptance set |
| SK13 | Drift | skill-contract | --help | skill.md:175,196 vs hoardcore.py:9781-9785,10276-10290 | fix | `--json` list omits `export` (D12/DC6) | Note export's native JSONL |
| SK14 | Structure | skill-contract | structural heading read | skill.md:68,150-151,170-171,255-256 | fix | Output contract nested under DeepResearch; API detail amid workflow; Capabilities/When to Use overlap (D12) | Promote/split/merge sections |
| SK15 | Drift | skill-contract | --help; contract tests | skill.md:175 vs hoardcore.py:1339-1350,9590-9664 | fix | `_` called "Common"; vault path hardcoded | Say `_` only for legacy form; `<storage.root_dir>/NAME/` |

## docs-coherence

| id | class | author | gate | evidence | decision | finding | suggested fix |
|---|---|---|---|---|---|---|---|
| DC1 | Drift | docs-coherence | version markers agree | hoardcore.toml:1 vs pyproject:7, README:5, CHANGELOG:6 | fix | Config header says v0.10.2 | Update header in place to v0.18.1; preserve local overrides (D25) |
| DC2 | Inconsistency | docs-coherence | config defaults | hoardcore.toml:15,46-48 vs hoardcore.py:284,339 | fix | "Off by default" contradicts `parallel = true`; local `solver.enabled = true` unmarked | Fix stale comments in place and mark `solver.enabled=true` as a local override; do NOT regenerate from DEFAULT_CONFIG (D25) |
| DC3 | Inconsistency | docs-coherence | Makefile target input | Makefile:5,28-30 | fix | `make discover` runs a placeholder live query | Add `QUERY ?=` + fail fast |
| DC4 | StaleRef | docs-coherence | Makefile header vs recipes | Makefile:3-7,15-22,32-34,65-70 | fix | Header misdescribes install/test/clean | Rewrite header; clean `.ruff_cache` |
| DC5 | Duplication | docs-coherence | CI gates execute once | ci.yml:4-6,10-34 vs release.yml:20-44 | fix | Tag push runs identical test matrix twice | Narrow ci.yml tag trigger; add bench to release |
| DC6 | Inconsistency | docs-coherence | --json stdout contract | README:267 vs skill.md:175 vs hoardcore.py:9517,9778-9785 | fix | Three-way mismatch on export/--json | Limit single-JSON claim, align help |
| DC7 | Inconsistency | docs-coherence | invocation convention | README:92,145,224 vs AGENTS.md:46,51 vs skill.md:175 | fix | Canonical vs legacy form labelled inconsistently | One convention per audience |
| DC8 | Inconsistency | docs-coherence | loop naming | AGENTS.md:6, README:39,135,177, skill.md:29,31 | fix | Loop name and one-pass vs multi-pass semantics drift | Define loop once; `research` = one pass |
| DC9 | Structure | docs-coherence | README Contents/hierarchy | README:9-23,119,135-153 | fix | Loop spec nested under Output contract, absent from Contents | Split `### Hardcore Research Loop` |
| DC10 | Drift | docs-coherence | README flags/config tables | README:248-269,294-311 vs hoardcore.py:9488,9817,465-469 | fix | Missing `--config`, `verify --recall`, `[verify]` section | Add rows |
| DC11 | Inconsistency | docs-coherence | FlareSolverr image | README:63,366 vs deploy/docker-compose.flaresolverr.yml:19 | fix | Two different images recommended | Standardize on compose file |
| DC12 | StaleRef | docs-coherence | tool diagnostics | tools/check_flaresolverr.py:80-81 vs README:175 | fix | "only built-in discovery engine" stale (DDG + Bing) | Reword warning |
| DC13 | Inconsistency | docs-coherence | make check = CI parity | Makefile:56-58, README:355, ci.yml:14-34 | fix | Python matrix and extras differ | Soften wording or align CI |
| DC14 | Inconsistency | docs-coherence | version gate description | README:359 vs tools/check_version.py:53-57 | defer | Tag equality only runs under GITHUB_REF on tags | Clarify README |
| DC15 | StaleRef | docs-coherence | README examples | README:100-101 vs test_skill_contract.py:127-134 | defer | Hardcoded month-old artifact path | Use schematic `artifacts/YYYY-MM-DD/` |

## tests-hygiene

| id | class | author | gate | evidence | decision | finding | suggested fix |
|---|---|---|---|---|---|---|---|
| TH1 | Isolation | tests-hygiene | pytest | tests/test_last_mile.py:189, test_crawl_recall_robustness.py:43, test_security_hardening.py:21-25 | fix | Unguarded global `validate_url_target` monkeypatch leaks | conftest fixture |
| TH2 | Isolation | tests-hygiene | pytest | tests/test_embeddings_cache.py:45-81 | fix | `_engine()` mutates real `~/custom_models` and cache dir | autouse HOME fixture |
| TH3 | Duplication | tests-hygiene | pytest | tests/conftest.py:12-15 + 10 modules | fix | `ConfigManager` monkeypatch + `_scraper` helpers + temp-TOML templates repeated | Centralize fixtures in conftest |
| TH4 | Duplication | tests-hygiene | pytest | tests/test_solver_lifecycle.py:23-60, test_last_mile.py:129-202, test_fix_round.py:392-404 | fix | Solver/aiohttp doubles reimplemented 3x | Move canonical doubles to conftest |
| TH5 | Duplication | tests-hygiene | pytest | 36 sites across 10 modules | defer | Manual `HoardCore.__new__` wiring | Add `make_core` factory incrementally |
| TH6 | Hygiene | tests-hygiene | pytest | 12 `tempfile.mkdtemp()` calls | fix | Temp vault dirs leak | Use `tmp_path` |
| TH7 | Structure | tests-hygiene | pytest | 27 modules named by audit round | defer | Event-named test modules split by subsystem | Group by subsystem + regression index |
| TH8 | Hygiene | tests-hygiene | pytest | timing assertions, 4 s sleep, global random.seed | fix | Flaky/order-sensitive tests | Deterministic budgets / local RNG |
| TH9 | Hygiene | tests-hygiene | pytest | prose substring assertions | fix | Brittle literal-prose checks | Replace with behavioral assertions EXCEPT D20's six pinned phrases and their `in SKILL` assertions (D28) |
| TH10 | Isolation | tests-hygiene | pytest | real DNS in CLI test; ambient env/cwd | fix | Network/env dependence | Stub DNS, pin cwd/env |
| TH11 | Structure | tests-hygiene | pytest | stale roadmap/version anchors | defer | Historical context mixed with live contract | Strip roadmap refs |
| TH12 | Coverage | tests-hygiene | pytest | optional-dep skips | defer | Coverage varies by installed extras | Centralized skip markers |

## code-correctness

| id | class | author | gate | evidence | decision | finding | suggested fix |
|---|---|---|---|---|---|---|---|
| CC1 | Security | code-correctness | save_binary=true stubbed refused fetch | hoardcore.py:8618-8619,8635,8646,8704 | fix | Refused responses persisted to binaries/ before refusal gate | Move save_binary after status/truncated/junk checks |
| CC2 | Bug | code-correctness | in-memory NFKC full-width chunk | hoardcore.py:7963-8014,695-698 | fix | Verify candidate prefilter misses NFKC-equivalent stored text | Add width-folded candidate probe |
| CC3 | Bug | code-correctness | `_normalize_argv` flag-first positional | hoardcore.py:9658-9664,9600-9602 | fix | Action-first positional value dropped when flags precede it | Walk rest skipping recognized flag+value pairs |
| CC4 | Robustness | code-correctness | interleaved `_destroy_solver_session` | hoardcore.py:4290-4304,4164-4174 | fix | Shared preferred sid/url globals not concurrency-safe | Pass preferred_url/owner explicitly |
| CC5 | Robustness | code-correctness | failed destroy of `_prev` with occupied pending slot | hoardcore.py:4344-4350 | fix | Pending destroy silently lost on cancelled create | Store pending destroys as list/queue |
| CC6 | Robustness | code-correctness | owner HTTP 500 to session-scoped request | hoardcore.py:4189-4195,4467-4483 | fix | HTTP error status conflated with transport unreachability | Return explicit error-status dict from `_solver_cmd` |
| CC7 | Bug | code-correctness | 80 matches, limit=100, fts_fast_path=false, top_k=0 | hoardcore.py:3154,3175-3177 | fix | FTS candidate pool capped at search_limit*3 (60) | `fts_pool = max(limit, int(search_limit * 3))` |
| CC8 | Security | code-correctness | `--vault ..` / `.` | hoardcore.py:1340-1351,10530-10531 | fix | Empty sanitized name redirects to default vault | Raise/refuse when not safe |
| CC9 | Bug | code-correctness | unhandled exception with `--json` | hoardcore.py:9905-9910 | fix | Unhandled exception emits prose-only stderr | Emit one JSON error doc on stdout under `--json` |
| CC10 | Bug | code-correctness | `solve.entity_anchor_min=0` | hoardcore.py:6858,6857,6859 | fix | `or 1` coerces explicit 0 to 1 | Explicit `None` check (also `front_overlap_min`) |
| CC11 | Bug | code-correctness | backticks before `[E]`/`[V#1]` in lint strict | hoardcore.py:8359,8368-8372,8398-8402 | fix | Offset mismatch between stripped and raw text | Mask backticked spans in raw coordinates |
| CC12 | Robustness | code-correctness | `migrate_page_size(8192)` | hoardcore.py:2482,2438 | fix | ConnectionPool keeps old page_size after migration | Pass target, update `self.page_size` |
| CC13 | Security | code-correctness | solver endpoint 307/308 to external host | hoardcore.py:4186-4188,4455-4461 | fix | aiohttp default redirects may forward cookie-bearing payload (promoted by D26) | `allow_redirects=False` or explicit allowlist |
