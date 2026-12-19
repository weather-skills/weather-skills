---
name: verify
description: "Verify any dataset against a reference (a forecast against observations, or one product against another) for every lead, optionally only on dates or cells a mask selects, pooled into one score, or kept per lead, cell, region or season, with metrics such as RMSE, correlation, ACC, POD, FAR, CSI, balanced error rate, ETS, fractions skill score, Heidke, BSS, RPSS, skill scores against any reference forecast (a climatology ensemble, a climatological mean, another model), spread/skill, reliability and ROC, event hits within a time margin, and errors of event dates in days. Use for forecast skill scores, skill maps, per-region or per-season scores, event verification, and event-date verification."
license: MIT
compatibility: Requires Python 3.12 and uv.
allowed-tools: Bash(uv run ${CLAUDE_SKILL_DIR}/scripts/verify.py *)
metadata:
  version: "0.0.13"
  catalog-group: transforms
---

# verify

Scores a forecast against obs. Name the metrics; every sample is pooled into one value per metric unless you keep dims (`--keep step`) or group by a label (`--by admin_1`); each forecast value is paired with its obs at its valid date, and each metric is computed from all the samples in a group.

## Usage

```bash
uv run ${CLAUDE_SKILL_DIR}/scripts/verify.py --forecast FC.zarr --obs OBS.zarr [--metric NAME ...] [--skill NAME ... --reference REF.zarr] \
  [--keep DIM ...] [--by LABEL ...] [--lat-weighted] [--threshold T] [--neighborhood N] [--filter MASK.zarr ...] [--filter-any MASK.zarr ...] [inputs below] -o METRICS.zarr
```

### Grouping
Every dim is pooled unless you keep it. What to pass:

| You want | Grouping flags |
|---|---|
| one number per metric | nothing |
| one value per lead | `--keep step` |
| a skill map (one value per cell) | `--keep latitude --keep longitude` (stations: `--keep station_id`) |
| one value per model (a `model` dim from `concat`) | `--keep model`; any extra dim is pooled unless kept |
| one value per region or season | label `--forecast` with `label-group` first (`--level admin_1`, `--time MAM,OND`), then `--by` that label |
| area-weighted pooling over a grid | add `--lat-weighted` |

Every sample in a group counts once: filtered or missing samples are skipped, never filled. `n_valid` in the output is the number of samples behind each value.

### Metrics
Each metric needs these inputs:

| `--metric` | Extra input |
|---|---|
| `mae`, `bias`, `mse`, `rmse`, `mape`, `smape`, `pearson`, `fcst`, `obs` | |
| `crps`, `crps_fair` | ensemble (≥ 2 members for `crps_fair`); without members `crps` is `mae` |
| `acc` | `--clim` |
| `pod`, `far`, `pofd`, `csi`, `balanced_error_rate`, `frequency_bias`, `ets` | `--threshold` (optional `--member-fraction`, `--margin`) |
| `brier`, `bss`, `reliability`, `roc` | `--threshold` (optional `--probability`) |
| `fss` | `--threshold` and `--neighborhood` (optional `--member-fraction`); gridded inputs |
| `heidke` | `--bins` |
| `spread` | ensemble, ≥ 2 members |
| `rps`, `rpss` | quintile forecast (pbc-fetch), or ensemble + `--fc-edges` / `--obs-edges` |

