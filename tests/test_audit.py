"""Tests for the audit action -- the execution-provenance gate.

Covers the three-link evidence chain for every [V#N] tag in an artifact:
VERBATIM (claim verifies against the vault), MAPPED (N -> Source Link),
INGESTED (cited URL has vault chunks), plus the dedupe rule and bare-[V]
(non-mapping) path.
"""

import os

import pytest

import hoardcore as hc
from tests.conftest import TempConfig


def _make_artifact(tmp_path, name: str = "artifact.md", body: str = "") -> str:
    path = os.path.join(str(tmp_path), name)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(body)
    return path


def _build_scraper(tmp_path, monkeypatch):
    """A HoardCore whose config is isolated into tmp_path."""
    cfg = TempConfig(str(tmp_path))
    monkeypatch.setattr(hc, "ConfigManager", lambda: cfg)
    scraper = hc.HoardCore()
    return scraper


# --- fixtures with an already-ingested vault -----------------------------

_VERBATIM_CLAIM = (
    "According to Financial Models Lab, the minimum budget to launch an indoor "
    "vertical farming facility in 2026 is projected at $36 million to grow "
    "lettuce."
)
_QUOTE = "the minimum budget to launch an indoor vertical farming facility in 2026 is projected at $36 million"
_URL = "https://foodlore.test/economics-vertical-farming"


@pytest.fixture()
def scraper(tmp_path, monkeypatch):
    """HoardCore with one ingested URL whose chunk holds the verbatim claim."""
    scraper = _build_scraper(tmp_path, monkeypatch)
    scraper.vault.index_document(
        _URL,
        [hc.Chunk(text=_VERBATIM_CLAIM,
                  metadata={"header_path": "startup costs", "source": _URL})],
        {},
    )
    return scraper


def _source_links(*pairs):
    lines = ["## Source Links / Citations", ""]
    for n, url in pairs:
        lines.append(f"[#{n}] {url} — {url}")
    return "\n".join(lines)


def _quote_body(quote, n):
    """One prose line carrying a [V#N] tag whose quoted span is the claim."""
    return (f'The FoodLore report says "{quote}" [V#{n}].\n\n'
            + _source_links((n, _URL)))


# --- VERBATIM -----------------------------------------------------------------


def test_audit_verified_quote_passes_all_links(scraper, tmp_path):
    """A quoted claim that is verbatim in the vault + a Source Link + an
    ingested URL must land VERIFIED with accuracy 1.0."""
    path = _make_artifact(
        tmp_path, body=_quote_body(_QUOTE, 1))
    out = scraper.audit_artifact(path)
    assert out["total"] == 1
    c = out["claims"][0]
    assert c["verdict"] == "verified"
    assert c["quote"] is True
    assert c["n"] == "1"
    assert out["counts"] == {"verified": 1, "partial": 0, "unverified": 0}
    assert out["accuracy"] == 1.0
    assert out["unmapped"] == []
    assert out["not_ingested"] == []


def test_audit_paraphrase_is_unverified(scraper, tmp_path):
    """Paraphrased prose (not verbatim in the vault) must be UNVERIFIED even
    though it maps to a real source."""
    paraphrase = "starting a vertical farm next year reportedly needs tens of millions"
    path = _make_artifact(
        tmp_path, body=_quote_body(paraphrase, 1))
    out = scraper.audit_artifact(path)
    assert out["claims"][0]["verdict"] == "unverified"
    assert out["counts"]["unverified"] == 1
    assert out["accuracy"] == 0.0
    assert out["unmapped"] == []  # mapping still passes
    assert out["not_ingested"] == []


def test_audit_non_quoted_line_uses_whole_line(scraper, tmp_path):
    """Without a distinctive quote, the whole cleaned line is the claim; a
    line that does not even paraphrase the source stays UNVERIFIED."""
    body = ("Chopped and reworded claims like this one are not in the vault "
            f"[V#1].\n\n{_source_links((1, _URL))}")
    out = scraper.audit_artifact(_make_artifact(tmp_path, body=body))
    assert out["claims"][0]["verdict"] == "unverified"


# --- MAPPED -------------------------------------------------------------------


def test_audit_unmapped_tag_reported(scraper, tmp_path):
    """A [V#N] whose N has no Source Link entry must be reported as unmapped
    and the INGESTED check skipped."""
    body = (f'The FoodLore report says "{_QUOTE}" [V#9].\n\n'
            + _source_links((1, _URL)))
    out = scraper.audit_artifact(_make_artifact(tmp_path, body=body))
    assert out["unmapped"] == ["9"]
    assert out["not_ingested"] == []  # gated on unmapped==[]
    assert out["claims"][0]["verdict"] == "verified"  # verbatim still passes


