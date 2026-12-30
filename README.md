# bench_kit

A kit for benchmarking programs on a Linux desktop from the outside: windows, terminal programs and commands. It
starts each program in a private session (its own runtime dir, D-Bus, sound server, home, no network, a headless
sway), sends it keys, watches its screen, its processes and the rest of the machine, and compares two runs without
calling noise a result.

It was vibecoded: pulec had it written by Claude Opus 5.5, Claude Opus 5.6 and Claude Fable 5.1, following
[llm_slop_rules](https://github.com/Pulecz/llm_slop_rules). No human wrote it line by line. Treat it as potentially
dangerous: it may contain hallucinated code.

Version 0.4.18, the first one published. Built and measured on one person's machines.

**Not all of it is proven yet.** The kit has 21 claims, each with its own test: twenty have passed, one has not, the
absolute screen time. Read [what that means](#not-proven-yet---read-this-before-you-quote-a-number) before you quote a number.

## What you get
A table that says how many runs stand behind each number. Two compressors packed the same folder of licence texts here:
```
$ python -I examples/compressors.py /tmp/bench
| contender | condition | n | cpu_pct | peak_rss_kib | size_kib | wall_s |
|---|---|---|---|---|---|---|
| gzip-6 | licences | 5 | 103.200 | 21972.000 | 405.900 | 0.040 |
| zstd-3 | licences | 5 | 112.100 | 7736.000 | 122.600 | 0.006 |
```
These are medians from one machine and say nothing about yours. Beside the table lies a record with the machine, the kernel and
each version, and `tools/compare.py` says whether two such results differ by more than their spread.

## Start
Arch Linux, from a checkout:
```
sudo pacman -S --needed python python-numpy python-pyte sway grim foot wev libxkbcommon dbus pipewire wireplumber \
    iproute2 util-linux time
python -I tools/known.py                       # about a minute: is the kit right on this machine?
python -I examples/compressors.py /tmp/bench   # gzip against zstd, a table and a full record
```
`known` says why when it cannot run a case. Optional: `perf` (clock and instructions), `python-evdev` (keys on your real
display), `rust` (`probes.sinktap`).

A window program, timed from its start to its first picture, is about ten lines: the docstring of `bench_kit/rig.py`.
Compare two result files with `python -I tools/compare.py A.csv -- B.csv`.

Two rules worth knowing:
- A difference counts only when it is over 5 % (and 3 ms) **and** over the spread of the runs, with five runs or more a
  side. Anything else is shown as "not comparable" or "informal", never as a pass.
- The rig refuses to start when other programs keep the processor busy, and says which. A run they disturbed later is
  marked busy in every report; the mark never changes a verdict.

## Not proven yet - read this before you quote a number
The kit has 21 claims, each with its own test. **Twenty have passed, one has not** ([TRUST.md](TRUST.md) has them
all, with the evidence and the bar). The one is the absolute screen time, and what that means for you:
- **Screen times** (C-4, C-5): with `probes.frames` a difference between two programs comes out right within one refresh on
  every machine tried. With `probes.region`, the default, it is within one or two screen captures (5 to 47 ms each, by
  machine), not in every setup. No outside clock has checked the absolute time yet (C-5).
- **The probe slows what it watches.** `probes.region` delays a small window by 13 to 16 ms on a 60 Hz screen, and Chromium
  and an image viewer that fill a 2560x1600 screen by 106 to 137 ms. `probes.frames` costs a simple window 1.5 ms at most, but
  Chromium a whole display frame, at any window size; the cause is not found. So compare a screen time of Chromium with
  Chromium's only (D-158), and read a program's own paint times in runs without a probe.

Two that passed and still need care:
- **"Repeatable"** (C-10): each row says the smallest drift it would have caught. A drift of exactly 5 % is caught only
  about half the time.
- **First sound** (C-15): the time moves in steps of the sound buffer, 21 ms at a desktop's usual size.

Version 1.0.0 comes when all 21 pass. Checks found real faults on the way, one of them in every version before 0.3.0.

## Platforms
- **Arch Linux with sway: supported.** Tested on an AMD workstation, an AMD desktop and an Intel notebook.
- **Other Linux distributions:** not tested. The rig needs sway (1.12 here), PipeWire, util-linux and a kernel that lets a
  user create a network namespace. Package lists in a record come from `pacman`.
- **X11 desktops, macOS, Windows:** not supported. The command-line half alone may work on X11; nobody has tried.

Running benches on several machines at once is left out of this version.

## What is in it
Each module's docstring is its manual (`python -c "import bench_kit.rig; help(bench_kit.rig)"`).

| module | what it does |
|---|---|
| `rig` | the private session: up, start a program in it, check what it was given, down. It stops only what it started, by recorded pid, never by name |
| `vkbd`, `uinput` | keys and a pointer in the headless session; keys on your real display, guarded by the focused window |
| `reach` | does each key do anything in each program, asked before timing it |
| `probes.cmd`, `cmdbench` | one command: time, CPU, peak memory, what it left running; several commands in turns, with their files in memory or out of it (`pagecache`) |
| `sweep`, `service` | one program at many settings; a server started for each of them, measured and stopped |
| `probes.region`, `frames`, `photon` | when the screen changed: by screenshots, or by a client that gets each changed frame |
| `probes.ptyprobe` | a terminal program's screen, as text with times |
| `probes.procstat`, `threads`, `gpumem`, `counters` | a process tree's CPU and memory, its threads, its graphics memory, clock and instructions |
| `probes.disturb`, `gpuload`, `thermal`, `loadcheck` | what else used the machine during the run, and how hot it was |
| `probes.sinktap` | the first sound a program plays (a small Rust program, `make sinktap`) |
| `compare`, `report`, `parity` | two sets of runs judged, one set as a table, headless against a real display |
| `manifest`, `results`, `clean` | the record beside each result: machine, kernel, versions, the compilers of the tested program; home paths and names taken out |
| `chunks`, `queue`, `marker` | long runs in pieces, several in a row, inside a time window if you set one, and a mark so two do not overlap |
| `browserbench` | page times in Chromium and Firefox |
| `known` | the kit's instruments against work of known size, on your machine |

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

## Related projects
| project | what it is for |
|---|---|
| [llm_slop_rules](https://github.com/Pulecz/llm_slop_rules) | rules and checks for building software with a coding agent |
| [llm_lessons_learned](https://github.com/Pulecz/llm_lessons_learned) | what coding agents got wrong, in eight kinds of code |
| [fuguhiki](https://github.com/Pulecz/fuguhiki) | a security second look at code that agents wrote |
| [vodlore](https://github.com/Pulecz/vodlore) | a searchable website made from a streamer's YouTube archive |

All of them follow llm_slop_rules, where a benchmark has an id and a bar before it runs.

## More
- [DESIGN.md](DESIGN.md): why it is built this way, and the decisions the code cites.
- [CHANGELOG.md](CHANGELOG.md): in 0.x a new minor version may rename or remove something; a project asks for the
  version it was written for with `bench_kit.require("0.4")`.
- Tests: `make test` (about three minutes; `make test-nogui` without the headless sway).

## Feedback
Tell us where it measures wrong or gets in the way: https://github.com/Pulecz/bench_kit/issues. No response time is
promised. Changes: [CONTRIBUTING.md](CONTRIBUTING.md). A security problem goes to GitHub too, privately, as
[SECURITY.md](SECURITY.md) says.

## License
GPL-3.0-or-later ([LICENSE](LICENSE)).
