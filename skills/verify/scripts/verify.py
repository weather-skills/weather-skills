# /// script
# requires-python = ">=3.12,<3.13"
# dependencies = [
#   "weather-skills-core>=0.4.2",
#   "pandas",
# ]
# ///
"""Verify a forecast against obs: per-sample statistics, pooled over groups, into metrics.

--forecast ─┐   statistics per sample      group means over the dims   metrics
            ├─► (mse, fcst, obs, …)    ─►  not kept, per --by label ─► rmse = √mean(mse), csi, …
--obs ──────┘
"""

import json
import sys
from collections import namedtuple
from functools import partial

import numpy as np
import pandas as pd
import pint
import pint_xarray
import xarray as xr
from weather_skills_core import Dataset, UsageError, weather_skill
from weather_skills_core.cf import auto_variable
from weather_skills_core.errors import DataError
from weather_skills_core.units import (
    AGGREGATION_COVERAGE_COORD,
    AGGREGATION_PERIOD_ATTR,
    parse_aggregation_period,
    ureg,
    variable_units,
)

# Auto-populated by the version-bump CI workflow. Do not edit manually.
_SKILL_VERSION = "0.0.13"


# Statistic functions: each takes the paired data (p) and returns one value per sample.
# p holds fc (members kept), mean (ensemble mean), truth, error (mean - truth), clim, the
# rps edges, bins, prob (forecast event probability), obs_event and fc_event.
def _fcst(p):
    return p["mean"]


def _obs(p):
    return p["truth"]


def _bias(p):
    return p["error"]


def _mae(p):
    return np.abs(p["error"])


def _mse(p):
    return p["error"] ** 2


def _mape(p):
    return np.abs(p["error"]) / np.maximum(np.abs(p["truth"]), 1e-10)


def _smape(p):
    total = np.abs(p["mean"]) + np.abs(p["truth"])
    # Both zero is a perfect forecast, not 0/0.
    return xr.where(total > 0, np.abs(p["error"]) / total.where(total > 0), 0.0)


def _squared_fcst(p):
    return p["mean"] ** 2


def _squared_obs(p):
    return p["truth"] ** 2


def _covariance(p):
    return p["mean"] * p["truth"]


def _squared_fcst_anom(p):
    return (p["mean"] - p["clim"]) ** 2


def _squared_obs_anom(p):
    return (p["truth"] - p["clim"]) ** 2


def _anom_covariance(p):
    return (p["mean"] - p["clim"]) * (p["truth"] - p["clim"])


def _contingency(p, fc_event, obs_event):
    # Fuzzy detection (Parasuraman et al. 2000): with --margin, fc_soft and obs_soft mark an
    # event within the margin, so a forecast event that near an observed one is a hit and not
    # a false alarm. Without a margin these are the plain counts.
    fc, obs = p["fc_event"].astype(float), p["obs_event"]
    if fc_event and obs_event:
        return np.minimum(p.get("fc_soft", fc), obs)
    if obs_event:
        return np.maximum(obs - p.get("fc_soft", fc), 0)
    if fc_event:
        return np.maximum(fc - p.get("obs_soft", obs), 0)
    return np.minimum(1 - fc, 1 - p.get("obs_soft", obs))


def _fss_error(p):
    return (p["fc_fraction"] - p["obs_fraction"]) ** 2


def _fss_reference(p):
    return p["fc_fraction"] ** 2 + p["obs_fraction"] ** 2


def _obs_event(p):
    return p["obs_event"]


def _brier(p):
    return (p["prob"] - p["obs_event"]) ** 2


def _crps(p, fair):
    fc = p["fc"]
    if "number" not in fc.dims:
        return np.abs(p["error"])
    # CRPS = E|X - y| - E|X - X'| / 2, with E|X - X'| from the sorted members.
    # The fair score averages over the m(m-1) distinct member pairs, not all m^2.
    # m counts the members with a value: NaN members (no date) sort last and are skipped.
    m = fc.notnull().sum("number")
    ranked = xr.apply_ufunc(
        np.sort, fc, input_core_dims=[["number"]], output_core_dims=[["number"]],
        kwargs={"axis": -1},
    )  # fmt: skip
    rank = xr.DataArray(np.arange(1, fc.sizes["number"] + 1), dims="number")
    spread = 2.0 * (ranked * (2.0 * rank - m - 1)).sum("number") / (m * (m - 1) if fair else m**2)
    return np.abs(fc - p["truth"]).mean("number") - 0.5 * spread


def _ensemble_variance(p):
    m = p["fc"].notnull().sum("number")  # members with a value
    # Finite-ensemble correction (m + 1) / m (Fortin et al. 2014).
    return p["fc"].var("number", ddof=1) * (m + 1) / m


def _rps(p, clim):
    # A value on an edge is in the upper category, as an event is a value >= threshold.
    fc = p["fc"]
    if "quintile" in fc.dims:
        inner = {"quintile": slice(0, -1)}
        obs_cdf = (p["truth"] < fc["quintile_threshold"]).astype(float).isel(inner)
        cdf = fc["quintile"] if clim else fc.cumsum("quintile")
        field = ((cdf.isel(inner) - obs_cdf) ** 2).sum("quintile")
        return field.drop_vars("quintile_threshold", errors="ignore")
    obs_cdf = (p["truth"] < p["obs_edges"]).astype(float)
    if clim:
        n_cat = p["fc_edges"].sizes["category_edge"] + 1
        cdf = xr.DataArray(np.arange(1, n_cat) / n_cat, dims="category_edge")
    else:
        # Members with no value are skipped, not counted below every edge.
        cdf = (fc < p["fc_edges"]).where(fc.notnull()).mean("number")
    return ((cdf - obs_cdf) ** 2).sum("category_edge")