### Arguments
- `--metric` — repeatable; every metric goes into one output Zarr.
- `--skill NAME` — repeatable; the skill score of `mae`, `mse`, `rmse`, `crps`, `crps_fair`, `brier` or `rps` against `--reference`, written as `NAME_skill` (see Skill scores). Needs `--reference`; give `--metric` or `--skill` or both.
- `--reference REF.zarr` — the reference forecast for `--skill`, scored like `--forecast` against the same obs.
- `--keep` — repeatable; a dim to keep. Every other dim is pooled.
- `--by` — repeatable; a label coord (from `label-group`) to pool samples by, one value per label.
- `--lat-weighted` — weigh each grid cell by cos(latitude) when pooling.
- `--forecast`, `--obs` — the dataset to score and its reference: any two datasets (a forecast, a satellite product, stations). Bias is forecast − obs; events are counted on the obs.
- `--variable`, `-v` — variable name in both inputs. Default: each input's first usable variable.
- `--threshold` — event cutoff, a plain number in the forecast's units: an event is a value ≥ it (`10` on `mm day-1` data means 10 mm per day). Convert other cutoffs yourself first: 50 mm in 3 days on 3-day mean rates is `16.67`. Required by event metrics, refused otherwise.
- `--member-fraction F` — contingency on an ensemble: forecast event when ≥ F of the members reach the threshold. Default: the ensemble mean reaches it. On dates: the share of members that must have a date (default 0.5).
- `--margin DAYS` — contingency on daily data: a forecast event within `DAYS` days of an observed one counts as a hit (see Time margin). Default: the same day only.
- `--neighborhood N` — for `fss`: odd window width in grid cells; each cell's event fraction is the share of event cells in the N × N window around it. `1` scores the cells alone.
- `--probability` — the forecast is already the event probability (0–1, no members), e.g. `indicator --probability`. The obs must then be a 0/1 event indicator (`indicator` on the obs) with `--threshold 1`; obs in mm are refused. Default: the share of members ≥ threshold (0 or 1 without members).
- `--clim CLIM.zarr` — climatology on obs dates (`clim-fetch`, `climatology`), for `acc`.
- `--bins E1 E2 ...` — category edges for `heidke`; category k holds values from edge k−1 up to edge k. A value on an edge is in the upper category, here, in `rps` and for `--threshold`.
- `--fc-edges`, `--obs-edges` — for `rps`/`rpss` on an ensemble: category edges with a `quantile` dim (`summarize-dim --method quantile -q 0.333 -q 0.667`), one from the forecast's own climate, one from the obs.
- `--filter MASK.zarr` — repeatable 0/1 mask (an `indicator` output): only samples where every mask is 1 are scored. A mask on `time` follows the forecast leads like the obs; a mask with no time axis (land, a region) holds for every date and lead. Missing mask values leave the sample out. To apply the same mask outside `verify` (plots, quantiles, climatologies), use `mask --true-in`.
- `--filter-any MASK.zarr` — repeatable 0/1 mask, paired like `--filter`: only samples where at least one `--filter-any` mask is 1 are scored (and every `--filter` mask). Use it for two-sided event scores: days the obs or the forecast had the event.
- `--output`, `-o` — output Zarr.

### Output
- One variable per metric (several for `reliability` and `roc`), float32, on the dims left after grouping. `fcst`, `obs`, `bias`, `mae`, `rmse`, `crps`, `crps_fair` in the forecast's units (K for °C), `mse` squared, scores unitless. `reliability` gives `forecast_probability`, `observed_frequency`, `sample_fraction` on `probability_bin`; `roc` gives `hit_rate`, `false_alarm_rate` on `probability_threshold` and `roc_area`.
- `n_valid`: the samples pooled into each value.
- Attrs: `cell_methods` (the pooling), `verify_metric`, `verify_config` (inputs and grouping); the file's `verify_metrics` lists the metrics.

### Notes
- A zero denominator (no observed event in a group for `bss`, `pod`) gives NaN.
- Partial windows (`aggregation_coverage` < 1 on either input) are not scored; `--filter` and `--filter-any` masks are read by value only. Inputs whose `aggregation_period` differs (daily obs against 3-day forecast means) exit 2: aggregate both onto the same windows first.
- Leads are scored directly: a forecast with init `time` and `step` pairs with the obs at init + step, so the samples are on `(time, step, …)`; keep `step` for per-lead scores. Label both on the same bins (forecast: `aggregate-temporal --time-dim step`; obs: `--period` with `--end-time`, which labels each window at its first day). Valid times outside the obs record stay NaN.
- Grid spacing must match (exit 2 otherwise): coarsen the obs onto the forecast (`coarsen --reference-grid FC.zarr --method conservative`). Inputs keep only shared labels; no overlap exits 2.
- Obs are converted to the forecast's units; a total against a rate, or units on one side only, exits 2. Offset units (°C) are scored in kelvin; `--threshold` stays in the forecast's °C.
- Deterministic metrics score the ensemble mean; `brier`, `bss`, `crps`, `crps_fair`, `spread`, `rps`, `rpss`, `reliability` and `roc` score the members. A NaN member drops the sample.
- Events on the ensemble mean undercount extremes: averaging members smooths peaks, so the mean rarely reaches a high threshold. For heavy-rain events use `--member-fraction` (e.g. 0.5) or the probabilistic metrics.
- `far` is the false alarm ratio FP / (TP + FP); `pofd` is the false alarm rate FP / (FP + TN).
- `csi` is TP / (TP + FP + FN). `balanced_error_rate` is the mean of the miss rate FN / (TP + FN) and `pofd`: 0 is perfect, 0.5 is no better than chance, whatever the event's base rate.
- `fss` is 1 − mean (Pf − Po)² / mean (Pf² + Po²), with Pf and Po the forecast and obs event fractions in each cell's neighbourhood (Roberts and Lean 2008): 1 is perfect, 0 no skill. Missing cells are left out of a window's fraction, and windows shrink at the domain edge. The forecast event is the ensemble mean ≥ `--threshold`, or `--member-fraction` of the members. For FSS against scale, run once per `--neighborhood` and `concat` the outputs.
- `spread` is √(mean ensemble variance / mean mse of the ensemble mean): 1 is ideal, below 1 under-dispersive, above 1 over-dispersive.
- `pearson` pooled over space and season includes spatial and seasonal variance, so it is not an anomaly correlation; use `acc` with `--clim` for that, or score per cell (`--keep latitude --keep longitude`). `acc` is uncentred: anomalies from `--clim` are not re-centred on their group mean.
- `smape` is |f − o| / (|f| + |o|), 0–1, without the factor 2. `mape` divides by the obs, so it explodes on dry days; prefer `mae` or `smape` for rainfall.
- To compare models with the same member count, `concat --dim model` the forecasts and verify once with `--keep model`. With different member counts (ECMWF 51, GEFS 31) verify each model separately, then `concat --dim model` the outputs: concat refuses forecasts whose members differ.
- Stations: sample the grid at the station points first, then pass the sample and the station Zarr.

