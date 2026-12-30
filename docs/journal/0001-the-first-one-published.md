# 0001 - 2026-12-30: 0.4.18, the first one published

- **Date:** 2026-12-30
- **Commits:** (this entry's commit)
- **Tier:** 2 (the kit's code from the lab)
- **Decisions:** D-135, D-136, D-138 to D-143, D-145 to D-150, D-154 to D-158, D-163, D-164, D-166,
  D-168 to D-178, D-180 to D-182

## What was done
- The lab's 0.4.18 without the part for several machines (D-123). `CHANGELOG.md` says what is new since 0.3.1.
- Two claims that were open in 0.3.1 have passed: a program's own timers against the screen (C-8), and a difference in
  screen time with `probes.frames` (C-4). The absolute screen time (C-5) is the one left; it needs an outside clock.
- The lab's copy tool now refuses a file that names one of the owner's machines. Eight comments had begun to.
- Another project of the owner's, auditer, read all of 0.4.7 with a language model before anything was published, and found 34
  faults, none of them rated high: files and processes taken on trust, text of others printed as it was, private forms in a
  record, no limit where a program sends without end. It then read the fixes (0.4.8), and 17 causes were still open, one of them
  rated high: a tested tree's git settings could start a program. All but one were fixed in 0.4.9. The one is Firefox's control
  port, which has no password: an accepted risk (D-166, `SECURITY.md`). The third look, at 0.4.9, found all of that fixed and 15
  smaller things, none rated high. They are fixed in 0.4.10. A fourth look found nine places more, none rated high, fixed in
  0.4.11. A fifth found six small ones, fixed in 0.4.12, a sixth five, fixed in 0.4.13, a seventh two, fixed in 0.4.14,
  an eighth one, fixed in 0.4.15, a ninth one in that very fix, repaired in 0.4.17, and a tenth one beside that, repaired in
  0.4.18. Every fix has a test (`tests/test_strangers.py`, `tests/test_procfs.py`).
- Issues, pull requests and security reports have one place, GitHub (D-178), and every link leads there (D-182).
- The git history starts with 0.4.6 of 2026-12-22: the copies before it were never published.

## Assumptions + risks
- **Assumed:** what a probe costs a program was measured with three programs (Chromium, Firefox, an image viewer) and a
  window that draws a rectangle. **Would break if:** another program loses a frame as Chromium does. Measure yours with
  and without the probe before you rely on a screen time beside another program's.
- **Assumed:** Arch Linux with sway. Nothing else was tried.

## How to verify
- `make test` and `python -I tools/known.py` on your machine.