def _categories(p, which):
    """1 where the forecast and obs fall in the same category (which="both"), or a 0/1
    indicator of the forecast's or obs's category on a category dim."""
    edges = np.sort(np.asarray(p["bins"], dtype=float))
    # Category k holds values from edge k-1 (inclusive) up to edge k.
    f_cat = xr.apply_ufunc(np.digitize, p["mean"], kwargs={"bins": edges})
    o_cat = xr.apply_ufunc(np.digitize, p["truth"], kwargs={"bins": edges})
    if which == "both":
        return (f_cat == o_cat).astype(float)
    category = xr.DataArray(np.arange(edges.size + 1), dims="category")
    field = ((f_cat if which == "fcst" else o_cat) == category).astype(float)
    return field.assign_coords(category=category)


def _reliability_bin(p, weight):
    """The weight (1, the forecast probability, or the observed event) in the forecast
    probability's bin of 0.1."""
    centre = np.round(np.arange(0.05, 1.0, 0.1), 2)
    # float32 probabilities read back a hair low (0.7 as 0.6999999); 1e-6 absorbs it.
    index = np.clip(np.floor(p["prob"] * 10 + 1e-6), 0, 9)
    in_bin = (index == xr.DataArray(np.arange(10), dims="probability_bin")).astype(float)
    value = {"count": 1.0, "fcst": p["prob"], "obs": p["obs_event"]}[weight]
    return (in_bin * value).assign_coords(probability_bin=centre)


def _roc_warned(p, event):
    """Samples with the observed event (event=1) or without it (0), warned at each level."""
    levels = np.round(np.arange(0.1, 1.01, 0.1), 2)
    level = xr.DataArray(levels, dims="probability_threshold")
    observed = p["obs_event"] if event else 1 - p["obs_event"]
    return ((p["prob"] >= level - 1e-6) * observed).assign_coords(probability_threshold=levels)


# Statistics: per-sample values whose mean over any group feeds a metric.
_STATISTICS = {
    "fcst": _fcst,
    "obs": _obs,
    "bias": _bias,
    "mae": _mae,
    "mse": _mse,
    "mape": _mape,
    "smape": _smape,
    "squared_fcst": _squared_fcst,
    "squared_obs": _squared_obs,
    "covariance": _covariance,
    "squared_fcst_anom": _squared_fcst_anom,
    "squared_obs_anom": _squared_obs_anom,
    "anom_covariance": _anom_covariance,
    "true_positives": partial(_contingency, fc_event=True, obs_event=1),
    "false_positives": partial(_contingency, fc_event=True, obs_event=0),
    "false_negatives": partial(_contingency, fc_event=False, obs_event=1),
    "true_negatives": partial(_contingency, fc_event=False, obs_event=0),
    "obs_event": _obs_event,
    "fss_error": _fss_error,
    "fss_reference": _fss_reference,
    "brier": _brier,
    "crps": partial(_crps, fair=False),
    "crps_fair": partial(_crps, fair=True),
    "ensemble_variance": _ensemble_variance,
    "rps": partial(_rps, clim=False),
    "rps_clim": partial(_rps, clim=True),
    "n_correct": partial(_categories, which="both"),
    "n_fcst_bin": partial(_categories, which="fcst"),
    "n_obs_bin": partial(_categories, which="obs"),
    "reliability_count": partial(_reliability_bin, weight="count"),
    "reliability_fcst": partial(_reliability_bin, weight="fcst"),
    "reliability_obs": partial(_reliability_bin, weight="obs"),
    "roc_hits": partial(_roc_warned, event=1),
    "roc_false_alarms": partial(_roc_warned, event=0),
}
_CONTINGENCY = ("true_positives", "false_positives", "false_negatives", "true_negatives")


# Metric functions: each takes the group means of its statistics (g) and returns the metric,
# or a dict of named outputs.
def _identity(g):
    """The group mean of the metric's one statistic is the metric."""
    (value,) = g.values()
    return value


def _rmse(g):
    return g["mse"] ** 0.5


def _pearson(g):
    fcst_sd = (g["squared_fcst"] - g["fcst"] ** 2) ** 0.5
    obs_sd = (g["squared_obs"] - g["obs"] ** 2) ** 0.5
    return (g["covariance"] - g["fcst"] * g["obs"]) / (fcst_sd * obs_sd)


def _acc(g):
    return g["anom_covariance"] / (g["squared_fcst_anom"] * g["squared_obs_anom"]) ** 0.5


def _bss(g):
    return 1 - g["brier"] / (g["obs_event"] * (1 - g["obs_event"]))


def _pod(g):
    return g["true_positives"] / (g["true_positives"] + g["false_negatives"])


def _far(g):
    return g["false_positives"] / (g["true_positives"] + g["false_positives"])


def _pofd(g):
    return g["false_positives"] / (g["false_positives"] + g["true_negatives"])


def _csi(g):
    return g["true_positives"] / (g["true_positives"] + g["false_positives"] + g["false_negatives"])


def _balanced_error_rate(g):
    return (1 - _pod(g) + _pofd(g)) / 2  # mean of the miss rate and pofd


def _frequency_bias(g):
    return (g["true_positives"] + g["false_positives"]) / (
        g["true_positives"] + g["false_negatives"]
    )


def _ets(g):
    a, b, c, d = (g[s] for s in _CONTINGENCY)
    random_hits = (a + b) * (a + c) / (a + b + c + d)
    return (a - random_hits) / (a + b + c - random_hits)


def _fss(g):
    return 1 - g["fss_error"] / g["fss_reference"]


def _heidke(g):
    chance = (g["n_fcst_bin"] * g["n_obs_bin"]).sum("category")
    return (g["n_correct"] - chance) / (1 - chance)


def _spread(g):
    return (g["ensemble_variance"] / g["mse"]) ** 0.5


def _rpss(g):
    return 1 - g["rps"] / g["rps_clim"]