### Example
```bash
uv run ${CLAUDE_SKILL_DIR}/scripts/verify.py --forecast gefs_weekly.zarr --obs chirps_weekly.zarr \
  --metric rmse --metric pearson --metric csi --threshold 5 \
  --keep step --lat-weighted -o skill_by_lead.zarr
```
Writes the area-weighted RMSE, correlation and CSI (weeks averaging ≥ 5 mm/day) of past GEFS forecasts (several inits, weekly leads) for each lead.

## Details

### Statistics
The metrics are computed from per-sample statistics, pooled by their mean over each group:

| Group | Statistics | For | Needs |
|---|---|---|---|
| Errors | `fcst`, `obs`, `bias`, `mae`, `mse`, `mape`, `smape` | the metric of the same name; `rmse` (`mse`) | |
| Moments | `fcst`, `obs`, `squared_fcst`, `squared_obs`, `covariance` | `pearson` | |
| Anomaly moments | `squared_fcst_anom`, `squared_obs_anom`, `anom_covariance` | `acc` | `--clim` |
| Contingency | `true_positives`, `false_positives`, `false_negatives`, `true_negatives` (1 or 0 per sample) | `pod`, `far`, `pofd`, `csi`, `balanced_error_rate`, `frequency_bias`, `ets` | `--threshold` |
| Probability | `brier`, `obs_event` (observed event, 1 or 0) | `brier`, `bss` | `--threshold` |
| Reliability | `reliability_count`, `reliability_fcst`, `reliability_obs` on `probability_bin` (10 bins of 0.1) | `reliability` | `--threshold` |
| ROC | `roc_hits`, `roc_false_alarms` on `probability_threshold` (0.1 … 1.0), with `obs_event` | `roc` | `--threshold` |
| Ensemble | `crps`, `crps_fair`, `ensemble_variance` (with `mse` for `spread`) | `crps`, `crps_fair`, `spread` | members |
| Fractions | `fss_error` (Pf − Po)², `fss_reference` Pf² + Po² | `fss` | `--threshold`, `--neighborhood` |
| Categories | `n_correct`, `n_fcst_bin`, `n_obs_bin` (the last two on `category`) | `heidke` | `--bins` |
| Ranked probability | `rps`, `rps_clim` | `rps`, `rpss` | quintile forecast, or members + `--fc-edges` / `--obs-edges` |

The probability, reliability and ROC statistics use the forecast event probability: the share of members ≥ `--threshold`, or the forecast itself with `--probability`.

### Skill scores
`--skill NAME --reference REF.zarr` gives 1 − (forecast score ÷ reference score) for a score where lower is better: 1 is perfect, 0 no better than the reference, below 0 worse. Both scores are pooled over the same samples first, with the same `--keep`, `--by`, `--filter` and `--threshold`. The ratio is of the score as named: `--skill mse` is the MSE skill score, `--skill rmse` is 1 − RMSE ratio.

The reference is any dataset scored like the forecast:
- A climatology ensemble (`climatology --members`), or another model's ensemble. Its member count may differ from the forecast's. Missing members are skipped, and the Brier probability is the share of the remaining members at the threshold.
- A climatological mean (`climatology`, `clim-fetch`), persistence, or any single field.
- Without a `step` axis, it is paired at each forecast's valid dates, like the obs. With init `time` and `step`, it is paired lead by lead with the forecast.

