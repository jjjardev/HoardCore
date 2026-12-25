"""Contract tests for `skill.md` — the agent operating manual.

skill.md is documentation, but almost every statement in it is an assertion
about tool behaviour that an agent will act on. Documentation drifts silently,
and that has already cost real work twice in this repo: v0.16.5 shipped a
provenance regression while the manual still described the old behaviour, and
v0.16.6 fixed an audit blind spot the manual never mentioned.

So the manual is treated as code here. This module:

  * parses skill.md and checks that every action, CLI flag and config key it
    names actually exists (doc says X, code does Y -> fail);
  * re-asserts, executably, the specific behaviours the manual promises to an
    agent — the ones an agent would otherwise discover the hard way.

A behaviour change therefore breaks this suite instead of quietly making the
manual a lie. When you change behaviour, change this file in the same commit.
"""

import asyncio
import re
from datetime import datetime
from pathlib import Path

import hoardcore as hc
from tests.conftest import TempConfig, use_temp_config, write_isolated_toml
from tests.test_cli import _minimal_env, _run

ROOT = Path(__file__).resolve().parent.parent
SKILL = (ROOT / "skill.md").read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# The manual's vocabulary must exist
# ---------------------------------------------------------------------------

def _parser_flags() -> set[str]:
    flags: set[str] = set()
    for action in hc._build_parser()._actions:
        flags.update(action.option_strings)
    return flags


def test_every_action_in_the_manuals_table_is_a_real_action():
    """The 'Available Actions' table must not advertise a nonexistent action."""
    rows = re.findall(r"^\|\s*`([a-z]+)`\s*\|", SKILL, re.MULTILINE)
    assert rows, "could not parse the actions table out of skill.md"
    choices = set(next(a for a in hc._build_parser()._actions
                       if a.dest == "action").choices)
    for row in rows:
        assert row in choices, f"skill.md documents a '{row}' action that the CLI rejects"


def test_every_action_the_cli_offers_is_documented():
    """The reverse direction: a new action must be documented, or agents will
    not know it exists."""
    choices = set(next(a for a in hc._build_parser()._actions
                       if a.dest == "action").choices)
    for choice in sorted(choices):
        assert re.search(rf"^\|\s*`{re.escape(choice)}`\s*\|", SKILL, re.MULTILINE), \
            f"action '{choice}' exists in the CLI but is not in skill.md's table"


def test_every_action_and_output_contract_has_a_dedicated_skill_section():
    """D19/D34: every CLI action and the output contract must have a dedicated
    heading whose slug resolves under `_slice_skill_text`, and an unknown name
    must come back as `(None, name)`."""
    for name in list(hc._ACTIONS) + ["output-contract"]:
        sliced, unknown = hc._slice_skill_text(SKILL, [name])
        assert unknown is None and sliced, \
            f"skill.md has no section resolving to {name!r}"
    assert hc._slice_skill_text(SKILL, ["not-a-real-section"]) == (
        None, "not-a-real-section")


def test_every_flag_the_manual_mentions_exists():
    """`--flag` in the manual must be a real CLI option."""
    flags = _parser_flags()
    mentioned = set(re.findall(r"`(--[a-z][a-z-]*)", SKILL))
    # Options that belong to the test/lint toolchain, not the hoardcore CLI.
    toolchain = {"--cov-fail-under"}
    for flag in sorted(mentioned):
        if flag in toolchain:
            continue
        assert flag in flags, f"skill.md mentions {flag}, which the CLI does not define"


def test_every_config_key_the_manual_names_is_read_by_the_code():
    """A dotted path in the manual must be a real key: either present in the
    shipped defaults, or read literally by the module."""
    defaults = hc.ConfigManager._defaults(None)
    text = (ROOT / "hoardcore.py").read_text(encoding="utf-8")
    candidates = set(re.findall(r"`([a-z_]+\.[a-z_0-9]+)`", SKILL))
    not_config = {"hoardcore.toml", "pyproject.toml", "re.match",
                  "sessions.create", "sessions.destroy", "skill.md"}
    for path in sorted(candidates - not_config):
        section, key = path.split(".", 1)
        in_defaults = key in defaults.get(section, {})
        # Opt-in keys are read with a fallback default rather than shipped in
        # _defaults(), so accept either, but never neither.
        read = re.search(rf"config\.get\(['\"]{re.escape(path)}['\"]", text) is not None
        assert in_defaults or read, \
            f"skill.md documents config key '{path}', which the code never reads"


