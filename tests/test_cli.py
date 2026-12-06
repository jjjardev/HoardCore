"""CLI smoke tests for the argparse entrypoint (E9): run the real process and
assert parsing + exit-code behavior, catching flag-typo regressions like the
old silent `--recal` ignore (D3)."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import hoardcore as hc  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
MODULE = REPO / "hoardcore.py"


def _run(*args, cwd=None):
    return subprocess.run(
        [sys.executable, str(MODULE), *args],
        capture_output=True, text=True, timeout=120,
        cwd=cwd or str(REPO),
    )


def _isolated_toml(tmp_path, extra: str = ""):
    """Write a sparse, temp-rooted hoardcore.toml so a CLI subprocess builds
    its engine against an isolated vault instead of the repo's (dense-mode,
    network-capable) config."""
    (tmp_path / "hoardcore.toml").write_text(
        f"[storage]\nroot_dir = '{tmp_path / 'data'}'\n\n"
        "[embeddings]\nenabled = true\nmode = 'sparse'\ndim = 64\n"
        "hybrid_search = true\n\n"
        "[network]\ndefault_strategy = 'fast'\nenable_preflight = false\n\n"
        f"{extra}",
        encoding="utf-8",
    )
    return str(tmp_path)


def test_cli_help_exits_zero():
    """`--help` must print usage and exit 0 (argparse)."""
    res = _run("--help")
    assert res.returncode == 0
    assert "--action" in res.stdout
    assert "--vault" in res.stdout


def test_cli_rejects_unknown_flag():
    """A typo like `--recal` must be rejected loudly instead of silently
    ignored, so a mis-typed recall count can't quietly change behavior."""
    res = _run("_", "--recal", "5")
    assert res.returncode != 0
    assert "usage" in (res.stderr + res.stdout).lower()


def test_cli_verify_requires_claim(tmp_path):
    """`--action verify` without --claim must exit 2 with a clear message.
    Runs in an isolated temp root so the (dense, network-enabled) repo config
    is never loaded into the subprocess engine."""
    cwd = _isolated_toml(tmp_path)
    res = _run("_", "--action", "verify", cwd=cwd)
    assert res.returncode == 2
    assert "--claim" in (res.stdout + res.stderr)


def test_cli_research_requires_query(tmp_path):
    """`--action research` without --query must exit 2, not run a bare loop."""
    cwd = _isolated_toml(tmp_path)
    res = _run("_", "--action", "research", cwd=cwd)
    assert res.returncode == 2


def test_cli_check_creates_vault_and_passes(tmp_path, monkeypatch):
    """End-to-end: `--action check` must open a fresh vault (in a temp root)
    and verify it cleanly. Uses an isolated config root via env-free override
    by pointing the storage at a temp dir through a one-shot TOML in cwd."""
    (tmp_path / "hoardcore.toml").write_text(
        f"[storage]\nroot_dir = '{tmp_path / 'data'}'\n\n"
        "[embeddings]\nenabled = true\nmode = 'sparse'\ndim = 64\n"
        "hybrid_search = true\n",
        encoding="utf-8",
    )
    env = dict(os.environ)
    env["HC_POOL_SIZE"] = "2"
    res = subprocess.run(
        [sys.executable, str(MODULE), "_", "--action", "check"],
        capture_output=True, text=True, timeout=120,
        cwd=str(tmp_path), env=env,
    )
    assert res.returncode == 0, res.stderr
    assert (tmp_path / "data" / "vault.db").exists()


def test_cli_stats_action_reports_vault_counts(tmp_path):
    """`--action stats` on a fresh vault exits 0 and prints a source count."""
    (tmp_path / "hoardcore.toml").write_text(
        f"[storage]\nroot_dir = '{tmp_path / 'data'}'\n\n"
        "[embeddings]\nenabled = true\nmode = 'sparse'\ndim = 64\n",
        encoding="utf-8",
    )
    res = subprocess.run(
        [sys.executable, str(MODULE), "_", "--action", "stats"],
        capture_output=True, text=True, timeout=120,
        cwd=str(tmp_path),
    )
    assert res.returncode == 0, res.stderr
    assert "Sources:" in res.stdout


