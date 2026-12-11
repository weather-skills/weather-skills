# /// script
# requires-python = ">=3.12,<3.13"
# dependencies = [
#   "weather-skills-core>=0.4.0",
#   "pandas",
# ]
# ///
"""Print a short summary of a Zarr: dimensions, coordinates, and each variable's dims, dtype and units; value statistics on request."""

import json
import math

import numpy as np
from weather_skills_core import Dataset, UsageError, weather_skill

# Auto-populated by the version-bump CI workflow. Do not edit manually.
_SKILL_VERSION = "0.0.11"

# Hard output limits, so one call can't flood the caller's context.
_MAX_VALUES_CAP = 100  # values per coordinate and per data sample
_MAX_VARS = 20  # data variables summarized without --var
_MAX_NAMES = 50  # names listed for the data variables left out
_MAX_ATTR_CHARS = 200  # characters per attribute value
# Variable attrs worth showing: what the values are and how they were made.
_KEY_ATTRS = (
    "long_name",
    "standard_name",
    "cell_methods",
    "aggregation_period",
    "data_interval",
)


def _plain(da):
    return da.pint.magnitude if getattr(getattr(da, "pint", None), "units", None) else da


def _numpy(da):
    data = _plain(da)
    data = data.values if hasattr(data, "values") else data
    return np.asarray(data.compute() if hasattr(data, "compute") else data)


def _units(da):
    u = getattr(getattr(da, "pint", None), "units", None)
    if u is not None:
        return f"{u:~cf}"
    return da.attrs.get("units") or None


def _fmt(v):
    if isinstance(v, np.datetime64):
        s = str(np.datetime_as_string(v, timezone="naive"))
        return s.split("T", 1)[0] if "T00:00:00" in s else s
    if isinstance(v, np.timedelta64):
        # Lead times as "7 days" / "0 days 03:00:00", not raw nanoseconds.
        import pandas as pd

        td = pd.Timedelta(v)
        if pd.isna(td):
            return "NaT"
        if td % pd.Timedelta(days=1) == pd.Timedelta(0):
            return f"{td.days} day" if td.days == 1 else f"{td.days} days"
        return str(td)
    v = v.item() if isinstance(v, np.generic) else v
    return v if type(v) in (int, float, str, bool) else str(v)


def _jsonable(v):
    if isinstance(v, float) and not math.isfinite(v):
        return None
    return v


def _show(v):
    if v is None:
        return "nan"
    if isinstance(v, float):
        return "nan" if not math.isfinite(v) else f"{v:g}"
    return str(v)


def _clip(v):
    s = str(v)
    return s if len(s) <= _MAX_ATTR_CHARS else f"{s[:_MAX_ATTR_CHARS]}… ({len(s)} chars)"


def _split_spec(ds, flag, spec):
    dim, sep, value = spec.partition("=")
    if not sep or not value:
        raise UsageError(f"{flag} {spec!r}: expected DIM=VALUE.")
    if dim not in ds.dims:
        raise UsageError(
            f"{flag} {spec!r}: no dimension {dim!r}; dimensions: {', '.join(map(str, ds.dims))}."
        )
    return dim, value


def _apply_isel(ds, spec):
    dim, value = _split_spec(ds, "--isel", spec)
    try:
        if ":" in value:
            start, stop = (int(x) if x else None for x in value.split(":", 1))
            out = ds.isel({dim: slice(start, stop)})
        else:
            out = ds.isel({dim: int(value)})
    except ValueError:
        raise UsageError(f"--isel {spec!r}: positions must be integers.") from None
    except IndexError:
        raise UsageError(f"--isel {spec!r}: {dim} has {ds.sizes[dim]} entries.") from None
    if dim in out.dims and not out.sizes[dim]:
        raise UsageError(f"--isel {spec!r}: selects nothing; {dim} has {ds.sizes[dim]} entries.")
    return out


def _apply_sel(ds, spec):
    dim, value = _split_spec(ds, "--sel", spec)
    if dim not in ds.coords:
        raise UsageError(f"--sel {spec!r}: {dim} has no coordinate values; use --isel.")
    numeric = ds[dim].dtype.kind in "iuf"
    span = f"{_show(_fmt(ds[dim].values[0]))} to {_show(_fmt(ds[dim].values[-1]))}"
    try:
        if "/" in value:
            start, stop = (x or None for x in value.split("/", 1))
            if numeric:
                start, stop = (None if x is None else float(x) for x in (start, stop))
            out = ds.sel({dim: slice(start, stop)})
        elif numeric:
            out = ds.sel({dim: float(value)}, method="nearest")
        else:
            out = ds.sel({dim: value})
    except (KeyError, ValueError, TypeError):
        raise UsageError(f"--sel {spec!r}: no match; {dim} runs {span}.") from None
    if dim in out.dims and not out.sizes[dim]:
        raise UsageError(f"--sel {spec!r}: selects nothing; {dim} runs {span}.")
    return out


