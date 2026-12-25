# HoardCore Spotless Refactor — Normative Specification

| Field | Value |
|---|---|
| Artifact | HoardCore v0.18.1 codebase, agent manual and human docs unified into one coherent structure (brownfield-fix) |
| Date | 2026-12-25 |
| Status | FROZEN (revision 7) |
| Decisions | 39 (D1 to D39), 0 OPEN |
| Completeness at draft | 100% |
| Skill version | 0.10.0 |
| Author | jjjarder |

## 0. How to Read This Spec

Written for the AI Builder implementing this refactor. The human reviewer reads it to verify intent.

- Status FROZEN means this spec is the single source of truth; implementation MUST conform or raise a spec query citing a decision number. (D1)
- Lines beginning `NOTE:` are Oracle review annotations; the Scribe enumerates every NOTE and revises; the human does not edit normative text directly. (D1)
- This is a brownfield-fix amendment pinned to the v0.18.1 baseline; no new user-visible behavior is permitted except the bounded correctness/security defect exception CC1–CC13. (D1) (D6) (D23) (D26) (D30)
- The non-normative pre-freeze abstract was presented in chat and the Oracle explicitly replied "next step please", recorded in D31 before the freeze gate. (D9) (D31)
- MUST, SHOULD, MAY follow RFC 2119. (D1)

## 1. Goals and Non-Goals

### 1.1 Goals
- G-1. Every public CLI action, flag, config key, default, exit code and documented behavior matches the implementation at v0.18.1, with CC1–CC13 defects repaired. (D3) (D23) (D26)
- G-2. `README.md`, `skill.md`, `AGENTS.md`, `Makefile`, `hoardcore.toml`, CI and `tools/` present one consistent terminology, invocation style and document hierarchy. (D3) (D7)
- G-3. `hoardcore.py` has a navigable, coherent internal structure with consistent naming, no dead code, no duplicated helpers and clean comment hygiene. (D2) (D8)
- G-4. The full pinned baseline gate set stays green, including `tests/test_skill_contract.py`, with one focused regression test per CC1–CC13 defect. (D3) (D6) (D30)

### 1.2 Non-Goals
- NG-1. Do not split `hoardcore.py` into a multi-module package. (D2)
- NG-2. Do not add or remove any CLI action, flag or config key, or change documented defaults or exit codes; restoring documented behavior and the bounded CC1–CC13 defect fixes are the explicit in-scope exception. (D1) (D23) (D26) (D30) (D33)
- NG-3. No version bump, tag or push by the agent unless the Oracle issues an explicit release override; D39 supersedes D5 for v0.18.2. (D5) (D39)
- NG-4. Do not rewrite research `artifacts/` or `CHANGELOG.md` history. (D1)
- NG-5. Do not lower coverage, lint, security or type-check thresholds. (D6)
- NG-6. Do not perform the recorded deferrals: large behavior-bearing decompositions, argv/config error-path changes beyond CC3, high-churn test reorganization, or optional-dep skip consolidation. (D11) (D16) (D18) (D27)

## 2. Data Model

- The authoritative runtime surface is the v0.18.1 `hoardcore.py` argparse parser, config defaults and exit-code paths. (D1) (D6)
- The authoritative agent manual is `skill.md`, shipped in-package via `[tool.setuptools.data-files]` and exposed by `--print-skill` / `--skill-section`; `tests/test_skill_contract.py` parses it as code. (D3)
- The authoritative human maintainer guide is `README.md`; `AGENTS.md` is the short harness entry point that points to `skill.md`. (D7)
- The pinned regression baseline is commit `c86f367` with `make check` green: ruff, bandit, pyright, 473 pytest cases at 77.06% coverage, `tools/check_version.py` OK and `tools/bench_vector.py` within its ceiling. (D6)
- `hoardcore.toml` is git-ignored local runtime config that may contain credentials; intentional local overrides are preserved and marked, not wiped by regeneration. (D25)
- The CC1–CC13 regression name mapping is recorded in `spec/cc-regressions.md`. (D30)

## 3. Normative Behavior