def test_cli_verify_hint_flag_errors_without_claim(tmp_path):
    """`--hint` still requires --claim (exit 2), not a silent no-op."""
    cwd = _isolated_toml(tmp_path)
    res = _run("_", "--action", "verify", "--hint", cwd=cwd)
    assert res.returncode == 2
    assert "--claim" in (res.stdout + res.stderr)


def test_cli_verify_unverified_exits_2(tmp_path):
    """The CI-wireable verify contract: an unsupported claim must exit 2
    (UNVERIFIED) from the CLI, not 0."""
    cwd = _isolated_toml(tmp_path)
    res = _run("_", "--action", "verify",
               "--claim", "absolutely absent gibberish xyzzy", cwd=cwd)
    assert res.returncode == 2
    assert "VERIFY: UNVERIFIED" in res.stdout


def test_cli_verify_claim_list_conflict_rejected(tmp_path):
    """improving_hoardcore.md #2: --claim-list is mutually exclusive with
    --claim/--claim-file (CLI contract error, not a silent merge)."""
    cwd = _isolated_toml(tmp_path)
    claims = tmp_path / "claims.txt"
    claims.write_text("some claim\n", encoding="utf-8")
    res = _run("_", "--action", "verify", "--claim-list", str(claims),
               "--claim", "other", cwd=cwd)
    assert res.returncode == 2
    assert "cannot be combined" in (res.stdout + res.stderr)


def test_cli_verify_claim_list_empty_file_exits_2(tmp_path):
    """A --claim-list containing only blanks/comments is a usage error (exit 2),
    not a silently empty (all-passing) batch."""
    cwd = _isolated_toml(tmp_path)
    claims = tmp_path / "claims.txt"
    claims.write_text("# only a comment\n\n", encoding="utf-8")
    res = _run("_", "--action", "verify", "--claim-list", str(claims), cwd=cwd)
    assert res.returncode == 2
    assert "no claims" in (res.stdout + res.stderr)


def test_cli_verify_claim_list_reports_aggregate_accuracy(tmp_path, make_chunk):
    """improving_hoardcore.md #2: batch verify must print a per-claim verdict
    table plus an aggregate citation-accuracy %, and exit with the worst
    verdict (any unverified -> 2)."""
    import hoardcore as hc
    cwd_s = _isolated_toml(tmp_path)  # root_dir = tmp_path/'data'
    cfg = hc.ConfigManager(str(tmp_path / "hoardcore.toml"))
    hc_obj = hc.HoardCore.__new__(hc.HoardCore)
    hc_obj.config = cfg
    hc_obj.vault = hc.VaultManager(cfg)
    hc_obj.vault.index_document(
        "https://coffee.test/1",
        [make_chunk("The Philippines has a coffee trade deficit of 13 million "
                    "dollars in 2022", url="https://coffee.test/1")],
        {})
    claims = tmp_path / "claims.txt"
    claims.write_text(
        "# batch audit\n"
        "The Philippines has a coffee trade deficit of 13 million dollars in 2022\n"
        "absolutely absent gibberish xyzzy\n",
        encoding="utf-8",
    )
    res = _run("_", "--action", "verify", "--claim-list", str(claims), cwd=cwd_s)
    assert res.returncode == 2  # worst verdict wins: one UNVERIFIED
    assert "VERIFIED" in res.stdout
    assert "UNVERIFIED" in res.stdout
    assert "citation accuracy: 1/2 = 50.0%" in res.stdout


def test_cli_scrape_ssrf_blocked_exits_2_without_traceback(tmp_path):
    """S3: an SSRF-refused target must exit 2 with a clean message and no
    Python traceback (the refusal used to crash main())."""
    cwd = _isolated_toml(tmp_path, "[network]\nssrf_protection = true\n")
    res = _run("https://127.0.0.1/x", "--action", "scrape", cwd=cwd)
    assert res.returncode == 2
    assert "Traceback" not in res.stderr
    assert "SSRF" in (res.stdout + res.stderr)


