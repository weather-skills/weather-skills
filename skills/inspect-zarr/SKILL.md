---
name: inspect-zarr
description: "Print a short summary of a weather-skills Zarr: dimension sizes, coordinate values, and for each data variable its dims, dtype, units, key attributes, min/max/mean, finite and NaN counts, and a small sample of values. Use to see what a Zarr holds, or to check values and units after a fetch or transform."
license: MIT
compatibility: Requires Python 3.12 and uv.
allowed-tools: Bash(uv run ${CLAUDE_SKILL_DIR}/scripts/inspect_zarr.py *)
metadata:
  version: "0.0.11"
  catalog-group: agent-tooling
---

# inspect-zarr

Prints the structure of a Zarr and a bounded summary of its data; it writes nothing. Output has hard limits, so ask for what you need with `--var` instead of a bigger dump.

Every skill that writes a Zarr already prints `Wrote: PATH (VAR UNITS, …)`, so there's no need to inspect an output just to confirm it was written or to read its variable names and units. Inspect once when you need dims, coordinate values, or value ranges, not after every step.

## Usage

```bash
uv run ${CLAUDE_SKILL_DIR}/scripts/inspect_zarr.py -i IN.zarr [--format human|json] [--var NAME ...] [--max-values N] [--skip-nan]
```

### Arguments
- `--input`, `-i` — any weather-skills Zarr (gridded, forecast, or station).
- `--format` — `human` or `json`. Default: `human`.
- `--var` — summarize only this data variable; repeat for more. Without it, the first 20 data variables are summarized and the rest are listed by name.
- `--max-values` — values shown per coordinate and per data-variable sample, 1 to 100. Default: `24`. Longer coordinates show the first and last values plus the total count. To read particular values, `select` or `clip-region` the Zarr first and inspect the subset.
- `--skip-nan` — sample the first finite values instead of the first cells. Off by default.

### Output
- `Dimensions`: each dim and its size.
- `Coordinates`: name, dims, dtype, units, and values. Times print as dates; forecast `step` prints as durations (`7 days`, `0 days 03:00:00`).
- `Data variables`: name, dims, dtype, shape, units; the attrs `long_name`, `standard_name`, `cell_methods`, `aggregation_period`, `data_interval` when set; `finite N/M`, `min`, `max`, `mean`; and a sample: the first `--max-values` cells in order, NaN included, so it lines up with the coordinate values; with `--skip-nan`, the first finite values. A cut-off sample ends `(K of N cells)` (`(K of N finite cells)` with `--skip-nan`). Datetime variables get NaT counts and the date range, with no mean.
- `Attributes`: every dataset-level attribute (e.g. `climatology_start_time`, `weather_skills_source`) except `weather_skills_history`, which the `provenance` skill reads. Values past 200 characters are cut and end `… (N chars)`. Omitted when there are none.
- Data variables left out (past the first 20, or not named by `--var`) are listed in one line, up to 50 names.
- `json`: the same as `{"dims", "coords", "data_vars", "attrs"}`. Coord entries have `values`, `truncated`, `size`; variable entries have `attrs`, `n`, `n_finite`, `n_nan`, `min`, `max`, `mean`, `sample`, `sample_truncated`. `omitted_data_vars` is `{"count", "names"}`. NaN statistics are `null`.

### Notes
- The whole input is read into memory for the statistics, so a large store is slow; output stays small. Subset a large store first if you only need part of it.
- The processing history (`weather_skills_history`) is not printed.

### Example
```bash
uv run ${CLAUDE_SKILL_DIR}/scripts/inspect_zarr.py -i chirps_kenya.zarr
```
Prints the time, latitude and longitude axes of the Kenya CHIRPS grid and the range, NaN count, and a sample of `precip`.
