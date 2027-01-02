# What is in bench_kit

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
| `chunks`, `queue`, `marker` | long runs in pieces, several in a row, inside a time window if you set one, with services stopped meanwhile if you name them, and a mark so two do not overlap |
| `browserbench` | page times in Chromium and Firefox |
| `known` | the kit's instruments against work of known size, on your machine |