def test_cli_unexpected_exception_exits_2_no_traceback(tmp_path, monkeypatch):
    """An unexpected exception inside an action must exit 2 with a clean
    message and no raw traceback on stderr (the CLI contract)."""
    import asyncio

    import hoardcore as hc
    from tests.conftest import TempConfig

    cfg = TempConfig(str(tmp_path))
    monkeypatch.setattr(hc, "ConfigManager", lambda: cfg)

    class _Boom:
        def __init__(self, *a, **k):
            pass

        config = type("C", (), {"_config": {}})()

        def organize_artifacts_by_day(self):
            return []

    monkeypatch.setattr(hc, "HoardCore", _Boom)
    with pytest.raises(SystemExit) as ei:
        asyncio.run(hc.main(
            ["_", "--action", "scrape", "https://example.test/x"]))
    assert ei.value.code == 2



def test_module_level_citation_list_is_exported():
    """skill.md documents hoardcore.citation_list(urls); it must exist as a
    top-level module function (was AttributeError before the fix)."""
    import hoardcore as hc
    urls = ["https://a.example/1", "https://b.example/2"]
    block = hc.citation_list(urls)
    assert "## Source Links / Citations" in block
    assert "[#1] https://a.example/1" in block
    assert "[#2] https://b.example/2" in block


def test_cli_parallel_flag_parses_on_off():
    """--parallel / --no-parallel must be accepted (BooleanOptionalAction) and
    yield True / False / None (unset), so a caller can force or force-off the
    threaded ingest pipeline independently of config indexer.parallel."""
    import hoardcore as hc
    parser = hc._build_parser()
    assert parser.parse_args(["_", "--parallel"]).parallel is True
    assert parser.parse_args(["_", "--no-parallel"]).parallel is False
    assert parser.parse_args(["_"]).parallel is None


def test_cli_parallel_flag_runs_check(tmp_path):
    """--parallel must be accepted end-to-end through main() without error.
    `check` doesn't ingest (parallel is a no-op there), but it proves the flag
    parses and reaches the engine config override cleanly."""
    cwd = _isolated_toml(tmp_path)
    res = _run("_", "--action", "check", "--parallel", cwd=cwd)
    assert res.returncode == 0, res.stderr
    res = _run("_", "--action", "check", "--no-parallel", cwd=cwd)
    assert res.returncode == 0, res.stderr


# --- audit CLI exit codes ------------------------------------------------


def _audit_fixture(tmp_path, make_chunk):
    """Isolated vault seeded with one verbatim chunk + artifact paths."""
    import hoardcore as hc
    cwd_s = _isolated_toml(tmp_path)
    cfg = hc.ConfigManager(str(tmp_path / "hoardcore.toml"))
    hc_obj = hc.HoardCore.__new__(hc.HoardCore)
    hc_obj.config = cfg
    hc_obj.vault = hc.VaultManager(cfg)
    url = "https://coffee.test/audit-1"
    claim = ("The Philippines has a coffee trade deficit of 13 million "
             "dollars in 2022")
    hc_obj.vault.index_document(url, [make_chunk(claim, url=url)], {})
    quotes = {"v": f'X says "{claim}" [V#1]',
              "p": 'X says "verifiably absent nonsense xyzzy" [V#1]'}
    for kind, body in quotes.items():
        (tmp_path / f"art_{kind}.md").write_text(body + "\n"
            "\n## Source Links / Citations\n"
            f"[#1] {url} — {url}\n", encoding="utf-8")
    return cwd_s, quotes


def test_cli_audit_requires_artifact(tmp_path):
    """`--action audit` without --artifact must exit 2 with a clear message."""
    cwd = _isolated_toml(tmp_path)
    res = _run("_", "--action", "audit", cwd=cwd)
    assert res.returncode == 2
    assert "--artifact" in (res.stdout + res.stderr)