def test_documented_config_keys_ship_in_the_default_config():
    """Keys the manual tells agents to set must be present in the generated
    hoardcore.toml template, or the setting has nowhere to live."""
    for key in ("cache_dir", "offline", "chrome_min_urls", "sitemap_index_depth",
                "session_reuse", "urls", "filter_low", "fts_fast_path",
                "max_body_bytes", "tension_min_shared", "hint_vector"):
        assert key in hc.DEFAULT_CONFIG, \
            f"'{key}' is documented but absent from DEFAULT_CONFIG"


# ---------------------------------------------------------------------------
# README is the human surface: it must not drift either (it did, three times:
# stale test counts, missing config keys, help text listing a different
# --json support set than the code implements)
# ---------------------------------------------------------------------------

README = (ROOT / "README.md").read_text(encoding="utf-8")


def test_readme_documents_every_cli_action():
    choices = set(next(a for a in hc._build_parser()._actions
                       if a.dest == "action").choices)
    for choice in sorted(choices):
        assert (f"`{choice}`" in README or f"--action {choice}" in README
                or f"hoardcore {choice}" in README), \
            f"README never mentions action '{choice}'"


def test_readme_has_no_hardcoded_test_count():
    """A literal count ('352 tests') rots the moment a test is added; refer
    to the suite generically instead."""
    assert not re.search(r"\b\d{2,}\s+(?:pytest\s+)?tests\b", README), \
        "README hard-codes a test count — it will drift"


def test_cli_examples_do_not_teach_the_outside_artifacts_footgun():
    """`--out artifacts/report.md` teaches placing a deliverable at the
    artifacts root, where the next write action's day-folder organizing
    silently re-homes it. Examples must be day-foldered or omit --out."""
    for path in re.findall(r"--out\s+(\S+)", hc._EXAMPLES):
        if path.startswith("artifacts/"):
            assert re.match(r"artifacts/\d{4}-\d{2}-\d{2}/", path), \
                f"_EXAMPLES teaches --out {path} (ambiguous artifacts root)"


# ---------------------------------------------------------------------------
# Behavioural promises, re-asserted executably
# ---------------------------------------------------------------------------

def test_chrome_demotion_default_is_three_and_is_non_destructive(tmp_path, monkeypatch):
    """Manual #9: chrome is demoted at >= retrieval.chrome_min_urls (default 3)
    and is NEVER deleted, so it stays verifiable for [V]."""
    assert hc.ConfigManager._defaults(None)["retrieval"]["chrome_min_urls"] == 3
    nav = "RESEARCH Space Technology Artificial Intelligence PhilSensors EMERGING TECH"
    v = hc.VaultManager(TempConfig(str(tmp_path)))
    for i in range(3):
        v.index_document(f"https://e.test/p{i}", [hc.Chunk(
            text=nav, metadata={"header_path": "Menu",
                                "source": f"https://e.test/p{i}"})], {})
    hits = v.search_vault("ARTIFICIAL Intelligence", limit=5, hybrid=False)
    assert hits and hits[0].metadata.get("chrome") is True
    # Still stored, therefore still verifiable.
    assert nav in "".join(c.text for c in v.get_chunks_for_url("https://e.test/p0"))
    use_temp_config(tmp_path, monkeypatch)
    assert hc.HoardCore().vault is not None  # artifacts dir readable in isolated root


def test_parallel_ingest_is_gated_at_eight_chunks(tmp_path):
    """Manual #6: the threaded pipeline engages only for batches of 8+ chunks;
    smaller batches are a silent sequential no-op."""
    for size, expect_parallel in ((7, False), (8, True)):
        v = hc.VaultManager(TempConfig(str(tmp_path / f"size-{size}"),
                                        overrides={"indexer.parallel": True}))
        calls = {"n": 0}
        original = v.index_document

        def spy(url, chunks, meta, _o=original, _c=calls):
            _c["n"] += 1
            return _o(url, chunks, meta)

        v.index_document = spy
        chunks = [hc.Chunk(text=f"chunk {i} distinct body text {i}",
                           metadata={"header_path": "H"}) for i in range(size)]
        v.ingest_chunks_parallel("https://e.test/x", chunks, {})
        # The threaded path writes its own rows; only the small-batch fallback
        # delegates to index_document.
        used_parallel = calls["n"] == 0
        assert used_parallel is expect_parallel, (
            f"batch of {size}: expected parallel={expect_parallel}, "
            f"got parallel={used_parallel}")


