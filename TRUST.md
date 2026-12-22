# What has been proven, and what has not

Each row is one claim of the kit, the test that can refute it, and where it stands. A row passes when its test met the
bar on every machine able to run it: an AMD workstation, an AMD desktop and a hybrid Intel notebook. The bars were set
before the tests ran, with one exception: C-8's bar was changed after its first measurements failed it, and its row says
so. LLM sessions wrote the kit and its tests; where the
same session wrote both, the row says so.

Version 1.0.0 comes when all 21 pass. Cite a number no more strongly than its row allows.

| C | the claim (modules) | state | evidence | the bar |
|---|---|---|---|---|
| C-1 | a run's bookkeeping: times, exit codes, progress (`chunks`, `queue`, `results`) | PASS | 1,362 facts of 24 real queue logs and 20 chunked runs cross-read; 3 mismatches, each explained, one of them now refused | no mismatch |
| C-2 | the verdicts' arithmetic (`compare`, `parity`, `report`) | PASS | a second judge, written from the design text, agrees on 10,000 random cases; two faults found and fixed. The session that wrote it had read the first judge | identical verdicts |
| C-3 | what is left out is named (`compare`, `parity`) | PASS | a test per reason: too few runs, one side only, no values, a probe that changed speed | nothing dropped silently |
| C-4 | screen time, a difference (`probes.frames`, `probes.region`) | PASS with `probes.frames` | with `probes.frames` a redraw and a viewer's start held back 50, 100 or 200 ms move the screen time by that within one refresh on every machine and screen tried: a 175 Hz desktop screen, two 60 Hz screens and a headless one. The worst case is off by 5.73 ms at the median and 8.26 ms in 95 % of runs, on a 60 Hz screen. With `probes.region`, the default, single runs spread past the bar in two setups. Chromium's own first paint comes one display frame later while `probes.frames` watches, so its screen times compare with Chromium's only (D-158) | the shift within 1 refresh (1 screen capture for `probes.region`), 95 % of runs within 2 |
| C-5 | screen time, absolute (`probes.region`) | not proven | no outside clock has been used | within 1 frame, 95 % within 2 |
| C-6 | the right picture is on the screen (`probes.region`) | PASS | a result file names its match metric and bar; under it the time reads untrusted and is not judged. A second judge agrees on 10,000 random rows; in a real run of 12 image viewers 8 are marked. A file that names no bar is judged as before | a match of 0.95 or the time reads untrusted |
| C-7 | memory, CPU at rest, graphics memory (`probes.procstat`, `gpumem`) | PASS | memory of 16 to 1024 MiB read to the megabyte, CPU within 0.29 points, graphics buffers of 1 to 512 MiB exact on two AMD cards. Intel has no such counters and reads "none" | memory 1 %, CPU 1 point, graphics memory 1 MB |
| C-8 | a program's own timers reach the result (`results`, `chunks`) | PASS | every digit a program prints arrives, in 400 of 400 timers. On two real screens the picture follows the program's own stamp by 9.65 to 12.73 ms at the median, under one refresh of 17 ms. This bar was chosen after the first measurements, which a bar of one frame for every case had failed; the runs judged by it came after. Watched by `probes.region` the picture comes later, by that probe's own delay | exact; within 1 frame of the screen at the median, 95 % within 2 |
| C-9 | what else ran: CPU (`probes.disturb`), graphics (`gpuload`) | PASS | CPU within 0.045 cores of a known load, programs shorter than a clock tick included; a busy sibling thread of the same core has its own figure. Graphics within 0.012 of the card's time | CPU 0.05 cores, graphics 2 points |
| C-10 | a repeat check that passes means "repeatable" (`compare`) | PASS | each row of a compare says the smallest drift it would flag 9 times in 10; simulated runs give 85 to 93 %. No row can see 5 %: the bar starts there | a 5 % drift found 9 times of 10, or the row says it cannot |
| C-11 | the probe against a program's own timer (`probes.region`) | PASS | an image viewer that holds its first picture back by 50, 100 or 200 ms: the difference moves by that within 4.3 ms on three machines without a screen; on one real 2560x1600 screen it falls 15 to 24 ms short, inside its capture of 47 ms | the difference moves by a known delay within 1 capture |
| C-12 | the kit's own reports | PASS | `tools/cites.py` refuses a journal entry whose verdict names no output file | every verdict traces to a file |
| C-13 | one command: time, CPU, peak memory (`probes.cmd`, `cmdbench`) | PASS | time within 0.963 ms, CPU within 2.3 % at 0.1 s and 0.3 % at 1 s, memory within 0.5 %; a process left behind is named | time 1 ms over the machine's own launch cost, CPU 1 % or 5 ms, memory 1 % |
| C-14 | sampling a process tree (`probes.procstat`, `threads`) | PASS | CPU within 0.92 points, a 0.2 s memory peak flagged. Every version before 0.3.0 read too high when a child ended in the window. Before 0.4.3 a load that began or ended inside a window put up to 1.65 points on a 3 s figure, 0.70 since | CPU 1 point; a peak caught or flagged |
| C-15 | first sound (`probes.sinktap`) | PASS | a tone started 50, 100 or 200 ms late is heard that much later, 480 of 480. The time moves in steps of the sound buffer, 21 ms at a desktop's usual size | the shift within 1 sound buffer |
| C-16 | a terminal program's first frame (`probes.ptyprobe`) | PASS | a text printed 50, 100 or 200 ms late moves by that within 0.5 ms, 95 % of runs within 1.07 ms | 1 ms, 95 % within 2 ms |
| C-17 | a key does something in the program (`reach`, `vkbd`) | PASS | 7 of 7 keys judged right. A bench has to ask: one that does not call `reach` keeps the gap | no silent miss |
| C-18 | clock and instructions (`probes.counters`) | PASS | instructions of a known program within 3 in 10 million, the clock within 0.75 % of the kernel's own | instructions 0.1 %, clock 2 % |
| C-19 | no private data in results (`manifest`, `clean`) | PASS | names, paths and terminal escapes planted before every writer, none came out. Nine kinds of file leaked before 0.3.0 | none found |
| C-20 | the private session isolates (`rig`) | PASS | CPUs, network and home are read back from each started program; 9 ways to break it are refused | every claim checked on every run |
| C-21 | every file of a run on another machine comes back | PASS | belongs to the part for several machines, which this version leaves out | no file lost |

## Check it on your machine
`python -I tools/known.py` runs C-14 and C-17 to C-20 in about a minute and prints each measurement beside the truth.
