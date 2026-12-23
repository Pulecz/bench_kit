# Contributing to bench_kit

bench_kit was vibecoded: pulec had it written by LLMs. pulec and the models are the whole team, and every session costs
money. Read this before you open anything.

## Expectations
- No response time is promised; an issue may wait weeks, and a pull request may be closed unreviewed.
- Every outside pull request is first reviewed by an automated check that runs nothing.
- Every file here is written from a private lab repo (D-122). A merged change is carried into the lab first and comes
  back with the next version, with your name as its author.
- Supported: Arch Linux with sway.

## Issues
- Report at https://git.pulec.foo/bench_kit/issue-new.html. GitHub holds a mirror only: an issue opened there is read, and
  one that is accepted is copied to git.pulec.foo by hand; a pull request there is handled like any other.
- One problem per issue: what you did, what happened, what you expected, the kit's version, the machine (CPU, graphics
  card), `sway --version`. A wrong number is best shown by the output of `python -I tools/known.py`.
- Written with an LLM? Say so, and check that it is true before you send it.

## Pull requests
1. `make test` passes, new logic comes with tests, and the text names the tests run.
2. A claim about a measurement shows the tool's output and the machine.
3. Your own work or the source named, compatible with GPL-3.0-or-later; every commit signed off (`git commit -s`).
4. One issue per pull request: `Fixes #NN`, and why this fix.

Quality decides, not who wrote it. Nothing is merged automatically. An agent follows `AGENTS.md`.

## Carrying it on in a fork
bench_kit is GPL-3.0-or-later, so your fork stays free. Put your own name in the credit and keep the warning at the top of
the README.