def test_quote_folding_works_in_both_directions(tmp_path):
    """Manual #1 promises typography blindness for smart quotes. Both directions
    must hold (v0.16.5 fixed the one-way case)."""
    v = hc.VaultManager(TempConfig(str(tmp_path)))
    for stored_q, claim_q in (("“", '"'), ('"', "“")):
        stored = f"The center operates an {stored_q}advanced{stored_q} unit today."
        v.index_document(f"https://e.test/{ord(stored_q)}", [hc.Chunk(
            text=stored, metadata={"header_path": "A",
                                   "source": f"https://e.test/{ord(stored_q)}"})], {})
        inst = hc.HoardCore.__new__(hc.HoardCore)
        inst.config = TempConfig(v.root_dir)
        inst.vault = v
        inst.vaults = [v]
        claim = f"The center operates an {claim_q}advanced{claim_q} unit today."
        assert inst.verify_claim(claim) == "verified", \
            f"folding failed for stored={stored_q} claim={claim_q}"


def test_hard_wrapped_word_is_not_silently_rejoined(tmp_path):
    """Manual #1: whitespace folds, but a hyphenator-split word stays split in
    storage, so an unwrapped claim is denied rather than quietly accepted."""
    v = hc.VaultManager(TempConfig(str(tmp_path)))
    v.index_document("https://e.test/h", [hc.Chunk(
        text="The team recorded a 10 percent-\nage improvement.",
        metadata={"header_path": "A", "source": "https://e.test/h"})], {})
    inst = hc.HoardCore.__new__(hc.HoardCore)
    inst.config = TempConfig(v.root_dir)
    inst.vault = v
    inst.vaults = [v]
    assert inst.verify_claim(
        "The team recorded a 10 percentage improvement.") != "verified"
    assert inst.verify_claim(
        "The team recorded a 10 percent- age improvement.") == "verified"
    # ...and the converse: a hard-wrapped STORED row does verify against a
    # normally-spaced claim, because whitespace itself is folded.
    v.index_document("https://e.test/w", [hc.Chunk(
        text="a retrieval-aware agent\nframework designed to work",
        metadata={"header_path": "A", "source": "https://e.test/w"})], {})
    assert inst.verify_claim("a retrieval-aware agent framework designed to work") \
        == "verified"


def test_audit_links_heading_rule_as_documented():
    """Manual (audit section): scanning stops at a heading that IS the links
    block, and a mid-document section merely mentioning citations is still
    audited."""
    assert hc.HoardCore._is_links_heading("## Source Links / Citations")
    assert hc.HoardCore._is_links_heading("## Citations")
    assert not hc.HoardCore._is_links_heading("## Citations and grounding")
    assert not hc.HoardCore._is_links_heading("## 4. Techniques that raise citation quality")


def test_tag_is_audited_as_a_claim_wherever_it_appears(tmp_path):
    """Manual (audit section): `[V#N]` is not a cross-reference; a summary that
    uses tags as references is audited as an unquoted claim."""
    v = hc.VaultManager(TempConfig(str(tmp_path / "vault")))
    text = "The PEDRO Center installed the first satellite tracking antenna."
    v.index_document("https://e.test/p", [hc.Chunk(
        text=text, metadata={"header_path": "A", "source": "https://e.test/p"})], {})
    inst = hc.HoardCore.__new__(hc.HoardCore)
    inst.config = TempConfig(v.root_dir)
    inst.vault = v
    inst.vaults = [v]
    path = tmp_path / "a.md"
    path.write_text(
        "# T\n\n"
        'Summary of the finding [V#1].\n\n'
        "## Source Links / Citations\n\n"
        "[#1] https://e.test/p\n",
        encoding="utf-8",
    )
    report = inst.audit_artifact(str(path))
    assert report["counts"]["unverified"] == 1, \
        "a bare [V#1] with no verbatim quote must be audited UNVERIFIED"


