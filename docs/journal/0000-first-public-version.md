# 0000 - 2026-12-17: the first public version

- **Date:** 2026-12-17
- **Commits:** (this entry's commit)
- **Tier:** 2 (the first public copy)
- **Decisions:** D-121, D-122, D-123, D-130

## What was done
- The kit was written from a private lab repo: the package, its tools and tests, and texts written for this copy. The
  lab's journals, experiments and run plans stay there: they name private projects and machines.
- It goes public as a 0.x: eighteen of its 21 claims have passed their tests (`TRUST.md`), three have not, all about screen
  times.
- The part that runs benches on several machines is left out until the tool it rests on is released (D-123).

## Assumptions + risks
- **Assumed:** the decisions retold in `DESIGN.md` are enough to follow the code's comments. **Would break if:** a
  comment turns on a lab record nobody outside can read. Say so in an issue.
- **Assumed:** Arch Linux with sway. Nothing else was tried.

## How to verify
- `make test` and `python -I tools/known.py` on your machine.
