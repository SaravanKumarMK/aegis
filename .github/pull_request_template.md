## What changed and why

## How it was verified

- [ ] `pytest tests -q`, `ruff check`, `mypy src` pass in `backend/`
- [ ] `npm run lint`, `typecheck`, `test`, `build` pass in `frontend/`
- [ ] New behaviour has tests that fail without the change

## Invariants (CLAUDE.md)

- [ ] Testbed actions still go only through the signed testbed agent
- [ ] Nothing is applied without human approval
- [ ] The break record is still unreachable from agents, prompts and logs
- [ ] UI copy has no em dashes, no full stops in headings, no eyebrow labels