def test_audit_bare_v_not_mapping_checked(scraper, tmp_path):
    """A bare [V] (no N) is verified but never mapping-checked."""
    body = f'The FoodLore report says "{_QUOTE}" [V].\n\n{_source_links((1, _URL))}'
    out = scraper.audit_artifact(_make_artifact(tmp_path, body=body))
    assert len(out["claims"]) == 1
    c = out["claims"][0]
    assert c["verdict"] == "verified"
    assert c["n"] is None
    assert out["used_n"] == []
    assert out["unmapped"] == []
    assert out["not_ingested"] == []


# --- INGESTED -----------------------------------------------------------------


def test_audit_not_ingested_url_reported(scraper, tmp_path):
    """[V#N] whose Source Link URL has no chunks in the vault -> not_ingested."""
    ghost_url = "https://neveringested.test/page"
    body = (f'The FoodLore report says "{_QUOTE}" [V#2].\n\n'
            + _source_links((1, _URL), (2, ghost_url)))
    out = scraper.audit_artifact(_make_artifact(tmp_path, body=body))
    assert out["used_n"] == ["2"]
    assert ("2", ghost_url) in out["not_ingested"]
    assert out["claims"][0]["verdict"] == "verified"


# --- wrapped quotes (multi-line) --------------------------------------------


def test_audit_wrapped_quote_spans_two_lines(scraper, tmp_path):
    """A quote that a markdown editor wraps over two physical lines must be
    joined into one logical line and verified as a single claim."""
    body = ('The FoodLore report says "the minimum budget to launch an indoor '
            'vertical farming facility in 2026 is projected at '
            f'$36 million" [V#1].\n\n{_source_links((1, _URL))}')
    out = scraper.audit_artifact(_make_artifact(tmp_path, body=body))
    assert out["total"] == 1
    c = out["claims"][0]
    assert c["verdict"] == "verified"
    assert c["quote"] is True
    assert c["text"] == (
        "the minimum budget to launch an indoor vertical farming facility "
        "in 2026 is projected at $36 million")
    assert out["accuracy"] == 1.0


def test_audit_wrapped_quote_spans_three_lines(scraper, tmp_path):
    """A quote wrapped across three physical lines joins into one claim."""
    body = ('The FoodLore report says "the minimum budget to launch an indoor '
            'vertical farming facility in 2026 is projected at $36 '
            'million" [V#1].\n\n' + _source_links((1, _URL)))
    out = scraper.audit_artifact(_make_artifact(tmp_path, body=body))
    assert out["total"] == 1
    assert out["claims"][0]["verdict"] == "verified"
    assert out["claims"][0]["quote"] is True


def test_audit_wrapped_paraphrase_still_unverified(scraper, tmp_path):
    """Joining wrapped lines must not turn prose into a verified quote: a
    wrapped, paraphrased claim (no distinctive quoted span) stays UNVERIFIED."""
    body = ("Chopped and reworded claims like this one are not in the vault "
            "and wrapping them over multiple lines "
            "changes nothing.\n"
            "Here is the continuation of the paraphrase [V#1].\n\n"
            + _source_links((1, _URL)))
    out = scraper.audit_artifact(_make_artifact(tmp_path, body=body))
    assert out["total"] == 1
    assert out["claims"][0]["verdict"] == "unverified"


def test_audit_logical_lines_joins_only_open_quotes():
    """Blank lines, balanced quotes, and headings break units; an open quote
    carries the next physical line into the same logical unit."""
    units = hc.HoardCore._logical_lines([
        'The country "aims to capture 4% of global hydrogen demand by 2030, targeting exports to',
        'Europe" [V#1].',
        "",
        "Balanced single-line prose stays its own unit.",
        "",
        "## Source Links / Citations",
        "[#1] https://example.test",
    ])
    texts = [t for t, _ in units]
    assert texts[0] == (
        'The country "aims to capture 4% of global hydrogen demand by 2030, '
        'targeting exports to Europe" [V#1].')
    assert texts[1] == "Balanced single-line prose stays its own unit."
    assert texts[2] == "## Source Links / Citations"


def test_audit_unclosed_quotes_tracks_straight_and_curly():
    """`_unclosed_quotes` toggles on straight quotes and honors curly pairs."""
    assert hc.HoardCore._unclosed_quotes('said "provides 1 million hectares')
    assert not hc.HoardCore._unclosed_quotes('said "provides 1 million hectares of land"')
    assert hc.HoardCore._unclosed_quotes('said \u201cprovides 1 million hectares')
    assert not hc.HoardCore._unclosed_quotes('said \u201cprovides 1 million hectares\u201d')


# --- per-tag attribution -----------------------------------------------------


