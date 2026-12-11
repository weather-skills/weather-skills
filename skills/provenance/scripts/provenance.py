# /// script
# requires-python = ">=3.12,<3.13"
# dependencies = [
#   "weather-skills-core>=0.4.2",
#   "pillow",
# ]
# ///
"""Print the processing history recorded on a Zarr, figure, GeoJSON or table as a lineage, JSON, or a script that regenerates it."""

import contextlib
import io
import json
import shlex
from pathlib import Path

from weather_skills_core import DataError, UsageError, weather_skill
from weather_skills_core.provenance import (
    HISTORY_ATTR,
    SOURCE_ATTR,
    coerce_chain,
    parse_chain,
    read_raw_history,
    validate_chain,
)

DEFAULT_REPO = "https://github.com/weather-skills/weather-skills-catalog"
# Ref a step runs from when it recorded no commit.
DEFAULT_REF = "main"
# Joins whose inputs are not a repeated --input, in the order the decorator
# records them (declaration order).
JOIN_FLAGS = {
    "verify": ["--forecast", "--obs"],
    "standardize-anomaly": ["--input", "--climatology"],
    "point-value": ["--input", "--points"],
}
# Skills whose recorded args include a positional, and skills that write their
# stamped file through a flag other than --output.
POSITIONAL_ARGS = {"resolve-region": "code"}
OUTPUT_FLAGS = {"resolve-region": "--geojson"}
_EXIF_USER_COMMENT = 0x9286
# Above this many characters the human lineage prints as a summary instead.
SUMMARY_CHARS = 20_000
SUMMARY_LAST_STEPS = 3
SUMMARY_ARG_CHARS = 120
# Other files the skills stamp; core reads them (tables from their sidecar).
_OTHER_SUFFIXES = (
    ".html",
    ".htm",
    ".gif",
    ".pdf",
    ".svg",
    ".geojson",
    ".json",
    ".csv",
    ".xlsx",
    ".xlsm",
)

# Auto-populated by the version-bump CI workflow. Do not edit manually.
_SKILL_VERSION = "0.0.12"


def _parent_histories(step: dict) -> list[tuple[str, list]]:
    """``(basename, nested history)`` for every parent that recorded a subgraph."""
    value = step.get("input")
    items = value if isinstance(value, list) else [value] if isinstance(value, dict) else []
    out = []
    for item in items:
        if not isinstance(item, dict):
            continue
        history = item.get("history")
        if isinstance(history, list):
            out.append((item.get("basename") or "?", history))
    return out


def _read_raw_histories(path: Path) -> tuple[dict, str | None]:
    """``({location_key: raw_string}, weather_skills_source)`` for every history present.

    A zarr keeps one store attr; a PNG keeps tEXt keys (``weather_skills_history``
    and, for older two-input plots, ``weather_skills_history_<label>``); a JPEG
    keeps the EXIF UserComment; every other stamped file is read by core's
    ``read_raw_history``.
    """
    if not path.exists():
        raise UsageError(f"Error: {path} not found.", prefix=False)
    suffix = path.suffix.lower()
    if path.is_dir():
        import xarray as xr

        try:
            with xr.open_zarr(path, consolidated=False) as ds:
                attrs = dict(ds.attrs)
        except Exception as exc:  # noqa: BLE001
            raise UsageError(
                f"Error: could not open {path} as a zarr store: {exc}", prefix=False
            ) from None
        raw = {HISTORY_ATTR: attrs[HISTORY_ATTR]} if attrs.get(HISTORY_ATTR) else {}
        return raw, attrs.get(SOURCE_ATTR)
    if path.is_file() and suffix in (".png", ".jpg", ".jpeg"):
        from PIL import Image

        try:
            with Image.open(path) as img:
                info = dict(img.info)
                comment = img.getexif().get(_EXIF_USER_COMMENT)
        except Exception as exc:  # noqa: BLE001
            raise UsageError(
                f"Error: could not open {path} as an image: {exc}", prefix=False
            ) from None
        if suffix != ".png":
            if isinstance(comment, bytes):
                comment = comment.removeprefix(b"ASCII\x00\x00\x00").decode("utf-8", "replace")
            return ({HISTORY_ATTR: comment} if comment else {}), None
        raw = {}
        for key in sorted(info):
            if (key == HISTORY_ATTR or key.startswith(f"{HISTORY_ATTR}_")) and info[key]:
                raw[key] = info[key]
        return raw, None
    if path.is_file() and suffix in _OTHER_SUFFIXES:
        try:
            raw = read_raw_history(path)
        except Exception as exc:  # noqa: BLE001
            raise UsageError(f"Error: could not read {path}: {exc}", prefix=False) from None
        return ({HISTORY_ATTR: raw} if raw else {}), None
    raise UsageError(
        f"Error: {path} is neither a zarr directory nor a file a skill stamps "
        "(.png, .jpg, .gif, .html, .pdf, .svg, .geojson, .json, .csv, .xlsx); "
        "cannot inspect provenance.",
        prefix=False,
    )


