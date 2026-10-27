# Magpie reference

Upstream: https://github.com/yetone/magpie, MIT, copyright 2026 yetone.
Reviewed on 2026-10-27; upstream main resolved to `e056779a67d2024a09aa25edad8a4373931a5b64` during the review.

Conductor's Python and JavaScript implementations adapt these architectural ideas:

- `internal/sessions/dsh.go`: native DSH home/layout, latest logical generation first, immutable session identity, bounded reads of live writers.
- `internal/sessions/codex_discovery.go` and `_windows.go`: file identity matters when caching native discovery; modification time alone does not identify a stable snapshot.
- `internal/sessions/carry.go` and `carry_convert.go`: create a new native target, keep the source read-only, reuse the same source snapshot, preserve user/assistant text, omit private reasoning, and render incompatible tools as historical text.

Upstream `convertsTo` maps Codex and Claude to each other. It does not implement Codex-to-DSH conversion in the reviewed source. Conductor's DSH writer uses the installed DSH 0.2.1-rc.2 Agent/Session/Persistence APIs and validates its V4 output with the native reader. The upstream Go source is not bundled or built by this project. The original MIT notice is retained beside this file.