def test_cli_audit_missing_artifact_file_exits_2(tmp_path):
    """A nonexistent --artifact path must exit 2, not raise."""
    cwd = _isolated_toml(tmp_path)
    res = _run("_", "--action", "audit",
               "--artifact", str(tmp_path / "nope.md"), cwd=cwd)
    assert res.returncode == 2
    assert "not found" in (res.stdout + res.stderr)


def test_cli_audit_verified_artifact_exits_0(tmp_path, make_chunk):
    """A fully-verified artifact (verbatim quote, mapped, ingested) exits 0."""
    import hoardcore as hc  # noqa: F401
    cwd, quotes = _audit_fixture(tmp_path, make_chunk)
    res = _run("_", "--action", "audit",
               "--artifact", str(tmp_path / "art_v.md"), cwd=cwd)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "VERIFIED" in res.stdout
    assert "100.0%" in res.stdout


def test_cli_audit_unverified_artifact_exits_2(tmp_path, make_chunk):
    """An artifact whose claims don't verify exits 2 (0% accuracy)."""
    cwd, quotes = _audit_fixture(tmp_path, make_chunk)
    res = _run("_", "--action", "audit",
               "--artifact", str(tmp_path / "art_p.md"), cwd=cwd)
    assert res.returncode == 2
    assert "UNVERIFIED" in res.stdout
    assert "0.0%" in res.stdout


def test_cli_audit_unmapped_source_exits_2(tmp_path, make_chunk):
    """A [V#N] with no Source Link entry exits 2 with the mapping warning."""
    import hoardcore as hc  # noqa: F401
    cwd, quotes = _audit_fixture(tmp_path, make_chunk)
    unmapped = (tmp_path / "art_unmap.md")
    unmapped.write_text(
        ('X says "The Philippines has a coffee trade deficit of 13 million '
         'dollars in 2022" [V#9]\n\n## Source Links / Citations\n'
         "[#1] https://coffee.test/audit-1 — https://coffee.test/audit-1\n"),
        encoding="utf-8")
    res = _run("_", "--action", "audit",
               "--artifact", str(unmapped), cwd=cwd)
    assert res.returncode == 2
    assert "Source-link mapping MISSING" in res.stdout
    assert "[V#9]" in res.stdout          # readable tag in the message
    assert "'],[V#" not in res.stdout     # no mangled separator


def _local_toml(tmp_path, extra: str = ""):
    """A temp-rooted config with an isolated local_inputs dir for --action local."""
    inputs = tmp_path / "inputs"
    inputs.mkdir(exist_ok=True)
    (tmp_path / "hoardcore.toml").write_text(
        f"[storage]\nroot_dir = '{tmp_path / 'data'}'\n"
        f"local_dir = '{inputs}'\n\n"
        "[embeddings]\nenabled = true\nmode = 'sparse'\ndim = 64\n"
        "hybrid_search = true\n\n"
        "[network]\ndefault_strategy = 'fast'\nenable_preflight = false\n\n"
        f"{extra}",
        encoding="utf-8")
    return str(tmp_path), inputs


def test_cli_local_ingest_list_skip_and_search(tmp_path):
    """`--action local` end-to-end through the real CLI: list, ingest, content-
    hash skip on re-run, and search over the vaulted local file."""
    cwd, inputs = _local_toml(tmp_path)
    (inputs / "note.txt").write_text("pomegranate yields doubled this season",
                                     encoding="utf-8")
    res = _run("_", "--action", "local", "--list", cwd=cwd)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "note.txt" in res.stdout

    res = _run("_", "--action", "local", cwd=cwd)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "Ingested 1 chunks" in res.stdout

    res = _run("_", "--action", "local", cwd=cwd)
    assert "Ingested 0 chunks" in res.stdout  # content-hash skip

    res = _run("_", "--action", "search", "--query", "pomegranate", cwd=cwd)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "local://local/note.txt" in res.stdout