def _read_artifact(path: Path) -> dict:
    raw, source = _read_raw_histories(path)
    chains = {}
    for key, value in raw.items():
        slot = path.name if key == HISTORY_ATTR else key[len(f"{HISTORY_ATTR}_") :]
        coerced = coerce_chain(value, f"{path.name} ({key})")
        if coerced is not None and slot not in chains:
            chains[slot] = coerced
    return {"chains": chains, "source": source, "name": path.name}


def _run_check(path: Path) -> tuple[int, str]:
    """Validate schema: 0=valid, 1=absent, 2=invalid."""
    raw_histories, _source = _read_raw_histories(path)
    if not raw_histories:
        return 1, f"no provenance found on {path}"

    violations, notes = [], []
    for key, raw in raw_histories.items():
        try:
            chain = parse_chain(raw)
        except ValueError as exc:
            violations.append(f"{key}: {exc}")
            continue
        chain_violations, chain_notes = validate_chain(chain, key)
        violations.extend(chain_violations)
        notes.extend(chain_notes)

    if violations:
        lines = [f"invalid weather_skills_history on {path}:"]
        lines += [f"  - {v}" for v in violations]
        if notes:
            lines.append("notes (not failures):")
            lines += [f"  - {n}" for n in notes]
        return 2, "\n".join(lines)

    lines = [f"valid weather_skills_history on {path}"]
    if notes:
        lines.append("notes (not failures):")
        lines += [f"  - {n}" for n in notes]
    return 0, "\n".join(lines)


def _short(text: str, limit: int | None) -> str:
    if limit is None or len(text) <= limit:
        return text
    return f"{text[:limit]}... ({len(text):,} chars)"


def _print_step(n: int, step: dict, indent: str, limit: int | None = None) -> None:
    if not isinstance(step, dict):
        print(f"{indent}{n}. (malformed entry: not an object)")
        return
    identity = f"{step.get('skill', '?')} (v{step.get('version', '?')}"
    commit = step.get("commit")
    if isinstance(commit, str) and commit:
        short = commit[:12] if len(commit) > 12 else commit
        identity += f" @{short}"
        if step.get("dirty") is True:
            identity += " dirty"
    identity += ")"
    print(f"{indent}{n}. {identity}")
    step_input = step.get("input")
    if step_input is None:
        inp = "(none -- fetcher)"
    elif isinstance(step_input, list):
        names = [i.get("basename", "?") if isinstance(i, dict) else "?" for i in step_input]
        inp = "[" + ", ".join(names) + "]"
    elif isinstance(step_input, dict):
        inp = step_input.get("basename", "?")
    else:
        inp = str(step_input)
    print(f"{indent}   input: {inp}")
    args = step.get("args") or {}
    if not isinstance(args, dict):
        print(f"{indent}   args: (malformed: not an object)")
        return
    # None means the flag was not passed; leave it out.
    shown = [f"{k}={_short(repr(v), limit)}" for k, v in sorted(args.items()) if v is not None]
    print(f"{indent}   args: " + (", ".join(shown) or "(none)"))


def _print_chain(chain: list, indent: str) -> None:
    for n, step in enumerate(chain, start=1):
        _print_step(n, step, indent)
        if not isinstance(step, dict):
            continue
        branches = _parent_histories(step)
        if len(branches) < 2:
            continue
        for idx, (basename, history) in enumerate(branches):
            label = chr(ord("a") + idx) if idx < 26 else str(idx)
            print(f"{indent}   input branch {label} ({basename}):")
            if not history:
                print(f"{indent}     (no recorded history)")
                continue
            _print_chain(history, indent + "     ")


def _render_human(data: dict) -> None:
    chains = data["chains"]
    source = data.get("source")
    if source:
        print(f"weather_skills_source: {source}")
        print()
    multi = len(chains) > 1
    first = True
    for label, chain in chains.items():
        if not first:
            print()
        first = False
        if multi:
            print(f"branch {label}:")
        indent = "  " if multi else ""
        _print_chain(chain, indent)