def test_audit_attributes_each_tag_to_its_own_quote(scraper, tmp_path):
    """Two different quotes with their own [V#N] tags on one line are audited
    separately: the paraphrase is UNVERIFIED and the verbatim quote is
    VERIFIED — the paraphrase must not be hidden behind the longest quote."""
    body = ('The report says "a fanciful invention about fairy farming '
            'economics" [V#1] and confirms "the minimum budget to launch an '
            'indoor vertical farming facility in 2026 is projected at $36 '
            f'million" [V#2].\n\n{_source_links((1, _URL), (2, _URL))}')
    out = scraper.audit_artifact(_make_artifact(tmp_path, body=body))
    assert out["total"] == 2
    by_n = {c["n"]: c for c in out["claims"]}
    assert by_n["1"]["verdict"] == "unverified"
    assert by_n["2"]["verdict"] == "verified"
    assert out["counts"] == {"verified": 1, "partial": 0, "unverified": 1}


def test_audit_nearest_quote_precedes_its_tag(scraper, tmp_path):
    """A tag cites the quote ending nearest before it, not a later one."""
    body = (f'The FoodLore report says "{_QUOTE}" [V#1]; a later quote on the '
            f'same line repeats it verbatim [V#2].\n\n'
            + _source_links((1, _URL), (2, _URL)))
    out = scraper.audit_artifact(_make_artifact(tmp_path, body=body))
    assert out["total"] == 2
    assert {c["n"] for c in out["claims"]} == {"1", "2"}
    assert all(c["verdict"] == "verified" for c in out["claims"])


# --- dedupe -------------------------------------------------------------------


def test_audit_dedupes_repeated_same_tag(scraper, tmp_path):
    """Two identical [V#3] tags on one line count once."""
    body = (f'The FoodLore report says "{_QUOTE}" [V#3] and insists again '
            f'"{_QUOTE}" [V#3].\n\n{_source_links((3, _URL))}')
    out = scraper.audit_artifact(_make_artifact(tmp_path, body=body))
    assert len(out["claims"]) == 1
    assert out["total"] == 1
    assert out["claims"][0]["n"] == "3"


def test_audit_keeps_distinct_tags_on_one_line(scraper, tmp_path):
    """[V#1] and [V#2] on the same line are two chain links, not one."""
    body = (f'The FoodLore report says "{_QUOTE}" [V#1]; the same page stats it '
            f'again [V#2].\n\n{_source_links((1, _URL), (2, _URL))}')
    out = scraper.audit_artifact(_make_artifact(tmp_path, body=body))
    assert len(out["claims"]) == 2
    ns = {c["n"] for c in out["claims"]}
    assert ns == {"1", "2"}


def test_audit_skips_source_links_block(scraper, tmp_path):
    """Lines under the Source Links heading are never treated as claims."""
    body = (f'The FoodLore report says "{_QUOTE}" [V#1].\n\n'
            + _source_links((1, _URL)))
    out = scraper.audit_artifact(_make_artifact(tmp_path, body=body))
    assert out["total"] == 1
    assert out["claims"][0]["text"] != "[#1]"


def test_audit_empty_vault_reports_not_ingested(tmp_path, monkeypatch):
    """An audit against a vault with zero chunks still verifies the claim
    (as UNVERIFIED — nothing verbatim) and flags the cited URL as not
    ingested."""
    scraper = _build_scraper(tmp_path, monkeypatch)
    body = _quote_body("capy and iguana farming economics", 1)
    out = scraper.audit_artifact(_make_artifact(tmp_path, body=body))
    assert out["total"] == 1
    assert out["claims"][0]["verdict"] == "unverified"
    assert out["unmapped"] == []
    assert ("1", _URL) in out["not_ingested"]


# --- authoring-smell warnings -------------------------------------------------


def test_audit_warns_v_tag_on_analysis_line(scraper, tmp_path):
    """A [V#N] that appears on a line where an [H]/[E] marker precedes it is
    flagged as an authoring smell (analysis prose likely carrying a cite tag),
    while the claim itself still audits normally."""
    body = (f'`[H]` This is analysis juxtaposing "{_QUOTE}" with other data '
            '[V#1].\n\n'
            + _source_links((1, _URL)))
    out = scraper.audit_artifact(_make_artifact(tmp_path, body=body))
    assert out["warnings"], "expected an authoring-smell warning"
    w = out["warnings"][0]
    assert w["type"] == "v_on_analysis_line"
    assert w["tag"] == "[V#1]"
    # The warning is informational: the underlying claim (a verbatim quote)
    # still verifies and the exit-relevant state is unchanged.
    assert out["accuracy"] == 1.0