def _reliability(g):
    count = g["reliability_count"]
    return {
        "forecast_probability": g["reliability_fcst"] / count,
        "observed_frequency": g["reliability_obs"] / count,
        "sample_fraction": count / count.sum("probability_bin"),
    }


def _roc(g):
    hit = (g["roc_hits"] / g["obs_event"]).transpose(..., "probability_threshold")
    false = (g["roc_false_alarms"] / (1 - g["obs_event"])).transpose(..., "probability_threshold")
    # Area under the curve from (1, 1) through each threshold to (0, 0), by trapezoids.
    one = np.ones((*hit.shape[:-1], 1))
    x = np.concatenate([one, false.values, 0 * one], -1)
    y = np.concatenate([one, hit.values, 0 * one], -1)
    area = ((x[..., :-1] - x[..., 1:]) * (y[..., :-1] + y[..., 1:]) / 2).sum(-1)
    return {
        "hit_rate": hit,
        "false_alarm_rate": false,
        "roc_area": hit.isel(probability_threshold=0, drop=True).copy(data=area),
    }


# A metric: its statistics, its function, the long name of each output, the inputs it needs
# and the optional inputs it takes ("ensemble" = a forecast with >= 2 members), and the units
# of its outputs ("units" of the forecast, "units^2", or None for unitless).
Metric = namedtuple(
    "Metric", "statistics function names needs allows units", defaults=(set(), set(), None)
)
# Dates and durations, scored in days, take only these.
_DATE_METRICS = ("bias", "mae", "mse", "rmse", "crps", "crps_fair", "spread")
_EVENT = {"needs": {"--threshold"}, "allows": {"--member-fraction", "--margin"}}
_PROBABILITY = {"needs": {"--threshold"}, "allows": {"--probability"}}
_EDGES = {"allows": {"--fc-edges", "--obs-edges"}}
_METRICS = {
    "fcst": Metric(("fcst",), _identity, {"fcst": "Mean forecast"}, units="units"),
    "obs": Metric(("obs",), _identity, {"obs": "Mean observation"}, units="units"),
    "bias": Metric(("bias",), _identity, {"bias": "Mean forecast - observation"}, units="units"),
    "mae": Metric(("mae",), _identity, {"mae": "Mean absolute error"}, units="units"),
    "mse": Metric(("mse",), _identity, {"mse": "Mean square error"}, units="units^2"),
    "rmse": Metric(("mse",), _rmse, {"rmse": "Root mean square error"}, units="units"),
    "mape": Metric(("mape",), _identity, {"mape": "Mean absolute percentage error"}),
    "smape": Metric(("smape",), _identity, {"smape": "Symmetric mean absolute percentage error"}),
    "crps": Metric(
        ("crps",), _identity, {"crps": "Continuous ranked probability score"}, units="units"
    ),
    "crps_fair": Metric(
        ("crps_fair",),
        _identity,
        {"crps_fair": "Fair continuous ranked probability score"},
        needs={"ensemble"},
        units="units",
    ),
    "spread": Metric(
        ("ensemble_variance", "mse"),
        _spread,
        {"spread": "Ensemble spread / RMSE of the ensemble mean"},
        needs={"ensemble"},
    ),
    "pearson": Metric(
        ("fcst", "obs", "squared_fcst", "squared_obs", "covariance"),
        _pearson,
        {"pearson": "Pearson correlation"},
    ),
    "acc": Metric(
        ("squared_fcst_anom", "squared_obs_anom", "anom_covariance"),
        _acc,
        {"acc": "Anomaly correlation coefficient"},
        needs={"--clim"},
    ),
    "pod": Metric(
        ("true_positives", "false_negatives"),
        _pod,
        {"pod": "Probability of detection"},
        **_EVENT,
    ),
    "far": Metric(
        ("true_positives", "false_positives"), _far, {"far": "False alarm ratio"}, **_EVENT
    ),
    "pofd": Metric(
        ("false_positives", "true_negatives"),
        _pofd,
        {"pofd": "Probability of false detection (false alarm rate)"},
        **_EVENT,
    ),
    "csi": Metric(_CONTINGENCY[:3], _csi, {"csi": "Critical success index"}, **_EVENT),
    "balanced_error_rate": Metric(
        _CONTINGENCY,
        _balanced_error_rate,
        {"balanced_error_rate": "Balanced error rate (mean of miss rate and false alarm rate)"},
        **_EVENT,
    ),
    "frequency_bias": Metric(
        _CONTINGENCY[:3],
        _frequency_bias,
        {"frequency_bias": "Frequency bias (forecast events / observed events)"},
        **_EVENT,
    ),
    "ets": Metric(_CONTINGENCY, _ets, {"ets": "Equitable threat score"}, **_EVENT),
    "fss": Metric(
        ("fss_error", "fss_reference"),
        _fss,
        {"fss": "Fractions skill score"},
        needs={"--threshold", "--neighborhood"},
        allows={"--member-fraction"},
    ),
    "heidke": Metric(
        ("n_correct", "n_fcst_bin", "n_obs_bin"),
        _heidke,
        {"heidke": "Heidke skill score"},
        needs={"--bins"},
    ),
    "brier": Metric(("brier",), _identity, {"brier": "Brier score"}, **_PROBABILITY),
    "bss": Metric(
        ("brier", "obs_event"),
        _bss,
        {"bss": "Brier skill score (reference: observed base rate)"},
        **_PROBABILITY,
    ),
    "reliability": Metric(
        ("reliability_count", "reliability_fcst", "reliability_obs"),
        _reliability,
        {
            "forecast_probability": "Mean forecast probability in the bin",
            "observed_frequency": "Observed event frequency in the bin",
            "sample_fraction": "Share of forecasts in the bin",
        },
        **_PROBABILITY,
    ),
    "roc": Metric(
        ("roc_hits", "roc_false_alarms", "obs_event"),
        _roc,
        {
            "hit_rate": "Hit rate (probability of detection)",
            "false_alarm_rate": "False alarm rate (probability of false detection)",
            "roc_area": "Area under the ROC curve",
        },
        **_PROBABILITY,
    ),
    "rps": Metric(("rps",), _identity, {"rps": "Ranked probability score"}, **_EDGES),
    "rpss": Metric(
        ("rps", "rps_clim"),
        _rpss,
        {"rpss": "Ranked probability skill score (reference: equal category odds)"},
        **_EDGES,
    ),
}


