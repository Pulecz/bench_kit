# What bench_kit cannot say yet

Read this before you quote a number.

## Not proven yet
The kit has 21 claims, each with its own test. **Twenty have passed, one has not** ([TRUST.md](../TRUST.md) has them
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

## When a difference counts
- A difference counts only when it is over 5 % (and 3 ms) **and** over the spread of the runs, with five runs or more a
  side. Anything else is shown as "not comparable" or "informal", never as a pass.
- The rig refuses to start when other programs keep the processor busy, and says which. A run they disturbed later is
  marked busy in every report; the mark never changes a verdict.

## Platforms
- **Arch Linux with sway: supported.** Tested on an AMD workstation, an AMD desktop and an Intel notebook.
- **Other Linux distributions:** not tested. The rig needs sway (1.12 here), PipeWire, util-linux and a kernel that lets a
  user create a network namespace. Package lists in a record come from `pacman`.
- **X11 desktops, macOS, Windows:** not supported. The command-line half alone may work on X11; nobody has tried.

Running benches on several machines at once is left out of this version.

`known` says why when it cannot run a case. Optional: `perf` (clock and instructions), `python-evdev` (keys on your real
display), `rust` (`probes.sinktap`).