def test_cli_cross_vault_search_and_verify(tmp_path):
    """`--vault a,b` through the real CLI: ingest into each vault, then a
    cross-vault search and a verify fold (verified with both, unverified with
    the vault that lacks the claim)."""
    cwd, inputs = _local_toml(tmp_path)
    (inputs / "a.txt").write_text("pineapple harvest records for bohol",
                                  encoding="utf-8")
    assert _run("_", "--action", "local", "--vault", "va", cwd=cwd).returncode == 0
    (inputs / "a.txt").unlink()
    (inputs / "b.txt").write_text("orange blossom honey from visayas",
                                  encoding="utf-8")
    assert _run("_", "--action", "local", "--vault", "vb", cwd=cwd).returncode == 0

    res = _run("_", "--action", "search", "--query", "pineapple honey",
               "--vault", "va,vb", cwd=cwd)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "'vault': 'va'" in res.stdout or "vault va" in res.stdout

    # Claim held only in va: verifies across va,vb, fails on vb alone.
    claim = "pineapple harvest records for bohol"
    res = _run("_", "--action", "verify", "--claim", claim,
               "--vault", "va,vb", cwd=cwd)
    assert res.returncode == 0, res.stdout + res.stderr
    res = _run("_", "--action", "verify", "--claim", claim,
               "--vault", "vb", cwd=cwd)
    assert res.returncode == 2, res.stdout + res.stderr


def test_ingest_ledger_reports_skips(tmp_path, capsys, monkeypatch):
    """The CLI surfaces a per-URL ledger so junk skips / failures are visible
    instead of hiding behind a lone 'Returned N chunks' line."""
    import asyncio

    from tests.conftest import TempConfig
    hc_inst = hc.HoardCore.__new__(hc.HoardCore)
    cfg = TempConfig(str(tmp_path))
    hc_inst.config = cfg
    hc_inst.bus = hc.EventBus()
    hc_inst.last_ingest_report = None
    hc_inst.vault = hc.VaultManager(cfg, None, event_bus=hc_inst.bus)
    hc_inst.vaults = [hc_inst.vault]

    async def fake_process(url, strategy, force_refresh, extra_meta=None):
        if "junk" in url:
            return ([], {"junk": True, "junk_reason": "transport_error"})
        return ([hc.Chunk(text="real content here", metadata={
            "header_path": "", "source": url})],
            {"quality_score": 1.0, "parser_used": "test"})

    monkeypatch.setattr(hc_inst, "_process_document", fake_process)
    out = asyncio.run(hc_inst.fetch("_", action="ingest", urls=[
        "https://ok.test/1", "https://bad.test/junk"]))
    assert any("real content" in c["text"] for c in out)
    report = hc_inst.last_ingest_report
    assert report["summary"] == {"ingested": 1, "cached": 0,
                                 "skipped_junk": 1, "failed": 0}
    assert report["urls"]["https://bad.test/junk"]["status"] == "skipped_junk"


def test_ingest_retry_sweep_recovers_transient_failures(tmp_path, monkeypatch):
    """A URL that fails once (network fault) gets exactly one retry inside the
    same batch; junk verdicts are never retried."""
    import asyncio

    from tests.conftest import TempConfig
    hc_inst = hc.HoardCore.__new__(hc.HoardCore)
    cfg = TempConfig(str(tmp_path))
    hc_inst.config = cfg
    hc_inst.bus = hc.EventBus()
    hc_inst.last_ingest_report = None
    hc_inst.vault = hc.VaultManager(cfg, None, event_bus=hc_inst.bus)
    hc_inst.vaults = [hc_inst.vault]

    attempts: dict[str, int] = {"flaky": 0}

    async def fake_process(url, strategy, force_refresh, extra_meta=None):
        if "flaky" in url:
            attempts["flaky"] += 1
            if attempts["flaky"] == 1:
                return ([], {"error": True, "junk_reason": "FETCH_FAILED"})
            return ([hc.Chunk(text="recovered content", metadata={
                "header_path": "", "source": url})],
                {"quality_score": 1.0, "parser_used": "test"})
        if "junk" in url:
            return ([], {"junk": True, "junk_reason": "transport_error"})
        return ([hc.Chunk(text="normal", metadata={
            "header_path": "", "source": url})],
            {"quality_score": 1.0, "parser_used": "test"})

    monkeypatch.setattr(hc_inst, "_process_document", fake_process)
    out = asyncio.run(hc_inst.fetch("_", action="ingest", urls=[
        "https://ok.test/1", "https://flaky.test/x", "https://bad.test/junk"]))
    assert any("recovered content" in c["text"] for c in out)
    ledger = hc_inst.last_ingest_report["urls"]
    assert ledger["https://flaky.test/x"]["status"] == "ingested"
    assert ledger["https://flaky.test/x"].get("retried") is True
    assert attempts["flaky"] == 2
    # Junk verdict must not be retried.
    assert ledger["https://bad.test/junk"]["status"] == "skipped_junk"


