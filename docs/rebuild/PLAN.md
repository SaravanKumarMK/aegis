# Aegis rebuild plan

Thin vertical slices, local mode first, each committed with tests.

| # | Slice | Done when |
|---|---|---|
| 0 | Cleanup of old docs, console, Firebase, old control plane | Separate commits, listed in [REMOVED.md](REMOVED.md) |
| 1 | Signing, config, contracts, persistence, local adapters | Unit tests green with no infrastructure |
| 2 | Testbed agent with voting app: start, probe, break, logs, source | Voting app starts from the agent, probe passes, a random break makes it fail |
| 3 | Agents, LLM client, orchestrator, runner, API | A break is detected, diagnosed, fixed, tested, approved, applied and verified locally |
| 4 | UI: Demo, Live, Report | A first-time visitor completes the journey in the browser |
| 5 | Analytics and Logs | Charts show recorded data with takeaways |
| 6 | Online Boutique compose, probes, breakable services | Same journey on Online Boutique |
| 7 | GCP adapters tested against fakes, Dockerfiles | Unit tests green; AWS code removed in its own commit |
| 8 | Evaluation runs | [EVAL.md](EVAL.md) records success rate, time and failures honestly |
| 9 | SETUP.md, DEPLOY_NOTES.md, CI | A fresh clone runs with `start-aegis.bat` |

Work streams run in parallel with fixed file ownership: testbed agent and
testbeds; control plane (config, persistence, adapters, API, runner); agents and
LLM; frontend. Integration and the browser end to end test run last.