def _preview(vals, n):
    if len(vals) <= n:
        return list(vals), False
    h = max(1, n // 2)
    t = n - h
    if t <= 0:
        return [vals[0], "…"], True
    return [*vals[:h], "…", *vals[-t:]], True


def _var_info(name, da):
    return {
        "name": name,
        "dims": list(da.dims),
        "shape": [int(s) for s in da.shape],
        "dtype": str(_plain(da).dtype),
        "units": _units(da),
        "attrs": {k: _clip(da.attrs[k]) for k in _KEY_ATTRS if da.attrs.get(k) is not None},
    }


def _var_stats(da, max_values, skip_nan):
    arr = _numpy(da)
    want = max_values
    n = int(arr.size)
    kind = arr.dtype.kind
    stats = {"n": n, "n_finite": None, "n_nan": None, "min": None, "max": None, "mean": None}
    sample = []
    if kind in "biufmM" and n:
        # One pass over blocks along the first axis: no full-size copies of a
        # large array.
        n_finite, total, lo, hi = 0, 0.0, None, None
        blocks = arr.reshape(arr.shape[0], -1) if arr.ndim else arr.reshape(1, 1)
        step = max(1, 10_000_000 // max(1, blocks.shape[1]))
        for start in range(0, blocks.shape[0], step):
            block = blocks[start : start + step].reshape(-1)
            if kind == "f":
                block = block[np.isfinite(block)]
            elif kind in "mM":
                block = block[~np.isnat(block)]
            if not block.size:
                continue
            n_finite += int(block.size)
            lo = block.min() if lo is None else min(lo, block.min())
            hi = block.max() if hi is None else max(hi, block.max())
            if kind not in "mM":
                total += float(block.sum(dtype="float64"))
            if skip_nan and len(sample) < want:
                sample.extend(_fmt(v) for v in block[: want - len(sample)])
        stats["n_finite"], stats["n_nan"] = n_finite, n - n_finite
        if n_finite:
            stats["min"], stats["max"] = _jsonable(_fmt(lo)), _jsonable(_fmt(hi))
            if kind not in "mM":
                stats["mean"] = _jsonable(total / n_finite)
    if skip_nan and stats["n_finite"] is not None:
        truncated = stats["n_finite"] > len(sample)
    else:
        # The first values in order, NaN included, so they line up with the coordinates.
        sample = [_fmt(v) for v in arr.reshape(-1)[:want]]
        truncated = n > len(sample)
    if truncated:
        sample.append("…")
    return {
        **stats,
        "sample": [_jsonable(v) for v in sample],
        "sample_truncated": truncated,
    }


@weather_skill(
    name="inspect-zarr",
    version=_SKILL_VERSION,
    output=False,
)
@weather_skill.argument("-i", "--input", type=Dataset("any"), required=True)
@weather_skill.argument("--format", choices=["human", "json"], default="human")
@weather_skill.argument(
    "--max-values",
    type=int,
    default=24,
    help=f"Values printed per coordinate and per data-variable sample, 1 to {_MAX_VALUES_CAP} (default 24).",
)
@weather_skill.argument(
    "--var",
    action="append",
    help="Summarize only this data variable (repeatable). "
    f"Without it, the first {_MAX_VARS} data variables are summarized.",
)
@weather_skill.argument(
    "--isel",
    action="append",
    help="Keep part of a dimension by position before summarizing: DIM=N or DIM=START:STOP "
    "(STOP excluded, negatives count from the end). Repeatable.",
)
@weather_skill.argument(
    "--sel",
    action="append",
    help="Keep part of a dimension by coordinate value before summarizing: DIM=VALUE or "
    "DIM=START/STOP (both included). Numeric values pick the nearest. Repeatable.",
)
@weather_skill.argument(
    "--stats",
    action="store_true",
    help="Print value statistics and samples for every summarized variable. "
    "They are printed anyway when --var, --isel or --sel is given.",
)
@weather_skill.argument(
    "--skip-nan",
    action="store_true",
    help="Sample only finite values (first ones found) instead of the first cells with NaN.",
)
def inspect_zarr(ds, format, max_values, skip_nan, var, isel, sel, stats, **kwargs):
    """Print a short summary of a Zarr: dimensions, coordinates, and each variable's dims, dtype and units; value statistics on request."""
    if not 1 <= max_values <= _MAX_VALUES_CAP:
        raise UsageError(f"--max-values must be 1 to {_MAX_VALUES_CAP}.")
    for spec in isel or []:
        ds = _apply_isel(ds, spec)
    for spec in sel or []:
        ds = _apply_sel(ds, spec)
    names = [str(n) for n in ds.data_vars]
    if var:
        unknown = [v for v in var if v not in names]
        if unknown:
            raise UsageError(
                f"--var {', '.join(unknown)} not in the Zarr; its data variables: "
                f"{', '.join(names[:_MAX_NAMES])}{' …' if len(names) > _MAX_NAMES else ''}"
            )
        shown_names = list(dict.fromkeys(var))
    else:
        shown_names = names[:_MAX_VARS]
    omitted = [n for n in names if n not in shown_names]

    dims = {str(k): int(v) for k, v in ds.sizes.items()}
    coords = []
    for name, da in ds.coords.items():
        arr = _numpy(da).reshape(-1)
        values, truncated = _preview([_fmt(v) for v in arr], max_values)
        coords.append(
            {
                "name": name,
                "dims": list(da.dims),
                "dtype": str(arr.dtype),
                "units": _units(da),
                "size": int(arr.size),
                "values": values,
                "truncated": truncated,
            }
        )
    # Values are read only when the caller narrowed the request or asked for them.
    with_stats = stats or bool(var or isel or sel)
    data_vars = []
    for name in shown_names:
        info = _var_info(name, ds[name])
        if with_stats:
            info.update(_var_stats(ds[name], max_values, skip_nan))
        data_vars.append(info)
    # Dataset-level attrs, minus the processing history (the provenance skill reads that).
    attrs = {str(k): _clip(v) for k, v in ds.attrs.items() if k != "weather_skills_history"}

    if format == "json":
        payload = {"dims": dims, "coords": coords, "data_vars": data_vars, "attrs": attrs}
        payload["omitted_data_vars"] = {"count": len(omitted), "names": omitted[:_MAX_NAMES]}
        print(json.dumps(payload, indent=2))
        return

    print("Dimensions:")
    for name, size in dims.items():
        print(f"  {name}: {size}")
    print("\nCoordinates:")
    for c in coords:
        units = f" [{c['units']}]" if c["units"] else ""
        dims_s = ", ".join(c["dims"]) or "scalar"
        extra = f"  ({c['size']} values)" if c["truncated"] else ""
        shown = ", ".join(_show(v) for v in c["values"])
        print(f"  {c['name']} ({dims_s}) {c['dtype']}{units}")
        print(f"    {shown}{extra}")
    print("\nData variables:")
    for v in data_vars:
        units = f" [{v['units']}]" if v["units"] else ""
        shape = " × ".join(map(str, v["shape"])) or "scalar"
        print(f"  {v['name']} ({', '.join(v['dims'])}) {v['dtype']} {shape}{units}")
        for key, val in v["attrs"].items():
            print(f"    {key}: {val}")
        if "sample" not in v:
            continue
        if v["n_finite"] is not None:
            mean = f"  mean {_show(v['mean'])}" if v["mean"] is not None else ""
            print(
                f"    finite {v['n_finite']}/{v['n']}  "
                f"min {_show(v['min'])}  max {_show(v['max'])}{mean}"
            )
        shown = ", ".join(_show(x) for x in v["sample"]) or "(no finite values)"
        of = (
            f"{v['n_finite']} finite cells"
            if skip_nan and v["n_finite"] is not None
            else f"{v['n']} cells"
        )
        extra = f"  ({len(v['sample']) - 1} of {of})" if v["sample_truncated"] else ""
        print(f"    sample: {shown}{extra}")
    if omitted:
        listed = ", ".join(omitted[:_MAX_NAMES]) + (" …" if len(omitted) > _MAX_NAMES else "")
        print(f"  … {len(omitted)} more, not summarized (pass --var NAME): {listed}")
    if attrs:
        print("\nAttributes:")
        for key, val in attrs.items():
            print(f"  {key}: {val}")


if __name__ == "__main__":
    inspect_zarr()