# --- Friendly action-first CLI (no '_' placeholder) -------------------------

def test_cli_no_args_prints_quickstart():
    res = _run()
    assert res.returncode == 0
    assert "quick start" in res.stdout.lower() or "start here" in res.stdout.lower()
    assert "hoardcore stats" in res.stdout


def test_cli_unknown_command_suggests_close_action():
    res = _run("serach")
    assert res.returncode == 2
    assert "did you mean 'search'" in (res.stdout + res.stderr)


def test_cli_short_form_stats_matches_legacy(tmp_path):
    cwd = _isolated_toml(tmp_path)
    short = _run("stats", "--json", cwd=cwd)
    legacy = _run("_", "--action", "stats", "--json", cwd=cwd)
    assert short.returncode == 0, short.stderr
    # db_bytes changes as SQLite allocates pages between runs; compare the
    # semantic stats only (the point is that both forms dispatch identically).
    def stable(out):
        return [{k: v for k, v in s.items() if k != "db_bytes"}
                for s in json.loads(out)]
    assert stable(short.stdout) == stable(legacy.stdout)


def test_cli_short_form_search_passes_query(tmp_path):
    cwd = _isolated_toml(tmp_path)
    res = _run("search", "coffee trade", "--json", cwd=cwd)
    assert res.returncode == 0, res.stderr
    assert json.loads(res.stdout)["action"] == "search"


def test_cli_search_without_query_is_usage_error(tmp_path):
    cwd = _isolated_toml(tmp_path)
    res = _run("search", cwd=cwd)
    assert res.returncode == 2
    assert "--query" in (res.stdout + res.stderr)


def test_cli_ingest_without_urls_is_usage_error(tmp_path):
    cwd = _isolated_toml(tmp_path)
    res = _run("ingest", cwd=cwd)
    assert res.returncode == 2
    assert "--urls" in (res.stdout + res.stderr)


def test_cli_short_form_verify_passes_claim(tmp_path):
    cwd = _isolated_toml(tmp_path)
    res = _run("verify", "absolutely absent gibberish xyzzy", "--json", cwd=cwd)
    assert res.returncode == 2  # UNVERIFIED is a real verdict, not a usage error
    payload = json.loads(res.stdout)
    assert payload["claim"] == "absolutely absent gibberish xyzzy"


def test_cli_audit_rejects_claim_in_wrong_source(tmp_path, make_chunk):
    """A claim verified in vault A but cited to source B must fail the gate."""
    import hoardcore as hc  # noqa: F401
    cwd_s = _isolated_toml(tmp_path)
    cfg = hc.ConfigManager(str(tmp_path / "hoardcore.toml"))
    obj = hc.HoardCore.__new__(hc.HoardCore)
    obj.config = cfg
    obj.vault = hc.VaultManager(cfg)
    obj.vaults = [obj.vault]
    claim = "The coffee trade deficit was 13 million dollars in 2022"
    good = "https://coffee.test/audit-good"
    bad = "https://coffee.test/audit-bad"
    obj.vault.index_document(good, [make_chunk(claim, url=good)], {})
    obj.vault.index_document(bad, [make_chunk("unrelated boilerplate content", url=bad)], {})
    art = tmp_path / "art_wrong_source.md"
    art.write_text(f'X says "{claim}" [V#1]\n\n'
                   f'## Source Links / Citations\n[#1] {bad} — {bad}\n',
                   encoding="utf-8")
    res = _run("_", "--action", "audit", "--artifact", str(art), cwd=cwd_s)
    assert res.returncode == 2
    assert "not in cited source" in res.stdout