# Scores where lower is better, so a skill score 1 - score / reference score makes sense.
_SKILL = ("mae", "mse", "rmse", "crps", "crps_fair", "brier", "rps")


def _at_valid_times(da, fc, role):
    """Pair a field on ``time`` with the forecast's (init ``time``, ``step``): its value at init + step."""
    if "time" in da.coords and da["time"].ndim == 0:
        da = da.expand_dims("time")
    if "step" not in fc.dims or "step" in da.dims or "time" not in da.dims:
        # No time axis: a static field (a land mask, a fixed climatology) holds for every lead.
        return da
    if "time" not in fc.dims:
        raise UsageError(
            f"forecast has a step axis but no init time; cannot match {role} dates to leads."
        )
    if not da.get_index("time").is_unique:
        raise UsageError(f"{role} has repeated dates; keep one value per date first.")
    init, lead = fc["time"].values, fc["step"].values
    if init.dtype == object:
        # cftime dates (noleap, 360_day) add Python timedeltas, not timedelta64.
        lead = np.array(pd.to_timedelta(lead).to_pytimedelta())
    valid = init[:, None] + lead[None, :]
    pos = pd.Index(da["time"].values).get_indexer(valid.ravel()).reshape(valid.shape)
    if (pos < 0).all():
        raise UsageError(
            f"no {role} time matches a forecast valid time (init + step): valid "
            f"{valid.min()} … {valid.max()} vs {role} "
            f"{da['time'].values.min()} … {da['time'].values.max()}. "
            "Label both with the same bins: obs windows start on the day each forecast step starts."
        )
    attrs = da.attrs
    picked = da.drop_vars([c for c in da.coords if c != "time" and "time" in da[c].dims]).isel(
        time=xr.DataArray(np.maximum(pos, 0), dims=("init", "step"))
    )
    da = picked.drop_vars("time").rename(init="time")
    # Valid times past the record stay NaN: not scored, never filled.
    da = da.where(xr.DataArray(pos >= 0, dims=("time", "step")))
    da = da.assign_coords(time=fc["time"].values, step=fc["step"].values)
    da.attrs = attrs
    return da


def _to_units(da, units, role):
    """Plain values of ``da`` in ``units`` (no units on either side: as stored)."""
    if units is None or da.pint.units is None:
        if (units is None) != (variable_units(da) is None):
            raise UsageError(f"{role} and the forecast must both carry units (or neither).")
        return da.pint.dequantify()
    try:
        return da.pint.to(units).pint.dequantify()
    except (pint.DimensionalityError, pint_xarray.errors.PintExceptionGroup):
        raise UsageError(
            f"{role} ({variable_units(da)}) cannot be converted to the forecast's units "
            f"({units:~}); put both on one basis: compare rates (mm day-1 means from "
            "aggregate-temporal on both sides), or totals from convert-to-totals on both sides."
        ) from None