def _distinct_steps(chains: dict) -> tuple[int, dict]:
    """``(recorded step count, {key: step})`` over every chain and nested input history.

    A step's key is its JSON without the nested input histories, so a step copied
    into several branches counts once.
    """
    recorded, distinct = 0, {}
    stack = [step for chain in chains.values() for step in chain]
    while stack:
        step = stack.pop()
        recorded += 1
        if not isinstance(step, dict):
            continue
        for _basename, history in _parent_histories(step):
            stack.extend(history)
        value = step.get("input")
        items = value if isinstance(value, list) else [value] if isinstance(value, dict) else []
        refs = [
            {k: v for k, v in i.items() if k != "history"} if isinstance(i, dict) else i
            for i in items
        ]
        bare = {**step, "input": refs if isinstance(value, list) else (refs[0] if refs else value)}
        distinct.setdefault(json.dumps(bare, sort_keys=True, default=str), step)
    return recorded, distinct


def _render_summary(data: dict) -> None:
    chains = data["chains"]
    recorded, distinct = _distinct_steps(chains)
    steps = [s for s in distinct.values() if isinstance(s, dict)]
    if data.get("source"):
        print(f"weather_skills_source: {data['source']}")
        print()
    print(
        f"Summary of {data['name']}: the full lineage is longer than {SUMMARY_CHARS:,} characters "
        f"({recorded:,} recorded steps, {len(distinct):,} distinct)."
    )
    print()
    sources = [s for s in steps if s.get("input") is None]
    print(f"Data sources ({len(sources)} distinct fetches):")
    # One line per fetch skill: an arg every fetch shares prints once; one that
    # differs prints its count and its lowest and highest value.
    by_skill = {}
    for step in sources:
        args = step.get("args") if isinstance(step.get("args"), dict) else {}
        by_skill.setdefault(step.get("skill", "?"), []).append(args)
    for skill, arg_sets in by_skill.items():
        shown = []
        for key in sorted({k for args in arg_sets for k in args}):
            values = sorted({repr(args.get(key)) for args in arg_sets} - {"None"})
            if len(values) == 1:
                shown.append(f"{key}={_short(values[0], SUMMARY_ARG_CHARS)}")
            elif values:
                low, high = (
                    _short(values[0], SUMMARY_ARG_CHARS),
                    _short(values[-1], SUMMARY_ARG_CHARS),
                )
                shown.append(f"{key}: {len(values)} values, {low} .. {high}")
        print(f"  {skill} ({len(arg_sets)}x): " + (", ".join(shown) or "(no args)"))
    for label, chain in chains.items():
        last = chain[-SUMMARY_LAST_STEPS:]
        print()
        print(
            f"Last {len(last)} of {len(chain)} steps"
            + (f" (branch {label}):" if len(chains) > 1 else ":")
        )
        for n, step in enumerate(last, start=len(chain) - len(last) + 1):
            _print_step(n, step, "  ", SUMMARY_ARG_CHARS)
    dirty = sum(1 for s in steps if s.get("dirty") is True)
    unpinned = sum(1 for s in steps if not s.get("commit"))
    if dirty or unpinned:
        print()
        print("Warnings:")
        if dirty:
            print(f"  {dirty} step(s) ran from a working tree with uncommitted changes.")
        if unpinned:
            print(f"  {unpinned} step(s) recorded no commit.")
    print()
    print(
        "Pass --full for the whole lineage, --format json for the raw history, "
        "or --format script to regenerate the file."
    )


def _command(step: dict, inputs: list, output: str) -> str:
    skill = step.get("skill", "?")
    args = step.get("args") if isinstance(step.get("args"), dict) else {}
    repo = step.get("repo") if isinstance(step.get("repo"), str) and step["repo"] else DEFAULT_REPO
    commit = step.get("commit")
    ref = commit if isinstance(commit, str) and commit else DEFAULT_REF
    # Run the skill's one script from a checkout at that ref, as skills-runner
    # does: works for any repo, whatever its CLI was called at that commit.
    script = f'"$(_script {shlex.quote(repo)} {shlex.quote(ref)} {shlex.quote(skill)})"'
    parts = ["uv", "run", "--script", script]
    positional = POSITIONAL_ARGS.get(skill)
    if positional in args:
        parts.append(shlex.quote(str(args[positional])))
    for dest, value in sorted(args.items()):
        if dest == positional:
            continue
        flag = "--" + dest.replace("_", "-")
        if value is None or value is False:
            continue
        if value is True:
            parts.append(flag)
            continue
        for item in value if isinstance(value, list) else [value]:
            if isinstance(item, list):
                # append + nargs="+" (`-v tp t2m`): one flag, several values.
                parts += [flag] + [shlex.quote(str(v)) for v in item]
            elif isinstance(item, dict):
                # A structured arg (a JSON spec) goes back as JSON, not a repr.
                parts += [flag, shlex.quote(json.dumps(item, sort_keys=True))]
            else:
                parts += [flag, shlex.quote(str(item))]
    for flag, path in inputs:
        parts += [flag, shlex.quote(path)]
    parts += [OUTPUT_FLAGS.get(skill, "--output"), shlex.quote(output)]
    line = " ".join(parts)
    if step.get("dirty") is True:
        return (
            f"# dirty working tree when this step ran; commit {step.get('commit')} "
            f"may not match what executed\n{line}"
        )
    return line


