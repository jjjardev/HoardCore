"""Config single-source parity (roadmap Phase 0/4 oracle).

Three mirrors of the config surface exist: the DEFAULT_CONFIG TOML
template shipped to users, ConfigManager._defaults(), and the test
TempConfig. They must not drift apart silently again: template ==
defaults exactly, and TempConfig covers every defaults key with only
its named test overrides differing.
"""

import tomllib

import hoardcore as hc
from tests.conftest import TempConfig

_NAMED_TEST_OVERRIDES = {
    "general.timeout_seconds", "general.user_agent",
    "network.default_strategy", "network.enable_preflight",
    "storage.root_dir", "storage.save_binary", "storage.save_raw_html",
    "embeddings.mode", "embeddings.dim", "embeddings.conf_low_abs",
    "indexer.parallel", "discovery.backoff_seconds",
    "discovery.max_retries", "crawler.respect_robots",
}


def test_template_and_defaults_are_identical():
    template = tomllib.loads(hc.DEFAULT_CONFIG)
    defaults = hc.ConfigManager._defaults(None)
    assert set(template) == set(defaults), (
        f"section drift: template-only={sorted(set(template) - set(defaults))} "
        f"defaults-only={sorted(set(defaults) - set(template))}")
    for section in sorted(defaults):
        t_keys, d_keys = set(template[section]), set(defaults[section])
        assert t_keys == d_keys, (
            f"{section}: template-only={sorted(t_keys - d_keys)} "
            f"defaults-only={sorted(d_keys - t_keys)}")
        for key in sorted(d_keys):
            assert template[section][key] == defaults[section][key], \
                f"{section}.{key} drifted between template and defaults"


def test_tempconfig_covers_defaults_with_named_overrides_only(tmp_path):
    cfg = TempConfig(str(tmp_path))
    defaults = hc.ConfigManager._defaults(None)
    sentinel = object()
    for section, keys in sorted(defaults.items()):
        for key in sorted(keys):
            path = f"{section}.{key}"
            value = cfg.get(path, sentinel)
            assert value is not sentinel, f"TempConfig is missing {path}"
            if path not in _NAMED_TEST_OVERRIDES:
                assert value == keys[key], \
                    f"TempConfig {path}={value!r} != defaults {keys[key]!r} " \
                    "(add it to _NAMED_TEST_OVERRIDES if deliberate)"
