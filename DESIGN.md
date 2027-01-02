# bench_kit (public) - Design

Why the kit is the way it is, and the decisions its code cites. The full record, with the runs behind it, is in the
owner's private lab repo; this file says what a reader of the code needs.

Status legend: DECIDED (D-nnn, date), UNDECIDED (open question named), REJECTED (reason).

**Ids in the code.** `D-n` is a row of the ledger below. `C-n` is a row of `TRUST.md`. `T-n`, `S-n` and `Sn` (a task, an
experiment), `H-n`, `O-n`, `Q-n` (a question to the owner) and `journal NNNN` point into the lab repo: they mark where a
number came from and are not needed to follow the code. An id behind a name (`blik:D-116`) belongs to that project. blik
is an image viewer, unda a music player, bag an archiver: the kit's first three users.

## 1. Why this exists, honestly
Two projects of one owner built a benchmark of desktop programs within weeks of each other, one for image viewers on a
real display, one for music players in a private session. Each had what the other lacked, and both were bitten by the
same fault: a kill by name, which once closed every terminal of the owner. The kit is the two made one.

No existing tool did the job. Command timers such as hyperfine time a command's end, not a window's picture or a key's
effect. Benchmark harnesses isolate batch tools, not a window in a session. The README's "Why not" names the closest ones.

Searches: the documentation of eleven tools read by URL on 2026-10-10 (Optuna, hyperfine, asv, ReFrame, BenchExec,
pytest-benchmark, Google Benchmark, criterion.rs, Hydra, MLflow, JUBE); four of them again on 2026-12-17.

## 2. Place in the ecosystem, non-goals
- **For** a project that compares its program with others on one machine. The project keeps its programs, launch lines,
  inputs, metrics and pass bar (D-001); the kit holds the session, the keys, the probes, the records and the verdicts.
- **Never:** a benchmark of its own, a results website, a place for one project's settings, or something that takes a
  person's display without their go.
- **Effort goes to** isolation and proof: that a number measured the right process, in the right session, with the
  feature on.

## 3. Constraints
- Linux with sway; built and tested on Arch Linux only.
- The user's own processes are sacred: never stopped, their settings never written.
- A run on a real display takes its user's go. Headless runs do not.
- Python from the standard library first; numpy, pyte, evdev and the browser packages only where a probe needs them.

## 4. Design principles
1. Never kill by name (D-002). A name is not an identity.
2. A plausible number is not proof the feature ran: probes keep evidence, and a project checks it before a long run.
3. Measure what the user sees, from outside the process. A program's own timers are a cross-check.
4. The same session for every program: output mode, graphics card, no network, CPUs, fresh settings.
5. Every run carries its record, so numbers years apart compare honestly (D-005).
6. Fail loudly: a check that fails names its fix; nothing falls back silently.
7. A probe can be what it measures: every probe's side effect is written down (`manifest.PROBE_NOTES`).
8. A comparison flags chance: dozens of rows flag a few by luck, so a shift must leave the spread too (D-009).

## 5. What a verdict means
`compare` reads two sets of runs. A row is FLAGGED when the medians differ by more than 5 % and 3 ms (0.5 points for CPU)
and by more than the larger interquartile range of the two sides. Fewer than five runs a side is never PASS or FAIL. A
metric may be declared exact, or judged within a tolerance (D-013, D-019). A screen time is judged only where the probe
itself ran at the same speed on both sides (D-025).

## 6. Sessions
- **Headless:** a private sway renders on the graphics card that drives the display, in the display's mode.
- **On a real display:** keys go through `uinput` behind a check of the focused window.
- A headless result is not assumed to equal one on a display: `parity` compares the two, metric by metric (D-015).

## Open questions ledger (LIVING)
None open here. What is not proven yet is in `TRUST.md`.

## Decisions ledger (LIVING, append only)
Retold from the lab's ledger: what holds, and the reason where the code needs it. Numbers missing here belong to the lab.

