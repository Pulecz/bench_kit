# Security policy

bench_kit starts the programs you name, as you, on your own machine. The private session keeps a benchmarked program away
from your settings, your sound and the network so that a measurement is clean. **It is not a security sandbox:** do not
use it to run a program you do not trust.

It sends nothing anywhere. `browserbench` loads the pages you give it, in a browser. Chromium runs in its own sandbox there.
Firefox is steered over a port on 127.0.0.1 that asks for no password. It takes one session, and `browserbench` opens that
one as soon as Firefox is up; a program of another user that is faster can take over that browser and read your files
through it (D-166, an accepted risk). **Use `browserbench` with Firefox on single-user machines only.** The kit opens no
other port.

Report a problem as an ordinary issue (`CONTRIBUTING.md`). If it would let a benchmarked program or a web page do more to a
user than that program could do anyway, do not write the details in a public issue: say only that you have such a report,
and wait for an answer. No fix time is promised.
