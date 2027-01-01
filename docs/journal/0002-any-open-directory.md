# 0002 - 2027-01-01: 0.4.19, any directory that is open to others

- **Date:** 2027-01-01
- **Commits:** (this entry's commit)
- **Tier:** 2 (the kit's code from the lab)
- **Decisions:** D-184 (amends D-181)

## What was done
- auditer read 0.4.18 by hand and found one place, rated low, beside the repair in it. Inside a container the kit
  refused a stranger's closed directory in `/tmp`, `/var/tmp` and `/dev/shm`. In any other directory that is open to all
  it was still accepted. Now each directory above is asked whether others can write to it.
- The documents' checks are those of llm_slop_rules 2.44.2.

## Assumptions + risks
- **Assumed:** a directory of 65534 whose parents are all closed to others is root's, as `/home` is. **Would break if:**
  whoever set the container up mounted a stranger's directory there.

## How to verify
- `python -m unittest tests.test_strangers.Files`, and the same with `unshare --user --map-current-user` before it.