| id | date | decision |
|---|---|---|
| D-001 | 2026-10-08 | The kit holds the session, keys, probes, checks, records and the result format; a project keeps its programs, launch lines, inputs, metrics and pass bar |
| D-002 | 2026-10-08 | Never kill by name or pattern: a pid recorded at start, its process group, or a process proven ours by `BENCH_KIT_RT` in its environment; the kit's sway by its socket or its config path. `tools/no_kill_by_name.py` checks the code |
| D-005 | 2026-10-08 | Each run writes one long CSV, a manifest (JSON) and a package list. CPU is in percent of one core |
| D-006 | 2026-10-08 | Two kinds of run: the real display, with its user's go, and headless. A headless number is not published until `parity` passes for that metric |
| D-008 | 2026-10-08 | A repeat moves when a median shifts by more than 5 % and 3 ms, or CPU by 0.5 points, at five runs or more; it is marked, never silently trusted |
| D-009 | 2026-10-09 | D-008 sharpened: the shift must also exceed the larger interquartile range of the two sides |
| D-010 | 2026-10-09 | A profile (`conf/profiles/<name>.toml`) sets once what a project's session starts, which CPUs programs and driver get, and which of the owner's paths are watched |
| D-011 | 2026-10-09 | A profile says whether its results may be published: `local` never leaves the machine, `gated` needs D-006's parity |
| D-012 | 2026-10-09 | A probe may be a Rust crate inside the kit, built on demand with its own lock file, never by a bare `make` |
| D-013 | 2026-10-09 | Sides under five runs are compared as INFORMAL only. A metric declared deterministic is judged by equality from one run |
| D-014 | 2026-10-09 | In 0.x a rename, a removal or a changed default raises the minor version, an addition or a fix the patch. `bench_kit.API` lists what a project may import; `require("0.3")` refuses another minor |
| D-015 | 2026-10-09 | Headless against display is judged per metric from paired runs with identical arguments; one flagged program fails the metric |
| D-016 | 2026-10-10 | A manifest's strings pass a map of names to labels, and the home directory reads `~`; host name, package list and process list can be left out |
| D-018 | 2026-10-10 | `sweep` makes the product of named value lists, with strict placeholders, and records the points |
| D-019 | 2026-10-10 | A metric may carry a tolerance: every value of both sides within it, from one run |
| D-020 | 2026-10-10 | A changed shape of a name in `bench_kit.API` is a new minor version |
| D-021 | 2026-10-10 | What else runs during a measurement is recorded, by the monitor of D-026 |
| D-022 | 2026-10-11 | Each check or run leaves a mark in `/run/user/<uid>/bench_kit/`, so two sessions do not measure over each other. It sees only those that take part |
| D-023 | 2026-10-11 | `queue` runs steps in series from a TOML file, each in its own process group, and goes on after a failure |
| D-025 | 2026-10-11 | A screen time is judged only where the probe's own capture time held within 3 ms between the sides |
| D-026 | 2026-10-11 | `probes.disturb` records the CPU used by everything that is not ours, per group of cores that share a cache; shown, never deciding |
| D-027 | 2026-10-11 | A Mann-Whitney p is shown beside a row with nine runs or more a side; it never decides |
| D-028 | 2026-10-12 | One virtual pointer per run: a device made for each call loses events in the headless session |
| D-029 | 2026-10-12 | `probes.gpuload` does for the graphics card what D-026 does for the CPU; shown, never deciding |
| D-030 | 2026-10-12 | In a queue file `dir` is relative to the file, `log` to where the queue was started |
| D-032 | 2026-10-12 | A check before a display run warns past a day of uptime or with swap in use: screen captures grow slower with both |
| D-034 | 2026-10-12 | A session that runs several benchmarks holds one mark over the gaps between them |
| D-035 | 2026-10-12 | Clock and instructions come from `perf`, an optional tool; `available()` says why not |
| D-037 | 2026-10-13 | The window has a soft limit, by which a step must be expected to end to be started, and a hard one, at which what still runs gets SIGTERM and 60 s later SIGKILL; since D-156 the queue has keys for both |
| D-042 | 2026-10-14 | Runs on other machines go through exarch, a tool not released yet; not part of this version (D-123) |
| D-048 | 2026-10-14 | A command is started through GNU time, because a child of Python reports Python's own peak memory |
| D-053 | 2026-10-15 | The bars for one command (C-13): time within 1 ms of the truth plus the machine's launch cost, CPU within 1 % or 5 ms, memory within 1 % |
| D-058 | 2026-10-15 | A process that a command leaves running is found by a token in its environment, named in the result and never stopped |
| D-067 | 2026-10-16 | The browser tool: headless Chromium and Firefox, a fresh profile for each run; its packages stay out of the kit's import path |
| D-071 | 2026-10-16 | A screen time counts only when the picture matches the reference at 0.95 or better |
| D-072 | 2026-10-16 | A queue step marked `always` runs even after the queue was stopped, so a step that undoes something is not lost |
| D-073 | 2026-10-16 | The browser tool can run a command before each run of one page; its time is not measured |
| D-074 | 2026-10-16 | Scroll notches and held modifier keys in the headless session |
| D-079 | 2026-10-17 | `compare` names the build of each side and marks a difference; it still compares |
| D-080 | 2026-10-18 | Where a machine has no counters for it, the time spent throttled is inferred from heat and clock |
| D-081 | 2026-10-18 | The browser tool also records when a page's last byte came; `--redact-page` keeps a private address out of the record |
| D-083 | 2026-10-20 | The terminal probe answers a program's questions as a plain xterm 377 |
| D-086 | 2026-10-21 | A queue file may name the requests it serves |
| D-093 | 2026-10-30 | The rig reads the load before it starts and refuses when other programs keep more than 1.5 cores busy near the measured one; `BENCH_KIT_FORCE=1` runs anyway |
| D-095 | 2026-10-30 | `probes.photon` reports when it received the compositor's answer, not the stamp inside it, which came too early |
| D-096 | 2026-10-30 | `probes.photon` speaks Wayland from Python's standard library |
| D-097 | 2026-10-30 | `manifest.write` records the load the rig read |
| D-104 | 2026-11-19 | An error in the terminal emulator ends the probe with that error; every wait names it |
| D-105 | 2026-11-19 | A program under the terminal probe dies with the probe |
| D-106 | 2026-11-19 | The terminal probe waits for events, never for a fixed time |
| D-107 | 2026-11-19 | Pictures sent to a terminal are dropped before the emulator and counted, never drawn as text |
| D-108 | 2026-11-19 | The terminal probe checks only the rows that changed, so its own work does not delay a time stamp |
| D-109 | 2026-11-19 | The rig refuses on low memory or graphics memory as it does on load |
| D-110 | 2026-11-24 | A screen time that falls on whole display frames is judged by frame, when declared so |
| D-111 | 2026-11-28 | A program under the terminal probe always gets `TERM=xterm-256color` |
| D-112 | 2026-11-28 | A drag is a held button with each step sent on its own; the button is released whatever happens |
| D-116 | 2026-11-30 | A left-behind process that lost its environment is found by its parent instead (extends D-058) |
| D-117 | 2026-12-01 | Scrolling within margins and two kinds of keyboard sequence that the emulator lacks are handled by the probe |
| D-118 | 2026-12-01 | So are moving by tab stops, repeating a character and going to a column |
| D-119 | 2026-12-05 | A package list's first line names the machine it is from |
| D-120 | 2026-12-10 | A display that is off and has no layout reserves no room for a bar |
| D-121 | 2026-12-17 | The first public version is a 0.x: it waited for the nine claims that need no camera and nobody's screen. Version 1.0.0 waits for all 21 |
| D-122 | 2026-12-17 | This repo is written from a private lab repo by a copy tool; every commit passes a check for private data first |
| D-123 | 2026-12-17 | The part for several machines is left out until exarch is released; nothing else in the kit depends on it |
| D-125 | 2026-12-17 | The rig reads its promises back from every program it starts (`Rig.check_contender`: CPUs, network, HOME) and stops one that breaks a promise. The counts go into the manifest as `rig_isolation`, with 0 checked said in words. A program started with a HOME outside the rig's scratch is refused unless the caller says `private_home=False`. It costs each start 0.6 to 0.9 ms of the driver's time, none of the program's |
| D-126 | 2026-12-17 | Home paths, private names and terminal escapes are removed where a file is written (`clean`) |
| D-127 | 2026-12-17 | The process sampler says what it could not see: a memory peak between two samples, a child that ended |
| D-129 | 2026-12-17 | `reach` sends each key once and looks for a change on the screen before anything is timed |
| D-130 | 2026-12-17 | What this repo holds is one list in the lab; a file on no list stops the copy |
| D-132 | 2026-12-17 | A second screen probe, `probes.frames`, stays connected to sway and gets each changed frame; opt-in, and its numbers do not compare with the screenshot probe's |
| D-133 | 2026-12-17 | A CSV names the metric that tells whether the right picture was shown, and its bar; under it a screen time is shown untrusted and not judged |
| D-135 | 2026-12-19 | A fit line may name the conditions it applies to; under them D-133 holds, under any other a screen time is judged as without a fit |
| D-136 | 2026-12-19 | The contender check reads a contender's CPUs against the set the caller pinned it to, and the manifest says the caller chose that set |
| D-138 | 2026-12-22 | A pointer motion of part of a pixel is its own call, `nudge`; `move_to` keeps landing on whole pixels, so no existing bench moves |
| D-139 | 2026-12-22 | The rig switches the box's implicit Vulkan layers (overlays, frame generators, capture hooks) off for what it measures, all but Mesa's device selection, by the variable each layer's own manifest names; the manifest of a run lists them |
| D-140 | 2026-12-22 | `no_titlebar` takes sway's titlebar off for a batch on a real display and gives back what sway's config sets; the value is read from the config, since sway does not tell it |
| D-141 | 2026-12-22 | A corpus can be put out of the page cache or into it before every launch, without root, and the share in memory is recorded; a launch not in the state asked for is invalid |
| D-142 | 2026-12-22 | On a CPU with fast and slow cores the manifest names both sets and the cpus a run was allowed; which kind a launch used is not recorded, since the cheap reading was wrong in half of the launches |
| D-143 | 2026-12-22 | A run with over 1.5 cores of other programs' work on its own L3 domain is marked busy in every report; the mark never changes a verdict. The bar was measured on one machine with two L3 domains |
| D-145 | 2026-12-22 | A Claude Code hook warns a session that is about to build or test while another project measures; it never blocks |
| D-146 | 2026-12-22 | A failed screen capture is tried again after a second; a second failure costs that run and not the batch, and every failure is listed |
| D-147 | 2026-12-22 | A program's own paint times are read in runs without a screen probe: on a real display even the light probe made one browser's first paint a display frame later |
| D-148 | 2026-12-22 | The process sampler takes its time when it reads the counts; before, a load that changed during a window put up to 1.7 points of error on a 3 s CPU figure |
| D-149 | 2026-12-22 | The time of a page's last byte is not reported for Firefox: its own clock stops at the first part of a streamed page, and the driver's right answer slows the page |
| D-150 | 2026-12-22 | No helper for the phases of a Python program's start: `python -X importtime` answers it |
| D-154 | 2026-12-22 | A contender can carry its own environment values, filled from a sweep's point and named in the manifest, and a hook that runs before each of its launches, untimed |
| D-155 | 2026-12-22 | A server under test is started per sweep point, waited for until its address answers, measured, and stopped with everything in its process group; a server already at that address is refused |
| D-156 | 2026-12-22 | A queue can have a time window: a step starts only if its estimate ends by `soft_at`, and the one running at `stop_at` is stopped |
| D-157 | 2026-12-22 | The manifest names the compilers of the tested binary, read from the file, and can carry one build per contender; a comparison marks different compilers |
| D-158 | 2026-12-22 | A screen time of Chromium is compared with Chromium's only: on a real display the light probe itself puts about one frame into it, at any window size, and a simple program's window shows no such frame. The cause is not found |
| D-163 | 2026-12-23 | A record names no unpublished project: what the kit reads from the machine (packages, processes, windows, commit subjects) gets the labels of the user's label map, the file llm_slop_rules' release check reads. The caller's own words stay unless it asks with `labels="all"`. Without a map nothing changes |
| D-164 | 2026-12-23 | The rig holds back the caller's variables that are named like a credential, or hold an address with a login, a known form of token or a private key; every other variable reaches the program measured, so that it runs as it does for its user. A list of what may pass was ruled out: it would change what every existing bench measures |
| D-166 | 2026-12-23 | Firefox's control port on 127.0.0.1 has no password, and Firefox has none to set: an accepted risk. Firefox takes one session, so once ours runs a second program is refused; what is left is the moment before it. `browserbench` with Firefox is for machines with one user (`SECURITY.md`) |
| D-168 | 2026-12-23 | A rig name in use is refused, with `force` too, while the process that started that rig lives (the caller and its ancestors excepted): a second start under the same name stopped the programs of a run in the middle. What a dead run left is cleared. Two runs at once need two names |
| D-169 | 2026-12-23 | What D-164 calls a known form of token is this list and nothing else: a private key (PEM, PuTTY, age); `Bearer` or `Basic` with a word behind it, at the start or after a colon; a token that carries its service's own prefix: GitHub, GitLab, Slack, OpenAI and Anthropic (`sk-`), Stripe and those built like it (`sk_live_`), SendGrid, Google (`ya29.`, `1//0`, `GOCSPX-`, `AIza`), AWS key ids, DigitalOcean, npm, PyPI, RubyGems, Docker, Hugging Face, Groq, NVIDIA, Replicate, Shopify, Square, Linear, Atlassian, Vault, Tailscale, Grafana, Notion, Postman, Sentry, Figma, Doppler, Twilio, Databricks, Mailgun, a JWT; the address of a Slack, Discord, Telegram or Teams hook; an address with a login; a `name=value` in an address, an option or a connection's words, where the name is a credential's (`?token=`, `&sig=`, `--api-key=`, `password=`) or a session's. A name counts with digits after it (`API_KEY1`). A token that its service does not mark passes unless its name says what it is. Judging a value by how random it looks was ruled out: a commit and a hash look the same, and a bench needs them |
| D-170 | 2026-12-23 | A bar that stands in the files of one side only (`# tolerance:`, `# fit:`, `# capture:`, `# frame:`) judges nothing: its rows are `bar?` and the whole compare is NOT COMPARABLE, unless the caller gives the bar (`--tolerance` and so on). Whoever makes one side's file would otherwise say how the other is judged: `m=1e99` in the file of a program five times slower read PASS. `# deterministic:` is left out: it only makes the rule stricter |
| D-171 | 2026-12-24 | What the files of the two sides say of a metric (`# tolerance:`, `# fit:`, `# capture:`, `# frame:`) has to be the same in the bar, the conditions and which metric is the capture time; where it is not, D-170 holds: `bar?`, NOT COMPARABLE. A metric that the caller names in `--fit` or `--capture` is judged by the caller's word alone, which was merged with the files' before. A time gets its floor of 3 ms only when both sides say `ms` |
| D-172 | 2026-12-24 | A record writes only what has a known harmless shape, and leaves everything else out: an address is scheme, host, port, a path of letters, digits and `._~/-` and the names in its query; a command is its first word, when nothing before it can hold another command. A list of what is bad (a login, a value) is never complete |
| D-173 | 2026-12-24 | The rig closes the one scratch directory it was given to other users (0700), also one that is there and belongs to this user; nothing in it is touched, and `status` and `down` change nothing. An entry directly in it that others can write to is refused by name |
| D-174 | 2026-12-24 | What a header line says of a metric goes through one function, `compare.what_holds`: the caller's word, else what the files of both sides say alike, holds; everything else is named as not agreed (`bar?`). `# deterministic:` too, which replaces that sentence of D-170: it also makes one run a side enough. In parity a metric is a capture metric per pair, and a flag is asked before SKIP. In `compare` a disagreement on a metric that one side alone measured does not spoil the verdict |
| D-175 | 2026-12-24 | The note of a failed browser run holds the browser's own code, the kit's own words or the kind of the error, for every page; its text is left out. Completes D-172 |
| D-176 | 2026-12-24 | A log's or a result's path is opened one name after the other, by handles. Each link on the way, in the middle too, is asked for its owner and followed by the same handle: only this user's and root's are followed, and in the middle one that a container shows as nobody's. The kernel's own links (`/dev/fd/63`) are asked too and then opened by name |
| D-177 | 2026-12-25 | (amends D-176) An owner 65534 is a stranger like any other, except where this process does not see every account by its own number (`/proc/self/uid_map` covers fewer than all 4294967295), which means in a container: there it can be root from outside. A link of such an owner is followed only where nobody else can write to the directory that holds it, sticky or not. One function, `ownership._stranger`, says it for a directory, for a link on the way and for a path's last link |
| D-178 | 2026-12-25 | A report about the public repo has one place, GitHub: issues and pull requests in its issue list, a security problem in its private form ("Report a vulnerability"). The repo's home stays git.pulec.foo, and its page leads there (`repo.toml`). "New issue" offers one form and the way to the private one, no blank issue. Against: who has no account there cannot report, and the issues are gone if GitHub closes the owner's |
| D-180 | 2026-12-25 | (amends D-177) In a container a link of 65534 is followed only where it lies in one of the system's own places: `/`, `/dev`, `/var`, compared by device and inode, and on `/proc`; and there only while nobody else can write. A directory of 65534 that others can write to is refused on the way, sticky or not, except `/tmp`, `/var/tmp` and `/dev/shm`. Reason: in there 65534 is root from outside and any other user from outside alike, and "nobody but its owner can write to this directory" says nothing while the owner is not known. Whether something lies on `/proc` is asked of `/proc/self/`: where no `/proc` is mounted its name is a directory of the disk |
| D-181 | 2026-12-27 | (amends D-180) In a container a directory of 65534 below `/tmp`, `/var/tmp` or `/dev/shm`, at any depth, is a stranger's, also when nobody else can write to it. Everywhere else such a one still passes, as `/home` and `/usr` do. Reason: below `/` every directory has a parent that is closed to others, so root made it or somebody root let in; in a place that is open to all, anybody from outside can make one, let the user work in it and close it afterwards |
| D-182 | 2026-12-30 | (amends D-178) Every text that goes public leads to GitHub: links, the package's `url`, the address of the other public projects. None calls the owner's server the repo's home. The code still goes to zabagit first, and `repo.toml` tells that site where GitHub is. Against: whoever takes the GitHub login can replace the code under the owner's name; the signed tag is what shows it |
| D-183 | 2026-12-31 | (amends D-182) One line at the top of the page, below the linked projects, names a second address where the same code lies: `Mirror: [git.pulec.foo](...)`. Every other link, each clone command, the issues and the private reports lead to GitHub as before. Against: it sends readers to a small machine, which is slow or away when too many come; the code stays reachable on GitHub then, and the line can go again | the owner, 2026-12-31, on where the link belongs: "At the top" (llm_vibecoding_standard:D-086) |
| D-184 | 2027-01-01 | (amends D-181) In a container a directory of 65534 is a stranger's below every directory that somebody else can write to, at any depth, and not only below `/tmp`, `/var/tmp` and `/dev/shm`. Each directory above it is asked: by its mode, its group and its access list, as all others are. Reason: D-181 held that everywhere else a directory has a parent that is closed to others. That is not so in a shared work directory of root's or of this user's own, open to all and sticky: there too anybody from outside can make a directory, let the user work in it and close it afterwards |
| D-185 | 2027-01-01 | (amends D-125) `check_contender` judges nothing before the process runs its program: while it is a fork that has started nothing (the kernel's `PF_FORKNOEXEC`), at the very start of its first program (an empty command line), or `unshare` that has not made its network yet, it shows the caller's network, HOME and CPUs. It waits for that up to 60 s (`start=`), then says that the program has not started; the 2 s for a claim to hold count from there. A program without the closed network is refused as before |
| D-186 | 2027-01-01 | (amends D-093) `BENCH_KIT_OURS=<pid>` names the program that runs several rigs side by side. At a rig's start and end the processes of every rig that was started below it count as the caller's, by the record each rig keeps of its starter (D-168); the reading says both numbers (`foreign_own_l3` is judged, `ours_own_l3` stands beside it). It has to be a process above the rig and not the session's systemd, or the start is refused. The in-run monitor still counts them as foreign |
| D-187 | 2027-01-01 | A queue file's `quiet_services` lists system services that would disturb its steps. Those that run are stopped in one call before the first step and read back, and started again after the last one, also after a failed step or a stop. When one does not stop, no step starts; when one does not come back, the queue ends with 1 and names it |