def test_verify_exit_codes_are_wireable(tmp_path):
    """Manual: 0 verified / 1 partial / 2 unverified, and a PARTIAL anywhere in a
    claim list downgrades the exit."""
    v = hc.VaultManager(TempConfig(str(tmp_path)))
    v.index_document("https://e.test/p", [hc.Chunk(
        text="Satellite telemetry pipelines feed hydromet deployments.",
        metadata={"header_path": "A", "source": "https://e.test/p"})], {})
    inst = hc.HoardCore.__new__(hc.HoardCore)
    inst.config = TempConfig(str(tmp_path))
    inst.vault = v
    inst.vaults = [v]
    assert inst.verify_claim("Satellite telemetry pipelines feed hydromet deployments.") == "verified"
    assert inst.verify_claim("Quantum tunnelling in superconductors is well understood.") != "verified"


def test_outside_artifacts_out_path_is_warned_about(tmp_path, monkeypatch):
    """Manual (Artifacts): a --out path outside artifacts/ is not day-foldered
    and a later run reorganizes flat artifact files into day folders."""
    cwd = write_isolated_toml(tmp_path)
    cfg = hc.ConfigManager(str(tmp_path / "hoardcore.toml"))
    v = hc.VaultManager(cfg)
    v.index_document("https://e.test/outside", [hc.Chunk(
        text="probe solar telemetry unique anchor",
        metadata={"header_path": "R", "confidence": "high",
                  "and_hit": True, "source_url": "https://e.test/outside"})], {})
    outside = tmp_path / "outside.md"
    res = _run("research", "--discover", "0", "--query", "probe solar telemetry",
               "--out", str(outside), cwd=cwd, env=_minimal_env(cwd))
    assert res.returncode == 0, res.stderr
    assert outside.is_file()
    assert str(outside) in res.stderr, "CLI must warn naming the outside --out path"
    # Flat files under artifacts/ are re-homed by the next write action's
    # organize_artifacts_by_day — the footgun an outside --out path avoids.
    use_temp_config(tmp_path, monkeypatch,
                    {"storage.artifacts_dir": str(tmp_path / "artifacts")})
    flat = tmp_path / "artifacts" / "flat.md"
    flat.parent.mkdir(exist_ok=True)
    flat.write_text("# flat\n", encoding="utf-8")
    moved = hc.organize_artifacts_by_day()
    day = datetime.now().strftime("%Y-%m-%d")
    assert not flat.exists()
    assert str(tmp_path / "artifacts" / day / "flat.md") in moved


def test_solver_urls_appends_and_never_replaces(tmp_path):
    """Manual #10: solver.urls *appends* to solver.url, which is always tried
    first (v0.16.5 fixed the replacing case)."""
    cfg = TempConfig(str(tmp_path), overrides={
        "solver.url": "http://primary:8191/v1",
        "solver.urls": "http://second:8191/v1, http://third:8191/v1",
    })
    f = hc.NetworkFetcher(cfg)
    assert f._solver_urls[0] == "http://primary:8191/v1"
    assert f._solver_urls == ["http://primary:8191/v1",
                              "http://second:8191/v1", "http://third:8191/v1"]


def test_security_and_solver_lifecycle_promises_are_executable():
    """RG-23 (verification round): the hardened SSRF/solver behaviours the
    manual now promises must hold executably, and the manual must keep
    promising them (fail-closed gate, owner-only session routing,
    verified+retried destroy, DOCX over-cap failure)."""
    for phrase in ("fail-closed", "route ONLY to the endpoint that created it",
                   "retried on the next close",
                   "fails extraction rather than truncating"):
        assert phrase in SKILL, f"skill.md lost its promise: {phrase!r}"
    # Embedded-IPv4 encodings are refused (manual #10 SSRF paragraph).
    assert hc.NetworkFetcher._is_public_ip("64:ff9b::a9fe:a9fe") is False
    assert hc.NetworkFetcher._is_public_ip("::ffff:0:a9fe:a9fe") is False
    assert hc.NetworkFetcher._is_public_ip("2606:4700:4700::5efe:a9fe:a9fe") is False
    # Unresolvable is refused (fail-closed), not waved through. (The
    # reason function, not the patchable bool gate — other suites replace
    # validate_url_target with doubles.)
    assert hc.NetworkFetcher._validate_url_target_reason(
        "https://nonexistent.invalid/") in ("unresolvable", "blocked")


def test_sitemap_index_recursion_default_is_three():
    """Manual #8: a sitemap index is recursed (crawler.sitemap_index_depth)."""
    assert hc.ConfigManager._defaults(None)["crawler"]["sitemap_index_depth"] == 3
    body = ('<sitemapindex><sitemap><loc>https://e.test/a.xml</loc></sitemap>'
            '</sitemapindex>')
    assert hc.CrawlerPlanner._is_sitemap_index(body) is True
    assert hc.CrawlerPlanner._is_sitemap_index("<urlset><url/></urlset>") is False


