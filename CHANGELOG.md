# Changelog

In 0.x a new minor version may rename, remove or change a default; a patch only adds or fixes (D-014). The versions before
the first public one are in the owner's lab repo.

## 0.4.20 - 2027-01-01
Added:
- queue: `quiet_services = ["NAME.service", ...]` under `[queue]`: stopped while the queue runs, started again at its end
  (D-187).
- rig: `BENCH_KIT_OURS=<pid>` for a program that runs several rigs side by side: they do not refuse each other (D-186).
- rig: `check_contender(..., start=60.0)`, how long a program may take to start (D-185).

Fixed:
- rig: on a busy machine a program that had not started yet was refused with "shares the box's network" after two seconds
  (D-185).

## 0.4.19 - 2027-01-01
Fixed:
- ownership: in a container a directory of user 65534 is refused on the way to a scratch or a log when any directory above it is
  open to others, not only below `/tmp`, `/var/tmp` and `/dev/shm` (D-184). The refusal names it; give another path.

## 0.4.18 - 2026-12-30
The first version published. Twenty of 21 claims proven (`TRUST.md`). Since 0.3.1, the copy this one was built on:

Changed:
- rig: the machine's implicit Vulkan layers (overlays, frame generators, capture hooks) are off for every program measured, and
  the manifest names them (D-139). A Vulkan program's numbers may differ from those of 0.3.1.

Fixed, and numbers change:
- procstat, threads: a sample carries the time at which the counts were read (D-148). A load that began or ended inside a
  window had put up to 1.65 points on a 3 s CPU figure of a process tree, 0.70 now.
- browserbench: the time of a page's last byte is an invalid row in Firefox (D-149). Its clock stops at the first part of a
  streamed page: 1 to 9 ms for a page of 1.5 s.

After ten reviews by another project, of 0.4.7 and of the fixes nine times (all fixed before anything was published, but for
one accepted risk, D-166: `SECURITY.md`):
- browserbench: Chromium runs in its own sandbox; a page that gives no answer in time is one invalid run and gets a new browser.
- report: a CSV without a manifest opens with NOT PUBLISHABLE. results: `nan`, `inf` and anything beyond 1e100 are invalid rows,
  and a line that says how a metric is judged (`# tolerance:` and four more) is refused where it would be lost: twice, under the
  rows, in capitals, without its colon, or with another bar in a second file. Where the files of the two sides do not say the
  same of a metric it judges nothing: the rows read `bar?` and the whole is NOT COMPARABLE, unless the caller says what holds
  (D-170, D-171, D-174). A header line has 4000 characters at most.
- compare, parity, crosscheck: an error ends with exit 2, never with the 1 that says FAIL. Above 100 runs a side the `p` is the
  approximation, `p~`.
- rig, marker, corpus, cmdbench: a directory, a link, a socket's name or an id that another user or a file could have chosen is
  checked before the kit writes, removes or stops anything by it. Variables named like a credential do not reach the program
  measured (D-164, D-169), and it is asked for its version in the same way, with an empty HOME and no network; nor does what a
  rig of before a restart left written down. On the way to a log or a result no link of another user's is followed (D-176,
  D-177, D-180, D-181).
- rig: a name that a live run holds is refused, with `force` too (D-168). window: a sway that gives no answer is an error and
  not "no window".
- manifest: git runs no program that the tested tree's own config names, and a file kept in git-lfs can read as changed;
  of the kernel's command line only words that can move a number are kept whole.
- clean: every line the kit prints is free of control sequences, and no name or text in it makes a line of its own. Logs are
  readable by their owner only.
- probes.ptyprobe, probes.region, probes.frames, service: limits on time and memory where a program sends without end.
- probes.ptyprobe: a program that does not read its input is an error; the probe waited for it without end.
- browserbench: the manifest holds a page's address only when it is plain from end to end, without the values of its query, and
  of a `--before-run` command the program only (D-172). The note of a failed run holds the browser's own code or the kind of
  the error (D-175).
- rig: the scratch directory it is given is closed to other users (0700), and nothing in it is touched (D-173).
- every tool: a JSON or TOML file nested too deep, or of another shape, is an ordinary error.
- probes.ptyprobe: an escape code the screen does not know is dropped whole, and text after an emoji's variation mark is drawn.
- service: a health address that redirects is not up; a program that holds the port and says nothing holds it.
- queue: a log directory that others can write to is refused, and `summary.json` names programs without their arguments.

Fixed:
- probes.sinktap: its lock file names rustix 1.1.7. The one before had an advisory (RUSTSEC-2026-0486) in functions the probe
  never calls.
- rig: a program is no longer stopped because its environment was read in the moment in which it started the next program.
- probes.region: one screen capture that times out costs its run, not the rest of the batch (D-146).

Added:
- compare, parity, report: a fit line names the conditions it applies to (D-135); a run beside more than 1.5 busy cores of
  other programs is marked busy, and no verdict changes (D-143).
- sweep, cmdbench: a setting can fill an environment variable; a program can carry its own environment and a step before each
  launch, not timed (D-154).
- service: a server under test, started for one setting, waited for, measured, and stopped with all it started (D-155).
- cmdbench: `run(cache="cold")` or `"warm"` puts the input files out of memory or into it before every launch (D-141).
- queue: a time window, `soft_at` and `stop_at` (D-156), and a step's `quiet` can ask for a low 1-minute load.
- manifest: the compilers of the tested program, one build per program, and `tools/manifest.py --diff A B`, what differs
  between two runs' machines (D-157); a hybrid processor's fast and slow cores (D-142).
- manifest: names of your unpublished projects are replaced by the labels of your label map (llm_slop_rules' `labels.tsv`)
  in the package list, process names, window names and commit subjects (D-163). Without that file nothing changes.
- vkbd: `VirtualPointer.nudge`, a motion of part of a pixel (D-138). window: `no_titlebar` for a run on a real display (D-140).
- probes.ptyprobe: `resize`, a terminal's new size with the moment before it. probes.thermal: the clock under load.
- rig: `check_contender(pid, cpus=...)` for a bench that places its programs itself (D-136).
- tools/heavy_hook.py: a Claude Code hook that warns a session about to build while another project measures (D-145).

Known:
- A screen probe costs the program it watches, Chromium a whole display frame (D-147, D-158; README).

## 0.3.1 - 2026-12-17
The first copy from the lab meant for others, not published by itself. Eighteen of 21 claims proven.
