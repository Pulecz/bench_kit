# 0003 - 2027-01-01: 0.4.20, a program that has not started yet, the caller's own rigs, and services kept quiet

- **Commits:** (this)
- **Decisions:** D-185 (amends D-125), D-186 (amends D-093), D-187

> Plain English. On a very busy computer the kit took a program that was only slow to start for one that has the network it
> should not have. A project that runs its test suites side by side had one of them refused because of the others. Both are
> repaired. And a run file can now name services that must be quiet while it runs: they are stopped first and started again
> at the end.

## What + why
1. **"Not yet" is told from "broken"** (D-185). Before a program runs, its process is a fork of the caller and then `unshare`,
   and in both it still has the caller's network. The rig waited two seconds and then called that a broken promise. It now
   asks the process itself whether it runs its program yet, for 60 seconds at most, and says so when it does not.
2. **`BENCH_KIT_OURS=<pid>`** (D-186) names the program that runs several rigs side by side. What those rigs use does not count
   as somebody else's load when another of them starts. It has to be a process above the rig. Both numbers are recorded, and a
   measurement beside them still counts as disturbed.
3. **`quiet_services`** in a queue file (D-187). What runs of the list is stopped and read back before the first step and
   started again after the last one, also after a failure or a stop.

## Assumptions + risks
- **Assumed:** the rig's network wrapper stands directly before the program. **Would break if:** another program in front of it
  takes longer than two seconds to start it.
- **Assumed:** whoever sets `BENCH_KIT_OURS` runs only its own work below that process.
- A queue that is killed with SIGKILL, or a power cut, leaves the services stopped; `series.log` names them.
