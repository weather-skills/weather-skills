# Weather Skills

> ⚠️ **Under active development — not production ready.**
>
> These skills are an early experiment in tool composition for weather/climate
> data pipelines. Interfaces, dataset schema, and skill boundaries may change
> without notice. Fetchers hit real APIs and require credentials; middle-
> pipeline skills have only been smoke-tested on small synthetic data. Do not
> use in any automated workflow you rely on, and do not assume outputs are
> scientifically validated. Expect breakage.

Small tools an AI agent can run to transform weather and climate data. Each
skill is a command-line script that reads and writes one shared Zarr format, so
the output of one skill feeds the next — see [`STANDARD_DATASET.md`](https://github.com/weather-skills/weather-skills-core/blob/main/docs/weather-skill-authoring/references/STANDARD_DATASET.md). Data comes in
through fetcher skills, and figures come from the plot skill; the
[weather-skills catalog](https://github.com/weather-skills/weather-skills-catalog)
lists them.

Built as [Agent Skills](https://agentskills.io).

## The Weather Skills project

These skills are part of [Weather Skills](https://weather-skills.org): Agent Skills
that fetch, transform and plot weather and climate data, all sharing one Zarr
format so the output of one skill feeds the next. The skills live in these repos:

| Repo | What it holds |
|---|---|
| [weather-skills/weather-skills](https://github.com/weather-skills/weather-skills) (this repo) | Transforms (clip, aggregate, convert, verify, …) and general tools (`resolve-region`, `resolve-time`, `inspect-zarr`, `provenance`) |
| [rhiza-research/weather-skills-fetchers](https://github.com/rhiza-research/weather-skills-fetchers) | Data fetchers (`dynamical-fetch`, `ecmwf-fetch`, `tahmo-fetch`, …) |
| [weather-skills/weather-skills-plotting](https://github.com/weather-skills/weather-skills-plotting) | `plot` and `report-dashboard`: maps, time series, animations, reports and dashboards |
| [rhiza-research/rhiza-weather-skills](https://github.com/rhiza-research/rhiza-weather-skills) | `clim-fetch`, `hindcast-fetch` and `submit-feedback` |
| [weather-skills/weather-skills-core](https://github.com/weather-skills/weather-skills-core) | The shared library and the standard Zarr dataset format every skill reads and writes |
| [weather-skills/weather-skills-catalog](https://github.com/weather-skills/weather-skills-catalog) | The catalog of skills from every provider, and the `weather-skills` Claude Code plugin and its agents |

## Skills

| `ecmwf-fetch` | All ECMWF forecasts, one `--product` per call: `s2s` (46-day daily ensemble; dynamical.org, then the ECMWF Data Store for pre-2026 inits, ocean and other fields), `s2s-6h`, `ifs-ens` (15-day 0.25° ensemble), `aifs-ens`, `aifs-single` (dynamical.org), and `hres` (deterministic, ECMWF Open Data, then the AWS mirror). One init or a range of inits → Zarr. `s2s` inits before 2026 come from the ECMWF reforecast (10 members, 1996–2025). |
| `gfs-fetch` | NOAA GFS and GEFS from dynamical.org, `--product gefs` (default, 31 members, 35 days), `gfs`, `gfs-analysis`, `gefs-analysis` → Zarr. GEFS inits before 2020-10 come from the GEFSv12 reforecast (11 members, daily, 1998–2019). No credentials. |
| `icon-eu-fetch` | DWD ICON-EU 5-day forecast over Europe from dynamical.org → Zarr. No credentials. |
| `mrms-fetch` | NOAA MRMS hourly CONUS precipitation analysis from dynamical.org → Zarr. No credentials. |
| `chirps-fetch` | CHIRPS daily rainfall: dynamical.org final + preliminary → `precip` Zarr. No credentials. |
| `imerg-fetch` | NASA IMERG precip: `--version early`/`late` half-hourly from dynamical.org (no login; Late falls back to the GES DISC daily files), `final` daily from GES DISC (Earthdata login) → `precip` Zarr. |
| `clim-fetch` | Climatology (mean + std) for a `--dataset` (`imerg_final`, `era5`, `chirps`, `ecmwf_ifs`, `oisst`, …), at a selected `--prediction-timedelta` lead and `--window` (days; correctly rolled up, centered, with circular padding if not pre-mirrored), expanded to a `--start-time`/`--end-time` window → Zarr. OISST SST is `--dataset oisst --variable sst`. |
| `tahmo-fetch` | TAHMO station observations (daily-aggregated) → Zarr |
| `3dpaws-fetch` | 3D-PAWS station observations from a CHORDS portal (default: FEWS NET Kenya; daily precip, temperature, humidity, pressure, wind) → station Zarr. Requires credentials. |
| `cumulus-fetch` | Cumulus AI operational ensemble precip (Aurora S2S run) — 30 members, 46 daily leads, 0.25° or 1° global (`--dataset precip`, `precip_1deg`, `precip_era5`), one init or a range of inits → Zarr. Inits before the live record come from the 1° Aurora hindcast (1996–2024). Requires credentials. |
| `neuralgcm-fetch` | NeuralGCM S2S ensemble (IMERG precip `precip`, ERA5 surface `t2m`/`d2m`) — up to 50 members, 6-hour leads to 60 days, ~2.8°, one init or a range of inits → Zarr. Requires credentials. |
| `weathernext-fetch` | Google WeatherNext 2 ensemble (2025 on; 64 members, 6-hour leads to 15 days, 0.25°, 13 pressure levels) or WeatherNext 3 (2026 on; 64-member ensemble, requester pays, or free ensemble mean/percentiles; hourly leads to 15 days, 0.1°) → Zarr. One init or a range of inits. WeatherNext 2 surface fields (precip, t2m, sst, msl, winds) come from dynamical.org with no credentials; other WeatherNext 2 fields, WeatherNext 3 and the fallback read GCS with Google credentials. Pass `-v` and `--member` or `--statistic` (full cubes are ~1 TB). |
| `windborne-fetch` | WindBorne data, one `--product` per call: WeatherMesh-6 ensemble grids (live or archived runs from mid-2026; 128 members as mean, std or all; 3-hour leads to 15 days, 0.25°), point forecasts with spread, percentiles and rain-exceedance probabilities, vertical soundings, plain-language site summaries, ERA5 1991–2020 hourly normals at points, the recent ECMWF IFS analysis, or US state heating/cooling degree days → Zarr. Requires credentials. |
| `pbc-fetch` | PBC / StillLearning AI Weather Quest precip **quintile probabilities** (`era5-p_pr_19` week 3, `era5-p_pr_26` week 4), 1.5° global, one init or a range of inits → Zarr. Requires credentials. |
| `arco-era5-fetch` | ERA5 hourly reanalysis (ARCO-ERA5) → Zarr. No credentials. |
| `cmip6-fetch` | One CMIP6 model run (historical 1850–2014 or `ssp*` to 2100) → Zarr. No credentials. |
| `rfe-fetch` | NOAA CPC African Rainfall Estimate (RFE2) — daily, 0.1° over Africa, from 2001 → Zarr. No credentials. |
| `gsmap-fetch` | JAXA GSMaP v6 gauge-corrected hourly 0.1° precip (from April 2025, 60°N–60°S) → Zarr. No credentials. |
| `oisst-fetch` | NOAA OISST v2.1 daily 0.25° sea-surface temperature (1981-09 on) → Zarr. No credentials. |
| `smap-fetch` | NASA SMAP Enhanced L3 (`SPL3SMP_E`) daily 9 km surface soil moisture → Zarr. Requires credentials. |
| `ghcn-daily-fetch` | NOAA GHCN-Daily station observations (daily precip and max/min/mean temperature, ~130,000 stations) → station Zarr. No credentials. |
| `openaq-fetch` | OpenAQ air-quality station observations (daily mean PM2.5, PM10, NO2, O3, SO2, CO) → station Zarr. Requires credentials. |
| `cams-fetch` | CAMS global air-quality fields (PM2.5, PM10, near-surface NO2/O3/SO2/CO, AOD, total columns) — 5-day forecast at 0.4° (2015 on) or EAC4 reanalysis at 0.75° (2003 on) → Zarr. Requires credentials. |
| `meteosat-fetch` | Meteosat FCI or SEVIRI satellite imagery (0° or Indian Ocean) at chosen times — visible reflectance and infrared brightness temperature on a regular lat/lon grid at native sampling → Zarr. Up to 12 scans per call by default, since each is a ~200 MB whole-disk download. Requires credentials. |
### Generic middle (operate on any standard dataset)
| Skill | What it does |
|---|---|
| `clip-region` | Clip a gridded or station Zarr to a `--bbox N/W/S/E`, a named `--region`, or a `--geojson` polygon (use `resolve-region` for a country's bbox) |
| `aggregate-temporal` | Resample rates along `time`/`step` (mean/min/max) into fixed (`--period`) or rolling (`--window` duration) windows; duration-weights CF bounds; stamps `data_interval` (the period; with `--window`, the input spacing, and each window's `{dim}_bounds`), `aggregation_period`, `aggregation_coverage` and `cell_methods` |
| `convert-to-totals` | Terminal: rate × stamped `aggregation_period` → amount (100% coverage default; refuses overlapping Δt < period — `select` first) |
| `deaccumulate` | Convert a leftover cumulative-since-init forecast variable into per-step diffs along the `step` axis (fetchers already write rates) |
| `regularize-time` | Put overlapping or irregular `time`/`step` samples (e.g. one weekly mean per init) on a regular `--period` grid (`1 day`, `15 minute`): each cell is the mean of the samples covering it, with `aggregation_coverage` per cell; run before aggregate-temporal when samples overlap |
| `step-to-time` | Realize a forecast's `step` lead-time axis as wall-clock valid times (`time = init + step`) so it can be compared against time-based observations — one init, or many inits at one selected lead |
| `densify` | Give a forecast archive an init on every day: a day with no run takes the latest earlier run's leads for the same valid dates (`source_init` says which run) |
| `prepend-obs` | Put the observed days before each init onto a forecast as negative leads (−N … −1 day), so rolling windows can start before the init |
| `select` | Pick entries along one dim by position or coordinate value; a single pick collapses the dim (e.g. one forecast week from each model before `concat`) |
| `convert-calendar` | Convert the time axis to another CF calendar (`standard`, `noleap`, `360_day`, …) so two datasets share one calendar before comparing |
| `unit-convert` | Convert a variable to target `--to-units` (e.g. precip flux `kg m-2 s-1` → depth rate `mm/day` via ÷ liquid-water density) |
| `downscale` | Spatial downscaling onto a finer grid (by factor, finer resolution, or a reference grid) via `--algorithm` (`linear-interpolation` or `q-q` empirical quantile mapping) |
| `coarsen` | Coarsen or align a grid onto a target `(resolution, offset)` or another Zarr's grid, by linear interpolation or an area-weighted (conservative) mean — adds no information |
| `edit-coords` | Rename data variables, coordinates, or dims (`--rename OLD=NEW`) and re-index a dim by another 1-D coordinate (`--swap-dims OLD=NEW`); refuses edits that lose an ontology dim |
| `clip-values` | Limit values to `--min` / `--max` (e.g. `--min 0` to remove negative rainfall); NaN stays NaN |
| `mask` | Set values to NaN wherever other Zarrs have no value (`--valid-in`) or a 0/1 mask is 0 (`--true-in`), e.g. keep only days every source has |
| `drop` | Drop named data variables or non-index coordinates (`--name`) — e.g. stray `valid_time` / `spatial_ref` before `concat` |
| `concat` | Join Zarr stores along a named dim (incl. new dims with coord values) |
| `merge` | Combine the variables of several Zarrs into one dataset on their shared coordinates |
| `label-group` | Add label coords: the country / admin-1 / admin-2 / subregion / continent or GeoJSON polygon each cell or station lies in (`--level`, `--geojson`), and time labels (`--time month`, `year`, `dayofyear`, `hour`, month groups `MAM,OND`, or hour ranges `00-03,03-06`, in local time with `--utc-offset`) — data unchanged |
| `summarize-dim` | Summarize named dims with a statistic (mean/std/min/max/sum/median/quantile) — e.g. ensemble spread as the std across `number`, a 10–90% band with `--method quantile -q 0.1 -q 0.9`, or a time-mean baseline. `--by LABEL` gives one value per label (per county, per season), e.g. after `label-group` |
| `point-value` | Sample a gridded dataset at point locations (station Zarr, `--point LAT,LON[,ID]`, or CSV) into a `station_id` point_obs dataset — nearest, bilinear, or N×N cell-mean — for grid-vs-station `difference` / `verify` |
| `local-extrema` | Find the local highs or lows of a gridded field (pressure centres, rainfall maxima) into a `station_id` point_obs dataset of locations and central values — for H / L map labels or listing centres |
| `csv-io` | Export a Zarr as it is to a CSV or Excel table (units in the headers), or read a CSV or Excel sheet — station records, a gridded table, or one gauge (`--point`) — into a Zarr. Day-first dates need `--date-format`; missing codes need `--na-value`. |
| `netcdf-io` | Export a Zarr to a NetCDF `.nc` file (attrs and history kept), or read one or more `.nc` files into a Zarr. Variables without units need `--units VAR=UNITS`. |
| `difference` | Subtract one dataset from another (A − B) with inner-join alignment and broadcasting — anomalies vs a baseline, scenario-minus-historical change maps |
| `climatology` | Daily climatology (mean, std, count per calendar day across years) computed from a multi-year daily Zarr, optional `--window` day pooling, laid onto a `--start-time`/`--end-time` window in `clim-fetch`'s layout — for a known base period or anything `clim-fetch` doesn't mirror |
| `standardize-anomaly` | Standardized anomaly aka z-score: `(field − clim_avg) / clim_std` against a climatology (e.g. `clim-fetch`) — dimensionless output, errors on units mismatch. For a plain physical-unit anomaly, use `difference` instead. |
| `zonal-moisture-transport` | Eastward moisture flux `q·u`, default column-integrated to IVT (`viwve`, kg m-1 s-1). Compose after `ecmwf-fetch` (46-day pressure levels) with `q` and `u` |
| `wind-speed-direction` | Wind speed (`hypot(u, v)`) and the directions the wind blows from and to (degrees clockwise from north) from a `--u` / `--v` component pair; calm cells (speed ≤ `--calm-speed`) get NaN direction |
| `wind-rose-counts` | Count wind samples by direction sector (16 by default, north-centred) and speed class from `wind_speed` / `wind_from_direction`, as counts and percent frequencies with calms apart: the table behind a wind rose; `--keep station_id` for one per station, `--by hour_group` for one per label-group label |
| `verify` | Forecast verification for every lead: pairs forecast and obs (optional `--filter` masks that must all hold, `--filter-any` masks of which one must), pools the samples into one score or keeps dims (`--keep`) or `--by` labels, optionally `--lat-weighted`, and writes RMSE, correlation, ACC, POD/FAR/ETS, Heidke, BSS, RPSS, spread, reliability and ROC, with the sample count behind each value. |
| `correlate` | Pearson or Spearman correlation of two datasets along a dim (default `time`), cell by cell, with p-value and pair count — forecast–obs anomaly correlation, or a climate index against a grid |
| `indicator` | Daily or weekly boolean indicator from one `--rule` (aliases `icpac-onset` / `chc-onset`, or clauses like `precip sum 8d >= 25mm`, thresholds in the data's units); optional `--probability`, `--detect first` / `any`, `--cumulative`; season running totals (`running-sum`, `running-share`, `group-sum`) restarting per `--by` label, with `--min-coverage` |

### Agent capabilities
Capabilities the agent uses alongside pipelines; none of them produces a
dataset output.

| Skill | What it does |
|---|---|
| `resolve-region` | Resolve a country, multi-country region, ocean box, state/province/county, or landmark to a `--bbox N/W/S/E` (and optional boundary polygon GeoJSON, or with `--level admin_1` every county of a country in one file). |
| `resolve-time` | Resolve relative calendar dates ("the last two weeks", `latest`, `now-3d`) to absolute `--start-time`/`--end-time` or `--date`. Latest published day is the fetcher's `--probe-latest`, not this skill. |
| `inspect-zarr` | Print dims, coordinate values, and a bounded data-variable summary of a Zarr (stdout; no write). Data arrays can be huge — this skill never dumps them in full. |
| `provenance` | Inspect `weather_skills_history` on a Zarr, figure (PNG/JPEG/GIF/HTML/PDF/SVG), GeoJSON, or CSV/Excel table (DAG lineage, JSON, or a commit-pinned reproduction script). |

## Install

### As a CLI tool

For ad-hoc command-line use (no agent involved), install the skills as a
single `weather-skills` binary:

```bash
# One-shot, no install — list available skills
uvx --from git+https://github.com/weather-skills/weather-skills weather-skills

# Run one
uvx --from git+https://github.com/weather-skills/weather-skills weather-skills <skill> [args]
```

Or install once and invoke directly:

```bash
uv tool install git+https://github.com/weather-skills/weather-skills
weather-skills                          # list
weather-skills <skill> [args]           # run one
```

Each skill's PEP 723 inline dependency block is resolved by `uv run`
on each invocation, so the runner itself contributes no Python deps to the
script's runtime environment.

### As agent skills

For use by an LLM agent (Claude Code, etc.), install the `SKILL.md` files
into your project with [skillkit](https://github.com/rohitg00/skillkit) — no
local install needed, `npx` runs the latest skillkit on demand (add `@latest`
to always pull the newest):

```bash
# List what skillkit discovers in the repo
npx skillkit install weather-skills/weather-skills --list

# Install all skills to the current project
npx skillkit install weather-skills/weather-skills --all --yes

# Install globally so any project can use them
npx skillkit install weather-skills/weather-skills --all --yes --global

# Target a specific agent (otherwise skillkit installs for every agent it detects)
npx skillkit install weather-skills/weather-skills --all --yes --agent claude-code

# Install just a subset
npx skillkit install weather-skills/weather-skills --skill=clip-region
npx skillkit install weather-skills/weather-skills --skills=clip-region,difference

# Overwrite an existing install
npx skillkit install weather-skills/weather-skills --all --yes --force
```

Pin in a manifest for team / reproducible use:

```bash
npx skillkit manifest init
npx skillkit manifest add weather-skills/weather-skills
npx skillkit manifest install
```

See `npx skillkit install --help` for more flags.

## Composition pattern

Skills are designed to chain. Example — weekly rainfall totals from a daily
Zarr written by any fetcher:

```bash
weather-skills aggregate-temporal \
    --input /tmp/daily.zarr --period weekly --output /tmp/weekly.zarr
weather-skills convert-to-totals \
    --input /tmp/weekly.zarr --output /tmp/weekly_totals.zarr
```

In practice a user just states the goal in natural language and the agent
picks and composes skills from this set.

## Standard dataset contract

Skills share a simple Zarr contract: fixed dimension names (`latitude`,
`longitude`, `time`, `step`, `number`, `station_id`, …) and short types (`spatial`, `observations`, `forecast`,
`vertical_forecast`, `point_obs`, …).
See
[`STANDARD_DATASET.md`](https://github.com/weather-skills/weather-skills-core/blob/main/docs/weather-skill-authoring/references/STANDARD_DATASET.md).
Fetchers write that shape; other skills only depend on dims, coords, data
variables, and `weather_skills_*` attrs — not on per-variable encoding.

## CLI flag conventions

Each skill declares its CLI through the `@weather_skill` decorator from
`weather_skills_core`, so common parameters (`--input` / `-o`, `--bbox`,
`--start-time` / `--end-time`, etc.) mean the same thing wherever they appear.
See
[`CONVENTIONS.md`](https://github.com/weather-skills/weather-skills-core/blob/main/docs/weather-skill-authoring/references/CONVENTIONS.md)
for the full mapping of concept → canonical flag.

## Contributing

See [`CONTRIBUTING.md`](CONTRIBUTING.md) for the publishing model (`main` is the
consumer-facing branch — every merge is a release), the PR workflow, and the
version-bump conventions (per-skill `metadata.version` in SKILL.md, driven by `release: major`
/ `release: minor` PR labels, with patch as the default).

## License

MIT. See [`LICENSE`](LICENSE).