def _recorded_path(item) -> tuple:
    """``(path, sep, name)`` of a recorded PATH or PATH=NAME arg item."""
    path, sep, name = str(item).rpartition("=")
    return (path, sep, name) if sep else (str(item), "", "")


def _emit_graph(chain: list, prefix: str, final_output: str) -> list:
    """Emit one command per step; a join step first reproduces each parent subgraph.

    A join can sit anywhere on the path (its output feeding later steps), so every
    step is checked, and nested joins recurse.

    A step whose args name every file it read (core records each input's path)
    is replayed from its args alone: each named file becomes the file the replay
    makes for it, and a file with no history is read from its recorded path.
    A step whose args do not name its inputs gets its input flags added.
    """
    lines = []
    prev = None
    n = len(chain)
    for i, step in enumerate(chain, start=1):
        if not isinstance(step, dict):
            lines.append(f"# (malformed entry skipped: not an object) -- step {i}")
            continue
        skill = step.get("skill", "?")
        step_input = step.get("input")
        output = final_output if i == n else f"{prefix}{i}.zarr"
        flags = JOIN_FLAGS.get(skill, [])
        branches = _parent_histories(step)
        args = step.get("args") if isinstance(step.get("args"), dict) else {}
        read = [
            item.get("basename")
            for item in (step_input if isinstance(step_input, list) else [step_input])
            if isinstance(item, dict)
        ]
        named = {
            Path(_recorded_path(v)[0]).name
            for value in args.values()
            for v in (value if isinstance(value, list) else [value])
            if isinstance(v, str)
        }
        recorded = bool(read) and all(name in named for name in read)
        # Basename of each file this step read -> the file the replay makes for it.
        replay = {}

        if len(branches) >= 2:
            branch_outputs = []
            for idx, (basename, history) in enumerate(branches):
                label = chr(ord("a") + idx) if idx < 26 else str(idx)
                branch_out = f"{prefix}{label}.zarr" if prefix != "step" else f"{label}.zarr"
                lines.append(f"# --- input branch {label} ---")
                if history:
                    lines += _emit_graph(history, f"{prefix}{label}_", branch_out)
                    replay[basename] = branch_out
                elif recorded:
                    lines.append(f"# branch {label} is {basename}, read from its recorded path.")
                else:
                    lines.append(
                        f"# branch {label} records no steps; "
                        f"supply {basename} as {branch_out} yourself."
                    )
                branch_outputs.append(branch_out)
                lines.append("")
            lines.append(f"# --- combine the input branches ({skill}) ---")
            inputs = [
                (flags[j] if j < len(flags) else "--input", out)
                for j, out in enumerate(branch_outputs)
            ]
        elif isinstance(step_input, list):
            inputs = []
            for j, item in enumerate(step_input):
                flag = flags[j] if j < len(flags) else "--input"
                if j == 0 and prev is not None:
                    inputs.append((flag, prev))
                else:
                    name = item.get("basename", "?") if isinstance(item, dict) else "?"
                    inputs.append((flag, name))
        elif step_input is None:
            inputs = []
        elif prev is not None:
            inputs = [("--input", prev)]
        elif recorded:
            inputs = []
        else:
            lines.append(f"# step {i} ({skill})'s input is an artifact outside this chain;")
            lines.append("# reproduce it separately and replace <UPSTREAM> below.")
            inputs = [("--input", "<UPSTREAM>")]

        if recorded:
            if prev is not None and len(branches) < 2:
                replay[read[0]] = prev
            relinked = {}
            for dest, value in args.items():
                items = []
                for item in value if isinstance(value, list) else [value]:
                    path, sep, name = (
                        _recorded_path(item) if isinstance(item, str) else ("", "", "")
                    )
                    base = Path(path).name
                    items.append(replay[base] + sep + name if base in replay else item)
                relinked[dest] = items if isinstance(value, list) else items[0]
            step, inputs = {**step, "args": relinked}, []

        lines.append(_command(step, inputs, output))
        prev = output
    return lines


