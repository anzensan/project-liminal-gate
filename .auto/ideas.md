# Ideas backlog

- **Split `test_every_core_story_stage_starts_clears_and_advances`** (the
  384-stage story replay in `tests/test_full_story_progression.py`, 7.18 s
  solo): it is one CPU-bound test method and caps the parallel suite's wall
  time at ~7.4-8.5 s no matter how the other 111 modules are packed. Tests
  are off limits for the runner session, so this is an owner decision:
  parametrize or chunk the stage loop (e.g. per-chapter subclasses sharing a
  fixture) and the sharded suite's floor drops toward ~2-3 s.
- **QoS/affinity staging on macOS** (utility-QoS workers so the heavy chunk
  holds P-cores): measured topology is 10 P + 4 E cores; putting the 7
  light workers on 4 E-cores stacks ~5.6 s of their work under the floor,
  so the expected gain is ~zero and the mechanism is unportable to CI.
  Left untried deliberately; revisit only if the suite's heavy-test profile
  changes.