# --- Fix-round exit-code + --json honesty tests -----------------------------

def _local_server_toml(tmp_path):
    """Isolated config with SSRF off, for tests against a localhost server."""
    (tmp_path / "hoardcore.toml").write_text(
        f"[storage]\nroot_dir = '{tmp_path / 'data'}'\n"
        "artifacts_dir = 'artifacts'\n\n"
        "[embeddings]\nenabled=true\nmode='sparse'\ndim=64\nhybrid_search=true\n\n"
        "[network]\ndefault_strategy='fast'\nenable_preflight=false\n"
        "ssrf_protection=false\n",
        encoding="utf-8")
    return str(tmp_path)


def _serve_once():
    """Localhost server: /ok serves a real page, everything else 404s."""
    import http.server
    import threading

    class _H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/ok":
                body = (b"<html><head><title>Ok</title></head><body>"
                        b"<h1>Alpha page</h1><p>alpha beta gamma delta "
                        b"epsilon zeta eta theta iota kappa lambda mu nu xi "
                        b"omicron pi rho sigma tau upsilon phi chi psi omega "
                        b"with enough prose to be real content here.</p>"
                        b"</body></html>")
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                body = b"not found"
                self.send_response(404)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def test_cli_scrape_junk_exits_1_and_ok_exits_0(tmp_path):
    cwd = _local_server_toml(tmp_path)
    srv, base = _serve_once()
    try:
        ok = _run(base + "/ok", "--action", "scrape", "--strategy", "fast",
                  cwd=cwd)
        assert ok.returncode == 0, ok.stdout + ok.stderr
        bad = _run(base + "/missing", "--action", "scrape",
                   "--strategy", "fast", cwd=cwd)
        # Nothing retrievable (404 junk) must fail, not "✅ Done" exit 0.
        assert bad.returncode == 1, bad.stdout + bad.stderr
    finally:
        srv.shutdown()


def test_cli_mixed_ingest_partial_success_exits_0(tmp_path):
    cwd = _local_server_toml(tmp_path)
    srv, base = _serve_once()
    try:
        res = _run("_", "--action", "ingest", "--strategy", "fast",
                   "--urls", f"{base}/ok,{base}/missing", cwd=cwd)
        # Documented contract: 0 when at least one source was ingested.
        assert res.returncode == 0, res.stdout + res.stderr
        assert "ingested 1" in res.stdout
    finally:
        srv.shutdown()


def test_cli_batch_ssrf_refusal_exits_2(tmp_path):
    """An SSRF refusal inside a --urls batch is a hard error (2), not a
    generic per-URL failure (1). Preflight + a cookie config makes the
    fetcher raise SSRF_BLOCKED deterministically, no network involved."""
    (tmp_path / "hoardcore.toml").write_text(
        f"[storage]\nroot_dir = '{tmp_path / 'data'}'\n\n"
        "[embeddings]\nenabled=true\nmode='sparse'\ndim=64\n"
        "hybrid_search=true\n\n"
        "[network]\ndefault_strategy='fast'\nenable_preflight=true\n"
        "ssrf_protection=true\n\n"
        "[auth]\ncookie_string = 'cf_clearance=testtoken'\n",
        encoding="utf-8")
    res = _run("_", "--action", "ingest", "--strategy", "fast",
               "--urls", "http://127.0.0.1:9/secret", cwd=str(tmp_path))
    assert res.returncode == 2, res.stdout + res.stderr