### 3.1 Codebase structure
- 3.1.1. `hoardcore.py` MUST remain a single Python module at the repository root with `py-modules = ["hoardcore"]` and the `hoardcore` console script entry point. (D2)
- 3.1.2. Every public function, class and constant MUST follow one consistent naming and documentation convention across the module. (D2)
- 3.1.3. Dead code, unreachable branches, commented-out code, changelog-in-comments and stale version references MUST be removed; comments explaining why, invariants and traps MUST be kept. (D8)
- 3.1.4. Identical helper logic repeated in multiple places SHOULD be unified behind one helper without changing behavior. (D2) (D10)
- 3.1.5. Large behavior-bearing decompositions (`_search_hybrid`, `_write_dossier`, CLI dispatch, `_init_db`) MUST NOT be attempted in this lane; they are recorded as deferrals. (D11)
- 3.1.6. CLI help text, `_ACTION_HELP` and config comments MUST match the implementation's effective values; `.get()` fallback literals, config precedence and documented exit mappings MUST NOT be changed by D15. (D15) (D16) (D33)
- 3.1.7. The defects CC1–CC13 MUST be fixed with a focused regression test each, mapped in `spec/cc-regressions.md`; CC3 includes flag/value recognition in `_normalize_argv` and CC13 uses `allow_redirects=False` in `_solver_cmd` and no-redirect urllib in `_solver_destroy_sync`, superseding the D24 deferral. (D23) (D24) (D26) (D27) (D30) (D38)
- 3.1.8. Local `hoardcore.toml` edits MUST update only the version header and stale comments, preserving operator overrides such as `solver.enabled = true` and `user_agent`, and MUST mark preserved overrides explicitly. (D25)

### 3.2 Documentation hierarchy
- 3.2.1. `skill.md` MUST be the single authoritative specification of agent-facing behavior, the Research Loop, the SIEGE Protocol, provenance tags and the output contract. (D3) (D7)
- 3.2.2. `README.md` MUST cover human-facing install, configuration, architecture, usage and limits without duplicating the full agent manual. (D3) (D7)
- 3.2.3. `AGENTS.md` MUST be a concise harness entry point that points to `skill.md` and the repo quick map. (D7)
- 3.2.4. Every action, CLI flag, config key and exit code named in `skill.md`, `README.md` or `AGENTS.md` MUST exist in `hoardcore.py`. (D3)
- 3.2.5. `skill.md` MUST use one top-level hierarchy with Output contract promoted to `##`, no `(new)` marker, depth presets labelled as agent-side conventions with real flag defaults, frontmatter qualified to research tasks, one normative Output Contract section with pointers elsewhere, single-line action-table rows, no fenced `#` heading that breaks `--skill-section` slicing, a dedicated heading for every one of the 15 CLI actions whose slug resolves under `_slice_skill_text`, links-heading wording matching `_LINKS_HEADING_RE`, `--json` / `export` wording matching the code, and a softened "key behavioural promises" claim; paragraphs over ~200 words SHOULD be split. (D12) (D20) (D29) (D34)
- 3.2.6. `README.md` MUST have a `### Hardcore Research Loop` entry in Contents, define "Hardcore Research Loop" once as the agent-level multi-pass protocol and `research` as one DISCOVER→INGEST→RECALL→EMIT pass, use short form as canonical, list `--config`, `verify --recall` and `[verify] hint_vector`, standardize on `deploy/docker-compose.flaresolverr.yml`, clarify local vs tag version check, and use schematic artifact paths. (D13)
- 3.2.7. Phrases pinned by existing contract tests (`fail-closed`, `route ONLY to the endpoint that created it`, `retried on the next close`, `fails extraction rather than truncating`, `IN SOURCE`, `not_in_source`) and the actions-table row format `^\|\s*`action`\s*\|` MUST be preserved in `skill.md` and enforced by their `in SKILL` assertions. (D20) (D28)

### 3.3 Coherence surfaces
- 3.3.1. `Makefile` targets, `.github/workflows/ci.yml`, `.github/workflows/release.yml`, `pyproject.toml` and `tools/check_version.py` MUST agree on the gate set and version `0.18.1`. (D5) (D6) (D14)
- 3.3.2. `hoardcore.py` `DEFAULT_CONFIG` shipped defaults MUST agree with the values documented in `README.md`; built-in `.get()` fallbacks are intentionally retained as-is per 3.1.6, and git-ignored local overrides are governed by 3.1.8. (D3) (D25) (D33)
- 3.3.3. Section headings, terminology and invocation examples MUST be consistent across `README.md`, `skill.md` and `AGENTS.md`. (D3) (D7)
- 3.3.4. Active `hoardcore.toml`, `Makefile`, CI workflows and `tools/check_flaresolverr.py` MUST be cleaned of drift and duplication without weakening gate outcomes or changing local operator overrides; the ops gate set includes least-privilege workflow permissions, `release.needs: [test, bench]`, `SHA256SUMS`, the CC-regression check and a 77% coverage floor. (D14) (D25) (D36) (D37)
- 3.3.5. High-churn test reorganizations (D18) MUST NOT be attempted in this lane. (D18)