def _with_checkout_helper(lines: list) -> list:
    """Define ``_script`` after the header when a step runs from a repo checkout."""
    if not any("$(_script " in line for line in lines):
        return lines
    helper = [
        "# Clone each repo once per ref into ./_checkouts and print the skill's script.",
        "# Skills sit at skills/<pack>/<skill> or skills/<skill>.",
        "_script() {",
        '  local dir="_checkouts/${1##*/}@$2"',
        '  if [ ! -d "$dir" ]; then',
        "    # A ref that won't check out must not leave the default branch behind.",
        '    if ! { git clone -q "$1" "$dir" && git -C "$dir" checkout -q "$2"; }; then',
        '      rm -rf "$dir"',
        '      echo "_script: cannot check out $1 at $2" >&2',
        "      return 1",
        "    fi",
        "  fi",
        '  for f in "$dir"/skills/*/"$3"/scripts/*.py "$dir"/skills/"$3"/scripts/*.py; do',
        '    if [ -e "$f" ]; then echo "$f"; return; fi',
        "  done",
        '  echo "_script: no script for $3 in $dir" >&2',
        "  return 1",
        "}",
        "",
    ]
    return lines[:4] + helper + lines[4:]


def _render_script(data: dict) -> None:
    chains = data["chains"]
    name = data.get("name", "artifact")
    lines = [
        "#!/usr/bin/env bash",
        "# Reproduction script generated by the `provenance` skill.",
        "set -eo pipefail",
        "",
    ]

    if len(chains) <= 1:
        chain = next(iter(chains.values()))
        lines += _emit_graph(chain, prefix="step", final_output=name)
        print("\n".join(_with_checkout_helper(lines)))
        return

    terminal = None
    branch_outputs = []
    for label, chain in chains.items():
        if not chain:
            continue
        terminal = chain[-1]
        sub = chain[:-1]
        branch_out = f"{label}.zarr"
        lines.append(f"# --- input branch {label} ---")
        if sub:
            lines += _emit_graph(sub, prefix=f"{label}_", final_output=branch_out)
        else:
            lines.append(
                f"# branch {label} records no steps before the final step; "
                f"supply {branch_out} yourself."
            )
        branch_outputs.append((label, branch_out))
        lines.append("")

    lines.append("# --- combine into the final step ---")
    if terminal is not None:
        if not isinstance(terminal, dict):
            lines.append("# (malformed terminal step skipped: not an object)")
        else:
            labels = [lab for lab, _ in branch_outputs]
            if set(labels) <= {"forecast", "mclimate"}:
                order = {"forecast": 0, "mclimate": 1}
                ordered = sorted(branch_outputs, key=lambda x: order.get(x[0], 99))
                ins = [("--" + lab, out) for lab, out in ordered]
            else:
                ordered = sorted(branch_outputs, key=lambda x: x[0])
                ins = [("--input", out) for _, out in ordered]
            lines.append(_command(terminal, ins, name))
    print("\n".join(_with_checkout_helper(lines)))


@weather_skill(
    name="provenance",
    version=_SKILL_VERSION,
    output=False,
)
@weather_skill.argument(
    "-i",
    "--input",
    required=True,
    help="Artifact to inspect: a zarr dir, a figure, a GeoJSON, or a CSV/Excel table.",
)
@weather_skill.argument(
    "--format",
    choices=["human", "json", "script"],
    default="human",
    help="Output view: human-readable lineage, raw JSON chain, or a reproduction script.",
)
@weather_skill.argument(
    "--check",
    action="store_true",
    help="Validate weather_skills_history schema (exit 0/1/2).",
)
@weather_skill.argument(
    "--full",
    action="store_true",
    help="Print the whole human lineage even when it is long (by default a long lineage prints as a summary).",
)
def provenance(input, format, check, full, **kwargs):
    """Print the processing history recorded on a Zarr, figure, GeoJSON or table as a lineage, JSON, or a script that regenerates it."""
    if check:
        code, report = _run_check(Path(input))
        if code == 0:
            print(report)
            return
        if code == 1:
            raise DataError(report, prefix=False)
        raise UsageError(report, prefix=False)

    data = _read_artifact(Path(input))
    if not data["chains"]:
        print(f"no provenance recorded on {input}")
        return

    if format == "human":
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            _render_human(data)
        if full or len(buf.getvalue()) <= SUMMARY_CHARS:
            print(buf.getvalue(), end="")
        else:
            _render_summary(data)
    elif format == "json":
        chains = data["chains"]
        payload = next(iter(chains.values())) if len(chains) == 1 else chains
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        _render_script(data)


if __name__ == "__main__":
    provenance()