It must cover the same windows as the obs. A sample the reference cannot score is left out of every score in the run, `--metric` ones included. `--skill rps` needs a reference ensemble, put into categories by `--obs-edges`. `bss` and `rpss` keep their own references (the sample base rate, equal category odds).

Build a climatology reference only from years before the forecasts: a base period holding the scored dates puts each observation in its own reference. For weekly CRPS skill by lead week:
1. Put the forecast on weekly lead windows: `aggregate-temporal --time-dim step --period '7 day'`.
2. Put the obs on 7-day windows starting every day: `aggregate-temporal --window '7 day' --align left`.
3. Run `climatology --members` on the obs windows from years before the forecasts (2006–2019 for 2020–2024 forecasts), with `--start-time` and `--end-time` spanning the forecasts' valid dates.
4. Score the rates. The skill score of 7-day mean rates equals that of 7-day totals.

```bash
uv run ${CLAUDE_SKILL_DIR}/scripts/verify.py --forecast fc_weekly.zarr --obs chirps_7d_2020_2024.zarr \
  --reference clim_members.zarr --skill crps_fair --skill brier --threshold 3.571 --keep step -o skill_by_week.zarr
```
Writes, for each lead week of 2020–2024 forecasts against the CHIRPS 2006–2019 ensemble in `clim_members.zarr`, the fair CRPS skill and the Brier skill for weeks of at least 25 mm (3.571 mm day-1).

### Time margin
`--margin DAYS` scores daily events with some slack in their timing, by fuzzy detection (Parasuraman et al. 2000): each event is spread over the days within `DAYS` either side. A hit is an observed event day with a forecast event within the margin; a miss, one without; a false alarm, a forecast event day with no observed event within the margin; a correct negative, a day with no forecast event and no observed event within the margin. The forecast is spread along its daily leads, the obs along its own daily record, so a forecast event at the last lead is not a false alarm when the obs has one just past it. `--margin 0` gives the plain counts.

```bash
uv run ${CLAUDE_SKILL_DIR}/scripts/verify.py --forecast fc_daily.zarr --obs imerg_daily.zarr \
  --metric pod --metric far --threshold 10 --margin 2 --keep latitude --keep longitude -o heavy_rain.zarr
```
Writes, for each cell, how many 10 mm days the forecast caught within 2 days, and how many of its 10 mm days had one within 2 days.

### Event dates
A date-valued variable is scored in days: the error metrics (`mae`, `bias`, `rmse`, `crps`) give how many days early or late a forecast date is. The forecast holds one date per init (and member), as a date or as a lead from the init, e.g. `indicator --detect first --time-dim step`; the obs holds one date per cell with no time dim, e.g. `indicator --detect first`. Name the date variable with `-v` (`indicator_time`) so both sides read dates. Against a forecast given as leads, an obs date on or before the init is not scored, since a forecast from that init cannot predict it; an obs with no date (NaT) is not scored. On an ensemble, members with no date are skipped, and the forecast is scored while at least `--member-fraction` of its members (default 0.5) have one: `mae`, `bias`, `mse` and `rmse` use the median date of those members, `crps` their spread.

