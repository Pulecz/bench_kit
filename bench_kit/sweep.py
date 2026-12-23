# SPDX-License-Identifier: GPL-3.0-or-later
"""Parameter sweeps (D-018; RESEARCH_benchmark_tools.md section 1): named value lists -> the product of
points, each point a contender. Every harness in the field builds its runs this way (hyperfine `-P` / `-L`
with `{VAR}`, JUBE parametersets, asv `params`, ReFrame `parameter()`, Hydra `-m`, Google Benchmark
`ArgsProduct`); a solver workbench built its 25 by hand.

    space = {"eps": ["1e-4", "2e-8"], "depth": [2, 3, 4]}
    for p in sweep.points(space):                  # {'eps': '1e-4', 'depth': 2}, ... six, the first key slowest
        cid = sweep.ident(p)                       # 'eps=1e-4,depth=2'
        argv = sweep.argv(["main_coarse", "--eps", "{eps}", "--multilevel", "11,{depth}"], p)
    manifest.static(..., contenders={sweep.ident(p): " ".join(sweep.argv(T, p)) for p in sweep.points(space)},
                    extra={"sweep": sweep.record(space)})
    cs = sweep.contenders(["tar", "-cf", "{work}/out.tar", "-C", "{corpus}", "."], {"level": [1, 9]}, version="tar 1.35")
    cmdbench.run(cs, corpus, "mixed", 5, csv_path, REPO, sweep=space)       # records the space in the manifest
    # a parameter the program reads from its environment (T-054): the point fills `env` as it fills argv
    cs = sweep.contenders(["ask-server", "{corpus}"], {"kv": ["f16", "q8_0"]}, env={"OLLAMA_KV_CACHE_TYPE": "{kv}"})

The id is the contract: `name=value` pairs joined by commas in the space's key order, so a sweep's rows compare
by name across runs (D-009) and sort by parameter. Substitution is strict both ways: a `{name}` the point does not
hold fails, and a parameter no token and no environment value uses fails (a sweep over an ignored flag measures
nothing); the `extra`
names (`work`, `corpus` in `contenders`) may go unused. Values are written with `str()`; argv is a list, so
nothing is quoted. A space is a project's to name (D-001); the kit only unrolls it.

    python -I tools/sweep.py eps=1e-4,2e-8 depth=2,3,4 [--env NAME={eps}] -- main_coarse --eps {eps} --multilevel 11,{depth}
"""
import itertools
import re
import sys

from . import clean

PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")


def points(space):
    """Every combination of the space's value lists as dicts, the first key varying slowest (itertools.product)."""
    if not space:
        raise ValueError("sweep: an empty space")
    names = list(space)
    for n in names:
        if not list(space[n]):
            raise ValueError(f"sweep: no values for {n!r}")
    return [dict(zip(names, combo)) for combo in itertools.product(*(list(space[n]) for n in names))]


def ident(point):
    """'name=value,name=value' in the point's key order: the contender id."""
    return ",".join(f"{k}={v}" for k, v in point.items())


def argv(template, point, extra=None):
    """The template's tokens with every `{name}` replaced by the point's value (or `extra`'s), a new list.
    Fails on a placeholder the point does not hold and on a parameter no token uses."""
    return fill(template, None, point, extra)[0]


def fill(template, env, point, extra=None):
    """(argv, environment) of one point: `argv`, and the values of the `env` template ({NAME: "text with {name}"}) filled
    the same way (T-054). A parameter used in either one is used. The names are taken as they are."""
    values = {**(extra or {}), **point}
    used = set()

    def put(tok):
        tok = str(tok)

        def sub(m):
            name = m.group(1)
            if name not in values:
                raise ValueError(f"sweep: {{{name}}} in {tok!r} is not a parameter of the point {ident(point)!r}")
            used.add(name)
            return str(values[name])
        return PLACEHOLDER.sub(sub, tok)
    out = [put(tok) for tok in template]
    out_env = {str(k): put(v) for k, v in (env or {}).items()}
    unused = [k for k in point if k not in used]
    if unused:
        raise ValueError(f"sweep: parameter(s) {unused} appear nowhere in the template {list(map(str, template))}"
                         + (f" or in the environment {dict(env)}" if env else ""))
    return out, out_env


def record(space):
    """{id: point} for every point: what was swept, for the manifest (`extra={"sweep": ...}`)."""
    return {ident(p): p for p in points(space)}


def contenders(template, space, version="", verify=None, env=None, before=None):
    """One `cmdbench.Contender` per point: id = `ident(point)`, argv = the template with the point plus
    `{work}` and `{corpus}` (the launch's dirs, as cmdbench hands them), `version` a string or a callable of
    the point, `verify` and `before` cmdbench's hooks, `env` a template of environment values, filled like argv."""
    from .cmdbench import Contender
    out = []
    for p in points(space):
        def mk(work, corpus, p=p, part=0):
            return fill(template, env, p, {"work": str(work), "corpus": str(corpus)})[part]
        out.append(Contender(ident(p), mk, version(p) if callable(version) else version, verify, before=before,
                             env=(lambda work, corpus, mk=mk: mk(work, corpus, part=1)) if env else None))
    return out


def parse_space(args):
    """['eps=1e-4,2e-8', 'depth=2,3,4'] -> {'eps': ['1e-4', '2e-8'], 'depth': ['2', '3', '4']} (strings: the
    CLI has no types; a project's own code passes typed lists)."""
    space = {}
    for a in args:
        name, eq, vals = a.partition("=")
        if not eq or not name or not vals:
            raise SystemExit(f"sweep: want name=v1,v2,..., got {a!r}")
        space[name] = vals.split(",")
    return space


@clean.program
def main(argv_=None):
    """Print every point's id and argv: a check of a space and its template before a run."""
    args = list(sys.argv[1:] if argv_ is None else argv_)
    if "--" not in args or args.index("--") == 0:
        clean.say(__doc__.strip().splitlines()[-1].strip(), file=sys.stderr)
        return 2
    i = args.index("--")
    opts, template, env = args[:i], args[i + 1:], {}
    while "--env" in opts:
        j = opts.index("--env")
        name, eq, value = (opts[j + 1] if j + 1 < len(opts) else "").partition("=")
        if not eq or not name:
            raise SystemExit("sweep: want --env NAME=VALUE")
        env[name] = value
        del opts[j:j + 2]
    space = parse_space(opts)
    for p in points(space):
        words, values = fill(template, env, p)
        clean.tell(f"{ident(p)}\t{' '.join([f'{k}={v}' for k, v in values.items()] + words)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
