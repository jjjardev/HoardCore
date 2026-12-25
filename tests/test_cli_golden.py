"""Golden CLI contract matrix (roadmap Phase 0 oracle).

Every case runs the real CLI subprocess in an isolated temp config and
asserts the agent-facing contract: exit code + stdout purity (exactly one
JSON document under --json, success AND error paths) + short/legacy form
equivalence. Later refactors (exit shim, handler extraction, normalize
changes) must keep this matrix green unchanged.
"""

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from tests.test_cli import MODULE, _isolated_toml, _minimal_env, _run


@pytest.mark.parametrize("args,code", [
    (["_","--action","stats","--json"], 0),
    (["stats","--json"], 0),
    (["_","--action","check","--json"], 0),
    (["check","--json"], 0),
    (["_","--action","verify","--json"], 2),
    (["_","--action","verify","--json","--recal","5"], 2),
    (["_","--action","audit","--artifact","nope.md","--json"], 2),
    (["_","--action","lint","--artifact","nope.md","--json"], 2),
    (["_","--action","search","--json"], 2),
])
def test_golden_json_matrix(tmp_path, args, code):
    cwd = _isolated_toml(tmp_path)
    res = _run(*args, cwd=cwd)
    assert res.returncode == code, res.stdout + res.stderr
    payload = json.loads(res.stdout)  # exactly one JSON document on stdout
    if isinstance(payload, list):
        assert code == 0  # stats list shape only on success here
    else:
        assert "action" in payload


def test_golden_help_and_aliases(tmp_path):
    cwd = _isolated_toml(tmp_path)
    for argv in (["--help"], ["help"], ["help", "search"],
                 ["search", "--help"], ["_", "--action", "search", "--help"]):
        res = _run(*argv, cwd=cwd)
        assert res.returncode == 0, (argv, res.stdout + res.stderr)
        assert res.stdout
    res = _run("search", "--help", cwd=cwd)
    assert "--query" in res.stdout
    assert "--fronts" not in res.stdout  # per-action help, not the global wall
    res = _run("solve", "--help", cwd=cwd)
    assert "--fronts" in res.stdout


def test_golden_flag_first_globals(tmp_path):
    cwd = _isolated_toml(tmp_path)
    res = _run("--json", "stats", cwd=cwd)
    assert res.returncode == 0, res.stdout + res.stderr
    assert isinstance(json.loads(res.stdout), list)


def test_golden_no_value_action_rejects_stray_positional(tmp_path):
    cwd = _isolated_toml(tmp_path)
    res = _run("stats", "extra", cwd=cwd)
    assert res.returncode == 2
    assert "Try:" in res.stderr


def test_golden_short_legacy_equivalence(tmp_path):
    cwd = _isolated_toml(tmp_path)
    short = _run("stats", "--json", cwd=cwd)
    legacy = _run("_", "--action", "stats", "--json", cwd=cwd)
    assert short.returncode == legacy.returncode == 0

    def _stable(out):
        return [{k: v for k, v in s.items() if k != "db_bytes"}
                for s in json.loads(out)]

    assert _stable(short.stdout) == _stable(legacy.stdout)


def test_skill_section_slicing(tmp_path):
    skill_text = (Path(__file__).resolve().parents[1] / "skill.md").read_text(
        encoding="utf-8")
    full = _run("--print-skill", cwd=tmp_path)
    assert full.returncode == 0
    assert full.stdout == skill_text  # whole-file output stays identical

    res = _run("--print-skill", "--skill-section", "verify", cwd=tmp_path)
    assert res.returncode == 0, res.stderr
    assert re.search(r"^#{1,6}\s+verify\b", res.stdout, re.M)
    assert not re.search(r"^#{1,6}\s+.*\bsolve\b", res.stdout, re.M)
    assert len(res.stdout) < len(full.stdout)

    bad = _run("--print-skill", "--skill-section", "nope", "--json", cwd=tmp_path)
    assert bad.returncode == 2
    assert json.loads(bad.stdout)["action"] == "print-skill"


def test_subprocess_coverage_pilot(tmp_path):
    """Subprocess coverage collection works for the CLI entry residue the
    in-process gate cannot see (cli_entry/__main__ path)."""
    pytest.importorskip("coverage")
    cwd = _isolated_toml(tmp_path)
    env = _minimal_env(cwd, COVERAGE_FILE=str(tmp_path / ".coverage"))
    res = subprocess.run(
        [sys.executable, "-m", "coverage", "run", str(MODULE),
         "_", "--action", "stats", "--json"],
        cwd=cwd, capture_output=True, text=True, timeout=180, env=env)
    assert res.returncode == 0, res.stderr
    assert isinstance(json.loads(res.stdout), list)
    rep = subprocess.run(
        [sys.executable, "-m", "coverage", "report"],
        cwd=cwd, capture_output=True, text=True, timeout=120, env=env)
    assert rep.returncode == 0, rep.stderr
    assert "hoardcore.py" in rep.stdout