### Event filters
Score only dates an obs condition holds, e.g. 30-day rain totals during droughts: run `indicator` on the obs as daily totals in mm (`--rule "precip sum 30d < 50mm"`) for the mask, put both inputs on 30-day totals (`aggregate-temporal --period '30 day'`, then `convert-to-totals`), then `--metric mae --filter drought.zarr`. Several `--filter` masks must all hold. For locally extreme days, take the q90 from `climatology --quantiles 0.9`, `difference` the obs minus it, and mask with `indicator --rule "precip >= 0mm/day"` (the threshold in the difference's units).

### Event windows across the init
An event window can start before the init: `prepend-obs --days N-1` puts the observed days before each init in front of the forecast as negative leads, then `aggregate-temporal --time-dim step --window 'N day' --align left|right|center` rolls the same N-day window on the forecast and (on `time`) on the obs. A window is scored at the lead its label sits on: a left-aligned window at lead −10 is 10 observed days plus 6 forecast days of a 16-day event, and a right-aligned N-day window at lead L holds N − 1 − L observed days, so only leads N − 1 and later are forecast alone. `--keep step` scores each lead, negative ones included. For every day as an init, `densify` the forecast first.

| Score | Mask (on the obs, daily) | Window on both inputs | verify |
|---|---|---|---|
| Rain on big-rain days | `indicator "precip > 15mm/day"` | 5 days, `--align center` | `--metric smape --filter` |
| Rain during dry spells | `indicator "precip <= 1.5mm/day"` on the obs' 5-day windows | 5 days, `--align right` | `--metric fcst --filter` |
| Rain on dry-spell days, two-sided (days either side had a spell) | the obs mask, and the same rule on the forecast's 5-day windows (`--time-dim step`; ensemble mean, or `--probability` then `>= 0.5`) | 5 days, `--align right` | `--metric fcst --filter-any OBS_MASK --filter-any FC_MASK` |
| Early-season accumulation | `label-group --time year` (or seasons) on daily totals, then `indicator "precip running-sum >= 100mm" --first-within 1d --by year` | 30 days, `--align right` | `--metric mae --filter` |
| Event hits, misses and false alarms | none: the obs mask is the obs, and the same rule on the forecast's windows (`--time-dim step`) is the forecast | the event's window, as above | `--metric pod --metric far --metric fcst --metric obs --threshold 1` (`fcst` and `obs` give each side's event rate) |
| Rain days, ±2-day margin | none: obs `indicator "precip > 3mm/day"` is the obs; the forecast's `indicator "precip > 3mm/day" --time-dim step`, rolled with `--window '5 day' --align center --method max`, is the forecast | — | `--metric pod --threshold 1` (for `far`, roll the obs instead) |

Rain during in-season dry spells (sheerwater's `in_season_dry_spell`), on daily obs totals in mm labelled `label-group --time MAM,OND --time year` (one label per rainy season): three `--filter` masks.
1. Season days: `indicator --by month_group --by year --rule "precip running-share >= 0.1 and precip running-share <= 0.4 and precip group-sum >= 150mm"`.
2. Pre-season (`PRE`): `aggregate-temporal --window '45 day' --align left --method max` on step 1.
3. Rain inside the pre-season: `edit-coords --rename indicator=pre_season` on `PRE`, `merge` it with the obs, then `indicator --rule "pre_season >= 1 and precip > 4mm"`.
4. The 45 days after such rain (`FIRST`): `aggregate-temporal --window '45 day' --align right --method max` on step 3.
5. Drying spell (`DRY`): `indicator "precip < 1.5mm/day"` on the obs' 10-day right-aligned windows.
6. `verify --metric fcst --filter PRE --filter FIRST --filter DRY` on 10-day right-aligned windows (forecast: `prepend-obs --days 9` first).

Both recipes below need the obs to run past the end of every season scored: a season cut short at the end of the obs is NaN (a season still under way is not scored).

Onset in seasons that only some cells have (two rainy seasons in one area, one in another): label the same seasons everywhere, then mask out the cells a season does not reach.
1. Onset per season (`ONSET_S`): on the obs' 3-day right-aligned windows, `label-group --time S --time year` for one season `S`, then `indicator --rule "precip >= 6.667mm/day" --first-within 1d --by month_group --by year`. Days outside `S` stay NaN.
2. Cells with season `S` (`CELLS_S`), either:
   - from a boundary: any `indicator` output with no time axis (`precip >= 0mm` on a climatology), then `clip-region --geojson AREA --keep-outside`; or
   - from the climate: `label-group --time MAM,JAS,OND --time year` on a long record of daily totals, `summarize-dim --by month_group --by year --method sum`, then `--dim year --method mean`, `select --dim month_group --value JAS`, and `indicator "precip < 100mm"` (a dry gap before OND marks OND as its own season).
3. One season: `verify --forecast FC_3D --obs OBS_3D --metric pod --threshold 6.667 --keep step --filter ONSET_S --filter CELLS_S`, with `FC_3D` from `prepend-obs --days 2` and the same 3-day right-aligned windows: the share of observed onsets the forecast caught, by lead (only onset days are scored, so no false alarms). For how many days early or late the forecast onset is, score the onset dates instead (Event dates), one season at a time. A mask without a time axis holds for every date and lead.
4. All seasons in one score: `clip-region --geojson AREA --keep-outside` on each `ONSET_S`, then `--filter-any` each clipped mask; NaN counts as no.

Forecast windows match the obs: `prepend-obs --days 2`, then `aggregate-temporal --time-dim step --window '3 day' --align right`.

For seasons as a share of their own rain, use `running-share` (`>= 0.15`) in place of `running-sum`; `group-sum >= 150mm` in the same rule leaves out dry seasons. `indicator --min-coverage` keeps seasons with a few missing days, their sums estimated.