def test_cli_audit_zero_claims_exits_2(tmp_path):
    """A tagless artifact must not pass vacuously (0/0 = 0.0% + all ✓)."""
    cwd = _isolated_toml(tmp_path)
    art = tmp_path / "artifacts" / "probe.md"
    art.parent.mkdir()
    art.write_text("# Probe\n\nPlain prose with no citation tags at all.\n",
                   encoding="utf-8")
    res = _run("_", "--action", "audit", "--artifact", "artifacts/probe.md",
               cwd=cwd)
    assert res.returncode == 2, res.stdout + res.stderr
    assert "vacuous" in res.stderr


def test_cli_lint_flat_artifact_is_not_moved(tmp_path):
    """Read-only actions must not reorganize artifacts: linting a flat
    artifact by path finds it where it was given (previously the file was
    moved to a day folder first and lint reported 'not found')."""
    cwd = _isolated_toml(tmp_path)
    art = tmp_path / "artifacts" / "probe.md"
    art.parent.mkdir()
    art.write_text("# Probe\n\nPlain prose with no citation tags at all.\n",
                   encoding="utf-8")
    res = _run("_", "--action", "lint", "--artifact", "artifacts/probe.md",
               cwd=cwd)
    assert res.returncode == 0, res.stdout + res.stderr
    assert art.exists()


def test_cli_research_and_check_json_stdout_is_pure(tmp_path):
    cwd = _isolated_toml(tmp_path)
    res = _run("_", "--action", "research", "--query", "unanswerable xyzzy",
               "--discover", "0", "--recall", "3", "--json", cwd=cwd)
    payload = json.loads(res.stdout)  # raises if stdout carries progress text
    assert payload["action"] == "research" and payload["written"] is False
    assert res.returncode == 1

    res = _run("_", "--action", "check", "--json", cwd=cwd)
    payload = json.loads(res.stdout)
    assert payload["ok"] is True
    assert res.returncode == 0


def test_cli_lint_json(tmp_path):
    cwd = _isolated_toml(tmp_path)
    art = tmp_path / "probe.md"
    art.write_text("# Probe\n\nPlain prose.\n", encoding="utf-8")
    res = _run("_", "--action", "lint", "--artifact", str(art), "--json",
               cwd=cwd)
    assert res.returncode == 0, res.stdout + res.stderr
    payload = json.loads(res.stdout)
    assert payload["counts"]["error"] == 0


def test_cli_audit_zero_claims_json_emits_document(tmp_path):
    """Under --json the vacuous-pass refusal is still one JSON document on
    stdout (agent consumers must never face a prose-only error path)."""
    cwd = _isolated_toml(tmp_path)
    art = tmp_path / "artifacts" / "probe.md"
    art.parent.mkdir()
    art.write_text("# Probe\n\nPlain prose with no citation tags at all.\n",
                   encoding="utf-8")
    res = _run("_", "--action", "audit", "--artifact", "artifacts/probe.md",
               "--json", cwd=cwd)
    assert res.returncode == 2, res.stdout + res.stderr
    payload = json.loads(res.stdout)
    assert payload["action"] == "audit"
    assert payload["total"] == 0
    assert "vacuous" in payload["error"]


def test_cli_audit_missing_artifact_json(tmp_path):
    cwd = _isolated_toml(tmp_path)
    res = _run("_", "--action", "audit", "--artifact", "nope.md", "--json",
               cwd=cwd)
    assert res.returncode == 2
    payload = json.loads(res.stdout)
    assert payload["action"] == "audit"
    assert "not found" in payload["error"]


def test_cli_verify_missing_claim_json(tmp_path):
    """Usage errors under --json are JSON documents too, not stderr prose."""
    cwd = _isolated_toml(tmp_path)
    res = _run("_", "--action", "verify", "--json", cwd=cwd)
    assert res.returncode == 2
    payload = json.loads(res.stdout)
    assert payload["action"] == "verify"
    assert "--claim" in payload["error"]


def test_cli_unknown_flag_json(tmp_path):
    cwd = _isolated_toml(tmp_path)
    res = _run("_", "--action", "verify", "--json", "--recal", "5", cwd=cwd)
    assert res.returncode == 2
    payload = json.loads(res.stdout)
    assert payload["action"] == "verify"
    assert payload["exit"] == 2