## 4. Error-Handling Matrix

| Condition | Required behavior | Decision |
|---|---|---|
| A proposed refactor breaks any baseline test or gate | Revert or fix the refactor before advancing; never weaken the gate | (D6) |
| A doc-only statement contradicts `hoardcore.py` | Change the doc to match the runtime contract, not the code to match a stale doc; defects CC1–CC13 are the bounded code-fix exception under 3.1.7 | (D1) (D3) (D23) (D30) |
| A finding requires user-visible behavior change outside CC1–CC13 | Record it as out of scope / OPEN; do not implement it in this lane | (D1) (D30) |
| `--skill-section` cannot parse `skill.md` after restructuring | Fix the structure so every defined slug resolves and unknown names still exit 2 | (D3) (D30) |
| Pre-freeze abstract not confirmed by the Oracle | Do not freeze; show abstract and halt at the Freeze Gate (confirmation recorded in D31) | (D9) (D31) |
| Contract test checks prose substrings or hidden CLI flags | Replace with behavioral assertions and tighten flag/config-key checks, exempting D20 phrase pins | (D17) (D19) (D28) |
| A swarm finding's class has no independent gate | Fix or defer it; never auto-accept on class coverage alone, keep verdicts in sync with decisions, and honour the Supersession Index | (D21) (D22) (D29) (D32) |

## 5. Architecture

- Single-file engine `hoardcore.py` (unchanged boundary), with `skill.md` shipped as data and `tests/test_skill_contract.py` enforcing the manual as code. (D2) (D3)
- Repository surface: `AGENTS.md` → `skill.md` (agent contract) · `README.md` (human guide) · `hoardcore.toml`, `Makefile`, `pyproject.toml`, `.github/workflows/`, `tools/`, `deploy/` (operations and gates) · `tests/` (regression) · `spec/` (frozen TAM amendment and findings ledger). (D4) (D7) (D30)
- No new runtime dependencies, modules or entry points. (D2)

## 6. Locked Decisions Log

Index of all decisions; full entries live in `decisions.md`.

- D1 brownfield-fix lane, no new behavior (§0, §1.2, §2, §4, §9)
- D2 keep single-file `hoardcore.py` (§1.2, §3.1, §5)
- D3 full unified restructure of `README.md` and `skill.md` (§1.1, §2, §3.2, §4, §9)
- D4 contract trio and findings ledger live in `spec/` (§5)
- D5 no version bump or push by agent; Oracle pushes via `gh` (§1.2, §3.3)
- D6 pinned v0.18.1 `make check` baseline (§0, §1.1, §2, §4, §8)
- D7 fixed documentation hierarchy (§2, §3.2, §5, §9)
- D8 comment hygiene rule (§3.1, §9)
- D9 pre-freeze abstract confirmed (§0, §4)
- D10 code structure/duplication fixes (§3.1)
- D11 defer large behavior-bearing decompositions (§1.2, §3.1)
- D12 unified `skill.md` restructure (§3.2, §9)
- D13 unified `README.md` restructure (§3.2, §9)
- D14 docs/CI/Makefile/config drift fixes (§3.3)
- D15 runtime-surface help/comment fixes (§3.1)
- D16 defer argv-precedence/error-path changes beyond CC3 (§1.2, §3.1)
- D17 test isolation/hygiene fixes (§4)
- D18 defer high-churn test reorganization (§1.2, §3.3)
- D19 tighten skill contract tests (§4)
- D20 preserve contract-pinned phrases and table format (§3.2)
- D21 pinned gate set as verification (§4)
- D22 no auto-accepts; gate-check compliance (§4)
- D23 fix CC1–CC13 with regressions (§0, §1.1, §1.2, §3.1, §4, §7)
- D24 superseded by D26 (§3.1)
- D25 preserve local `hoardcore.toml` overrides (§2, §3.1, §3.3)
- D26 promote CC13 to fix (§0, §1.2, §3.1, §7)
- D27 fold `_valued_globals` into CC3 (§1.2, §3.1)
- D28 exempt D20 pins from TH9; exhaustive test edit scope (§3.2, §4, §7)
- D29 re-adjudicate findings; paragraph bound is SHOULD (§3.2, §4)
- D30 tighten ACs and defect exception (§0, §1.2, §2, §3.1, §4, §7)
- D31 Oracle confirmation record (§0, §4)
- D32 supersession index in `decisions.md` (§4, §7)
- D33 comment/help-only runtime-surface fixes (§1.2, §3.1, §3.3)
- D34 dedicated `skill.md` heading per action (§3.2)
- D35 AC-2 permitted test edits extended to D17/TH6/TH9 (§7)
- D36 mechanically gated 77% coverage floor (§3.3, §7)
- D37 ops/code gate set extension (§3.3, §7)
- D38 cold-sweep code and documentation polish (§3.1, §3.3, §4)
- D39 Oracle release override for v0.18.2 (§1.2)

