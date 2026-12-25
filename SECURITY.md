# Security policy

bench_kit starts the programs you name, as you, on your own machine. The private session keeps a benchmarked program away
from your settings, your sound and the network so that a measurement is clean. **It is not a security sandbox:** do not
use it to run a program you do not trust.

It sends nothing anywhere. `browserbench` loads the pages you give it, in a browser. Chromium runs in its own sandbox there.
Firefox is steered over a port on 127.0.0.1 that asks for no password. It takes one session, and `browserbench` opens that
one as soon as Firefox is up; a program of another user that is faster can take over that browser and read your files
through it (D-166, an accepted risk). **Use `browserbench` with Firefox on single-user machines only.** The kit opens no
other port.

## How to report
Privately, on GitHub: https://github.com/Pulecz/bench_kit/security/advisories/new (the Security tab, "Report a
vulnerability"). Please open no public issue for it. A security problem is one that lets a benchmarked program, a web page or
another user of the machine do more to you than they could do anyway.

Include what you found, how to reproduce it, and the version (`cat VERSION`). You get a reply that the report was seen; no
fix time is promised. The release that fixes it names the hole in its `CHANGELOG.md`, and you, unless you ask not to be named.
Please do not publish the details before that release, or 90 days after your report, whichever comes first.
