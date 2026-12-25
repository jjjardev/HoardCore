# CC1–CC13 Regression Map (normative index for AC-1)

Every defect in the correctness lens has exactly one focused regression test in
`tests/test_spotless_regressions.py`. Each test must fail on baseline `c86f367`
and pass on the refactored tree.

| Defect | Test | Failure it proves |
|---|---|---|
| CC1 | `test_cc1_refused_binary_not_persisted` | Refused HTTP status / truncated PDF binary is not written to `binaries/` |
| CC2 | `test_cc2_nfkc_fullwidth_verify` | NFKC-equivalent full-width stored text verifies verbatim |
| CC3 | `test_cc3_flag_first_positional_value` | `--json search "q"` and `--vault v search "q"` normalize action-first positionals |
| CC4 | `test_cc4_solver_destroy_concurrent_routing` | Interleaved destroys for different sids route to their own owning endpoint |
| CC5 | `test_cc5_pending_destroy_chain` | A failed destroy of `_prev` is not lost when the primary pending slot is occupied |
| CC6 | `test_cc6_solver_owner_http_error_status` | Session-owner HTTP error status does not drop a reusable session |
| CC7 | `test_cc7_fts_pool_scales_with_limit` | `search --limit 70` with `fts_fast_path=false` and 80 FTS matches returns 70 (was capped at 60) |
| CC8 | `test_cc8_empty_vault_name_refused` | `--vault ..` / `--vault .` is refused instead of aliasing the default vault |
| CC9 | `test_cc9_unhandled_exception_json_error_doc` | Unhandled exception with `--json` prints one JSON error document on stdout |
| CC10 | `test_cc10_explicit_zero_entity_anchor_min` | `solve.entity_anchor_min=0` disables the entity-anchor gate |
| CC11 | `test_cc11_lint_backtick_offset` | Backticks before `[E]`/`[V#1]` do not hide `v_on_analysis_line` in strict lint |
| CC12 | `test_cc12_migration_updates_pool_page_size` | `migrate_page_size(8192)` updates `vault._pool.page_size` to 8192 |
| CC13 | `test_cc13_solver_cmd_no_redirects` | `_solver_cmd` posts with `allow_redirects=False` so a 307 cannot forward cookies |