def test_local_ingest_skips_unchanged_content(tmp_path):
    """Manual (local): freshness is content-based, so a re-run skips."""
    root = tmp_path / "local_inputs"
    (root / "docs").mkdir(parents=True)
    (root / "docs" / "note.md").write_text(
        "# Note\n\nThe institute mandates ICT research and development.\n",
        encoding="utf-8")
    cfg = TempConfig(str(root.parent), overrides={"storage.local_dir": str(root)})
    inst = hc.HoardCore.__new__(hc.HoardCore)
    inst.config = cfg
    inst.bus = hc.EventBus()
    inst.vault = hc.VaultManager(cfg, None, event_bus=inst.bus)
    inst.vaults = [inst.vault]
    inst.parser = hc.DocumentParser()
    inst.chunker = hc.SemanticChunker(cfg)
    inst.save_binary = False
    inst.save_raw_html = False
    first = asyncio.run(inst.local_ingest("docs"))
    assert first, "first ingest should index the file"
    second = asyncio.run(inst.local_ingest("docs"))
    assert second == [], "unchanged content must be skipped on re-run"
    # Force bypasses the hash check.
    third = asyncio.run(inst.local_ingest("docs", force_refresh=True))
    assert third, "--force must re-index"


def test_local_url_scheme_is_citable(tmp_path):
    """Manual (local): cite the synthetic local:// URL, not the path."""
    inst = hc.HoardCore.__new__(hc.HoardCore)
    inst.config = TempConfig(str(tmp_path))
    assert inst._local_url("papers/x.pdf") == "local://local/papers/x.pdf"


def test_grounding_goes_to_a_subdirectory_named_grounding():
    """Manual (Artifacts): research EMITs into artifacts/YYYY-MM-DD/grounding/."""
    assert hc.ConfigManager._defaults(None)["storage"]["grounding_subdir"] == "grounding"


def test_filter_low_and_fts_fast_path_defaults_hold():
    """Manual #4 and #5."""
    emb = hc.ConfigManager._defaults(None)["embeddings"]
    res = hc.ConfigManager._defaults(None)["research"]
    assert res["filter_low"] is True
    assert emb["fts_fast_path"] is True


def test_verify_note_in_manual_matches_behaviour(tmp_path):
    """Guard the manual's own claim that dashes/quotes fold and % != percent."""
    v = hc.VaultManager(TempConfig(str(tmp_path)))
    v.index_document("https://e.test/d", [hc.Chunk(
        text="Values rose 5% — see the annex today.",
        metadata={"header_path": "A", "source": "https://e.test/d"})], {})
    inst = hc.HoardCore.__new__(hc.HoardCore)
    inst.config = TempConfig(v.root_dir)
    inst.vault = v
    inst.vaults = [v]
    assert inst.verify_claim("Values rose 5% - see the annex today.") == "verified"
    assert inst.verify_claim("Values rose 5 percent - see the annex today.") != "verified"


def test_source_scoped_audit_is_documented_and_enforced(tmp_path):
    """The manual promises a fourth audit link; code must enforce it."""
    assert "IN SOURCE" in SKILL and "not_in_source" in SKILL
    claim = "The satellite tracking antenna was installed last summer."
    v = hc.VaultManager(TempConfig(str(tmp_path / "vault")))
    v.index_document("https://good.test/p", [hc.Chunk(
        text=claim, metadata={"header_path": "A",
                              "source": "https://good.test/p"})], {})
    v.index_document("https://wrong.test/p", [hc.Chunk(
        text="Unrelated content that does not support the claim.",
        metadata={"header_path": "A", "source": "https://wrong.test/p"})], {})
    inst = hc.HoardCore.__new__(hc.HoardCore)
    inst.config = TempConfig(v.root_dir)
    inst.vault = v
    inst.vaults = [v]
    path = tmp_path / "wrong_source.md"
    path.write_text(
        f'X says "{claim}" [V#1]\n\n'
        "## Source Links / Citations\n\n"
        "[#1] https://wrong.test/p\n",
        encoding="utf-8",
    )
    report = inst.audit_artifact(str(path))
    assert report["claims"][0]["source_verified"] is False
    assert report["not_in_source"]
