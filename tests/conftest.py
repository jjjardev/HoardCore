"""Shared fixtures for HoardCore tests: isolate the vault in a temp dir."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import hoardcore as hc  # noqa: E402

# Capture the real defaults factory at import time: several tests
# monkeypatch hc.ConfigManager with a zero-arg lambda, after which
# hc.ConfigManager._defaults no longer exists.
_REAL_CONFIG_DEFAULTS = hc.ConfigManager._defaults


class TempConfig:
    """Minimal stand-in for ConfigManager.

    Derives from the REAL defaults (single source: the shipped template
    via ConfigManager._defaults) with only the named test overrides
    below differing — tests/test_config_defaults.py pins the parity
    contract. Redirects vault/filesystem writes to the temp root.
    """

    def __init__(self, root: str, overrides: dict | None = None):
        self._root = root
        self._overrides = overrides or {}
        self._config = _REAL_CONFIG_DEFAULTS(None)
        self._config["general"].update(
            {"timeout_seconds": 10, "user_agent": "hctest"})
        self._config["network"].update(
            {"default_strategy": "fast", "enable_preflight": False})
        self._config["crawler"]["respect_robots"] = False
        self._config["storage"].update(
            {"root_dir": root, "save_binary": False, "save_raw_html": False})
        self._config["embeddings"].update(
            {"mode": "sparse", "dim": 64, "conf_low_abs": 0.013})
        self._config["indexer"]["parallel"] = False
        self._config["discovery"].update(
            {"max_retries": 1, "backoff_seconds": 0.05})

    def get(self, path: str, default=None):
        if path in self._overrides:
            return self._overrides[path]
        value = self._config
        for key in path.split("."):
            if isinstance(value, dict) and key in value:
                value = value[key]
            else:
                return default
        return value


class FakeResp:
    """aiohttp response stand-in shared by the suite: `text()` and a
    `content.read()` (the engine streams bodies via content.read for its
    size cap, so doubles must serve both shapes identically)."""

    def __init__(self, status=200, body="", headers=None):
        self.status = status
        self._body = body
        self.headers = (headers if headers is not None
                        else {"Content-Type": "text/html"})
        self.charset = "utf-8"

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def text(self):
        return self._body

    @property
    def content(self):
        body = (self._body.encode("utf-8") if isinstance(self._body, str)
                else self._body)

        class _Content:
            async def read(self, _n=-1):
                return body

            async def iter_chunked(self, _n: int = 65536):
                _step = _n or 65536
                for _i in range(0, len(body), _step):
                    yield body[_i:_i + _step]

        return _Content()


@pytest.fixture()
def vault(tmp_path):
    """A VaultManager isolated in a temp directory."""
    return hc.VaultManager(TempConfig(str(tmp_path)))


@pytest.fixture()
def make_chunk():
    def _make(text: str, header: str = "Root", url: str = "https://example.test/a") -> hc.Chunk:
        return hc.Chunk(text=text, metadata={"header_path": header, "source": url})
    return _make
