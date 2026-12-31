# bench_kit

![A tortoise whose shell is a stopwatch](docs/logo.svg)

**Measures how fast Linux desktop programs are and what they use.**

Rules: [llm_slop_rules](https://github.com/Pulecz/llm_slop_rules) | Security:
[fuguhiki](https://github.com/Pulecz/fuguhiki) |
Known mistakes: [llm_lessons_learned](https://github.com/Pulecz/llm_lessons_learned) | Measuring: **bench_kit**

Made with them: [blik](https://github.com/Pulecz/blik), a viewer for pictures and videos |
[vodlore](https://github.com/Pulecz/vodlore), a website from a streamer's videos |
[stream_ride](https://github.com/Pulecz/stream_ride), a small game

Mirror: [git.pulec.foo](https://git.pulec.foo/bench_kit)

It was vibecoded: pulec had it written by Claude Opus 5.5, Claude Opus 5.6 and Claude Fable 5.1, following
llm_slop_rules. No human wrote it line by line. Treat it as potentially dangerous: it may contain hallucinated code.

## What it does
How long does a program take from its start to its first picture? Which of two terminals needs less processor? bench_kit
starts a program on a hidden desktop of its own, presses keys, watches the screen, and counts time, processor and
memory. It repeats that, and it calls one program faster only when the difference is bigger than the noise.

It is for people who write or compare desktop programs. It is a set of Python modules with ready examples, not an app
with a window, and it needs Arch Linux with sway.

Two compressors packed the same folder of licence texts here, five times each:
```
$ python -I examples/compressors.py /tmp/bench
| contender | condition | n | cpu_pct | peak_rss_kib | size_kib | wall_s |
|---|---|---|---|---|---|---|
| gzip-6 | licences | 5 | 103.200 | 21972.000 | 405.900 | 0.040 |
| zstd-3 | licences | 5 | 112.100 | 7736.000 | 122.600 | 0.006 |
```
These are medians from one machine and say nothing about yours. Beside the table lies a record with the machine, the
kernel and each version.

## Start
From a checkout:
```
git clone https://github.com/Pulecz/bench_kit.git && cd bench_kit
sudo pacman -S --needed python python-numpy python-pyte sway grim foot wev libxkbcommon dbus pipewire wireplumber \
    iproute2 util-linux time
python -I tools/known.py                       # about a minute: is the kit right on this machine?
python -I examples/compressors.py /tmp/bench   # gzip against zstd, a table and a full record
python -I tools/compare.py A.csv -- B.csv      # two result files: is one faster, or is it noise?
```
A program with a window, timed from its start to its first picture, is about ten lines of Python: the first lines of
`bench_kit/rig.py` show them.

## What it does not do
- **It does not prove every number yet.** The kit makes 21 claims, each with its own test. Twenty have passed, one has
  not: the absolute time on the screen. Compare two programs, and read [docs/limits.md](docs/limits.md) before you quote
  a single number ([TRUST.md](TRUST.md) has the evidence).
- **It does not call a small difference a win.** Under 5 %, or within the spread of the runs, it says "not comparable".
- **It does not measure on a busy PC.** It refuses to start when other programs keep the processor busy, and says which.
- **It does not run on X11, macOS or Windows,** and nobody has tried another Linux than Arch.

## Why not ...
Each by its own documentation, read again on 2026-12-17; hyperfine is the only one that was also run here.

| tool | what it is for | use it instead when |
|---|---|---|
| [hyperfine](https://github.com/sharkdp/hyperfine) 2.0.0 (2026-12-17) | timing commands, with statistics, warmup, parameter scans and counters | you compare commands that end by themselves |
| [BenchExec](https://github.com/sosy-lab/benchexec) 3.38 (2026-12-17) | reliable limits and measurement of resources, through cgroups and containers | you need hard limits on CPU and memory, or run large sets of non-interactive tools |
| [ReFrame](https://github.com/reframe-hpc/reframe) 4.11.0 (2026-12-17) | regression tests and benchmarks on HPC systems, with job submission | your benchmarks are jobs on a cluster |
| [asv](https://github.com/airspeed-velocity/asv) 0.6.6 (2026-12-17) | a Python package's speed over its history, shown as a website | you follow one Python package across commits |

None of the four measures a desktop program's window, the effect of a key, or a program that stays open. That is what
this kit is for.

## More
- [docs/modules.md](docs/modules.md): every module in one line: keys, screen, sound, processor, graphics memory,
  servers.
- [docs/limits.md](docs/limits.md): what is not proven, how the kit slows what it watches, which systems were tried.
- [CHANGELOG.md](CHANGELOG.md): in 0.x a new minor version may rename or remove something; a project asks for the
  version it was written for with `bench_kit.require("0.4")`.
- [DESIGN.md](DESIGN.md): why it is built this way. Tests: `make test` (about three minutes; `make test-nogui` without
  the hidden desktop).

## Feedback
Tell us where it measures wrong or gets in the way: https://github.com/Pulecz/bench_kit/issues. No response time is
promised. Changes: [CONTRIBUTING.md](CONTRIBUTING.md). A security problem goes to GitHub too, privately, as
[SECURITY.md](SECURITY.md) says.

## Licence
GPL-3.0-or-later ([LICENSE](LICENSE)). The logo was drawn by Recraft, a program that makes pictures, on a paid plan that
leaves the rights with its user.