@weather_skill(
    name="verify",
    version=_SKILL_VERSION,
)
@weather_skill.argument("--forecast", type=Dataset("any"))
@weather_skill.argument("--obs", type=Dataset("any"))
@weather_skill.argument(
    "--metric",
    action="append",
    choices=list(_METRICS),
    help="Metric (repeatable); all go into one output Zarr.",
)
@weather_skill.argument(
    "--reference",
    type=Dataset("any"),
    help="Reference forecast for --skill (climatology ensemble, climatological mean, another "
    "model), scored like --forecast against the same obs.",
)
@weather_skill.argument(
    "--skill",
    action="append",
    choices=list(_SKILL),
    help="Skill score of this metric against --reference (repeatable): 1 - score / reference "
    "score, written as METRIC_skill.",
)
@weather_skill.argument("--variable", "-v")
@weather_skill.argument(
    "--threshold",
    type=float,
    help=(
        "Event cutoff, in the forecast's units: an event is a value >= this "
        "(10 on mm day-1 data means 10 mm per day)."
    ),
)
@weather_skill.argument(
    "--member-fraction",
    type=float,
    help="Contingency on an ensemble: the forecast event is at least this share of members.",
)
@weather_skill.argument(
    "--probability",
    action="store_true",
    help="The forecast is already the event probability (0-1, no members).",
)
@weather_skill.argument("--clim", type=Dataset("any"), help="Climatology on obs dates, for acc.")
@weather_skill.argument(
    "--bins",
    type=float,
    nargs="+",
    help="Category edges for heidke, in the forecast's units.",
)
@weather_skill.argument(
    "--fc-edges", type=Dataset("any"), help="rps/rpss: forecast category edges (a quantile dim)."
)
@weather_skill.argument(
    "--obs-edges", type=Dataset("any"), help="rps/rpss: observed category edges (a quantile dim)."
)
@weather_skill.argument(
    "--filter",
    type=Dataset("any"),
    action="append",
    help="0/1 mask (repeatable): only samples where every mask is 1 are kept.",
)
@weather_skill.argument(
    "--filter-any",
    type=Dataset("any"),
    action="append",
    help="0/1 mask (repeatable): only samples where at least one of these masks is 1 are kept.",
)
@weather_skill.argument(
    "--keep",
    action="append",
    help="Dim to keep (repeatable), e.g. step for one value per lead; every other dim is pooled.",
)
@weather_skill.argument(
    "--by",
    action="append",
    help="Label coord (label-group) to pool samples by (repeatable): one value per group.",
)
@weather_skill.argument(
    "--lat-weighted",
    action="store_true",
    help="Weigh each grid cell by cos(latitude) when pooling.",
)
@weather_skill.argument(
    "--margin",
    type=int,
    help="Event metrics on daily data: a forecast event within this many days of an observed "
    "one counts as a hit, not a miss and a false alarm.",
)
@weather_skill.argument(
    "--neighborhood",
    type=int,
    help="fss: odd window width N; event fractions are taken over N x N grid cells.",
)
def verify(
    forecast,
    obs,
    metric,
    variable,
    threshold,
    member_fraction,
    probability,
    clim,
    bins,
    fc_edges,
    obs_edges,
    filter,
    filter_any,
    keep,
    by,
    lat_weighted,
    margin=None,
    neighborhood=None,
    reference=None,
    skill=None,
    **kwargs,
):
    """Verify a forecast against obs: per-sample statistics, pooled over groups, into metrics."""
    metrics = list(dict.fromkeys(metric or ()))
    skills = list(dict.fromkeys(skill or ()))
    if not metrics and not skills:
        raise UsageError("name at least one --metric or --skill.")
    if (reference is None) != (not skills):
        raise UsageError("--skill and --reference go together.")
    # Metrics computed for the forecast: those named, and those a skill score needs.
    scored = list(dict.fromkeys(metrics + skills))
    flags = {
        "--forecast": forecast,
        "--obs": obs,
        "--threshold": threshold,
        "--member-fraction": member_fraction,
        "--probability": probability or None,
        "--clim": clim,
        "--bins": bins,
        "--fc-edges": fc_edges,
        "--obs-edges": obs_edges,
        "--filter": filter,
        "--filter-any": filter_any,
        "--margin": margin,
        "--neighborhood": neighborhood,
        "--reference": reference,
    }
    given = {flag for flag, value in flags.items() if value is not None}
    if forecast is None or obs is None:
        raise UsageError("verify needs --forecast and --obs.")
    # Every statistic the metrics need, each once.
    statistics = list(dict.fromkeys(c for m in scored for c in _METRICS[m].statistics))

    fc_name = variable or auto_variable(forecast)
    obs_name = variable or auto_variable(obs)
    for name, data, role in ((fc_name, forecast, "forecast"), (obs_name, obs, "obs")):
        if not name or name not in data:
            raise UsageError(
                f"variable {name!r} missing from --{role}. Available: {list(data.data_vars)}; "
                "name one with -v NAME"
            )
    fc, truth = forecast[fc_name], obs[obs_name]
    # Dates and durations are scored in days. A forecast lead scored against obs dates becomes
    # its date (init + lead), and an obs date on or before the init is left out: a forecast from
    # that init cannot predict it.
    if fc.dtype.kind == "m" and truth.dtype.kind == "M" and "time" in fc.coords:
        fc = fc["time"] + fc
        truth = truth.where(truth > fc["time"])
    kinds = fc.dtype.kind + truth.dtype.kind
    dates = kinds in ("MM", "mm")
    if not dates and set(kinds) & set("mM"):
        raise UsageError(
            f"forecast {fc_name!r} ({fc.dtype}) and obs {obs_name!r} ({truth.dtype}) must both "
            "be dates (a forecast may give leads from its init), or both durations; name the "
            "date variable of each with -v."
        )
    if dates and reference is not None:
        raise UsageError("--skill scores values, not dates; drop --skill and --reference.")
    if dates:
        epoch = np.datetime64("1970-01-01", "ns") if kinds == "MM" else np.timedelta64(0, "ns")
        fc, truth = (
            ((da - epoch) / np.timedelta64(1, "D")).pint.quantify("d") for da in (fc, truth)
        )
        other = [m for m in metrics if m not in _DATE_METRICS]
        if other:
            raise UsageError(
                f"dates are scored in days with {', '.join(_DATE_METRICS)}; drop {', '.join(other)}."
            )
        unpaired = sorted(set(truth.dims) - set(fc.dims))
        if unpaired:
            raise UsageError(
                f"--obs dates have dims {unpaired} the forecast lacks, so every forecast would be "
                "scored against each; select the one that goes with the forecast first."
            )
    members = "number" in fc.dims
    quintiles = "quintile" in fc.dims

    # Each metric's inputs: every one it needs is given, and every input given is used.
    have = given | ({"ensemble"} if fc.sizes.get("number", 0) >= 2 else set())
    for m in scored:
        for need in sorted(_METRICS[m].needs - have):
            what = "an ensemble forecast with at least 2 members" if need == "ensemble" else need
            flag = "--metric" if m in metrics else "--skill"
            raise UsageError(f"{flag} {m} needs {what}.")
    for flag in sorted(given - {"--forecast", "--obs", "--filter", "--filter-any", "--reference"}):
        if flag == "--member-fraction" and dates:
            continue  # the share of members that need a date
        if not any(flag in _METRICS[m].needs | _METRICS[m].allows for m in scored):
            raise UsageError(f"{flag} is not used by any of: {', '.join(scored)}.")
    # Checks that depend on the data, not only on which flags are given.
    if (fc_edges is None) != (obs_edges is None):
        raise UsageError("--fc-edges and --obs-edges go together.")
    if margin is not None and margin < 0:
        raise UsageError(f"--margin must be 0 or more days; got {margin}")
    if neighborhood is not None and (neighborhood < 1 or neighborhood % 2 == 0):
        raise UsageError(f"--neighborhood must be an odd number of cells; got {neighborhood}")
    if member_fraction is not None:
        if not 0 < member_fraction <= 1:
            raise UsageError(f"--member-fraction must be in (0, 1]; got {member_fraction}")
        if not members:
            raise UsageError("--member-fraction needs an ensemble forecast (a number dim).")
    if probability and members:
        raise UsageError(
            "--probability takes one probability per cell, but the forecast has members "
            "(a number dim); drop --probability to score the member fraction."
        )
    if quintiles:
        other = [m for m in metrics if m not in ("rps", "rpss")]
        if other or fc_edges is not None:
            raise UsageError(
                "a forecast of category probabilities (a quintile dim) only gives rps and "
                f"rpss, without edges; drop {', '.join(other) or '--fc-edges/--obs-edges'}."
            )
        if "quintile_threshold" not in fc.coords:
            raise UsageError(
                f"forecast {fc_name!r} has a quintile dim but no quintile_threshold coordinate "
                "(the category edges); rps needs them to place the obs in a category."
            )
    elif {"rps", "rps_clim"} & set(statistics) and (fc_edges is None or not members):
        raise UsageError(
            "rps and rpss need either a forecast of quintile probabilities (pbc-fetch) or an "
            "ensemble (number dim) with --fc-edges and --obs-edges from summarize-dim "
            "--method quantile."
        )

    # Grid spacing must match: the median step of each lat/lon dim both inputs have.
    mismatched = []
    for axis, names in (("latitude", ("latitude", "lat")), ("longitude", ("longitude", "lon"))):
        spacing = [
            np.median(np.abs(np.diff(np.asarray(d[n].values, dtype=float))))
            for d in (forecast, obs)
            for n in names
            if n in d.dims and d.sizes[n] > 1
        ]
        if len(spacing) == 2 and not np.isclose(*spacing, rtol=0.01, atol=1e-6):
            mismatched.append(axis)
    if mismatched:
        raise UsageError(
            "obs grid spacing does not match the forecast on "
            f"{' and '.join(mismatched)}; coarsen --obs onto the forecast "
            "with --reference-grid <forecast.zarr>. Do not "
            "downscale the forecast to the obs grid."
        )

    periods = []
    for p in (fc.attrs.get(AGGREGATION_PERIOD_ATTR), truth.attrs.get(AGGREGATION_PERIOD_ATTR)):
        try:
            periods.append(pd.Timedelta(p) if p is not None else None)
        except ValueError:
            periods.append(str(p).strip())  # calendar periods ("1 month") compare as text
    if None not in periods and periods[0] != periods[1]:
        raise UsageError(
            f"--forecast covers {fc.attrs[AGGREGATION_PERIOD_ATTR]!r} per value but --obs "
            f"{truth.attrs[AGGREGATION_PERIOD_ATTR]!r}; aggregate-temporal both onto the same "
            "windows first."
        )
    # Partial windows (aggregation_coverage < 1) are left out, never scored as complete.
    fc, truth = (
        da.where(da[AGGREGATION_COVERAGE_COORD] >= 1 - 1e-6)
        if AGGREGATION_COVERAGE_COORD in da.coords
        else da
        for da in (fc, truth)
    )

    if "time" in fc.coords and fc["time"].ndim == 0:
        fc = fc.expand_dims("time")
    if "number" in truth.dims:
        # A NaN member leaves the mean NaN (no mean over the members left).
        truth = truth.mean("number", skipna=False, keep_attrs=True)
    units = fc_units = fc.pint.units
    if quintiles:
        # Category probabilities: the units belong to the quintile_threshold edges.
        edge_units = fc["quintile_threshold"].attrs.get("units")
        units = ureg.Unit(edge_units) if edge_units else None
        fc = fc.pint.dequantify()
    elif units is not None:
        if ureg.Quantity(0.0, units).to_base_units().magnitude != 0:
            # Squares and products of °C are meaningless; score offset units as kelvin.
            print(f"verify: scoring in K, not {units:~}.", file=sys.stderr)
            units = ureg.Unit("K")
        fc = fc.pint.to(units).pint.dequantify()
    truth = _to_units(truth, units, f"--obs {obs_name!r}")
    if margin is not None:
        # The obs's largest value within the margin, over its own daily record.
        if (
            "time" not in truth.dims
            or (np.diff(truth["time"].values) != np.timedelta64(1, "D")).any()
        ):
            raise UsageError("--margin needs --obs on a daily time axis.")
        soft_obs = truth.rolling(time=2 * margin + 1, center=True, min_periods=1).max()
    truth = _at_valid_times(truth, fc, "--obs")

    # Side inputs: the climatology, rps edges and filter masks, each paired with the
    # forecast leads like the obs.
    side = [] if margin is None else [("obs_soft", soft_obs, "--obs")]
    if clim is not None:
        name = next(
            (n for n in (variable, f"{fc_name}_avg", fc_name, f"{obs_name}_avg") if n in clim),
            auto_variable(clim),
        )
        side.append(("clim", clim[name], "--clim"))
    if reference is not None:
        name = next(
            (n for n in (variable, fc_name, f"{fc_name}_avg") if n in reference),
            auto_variable(reference),
        )
        ref = reference[name]
        windows = [x.attrs.get(AGGREGATION_PERIOD_ATTR) for x in (ref, truth)]
        if None not in windows and (
            parse_aggregation_period(windows[0]) != parse_aggregation_period(windows[1])
        ):
            raise UsageError(
                f"--reference covers {windows[0]!r} per value but --obs {windows[1]!r}; put "
                "both on the same windows first."
            )
        if "rps" in skills and "number" not in ref.dims:
            raise UsageError("--skill rps needs a --reference ensemble (a number dim).")
        # Its own member dim: the reference and the forecast may have different member counts.
        ref = ref.rename(number="ref_member") if "number" in ref.dims else ref
        side.append(("reference", ref, "--reference"))
    for key, eds, role in (
        ("fc_edges", fc_edges, "--fc-edges"),
        ("obs_edges", obs_edges, "--obs-edges"),
    ):
        if eds is None:
            continue
        name = next((n for n in (variable, fc_name, obs_name) if n in eds), auto_variable(eds))
        if "quantile" not in eds[name].dims or "number" in eds[name].dims:
            raise UsageError(
                f"{role} {name!r} has dims {list(eds[name].dims)}; it needs a quantile dim and no "
                "number dim (summarize-dim --dim time --dim number --method quantile -q 0.333 -q 0.667)."
            )
        e = eds[name].sortby("quantile")
        side.append((key, e.drop_vars("quantile").rename(quantile="category_edge"), role))
    for flag, masks in (("--filter", filter), ("--filter-any", filter_any)):
        for i, mds in enumerate(masks or ()):
            m = mds[auto_variable(mds) or next(iter(mds.data_vars))]
            if "number" in m.dims:
                raise UsageError(
                    f"{flag} #{i + 1} has a number dim; a mask applies to every member."
                )
            key = "filter" if flag == "--filter" else "filter_any"
            side.append((f"{key}{i}", m, f"{flag} #{i + 1}"))
    extras = {}
    for key, da, role in side:
        da = _at_valid_times(da, fc, role)
        if key.startswith("filter"):
            da = da.pint.dequantify()
            # Missing mask values leave the sample out, as 0 does.
            extras[key] = da.fillna(0) != 0
        else:
            extras[key] = _to_units(da, units, role)
    if fc_edges is not None and (
        extras["fc_edges"].sizes["category_edge"] != extras["obs_edges"].sizes["category_edge"]
    ):
        raise UsageError("--fc-edges and --obs-edges must hold the same number of quantiles.")

    names = list(extras)
    fc, truth, *rest = xr.align(fc, truth, *extras.values(), join="inner")
    extras = dict(zip(names, rest, strict=True))
    empty = [d for d, size in fc.sizes.items() if size == 0]
    if empty:
        raise UsageError(
            f"no overlapping {', '.join(empty)} labels between --forecast, --obs and the other "
            "inputs. Labels must match exactly: for lat/lon, coarsen --obs --reference-grid "
            "<forecast.zarr>; for time, aggregate both with the same bins."
        )

    cutoff = threshold
    if cutoff is not None and fc_units is not None and units is not None:
        # The cutoff is in the forecast's own units; scoring may have moved them (°C to K).
        cutoff = float(ureg.Quantity(cutoff, fc_units).to(units).magnitude)
    if probability:
        lo, hi = float(fc.min(skipna=True)), float(fc.max(skipna=True))
        if lo < 0 or hi > 1:
            raise DataError(
                f"--probability needs forecast values in 0-1; {fc_name!r} spans {lo:g} to {hi:g}."
            )
    # A NaN member leaves the sample out, as it leaves the ensemble mean NaN.
    core = [d for d in ("number", "quintile") if d in fc.dims]
    valid = (fc.notnull().all(core) if core else fc.notnull()) & truth.notnull()
    if dates and members:
        # Members with no date are skipped, while enough members have one.
        valid = (fc.notnull().mean("number") >= (member_fraction or 0.5)) & truth.notnull()
    hit = None  # --filter-any: at least one of those masks is 1
    for key, e in extras.items():
        if key.startswith("filter_any"):
            hit = e if hit is None else hit | e
        elif key.startswith("filter"):
            valid = valid & e
        elif key == "reference":
            continue  # a sample the reference cannot score drops out with its statistics below
        else:
            valid = valid & (e.notnull().all("category_edge") if "edges" in key else e.notnull())
    if hit is not None:
        valid = valid & hit

    # On dates, the median member date: members often split between an early and a late date,
    # and the mean of the two lands on a date neither group forecast.
    mean = (fc.median("number") if dates else fc.mean("number")) if members else fc
    paired = {"fc": fc, "mean": mean, "truth": truth, "error": mean - truth, "bins": bins}
    paired |= {k: v for k, v in extras.items() if not k.startswith("filter")}
    if cutoff is not None:
        paired["obs_event"] = (truth >= cutoff).astype(float)
        if probability:
            paired["prob"] = fc
        else:
            prob = (fc >= cutoff).astype(float)
            paired["prob"] = prob.mean("number") if members else prob
        if member_fraction is not None:
            paired["fc_event"] = paired["prob"] >= member_fraction
        else:
            paired["fc_event"] = mean >= cutoff
        if margin is not None:
            axis = "step" if "step" in fc.dims else "time"
            if (np.diff(fc[axis].values) != np.timedelta64(1, "D")).any():
                raise UsageError(f"--margin needs --forecast on a daily {axis} axis.")
            fc_soft = paired["fc_event"].astype(float)
            window = {axis: 2 * margin + 1}
            paired["fc_soft"] = fc_soft.rolling(window, center=True, min_periods=1).max()
            paired["obs_soft"] = (paired["obs_soft"] >= cutoff).astype(float)
        if neighborhood is not None:
            # Share of event cells in the N x N window around each cell (Roberts and Lean 2008).
            # Missing cells are left out of the share; the window shrinks at the domain edge.
            grid = [d for d in ("latitude", "lat", "longitude", "lon") if d in fc.dims]
            if len(grid) != 2:
                raise UsageError("fss needs gridded inputs with latitude and longitude dims.")
            window = dict.fromkeys(grid, neighborhood)
            for key, event, value in (
                ("fc_fraction", paired["fc_event"], mean),
                ("obs_fraction", paired["obs_event"], truth),
            ):
                event = event.astype(float).where(value.notnull())
                paired[key] = event.rolling(window, center=True, min_periods=1).mean()
    fields = {c: _STATISTICS[c](paired) for c in statistics}
    if reference is not None:
        # The reference scored like the forecast: its members (missing ones skipped), their
        # mean, and the share of them at the threshold. Its statistics end in _ref.
        ref = extras["reference"]
        ref = ref.rename(ref_member="number") if "ref_member" in ref.dims else ref
        ref_mean = ref.mean("number") if "number" in ref.dims else ref
        ref_paired = {**paired, "fc": ref, "mean": ref_mean, "error": ref_mean - truth}
        if "obs_edges" in paired:
            ref_paired["fc_edges"] = paired["obs_edges"]  # its categories on the obs's climate
        if cutoff is not None:
            event = (ref >= cutoff).astype(float).where(ref.notnull())
            ref_paired["prob"] = event.mean("number") if "number" in ref.dims else event
        for c in dict.fromkeys(c for m in skills for c in _METRICS[m].statistics):
            fields[f"{c}_ref"] = _STATISTICS[c](ref_paired)

    # One sample set for every statistic: a NaN in any statistic drops that sample from all,
    # so their group means pool the same samples.
    for field in fields.values():
        extra = [d for d in field.dims if d not in valid.dims]
        valid = valid & (field.notnull().all(extra) if extra else field.notnull())
    fields["n_valid"] = xr.ones_like(valid, dtype=float)
    if int(valid.sum()) == 0:
        raise DataError(
            "no sample has both a forecast and an observation (after any --filter or --filter-any)."
        )

    # Group: pool every sample in each group, skipping filtered or missing ones. Sums are
    # taken over every dim not kept, then per --by label, and divided once, so a group's mean
    # is over its samples, not a mean of means. With --lat-weighted, each cell weighs cos(lat).
    for d in keep or ():
        if d not in valid.dims:
            raise UsageError(f"--keep {d!r} is not a dim of the paired data: {list(valid.dims)}.")
    labels = {}
    for b in by or ():
        coord = next((f.coords[b] for f in fields.values() if b in f.coords), None)
        if coord is None:
            raise UsageError(
                f"--by {b!r} is not a label on the forecast; add it with label-group "
                "(--level admin_1, --time MAM,OND) first."
            )
        labels[b] = coord
    label_dims = {d for coord in labels.values() for d in coord.dims}
    if label_dims & set(keep or ()):
        raise UsageError(
            f"--keep {', '.join(sorted(label_dims & set(keep)))} is grouped by --by "
            f"{', '.join(labels)}; keep it or group by it, not both."
        )
    first = [d for d in valid.dims if d not in (keep or ()) and d not in label_dims]
    weight = xr.DataArray(1.0)
    if lat_weighted:
        lat = next((d for d in ("latitude", "lat") if d in valid.dims), None)
        if lat is None:
            raise UsageError("--lat-weighted needs a latitude dim.")
        weight = np.cos(np.deg2rad(valid[lat]))
    grouped = {}
    for c, x in fields.items():
        x = x.where(valid)
        w = 1.0 if c == "n_valid" else weight
        sums = [(x * w).sum(first), (x.notnull() * w).sum(first)]
        if labels:
            sums = [s.groupby(list(labels)).sum() for s in sums]
        total, count = sums
        # n_valid stays a count of the samples pooled.
        grouped[c] = total if c == "n_valid" else total / count
    step = f"{': '.join([*first, *label_dims])}: mean" if first or labels else ""
    step += " (latitude-weighted)" if lat_weighted and step else ""
    step += f" (grouped by {', '.join(labels)})" if labels else ""

    config = {
        "forecast_variable": fc_name,
        "obs_variable": obs_name,
        "threshold": cutoff,
        "member_fraction": member_fraction,
        "probability": bool(probability),
        "clim": clim is not None,
        "bins": list(bins) if bins else None,
        "edges": fc_edges is not None,
        "filters": len(filter or ()),
        "filters_any": len(filter_any or ()),
        "keep": list(keep or ()),
        "by": list(by or ()),
        "lat_weighted": bool(lat_weighted),
        "margin_days": margin,
        "neighborhood_cells": neighborhood,
        "reference": reference is not None,
    }
    unit_of = {"units": units, "units^2": units**2 if units is not None else None, None: None}
    out = xr.Dataset()
    for m in metrics:
        entry = _METRICS[m]
        with np.errstate(divide="ignore", invalid="ignore"):
            results = entry.function({c: grouped[c] for c in entry.statistics})
        if not isinstance(results, dict):
            results = {m: results}
        u = unit_of[entry.units]
        for name, field in results.items():
            # A zero denominator (no observed event in a group) gives NaN, never ±inf.
            field = field.where(np.isfinite(field)).astype("float32")
            field.attrs = {
                "long_name": entry.names[name],
                "cell_methods": step,
                "verify_metric": m,
                "verify_config": json.dumps(config),
            }
            out[name] = field.pint.quantify("1" if u is None else u)
    for m in skills:
        entry = _METRICS[m]
        with np.errstate(divide="ignore", invalid="ignore"):
            score = entry.function({c: grouped[c] for c in entry.statistics})
            ref_score = entry.function({c: grouped[f"{c}_ref"] for c in entry.statistics})
            field = 1 - score / ref_score
        field = field.where(np.isfinite(field)).astype("float32")
        field.attrs = {
            "long_name": f"{entry.names[m]} skill score (reference: --reference)",
            "cell_methods": step,
            "verify_metric": f"{m}_skill",
            "verify_config": json.dumps(config),
        }
        out[f"{m}_skill"] = field.pint.quantify("1")
    out["n_valid"] = grouped["n_valid"].astype("float32")
    out["n_valid"].attrs = {"long_name": "Samples pooled", "units": "1"}
    out.attrs = {
        "Conventions": "CF-1.13",
        "verify_metrics": " ".join(metrics + [f"{m}_skill" for m in skills]),
    }
    return out


if __name__ == "__main__":
    verify()