## 7. Acceptance Criteria

- AC-1. `make check` passes, pytest collects >=485 cases (473 baseline + 13 CC regressions), coverage >=77% enforced by `--cov-fail-under=77` in Makefile/CI/release and `fail_under = 77` in `pyproject.toml` with no baseline test deleted, and `tools/check_cc_regressions.py` (wired into `make check`, CI and release) verifies 13 unique mapped node IDs matching the collected `test_cc*` set. (D6) (D23) (D26) (D30) (D36) (D37)
- AC-2. Changes to `tests/test_skill_contract.py` are limited to SK10 config-key tightening, SK11 toolchain set narrowing, the D19 slicing assertion, D17/TH6/TH9-authorized `tmp_path` conversions and behavioral assertion replacements, and one-for-one replacement of invalidated prose pins with all D20 phrases and their `in SKILL` assertions retained, with no net loss of assertions. (D28) (D30) (D35)
- AC-3. Every slug in the defined set (all `skill.md` H2/H3 heading slugs plus all 15 action names and `output-contract`) resolves under `--print-skill --skill-section NAME`, and an unknown name still exits `2` with a JSON error under `--json`. (D3) (D19) (D30)
- AC-4. `tools/check_version.py` reports `version OK: 0.18.1` with no version bump. (D5)
- AC-5. Set comparison against `c86f367` over `_ACTIONS`, argparse `option_strings` and defaults, `DEFAULT_CONFIG` keys/values, `ConfigManager._defaults()`, and shipped config defaults shows no additions or removals; the only intentional effective-value deviations are CC3 (flag-first argv), CC7 (FTS pool scaling only; `vec_pool` stays baseline), CC10 (explicit-zero anchor config), CC12 (post-migration pool page size) and CC13 (no solver redirects). Ops gates follow D37. (D1) (D2) (D23) (D26) (D30) (D33) (D37) (D38)
- AC-6. `spec/spec.md`, `spec/decisions.md` and `spec/open-questions.md` are FROZEN with 0 OPEN, `decisions.md` carries `Status: FROZEN`, and all D1–D34 are normatively cited; `verify-spec-outputs.sh spec` plus `spec-diff.py spec` pass using the TAM scripts resolved via `$TAM_SKILL_DIR/scripts/` or the installed skill directory. (D4) (D30)
- AC-7. `spec/findings.json` and `spec/swarm-findings.md` verdicts and suggested fixes match D11/D12/D25/D26/D27/D28/D29, the Supersession Index resolves every superseded clause, and `gate-check.py spec/findings.json` exits 0 (WARN on unknown classes is acceptable) with zero `auto-accept` decisions. (D22) (D29) (D32)

## 8. Performance Targets

- PT-1. `tools/bench_vector.py --vectors 20000 --max-ms 500` passes within the v0.18.1 ceiling. (D6)
- PT-2. Full `make check` completes within the baseline budget (~100 s for pytest plus gates). (D6)

## 9. Design Conventions

- DC-1. RFC 2119 modality (MUST/SHOULD/MAY) in normative documents; prose in chat summaries. (D1)
- DC-2. Short form (`hoardcore ACTION [ARG] [flags]`) is canonical in `README.md`; `_ --action` is the supported agent/script form shown in `skill.md`, `AGENTS.md` and `_EXAMPLES`. (D3) (D7) (D13)
- DC-3. Consistent terminology: "Hardcore Research Loop" for the agent-level multi-pass protocol, "SIEGE Protocol" for `solve`, "vault" for SQLite storage, "artifact" for deliverables in `artifacts/`. (D3) (D7)
- DC-4. Comment rule: keep why/invariants/traps; remove narration, commented-out code and changelog-in-comments. (D8)
- DC-5. Markdown headings use one hierarchy per document with no duplicate or skipped levels; `skill.md` depth presets and paragraph splitting follow D12. (D3) (D12) (D13) (D29)

## 10. Open Questions