def test_audit_no_warning_when_quote_precedes_tag(scraper, tmp_path):
    """A [V#N] that ends a verbatim quote with no preceding [H]/[E] marker
    produces no authoring-smell warning."""
    body = _quote_body(_QUOTE, 1)
    out = scraper.audit_artifact(_make_artifact(tmp_path, body=body))
    assert out.get("warnings") == []


def test_audit_warns_h_analysis_with_unverified_prose(scraper, tmp_path):
    """Analysis prose carrying a [V#N] on an [H] line both warns AND lands
    UNVERIFIED — the warning is the early signal, the verdict the gate."""
    body = ('`[H]` Comparing these figures reveals the sector is in retreat '
            '[V#1].\n\n'
            + _source_links((1, _URL)))
    out = scraper.audit_artifact(_make_artifact(tmp_path, body=body))
    assert out["warnings"], "expected an authoring-smell warning"
    assert out["claims"][0]["verdict"] == "unverified"
    assert out["accuracy"] == 0.0


# ---------------------------------------------------------------------------
# Source Links block detection must not swallow earlier claims
# ---------------------------------------------------------------------------

def test_links_heading_requires_the_phrase_not_the_word():
    """REGRESSION: the block detector used `"citation" in heading`, so ANY heading
    mentioning citations ended claim scanning. An artifact *about* citations had
    every claim after the first such heading silently skipped — while the audit
    still reported 100% over the handful it did check."""
    H = hc.HoardCore._is_links_heading
    for heading in ("## Source Links / Citations", "## Source Links",
                    "## Citations", "## Sources", "# source links"):
        assert H(heading), heading
    for heading in ("## Grounding techniques that raise citation quality",
                    "## 3. The verification mechanism: entailment",
                    "## 9. HoardCore re-test",
                    "## Citations and grounding",
                    "## Source Links are mapped by N"):
        assert not H(heading), heading


def test_audit_checks_claims_after_a_heading_that_mentions_citation(tmp_path, monkeypatch):
    """The end-to-end consequence: a claim AFTER a citation-mentioning heading
    must still be audited, not skipped."""
    scraper = _build_scraper(tmp_path, monkeypatch)
    vault = scraper.vault
    text = "The Philippine Earth Data Resource Observation Center installed an antenna."
    vault.index_document("https://e.test/p", [hc.Chunk(
        text=text, metadata={"header_path": "A", "source": "https://e.test/p"})], {})

    body = (
        "# Report\n\n"
        "## 1. Early claim\n\n"
        f'It says "{text}" [V#1].\n\n'
        "## 2. Grounding techniques that raise citation quality\n\n"
        "## 3. Conclusion\n\n"
        f'It also says "{text}" [V#2].\n\n'
        "## Source Links / Citations\n\n"
        "[#1] https://e.test/p\n"
        "[#2] https://e.test/p\n"
    )
    path = _make_artifact(tmp_path, body=body)
    report = scraper.audit_artifact(path)
    # BOTH tags must be analysed; before the fix only the first was.
    assert {c["n"] for c in report["claims"]} == {"1", "2"}, report["claims"]
    assert report["counts"]["unverified"] == 0


def test_audit_resumes_after_mid_document_links_heading(tmp_path, monkeypatch):
    """An exact-links heading mid-document starts a block, but the NEXT
    heading ends it (mirroring _extract_source_links): a bad tag after it
    must be audited and fail, not silently skipped while accuracy reports
    over the checked subset."""
    scraper = _build_scraper(tmp_path, monkeypatch)
    body = (
        "# Report\n\n"
        "## Citations\n\n"
        "[#99] https://e.test/not-a-claim\n\n"
        "## Findings\n\n"
        'It claims "totally absent wording zzzqqq" [V#1].\n\n'
        "## Source Links / Citations\n\n"
        "[#1] https://e.test/p\n"
    )
    report = scraper.audit_artifact(_make_artifact(tmp_path, body=body))
    assert report["total"] == 1, report["claims"]
    assert report["claims"][0]["verdict"] == "unverified"


def test_lint_resumes_after_mid_document_links_heading(tmp_path, monkeypatch):
    """Lint uses the same reset rule: a table-cell tag after a later
    heading is still flagged, not skipped past the first links block."""
    scraper = _build_scraper(tmp_path, monkeypatch)
    body = (
        "# Report\n\n"
        "## Citations\n\n"
        "[#99] https://e.test/not-a-claim\n\n"
        "## Findings\n\n"
        "| cell [V#1] |\n\n"
        "## Source Links / Citations\n\n"
        "[#1] https://e.test/p\n"
    )
    report = scraper.lint_artifact(_make_artifact(tmp_path, body=body))
    types = {f["type"] for f in report["findings"]}
    assert "tag_in_table" in types, report["findings"]
