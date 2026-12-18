"""FIADB-API client - Forest Inventory and Analysis estimates.

Wraps **EVALIDator**, the USFS tool behind ``fiadb-api/fullreport``.
EVALIDator is the name people know this service by, so it is said
here in prose: an agent searching the codebase for "EVALIDator"
found nothing but a test, because the word lived only in comments.

FIA is a **probability sample** of forest plots, not a census. Every
estimate it produces is a design-based estimate with a sampling error,
and this client is built around refusing to let you forget that.

A real query illustrates why. Forest area by county and forest type
group for Alabama returns, among 4,241 plots:

===============================  ===========  ======  =====
Forest type group                      Acres  SE (%)  Plots
===============================  ===========  ======  =====
Total                             22,963,960    0.51   4241
Longleaf / slash pine group        1,184,334    6.07    258
White / red / jack pine group         15,748   54.92      4
===============================  ===========  ======  =====

That last row is a number with a 54.9% standard error resting on four
plots. Rendered as a bare value in a chart it reads as fact. So
:func:`estimate` returns ``se_pct`` and ``plots`` on every row, and
flags the ones too thin to report.

Why plot count as well as standard error, when SE already grows as the
sample shrinks: there are three regimes where SE cannot police itself.
At ``n = 0`` it is zero or undefined - reading as *maximum precision*
when it means *no information*, which is the dangerous inversion. At
``n = 1`` no variance estimate exists at all. And at small ``n`` the SE
is itself estimated from that same tiny sample, so a small value can be
luck rather than precision. There is a fourth, quieter problem: an SE
is normally consumed as ``estimate ± 1.96·SE``, which assumes
approximate normality - at small ``n`` that interval *undercovers*, in
the direction of overconfidence.

See Bechtold & Patterson, *The Enhanced Forest Inventory and Analysis
Program* (GTR-SRS-80), for the estimation design itself.

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""

from __future__ import annotations

import difflib
import functools
import logging
from collections.abc import Sequence
from typing import Any, Union

from ._http import UpstreamError, UpstreamUnavailable, get_json

# FIA's discovery functions live in vocab, beside the catalog cache, but
# they are part of using FIA, so they are reachable here too: one import,
# ``from georest.usfs import fia``, covers finding and estimating.
from .vocab import (
    FIA_BASE,
    _frame,
    describe_grouping,
    find_attributes,
    find_evaluations,
    find_groupings,
    get_attribute,
    get_evaluation,
    grouping_labels,
)

__all__ = [
    "find_attributes", "get_attribute",
    "find_evaluations", "get_evaluation",
    "find_groupings", "describe_grouping", "grouping_labels",
    "estimate", "validate", "reliable",
    "plots", "plot_values",
    "find_urban_areas", "find_urban_attributes", "find_urban_groupings", "urban_estimate",
    "FIAValidationError", "UpstreamError", "UpstreamUnavailable", "FOREST_DEFINITIONS", "TEMPORAL_BASES",
    "DEFAULT_MAX_SE_PCT", "DEFAULT_MIN_PLOTS",
    "OWNER_GROUPS", "PLOT_LOCATION_NOTE", "PLOT_VALUES_NOTE",
]

logger = logging.getLogger(__name__)

#: Flag a cell whose standard error exceeds this percentage.
DEFAULT_MAX_SE_PCT = 30.0

#: Flag a cell resting on fewer than this many plots. 30 is the
#: conventional floor for the normal approximation that turns an SE into
#: a confidence interval - which is exactly the assumption ``± 1.96·SE``
#: relies on.
DEFAULT_MIN_PLOTS = 30

#: Evaluation types that require growth accounting on the evaluation.
#: Asking for mortality against an evaluation without it fails upstream
#: with a message that does not name the real problem.
_NEEDS_GROWTH_ACCT = frozenset({"EXPGROW", "EXPMORT", "EXPREMV", "EXPCHNG"})

#: Forest land definitions. FIA and RPA produce *different areas*: for
#: Nevada's current evaluation, 10.52 million acres under FIADEF and 7.69
#: million under RPADEF (checked 2026-10-27). The definition is always
#: sent explicitly, so two people pulling "the same" number agree.
FOREST_DEFINITIONS = ("FIADEF", "RPADEF")

#: The temporal basis of a grouping (``rtime``, ``ctime``, ``ptime``): which
#: measurement of a remeasured plot classifies it. They matter only for
#: change, growth, removals and mortality, which span two measurements: the
#: same mortality, grouped by stand size, differs by which visit's stand
#: size is used. FIADB-API's own values, matched without regard to case.
TEMPORAL_BASES = ("CURRENT", "PREVIOUS", "CURRENT IF AVAILABLE ELSE PREVIOUS",
                  "PREVIOUS IF AVAILABLE ELSE CURRENT", "ACCOUNTING")

#: Above this many characters of ``strFilter`` the request goes by POST,
#: keeping a long filter out of the URL. FIADB-API answers POST and GET
#: identically (checked 2026-10-27).
_POST_FILTER_CHARS = 1000


class FIAValidationError(ValueError):
    """A request that would fail upstream, caught locally first.

    Every check here is cheap and offline. Turning an opaque server
    error into a specific local one matters most for agents, where a
    rejected call costs a whole turn.
    """


def _as_list(wc: Union[int, Sequence[int]]) -> list[int]:
    """One evaluation code or several, as a list of ints."""
    if isinstance(wc, (list, tuple, set)):
        return [int(w) for w in wc]
    return [int(wc)]


def validate(wc: Union[int, Sequence[int]], snum: int) -> None:
    """Check an attribute is answerable by an evaluation. Raises if not.

    Pre-flight for the EVALIDator request, so a bad pairing fails here
    with a named reason instead of arriving as EVALIDator's own "Key
    Error / Received an Error" HTML page.

    Attributes declare the evaluation type they need (``EXPCURR``,
    ``EXPVOL``, ``EXPGROW``, ``EXPMORT``, ``EXPREMV``, ``EXPCHNG``,
    ``EXPDWM``); evaluations advertise whether they support growth
    accounting. The pairing is knowable before the request leaves.

    Example::

        from georest.usfs import fia

        # Wyoming's current inventory has no growth accounting, so a
        # mortality attribute is refused here, with the reason, before any
        # request is sent.
        wyoming = fia.find_evaluations("Wyoming")["wc"].iloc[0]
        mortality = fia.find_attributes("mortality", eval_typ="EXPMORT")["snum"].iloc[0]
        try:
            fia.validate(wyoming, mortality)
        except fia.FIAValidationError as err:
            print(err)
    """
    evaluations = []
    for one in _as_list(wc):
        ev = get_evaluation(one)
        if ev is None:
            raise FIAValidationError(
                f"no evaluation with wc={one}. Use find_evaluations('<state>') "
                f"to list them."
            )
        evaluations.append((one, ev))
    attr = get_attribute(snum)
    if attr is None:
        raise FIAValidationError(
            f"no attribute with snum={snum}. Use find_attributes('<term>') "
            f"to search the 752 available."
        )

    eval_typ = str(attr.get("EVAL_TYP", "")).upper()
    if eval_typ in _NEEDS_GROWTH_ACCT:
        for one, ev in evaluations:
            if str(ev.get("GROWTH_ACCT", "")).upper() != "Y":
                raise FIAValidationError(
                    f"attribute {snum} ({attr.get('ATTRIBUTE_DESCR')!r}) needs "
                    f"evaluation type {eval_typ}, which requires growth "
                    f"accounting, but evaluation {one} "
                    f"({ev.get('STATE')}) has GROWTH_ACCT="
                    f"{ev.get('GROWTH_ACCT')!r}. Use "
                    f"find_evaluations('{ev.get('STATE')}', growth_only=True)."
                )


def _check_grouping(which: str, label: str) -> None:
    """Refuse a grouping label EVALIDator does not know. Raises if so.

    EVALIDator does not reject an unknown ``rselected`` / ``cselected`` /
    ``pselected``: it drops it and answers ungrouped. So "Forest-type
    group" (the real label is "Forest type group") came back as the state
    total, shaped like a one-row breakdown, with nothing to say the
    grouping was ignored -- an agent then reports it as the answer by
    forest type. Labels are display strings matched character for
    character, so they are checked against the catalog here, with the
    nearest real labels in the error.
    """
    labels = grouping_labels()
    if label in labels:
        return
    near = difflib.get_close_matches(label, labels, n=3, cutoff=0.5)
    hint = (f" Did you mean {', '.join(repr(n) for n in near)}?" if near
            else " Use find_groupings('<term>') to search them.")
    raise FIAValidationError(
        f"{which}={label!r} is not an FIA grouping label (labels are matched "
        f"exactly; EVALIDator would silently ignore it and return ungrouped "
        f"totals).{hint}"
    )


def _circle_params(circle) -> dict[str, Any]:
    """FIADB-API's circle retrieval for ``circle``: ``(lat, lon, miles)`` or
    ``{"lat", "lon", "miles"}``. ``reptype=Circle`` goes with it: the API
    ignores lat, lon and radius without it and estimates the whole state
    (seen live: all of Minnesota's 17.5 million acres of forest for a
    30-mile circle around Duluth)."""
    try:
        if isinstance(circle, dict):
            lat, lon, miles = circle["lat"], circle["lon"], circle.get("miles", circle.get("radius"))
        else:
            lat, lon, miles = circle
        lat, lon, miles = float(lat), float(lon), float(miles)
    except (TypeError, ValueError, KeyError):
        raise FIAValidationError(
            f"circle: (lat, lon, miles) or {{'lat': ..., 'lon': ..., 'miles': ...}}, in decimal degrees and "
            f"miles, not {circle!r}") from None
    if not (0 < lat <= 90 and -180 <= lon < 0 and miles > 0):
        raise FIAValidationError(
            f"circle: FIA covers the United States, so its latitude is 0 to 90 and its longitude -180 to 0 "
            f"(west is negative), and its radius more than 0 miles; got lat={lat}, lon={lon}, miles={miles}")
    num = lambda v: int(v) if float(v).is_integer() else v  # noqa: E731
    return {"lat": num(lat), "lon": num(lon), "radius": num(miles), "reptype": "Circle"}


def _report_params(wc, snum, *, rselected, cselected, pselected, forest_definition, str_filter,
                   circle=None, rtime="", ctime="", ptime="", validate_first=True) -> dict[str, Any]:
    """The ``/fullreport`` request shared by :func:`estimate` and
    :func:`plot_values`, checked."""
    if validate_first:
        validate(wc, snum)
        for _which, _label in (("rselected", rselected), ("cselected", cselected),
                               ("pselected", pselected)):
            if _label:
                _check_grouping(_which, _label)
    fd = str(forest_definition).upper()
    if fd not in FOREST_DEFINITIONS:
        raise FIAValidationError(
            f"forest_definition must be one of {FOREST_DEFINITIONS}, "
            f"got {forest_definition!r}"
        )
    params: dict[str, Any] = {
        "wc": ",".join(str(w) for w in _as_list(wc)),
        "snum": snum,
        # NJSON, not JSON. ``/fullreport`` with outputFormat=JSON is broken
        # server-side: EVALIDator raises "Key Error / Received an Error:
        # 'row'" while building the nested row/column structure and hands
        # back an HTML error page under HTTP 200. Confirmed against API
        # v2.1.7 (2026-07-30) / FIADB_1.9.4.00 -- the SAME query returns a
        # full report as HTML, NHTML, CSV, XML or NJSON, so this is a bug
        # in that one serializer rather than an outage or a bad request.
        #
        # NJSON is also the better shape for us: a flat ``estimates`` list
        # carrying SE_PERCENT and PLOT_COUNT directly, instead of
        # cellSE/cellPlotNumerator nested two levels deep.
        #
        # Note the asymmetry -- the PARAMETER endpoints
        # (/fullreport/parameters/<name>, used by vocab.py) are the
        # reverse: JSON works there and NJSON returns an error page. Do
        # not "unify" these two on one format.
        "outputFormat": "NJSON",
        "FIAorRPA": fd,
    }
    for key, value in (("rselected", rselected), ("cselected", cselected), ("pselected", pselected)):
        if value:
            params[key] = value
    for key, value in (("rtime", rtime), ("ctime", ctime), ("ptime", ptime)):
        if value:
            basis = " ".join(str(value).upper().split())
            if basis not in TEMPORAL_BASES:
                raise FIAValidationError(f"{key}={value!r} is not a temporal basis FIA knows: "
                                         f"{', '.join(TEMPORAL_BASES)}")
            params[key] = basis
    if circle is not None:
        params.update(_circle_params(circle))
    if str_filter:
        params["strFilter"] = str_filter
    return params


def estimate(wc: Union[int, Sequence[int]], snum: int, *,
             rselected: str = "",
             cselected: str = "",
             pselected: str = "",
             sdenom: int | None = None,
             forest_definition: str = "FIADEF",
             str_filter: str = "",
             num_filter: str = "",
             circle=None,
             rtime: str = "",
             ctime: str = "",
             ptime: str = "",
             totals: bool = True,
             max_se_pct: float = DEFAULT_MAX_SE_PCT,
             min_plots: int = DEFAULT_MIN_PLOTS,
             validate_first: bool = True) -> Any:
    """Run an FIA estimate and return it tidy, with its sampling error.

    This is the EVALIDator ``fullreport`` call.

    Args:
        wc: Evaluation group, see :func:`~georest.usfs.fia.find_evaluations`.
            Pass several (``[102025, 242025]``) to estimate across them in
            one request. That is the only way to get a correct combined
            standard error: estimating each separately gets a summed total
            right, but not its error.
        snum: Estimate attribute - see
            :func:`~georest.usfs.fia.find_attributes`.
        rselected: Row grouping, as the exact display string from
            :func:`~georest.usfs.fia.find_groupings`.
        cselected: Column grouping. Optional.
        pselected: Page grouping. Optional.
        sdenom: Denominator attribute, to produce a ratio estimate.
        forest_definition: ``"FIADEF"`` (the default) or ``"RPADEF"``.
            The two define forest land differently and give different
            areas, so it is always sent explicitly. The returned
            ``forest_definition`` column carries the definition the
            server reports having applied, so a saved frame records it.
        str_filter: SQL-style filter passed through as ``strFilter``.
            Qualify columns with the FULL table name - ``plot.unitcd``,
            ``cond.owncd``, ``tree.spcd``. The short aliases that appear
            in FIA documentation and in the ``db_column`` values from
            :func:`find_groupings` (``P.``, ``C.``, ``PG.``) are NOT
            accepted here: EVALIDator answers ``p.unitcd in (0, 1, 2)``
            with HTTP 200 carrying an "Internal Server Error - SQL
            Error" page, which says nothing about the alias being the
            problem. Two separate agent sessions burned several turns
            guessing before landing on ``plot.``.

            Example - western Oregon survey units only::

                estimate(wc=412022, snum=98, rselected="Unit code",
                         str_filter="plot.unitcd in (0, 1, 2)")
        num_filter: A filter on a ratio's numerator only (FIADB-API's
            ``wnum``), with ``sdenom``: live paper birch per acre of all
            forest land is ``snum=4, sdenom=2,
            num_filter="tree.spcd = 375"``, where ``str_filter`` would
            filter both and give paper birch per acre of land with paper
            birch.
        circle: Estimate a circle instead of the whole evaluation:
            ``(lat, lon, miles)`` or ``{"lat", "lon", "miles"}``, in
            decimal degrees (west negative). EVALIDator's circle
            retrieval. The plots in the circle are few next to a state's,
            so mind ``se_pct`` and ``plots``.
        rtime, ctime, ptime: The temporal basis of the row, column and page
            grouping, one of :data:`TEMPORAL_BASES`. Only for change,
            growth, removals and mortality, which span two measurements of
            a plot: which measurement's class (say, stand size) a plot
            goes in. FIADB-API's default is ``"CURRENT"``.
        totals: False leaves out the totals and subtotals (FIADB-API's
            ``estOnly=Y``).
        max_se_pct: Flag cells whose standard error exceeds this.
        min_plots: Flag cells resting on fewer plots than this.
        validate_first: Check attribute/evaluation compatibility locally
            before sending. Turn off only to probe the API directly.

    Returns:
        ``pandas.DataFrame`` with one row per cell: ``row``, ``column``,
        ``estimate``, ``se_pct``, ``plots``, ``units``, ``unreliable``,
        ``unreliable_reason``, plus ``attribute``, ``evaluation`` and
        ``forest_definition`` for provenance (a ratio adds its
        ``numerator`` and ``denominator``). Warnings the API attached to
        the estimate are in ``df.attrs["warnings"]``, and logged; the SQL
        FIADB-API ran is in ``df.attrs["sql"]``.

    Raises:
        FIAValidationError: The request would fail upstream.
        UpstreamError / UpstreamUnavailable: The API refused or could
            not be reached.

    Example::

        from georest.usfs import fia

        oregon = fia.find_evaluations("Oregon")["wc"].iloc[0]

        # Forest land (attribute 2) by county, each cell with its sampling error
        df = fia.estimate(oregon, 2, rselected="County code and name")
        df[["row", "estimate", "se_pct", "plots", "unreliable"]]

        # Oregon and Washington as one estimate, with a correct combined error
        washington = fia.find_evaluations("Washington")["wc"].iloc[0]
        both = fia.estimate([oregon, washington], 2)
        both[both["row"] == "Total"]
        both.attrs["warnings"]   # anything FIADB-API flagged about the estimate

        # Forest land within 30 miles of Duluth
        minnesota = fia.find_evaluations("Minnesota")["wc"].iloc[0]
        fia.estimate(minnesota, 2, circle=(46.78, -92.12, 30))
    """
    if num_filter and sdenom is None:
        raise FIAValidationError(
            "num_filter (FIADB-API's wnum) filters a ratio's numerator only, so it needs sdenom; "
            "filter an ordinary estimate with str_filter")
    params = _report_params(wc, snum, rselected=rselected, cselected=cselected, pselected=pselected,
                            forest_definition=forest_definition, str_filter=str_filter, circle=circle,
                            rtime=rtime, ctime=ctime, ptime=ptime, validate_first=validate_first)
    if sdenom is not None:
        params["sdenom"] = sdenom
    if num_filter:
        params["wnum"] = num_filter
    if not totals:
        params["estOnly"] = "Y"

    method = "POST" if len(str_filter) + len(num_filter) > _POST_FILTER_CHARS else "GET"
    payload = get_json(f"{FIA_BASE}/fullreport", params=params, method=method)
    df = _to_frame(payload, max_se_pct=max_se_pct, min_plots=min_plots,
                   snum_hint=snum,
                   selections=(bool(pselected), bool(rselected),
                               bool(cselected)),
                   sdenom_hint=sdenom)
    df.attrs["sql"] = str(((payload or {}).get("metadata") or {}).get("sql") or "")
    df.attrs["sqlite"] = str(((payload or {}).get("metadata") or {}).get("sqlite") or "")
    df.attrs["estMeta"] = str(((payload or {}).get("metadata") or {}).get("estMeta") or "")
    df.attrs["citation"] = str((payload or {}).get("citation") or "")
    df.attrs["dbVersion"] =  str(((payload or {}).get("metadata") or {}).get("dbVersion") or "")

    return df


def _reason(se_pct, plots, max_se_pct, min_plots) -> str:
    """Why a cell should not be reported, or '' when it is fine.

    ``n = 0`` and ``n = 1`` get their own reasons rather than being
    folded into "high error", because their standard errors are not
    merely large - they are meaningless, and a zero SE on an empty cell
    looks like the most precise number on the page.
    """
    if plots is None:
        return "no plot count reported"
    if plots == 0:
        return "no plots - estimate carries no information"
    if plots == 1:
        return "single plot - no variance estimate possible"
    if plots < min_plots:
        return (f"only {plots} plots (< {min_plots}); normal approximation "
                f"for a confidence interval does not hold")
    if se_pct is not None and se_pct > max_se_pct:
        return f"standard error {se_pct:.1f}% exceeds {max_se_pct:.0f}%"
    return ""


def _grp_assignment(selections: tuple | None) -> dict[str, str | None]:
    """Map page/row/column onto the GRP keys NJSON will actually use.

    NJSON numbers its grouping columns GRP1..GRPn over the selections
    that were SENT, in p, r, c order - not into fixed slots. So with
    ``rselected`` and ``cselected`` but no ``pselected``, the row lands
    in ``GRP1`` and the column in ``GRP2``.

    ``selections`` is ``(has_p, has_r, has_c)``. When it is None (a
    caller invoking ``_to_frame`` directly, or a recorded payload in a
    test) fall back to the all-three layout, which is what the raw key
    names suggest.
    """
    if selections is None:
        return {"page": "GRP1", "row": "GRP2", "column": "GRP3"}
    has_p, has_r, has_c = (bool(x) for x in selections)
    out: dict[str, str | None] = {"page": None, "row": None, "column": None}
    n = 0
    for key, present in (("page", has_p), ("row", has_r), ("column", has_c)):
        if present:
            n += 1
            out[key] = f"GRP{n}"
    return out


def _cell(rec: dict) -> tuple:
    """An NJSON cell's (estimate, se_pct, plots, extra). A ratio estimate
    (``sdenom``) names its fields RATIO_*, NUMERATOR_* and DENOMINATOR_*:
    its estimate is the ratio, with the ratio's own error, on the
    numerator's plots, and extra carries the numerator's and denominator's
    totals."""
    def num(v, kind=float):
        return kind(v) if v is not None else None
    if "RATIO_ESTIMATE" in rec:
        return (num(rec.get("RATIO_ESTIMATE")), num(rec.get("RATIO_SE_PERCENT")),
                num(rec.get("NUMERATOR_PLOT_COUNT"), int),
                {"numerator": num(rec.get("NUMERATOR_ESTIMATE")), "denominator": num(rec.get("DENOMINATOR_ESTIMATE"))})
    return num(rec.get("ESTIMATE")), num(rec.get("SE_PERCENT")), num(rec.get("PLOT_COUNT"), int), {}


def _ratio_units(num_units: str, den_units: str) -> str:
    """'short tons' over 'acres' -> 'short tons per acre'."""
    den = str(den_units or "").strip()
    one = den[:-1] if den.endswith("s") else den
    return f"{num_units} per {one}" if num_units and one else num_units or ""


def _to_frame(payload: Any, *, max_se_pct: float, min_plots: int,
              snum_hint: Any = None,
              selections: tuple | None = None,
              sdenom_hint: Any = None) -> Any:
    """Flatten an FIA report into tidy rows.

    Handles both response shapes:

    * **NJSON** (what ``estimate`` now requests) - a flat object with an
      ``estimates`` list at the top level and no wrapper.
    * **legacy JSON** - everything nested under ``EVALIDatorOutput`` as a
      row/column tree.
    """
    if not isinstance(payload, dict):
        raise ValueError(
            "unexpected FIA response shape - expected a JSON object, "
            f"got {type(payload).__name__}"
        )

    # NJSON has no wrapper; fall back to the payload itself so the shared
    # extraction below works for both. Requiring 'EVALIDatorOutput' here
    # is what made the NJSON switch fail with a confusing "got dict".
    out = payload.get("EVALIDatorOutput")
    if not isinstance(out, dict):
        if "estimates" not in payload:
            raise ValueError(
                "unexpected FIA response shape - expected either an "
                "'EVALIDatorOutput' object (legacy JSON) or a top-level "
                f"'estimates' list (NJSON), got keys: "
                f"{sorted(payload.keys())}"
            )
        out = payload

    meta_early = out.get("metadata") or {}
    attr_name = (out.get("numeratorName")
                 or str(meta_early.get("numEstDesc") or "") or "")
    # NJSON does not echo the attribute number, so fall back to the snum
    # the caller asked for. Without this, attr_nbr is None -> _units_for
    # returns "" and every row loses its units label.
    attr_nbr = out.get("numeratorAttributeNumber")
    if attr_nbr is None:
        attr_nbr = snum_hint
    inventories = out.get("selectedInventories") or {}
    states = inventories.get("stateInventory") or []
    # The API echoes back the definition it actually applied, e.g.
    # "RPADEF as the forest land definition." Carrying it through means
    # a saved frame is self-describing about which definition produced
    # it, rather than depending on the caller's memory.
    fd_echo = str(out.get("FIAorRPAfilter") or "")
    units = _units_for(attr_nbr)
    if sdenom_hint is not None:
        units = _ratio_units(units, _units_for(sdenom_hint))
    warnings = _api_warnings(meta_early)

    records: list[dict] = []

    # ── NJSON (current) ─────────────────────────────────────────────────
    # Flat ``estimates`` list keyed GRP1..GRPn.
    #
    # The GRP numbers are POSITIONAL OVER THE GROUPINGS ACTUALLY SENT, in
    # p, r, c order -- they are not fixed slots. Verified against live
    # responses:
    #
    #   pselected + rselected + cselected -> GRP1=p, GRP2=r, GRP3=c
    #   rselected + cselected (no p)      -> GRP1=r, GRP2=c
    #   rselected only                    -> GRP1=r
    #
    # Assuming fixed slots is wrong the moment pselected is omitted --
    # which is the common case. It put the COLUMN value in ``row`` and
    # left ``column`` empty, silently transposing the table while still
    # producing plausible-looking numbers. Caught by the example
    # notebook, whose cells came back with column=None.
    grp_for = _grp_assignment(selections)
    estimates = out.get("estimates")
    if isinstance(estimates, list) and estimates:
        meta = out.get("metadata") or {}
        # NJSON reports the applied definition as metadata.FIAorRPA;
        # legacy put it at top level as FIAorRPAfilter.
        fd_echo = str(meta.get("FIAorRPA") or fd_echo or "")
        eval_grps = meta.get("evalGrps")
        eval_label = ("; ".join(str(g) for g in eval_grps)
                      if isinstance(eval_grps, list) and eval_grps
                      else "; ".join(str(s) for s in states))
        for r in estimates:
            if not isinstance(r, dict):
                continue
            # SE_PERCENT is already a percentage -- the reliability floors
            # compare against max_se_pct, so do NOT substitute the
            # absolute SE field here.
            est, se, plots, extra = _cell(r)
            reason = _reason(se, plots, max_se_pct, min_plots)
            records.append({
                "row": r.get(grp_for["row"]) if grp_for["row"] else None,
                "column": r.get(grp_for["column"]) if grp_for["column"] else None,
                "page": r.get(grp_for["page"]) if grp_for["page"] else None,
                "estimate": est,
                "se_pct": se,
                "plots": plots,
                "units": units,
                "unreliable": bool(reason),
                "unreliable_reason": reason,
                "attribute": attr_name,
                "snum": attr_nbr,
                "evaluation": eval_label,
                "forest_definition": fd_echo,
                **extra,
            })

        # ── Totals and marginals ────────────────────────────────────────
        # Legacy JSON carried a "Total" row inline; NJSON moves them to
        # separate ``totals`` (grand total) and ``subtotals`` (per-group
        # marginals) keys. Callers filtering ``df['row'] == 'Total'`` --
        # which the example notebook does -- got an empty frame until
        # these were re-emitted.
        def _add(row_label, col_label, rec):
            if not isinstance(rec, dict):
                return
            e, s_, p_, extra = _cell(rec)
            why = _reason(s_, p_, max_se_pct, min_plots)
            records.append({
                "row": row_label, "column": col_label, "page": None,
                "estimate": e, "se_pct": s_, "plots": p_, "units": units,
                "unreliable": bool(why), "unreliable_reason": why,
                "attribute": attr_name, "snum": attr_nbr,
                "evaluation": eval_label, "forest_definition": fd_echo,
                **extra,
            })

        subs = out.get("subtotals")
        if isinstance(subs, dict):
            # A marginal over the ROW grouping varies by row and is
            # totalled across columns -> column='Total', and vice versa.
            # With only one grouping there is nothing to total across:
            # the subtotals ARE the estimates, and re-emitting them would
            # list every row twice.
            if grp_for["row"] and (grp_for["column"] or grp_for["page"]):
                for rec in subs.get(grp_for["row"]) or []:
                    _add(rec.get(grp_for["row"]), "Total", rec)
            if grp_for["column"] and (grp_for["row"] or grp_for["page"]):
                for rec in subs.get(grp_for["column"]) or []:
                    _add("Total", rec.get(grp_for["column"]), rec)

        for rec in out.get("totals") or []:
            _add("Total", "Total", rec)

        return _estimate_frame(records, warnings)

    # ── Legacy nested row/column (outputFormat=JSON) ────────────────────
    # Retained as a fallback: if the upstream JSON serializer is repaired,
    # or a deployment pins the older format, this still parses correctly.
    for row in out.get("row", []) or []:
        row_label = row.get("content")
        cols = row.get("column") or [row]
        for col in cols:
            est = col.get("cellValueNumerator")
            se = col.get("cellSE")
            plots = col.get("cellPlotNumerator")
            est = float(est) if est is not None else None
            se = float(se) if se is not None else None
            plots = int(plots) if plots is not None else None
            reason = _reason(se, plots, max_se_pct, min_plots)
            records.append({
                "row": row_label,
                "column": col.get("content"),
                "estimate": est,
                "se_pct": se,
                "plots": plots,
                "units": units,
                "unreliable": bool(reason),
                "unreliable_reason": reason,
                "attribute": attr_name,
                "snum": attr_nbr,
                "evaluation": "; ".join(str(s) for s in states),
                "forest_definition": fd_echo,
            })
    return _estimate_frame(records, warnings)


def _units_for(snum) -> str:
    try:
        attr = get_attribute(int(snum))
        return str((attr or {}).get("ESTN_UNITS_DISPLAY") or "")
    except Exception:
        return ""


def reliable(df) -> Any:
    """Drop cells flagged unreliable.

    Separate from :func:`estimate` on purpose. The data layer returns
    everything with a reason attached; discarding is the caller's
    decision, and a silent drop at fetch time would hide how much of a
    cross-tabulation is too thin to use.

    Example::

        from georest.usfs import fia

        oregon = fia.find_evaluations("Oregon")["wc"].iloc[0]
        df = fia.estimate(oregon, 2, rselected="Forest type group")
        fia.reliable(df)   # the same table without the cells flagged too uncertain
    """
    try:
        return df[~df["unreliable"]]
    except Exception:
        return df


def _api_warnings(meta: dict) -> list[str]:
    """Warnings FIADB-API attached to an estimate, as plain strings.

    ``metadata.warnings`` is a list; ``grmRatioWarning`` is set on some
    growth, removals and mortality ratio estimates. Both describe a
    limitation of the number itself, so they travel with the frame.
    """
    out: list[str] = []
    w = meta.get("warnings") if isinstance(meta, dict) else None
    if isinstance(w, list):
        out.extend(str(x) for x in w if x)
    elif w:
        out.append(str(w))
    grm = meta.get("grmRatioWarning") if isinstance(meta, dict) else None
    if grm:
        out.append(str(grm))
    return out


def _estimate_frame(records: list[dict], warnings: list[str]):
    """The estimate DataFrame, with the API's warnings in ``attrs``."""
    df = _frame(records)
    df.attrs["warnings"] = list(warnings)
    for w in warnings:
        logger.warning("usfs.fia: FIADB-API warning: %s", w)
    return df


# ---------------------------------------------------------------- plot locations

#: Where the FIA DataMart keeps FIADB's tables, one CSV per state and table
DATAMART = "https://apps.fs.usda.gov/fia/datamart/CSV/"
#: FIADB's owner groups (OWNGRPCD)
OWNER_GROUPS = {10: "Forest Service", 20: "Other federal", 30: "State and local government", 40: "Private"}
#: What every plot location from the DataMart is, in FIA's own terms
PLOT_LOCATION_NOTE = (
    "FIA plot coordinates in public data are not the plots' true locations: they are perturbed (moved), up to "
    "1 mile and most within 0.5 mile, and on private land up to 20 percent of plots are also swapped with a "
    "similar private plot in the same county, as the law protecting owners' privacy requires. Map them as where "
    "the sample is, never as where a particular tree stands."
)


def _download(name: str, path) -> None:
    """Save the DataMart's ``name`` (a CSV) to ``path``."""
    import shutil
    import urllib.request
    part = path.with_suffix(path.suffix + ".part")
    req = urllib.request.Request(DATAMART + name, headers={"User-Agent": "georest"})
    with urllib.request.urlopen(req, timeout=300) as r, open(part, "wb") as f:
        shutil.copyfileobj(r, f)
    part.replace(path)


def _datamart_file(name: str, refresh: bool):
    """A DataMart CSV, kept in the USFS cache and read again after
    :data:`vocab.CACHE_TTL_SECONDS` (FIA publishes new data a few times a
    year)."""
    import time

    from . import vocab
    path = vocab.cache_dir() / "datamart" / name
    stale = not path.is_file() or time.time() - path.stat().st_mtime > vocab.CACHE_TTL_SECONDS
    if refresh or stale:
        path.parent.mkdir(parents=True, exist_ok=True)
        _download(name, path)
    return path


def _state_abbr(state) -> str:
    """A state's postal code, from it, its name or its FIPS code."""
    from ..nifc.perimeters import _STATES
    from ..usgs.wqp import STATE_FIPS
    s = str(state).strip()
    if s.upper() in STATE_FIPS:
        return s.upper()
    if s.upper() in _STATES:
        return _STATES[s.upper()]
    by_fips = {v: k for k, v in STATE_FIPS.items()}
    if s.isdigit() and s.zfill(2) in by_fips:
        return by_fips[s.zfill(2)]
    raise ValueError(f"state: a postal code (\"OR\"), a name (\"Oregon\") or a FIPS code (41), not {state!r}")


def plots(state, *, evaluation=None, refresh: bool = False):
    """FIA's plots in a state, where the public data puts them: the plots of
    an evaluation, each at the measurement it uses, with its forest type and
    owner.

    An evaluation is the set of plot measurements FIA's estimates for a
    state stand on (its ``EVALID``: state, year, type); by default the
    state's latest all-area evaluation (type 00), so these are the plots
    behind :func:`estimate`'s current numbers. From the FIA DataMart's PLOT,
    COND and POP_PLOT_STRATUM_ASSGN tables (FIADB), downloaded once and kept
    (``~/.georest/usfs/datamart``; the last is large, 50 MB for Oregon). **The locations are not the plots'
    true locations**: FIA perturbs every public plot coordinate (up to a
    mile, most within half a mile) and swaps some private plots within their
    county (:data:`PLOT_LOCATION_NOTE`, also in ``df.attrs["note"]``). They
    show where the sample is: its density, its forest types, its owners,
    across a county or a state. They do not locate a stand.

    Args:
        state: A postal code (``"OR"``), a name (``"Oregon"``) or a FIPS
            code (``41``).
        evaluation: An ``EVALID`` (``412400``: state, two-digit year,
            type), or the ``wc`` :func:`find_evaluations` gives
            (``412024``), meaning that year's all-area EVALID; the latest
            all-area one when None. ``df.attrs["evaluation"]`` says which
            EVALID was used.
        refresh: Download the DataMart's tables again now.

    Returns:
        A ``pandas.DataFrame``, one row per sampled plot of the evaluation
        (forest or not; plots not sampled, as on land denied access, are
        left out): ``plot`` (state-unit-county-plot),
        ``lat``, ``lon`` (perturbed), ``measured`` (the year),
        ``countycd``, ``status`` ("forest" or "nonforest"),
        ``forest_share`` (of the plot's area in forest conditions),
        ``forest_type`` and ``forest_type_group`` (its largest forest
        condition's), ``owner`` (its largest condition's owner group),
        ``elevation_ft``, and ``geometry`` (a GeoJSON point, for
        ``Map.addLayer``).

    Example::

        from georest.usfs import fia
        from georest.view import Map

        p = fia.plots("OR")
        Map.addLayer(p[p["status"] == "forest"], {"strokeColor": "1b7837"}, "FIA plots (perturbed)")
    """
    import pandas as pd
    st = _state_abbr(state)
    plot = pd.read_csv(_datamart_file(f"{st}_PLOT.csv", refresh),
                       usecols=["CN", "STATECD", "UNITCD", "COUNTYCD", "PLOT", "INVYR", "PLOT_STATUS_CD",
                                "MEASYEAR", "LAT", "LON", "ELEV"], low_memory=False)
    cond = pd.read_csv(_datamart_file(f"{st}_COND.csv", refresh),
                       usecols=["PLT_CN", "CONDID", "COND_STATUS_CD", "FORTYPCD", "CONDPROP_UNADJ", "OWNGRPCD"],
                       low_memory=False)
    types = pd.read_csv(_datamart_file("REF_FOREST_TYPE.csv", refresh), usecols=["VALUE", "MEANING", "TYPGRPCD"])
    groups = pd.read_csv(_datamart_file("REF_FOREST_TYPE_GROUP.csv", refresh), usecols=["VALUE", "MEANING"])

    # the evaluation's plot measurements: by default the latest all-area one
    pop = pd.read_csv(_datamart_file(f"{st}_POP_PLOT_STRATUM_ASSGN.csv", refresh), usecols=["PLT_CN", "EVALID"],
                      low_memory=False)
    all_area = sorted({int(e) for e in pop["EVALID"].unique() if int(e) % 100 == 0})
    if evaluation is None:
        if not all_area:
            raise ValueError(f"{st} has no all-area evaluation in the DataMart")
        evaluation = all_area[-1]
    else:
        evalids = set(pop["EVALID"].astype(int))
        asked = int(evaluation)
        if asked not in evalids:
            # a wc (find_evaluations, estimate): state and four-digit year,
            # meaning that year's all-area EVALID (state, two-digit year, 00)
            state, year = divmod(asked, 10000)
            as_evalid = state * 10000 + (year % 100) * 100
            if not (1900 <= year <= 2100 and as_evalid in evalids):
                raise ValueError(f"evaluation {evaluation} is not one of {st}'s; its all-area evaluations are "
                                 f"{', '.join(map(str, all_area))} (EVALIDs: state, two-digit year, type; the "
                                 f"wc find_evaluations gives, state and four-digit year, works too)")
            asked = as_evalid
        evaluation = asked
    evaluation = int(evaluation)
    used = set(pop.loc[pop["EVALID"].astype(int) == evaluation, "PLT_CN"])
    # of those, the plots sampled (1 forest, 2 nonforest; 3 not sampled)
    plot = plot[plot["CN"].isin(used) & plot["PLOT_STATUS_CD"].isin([1, 2])]
    plot = plot.sort_values(["UNITCD", "COUNTYCD", "PLOT"]).reset_index(drop=True)

    cond = cond[cond["PLT_CN"].isin(plot["CN"])]
    forest = cond[cond["COND_STATUS_CD"] == 1]
    share = forest.groupby("PLT_CN")["CONDPROP_UNADJ"].sum()
    largest_forest = forest.sort_values("CONDPROP_UNADJ").drop_duplicates("PLT_CN", keep="last").set_index("PLT_CN")
    largest = cond.sort_values("CONDPROP_UNADJ").drop_duplicates("PLT_CN", keep="last").set_index("PLT_CN")
    type_name = types.set_index("VALUE")["MEANING"]
    type_group = types.set_index("VALUE")["TYPGRPCD"]
    group_name = groups.set_index("VALUE")["MEANING"]

    fortyp = plot["CN"].map(largest_forest["FORTYPCD"])
    out = pd.DataFrame({
        "plot": [f"{a}-{b}-{c}-{d}" for a, b, c, d in zip(plot["STATECD"], plot["UNITCD"], plot["COUNTYCD"], plot["PLOT"])],
        "lat": plot["LAT"].astype(float),
        "lon": plot["LON"].astype(float),
        "measured": plot["MEASYEAR"].astype(int),
        "countycd": plot["COUNTYCD"].astype(int),
        "status": plot["PLOT_STATUS_CD"].map({1: "forest", 2: "nonforest"}),
        "forest_share": plot["CN"].map(share).fillna(0.0).astype(float),
        "forest_type": fortyp.map(type_name),
        "forest_type_group": fortyp.map(type_group).map(group_name),
        "owner": plot["CN"].map(largest["OWNGRPCD"]).map(OWNER_GROUPS),
        "elevation_ft": plot["ELEV"],
    })
    out["geometry"] = [{"type": "Point", "coordinates": [lon, lat]} for lon, lat in zip(out["lon"], out["lat"])]
    out.attrs["note"] = PLOT_LOCATION_NOTE
    out.attrs["state"] = st
    out.attrs["evaluation"] = evaluation
    return out


# ---------------------------------------------------------------- each plot's part of an estimate

#: What plot_values' rows are, and are not
PLOT_VALUES_NOTE = (
    "Each plot's part of the estimate: its value per acre it stands for (adjusted, as FIA adjusts, for the part "
    "of the plot not sampled) times the acres each plot of its stratum stands for. They add up to fia.estimate's "
    "total, for any group of plots. They do not give a standard error: that needs each stratum's weight, which is "
    "not here, so take errors from fia.estimate. Locations are FIA's public ones, perturbed (up to a mile, most "
    "within half) and on private land partly swapped."
)


def plot_values(wc: Union[int, Sequence[int]], snum: int, *,
                rselected: str = "",
                cselected: str = "",
                pselected: str = "",
                forest_definition: str = "FIADEF",
                str_filter: str = "",
                circle=None,
                rtime: str = "",
                ctime: str = "",
                ptime: str = "",
                per: str = "plot",
                validate_first: bool = True) -> Any:
    """Each plot's part of an FIA estimate: the plots behind the number,
    with their values and where they are (perturbed).

    The same request as :func:`estimate` (any of FIA's attributes, groupings
    and filters), with FIADB-API's ``plotData=T``: instead of the totals it
    returns every plot condition that went into them. ``value`` is the
    plot's value per acre it stands for (for forest land, the share of the
    plot in forest; for carbon, tons per acre), ``acres_per_plot`` how many
    acres each plot in its stratum stands for, and ``contribution`` their
    product. The contributions add up to the estimate, for the whole and for
    any group of plots; a sampling error cannot be rebuilt from them (see
    :data:`PLOT_VALUES_NOTE`).

    ``wc``, ``snum``, ``rselected``, ``cselected``, ``pselected``,
    ``forest_definition``, ``str_filter``, ``circle``, ``rtime``, ``ctime``,
    ``ptime`` and ``validate_first`` are as for :func:`estimate`.

    Args:
        per:``"plot"`` (the default) adds up each plot's conditions within
            each group, one row per plot and group; ``"condition"`` keeps
            each condition a row.

    Returns:
        A ``pandas.DataFrame``: ``plot``, ``condition`` (per condition) or
        ``conditions`` (how many, per plot), ``previous_plot``, ``lat``,
        ``lon`` (perturbed), ``value``, ``acres_per_plot``,
        ``contribution``, ``stratum``, ``estimation_unit``, the groupings
        asked for as ``row``, ``column`` and ``page`` (labeled as
        :func:`estimate` labels them), and ``geometry`` (a GeoJSON point,
        for ``Map.addLayer``). ``df.attrs``: ``units``, ``snum``, ``wc``,
        ``note``.

    Example::

        from georest.usfs import fia

        oregon = int(fia.find_evaluations("Oregon")["wc"].iloc[0])
        carbon = fia.find_attributes("aboveground carbon in live trees", limit=1)["snum"].iloc[0]
        plots = fia.plot_values(oregon, carbon)          # tons per acre at each plot
        plots.nlargest(5, "value")[["plot", "lat", "lon", "value"]]
    """
    import pandas as pd

    if per not in ("plot", "condition"):
        raise ValueError(f"per: 'plot' (each plot's conditions added up) or 'condition', not {per!r}")
    params = _report_params(wc, snum, rselected=rselected, cselected=cselected, pselected=pselected,
                            forest_definition=forest_definition, str_filter=str_filter, circle=circle,
                            rtime=rtime, ctime=ctime, ptime=ptime, validate_first=validate_first)
    params["plotData"] = "T"
    method = "POST" if len(str_filter) > _POST_FILTER_CHARS else "GET"
    payload = get_json(f"{FIA_BASE}/fullreport", params=params, method=method)
    rows = (payload or {}).get("estimates") or []
    grp = _grp_assignment((bool(pselected), bool(rselected), bool(cselected)))

    df = pd.DataFrame({
        "plot": [r.get("PLOT_CN") for r in rows],
        "condition": [r.get("COND_CN") for r in rows],
        "previous_plot": [r.get("PREV_PLT_CN") for r in rows],
        "lat": [r.get("LAT") for r in rows],
        "lon": [r.get("LON") for r in rows],
        "value": [r.get("PLOT_VALUE") for r in rows],
        "acres_per_plot": [r.get("EXPNS") for r in rows],
        "stratum": [r.get("STRATACN") for r in rows],
        "estimation_unit": [r.get("ESTN_UNIT_CN") for r in rows],
    }, columns=["plot", "condition", "previous_plot", "lat", "lon", "value", "acres_per_plot", "stratum",
                "estimation_unit"])
    for name in ("page", "row", "column"):
        if grp[name]:
            df[name] = [r.get(grp[name]) for r in rows]
    df["contribution"] = df["value"].astype(float) * df["acres_per_plot"].astype(float)
    groups = [g for g in ("page", "row", "column") if g in df.columns]
    if per == "plot" and len(df):
        keys = ["plot", *groups]
        firsts = df.groupby(keys, sort=False, dropna=False).first()
        sums = df.groupby(keys, sort=False, dropna=False)[["value", "contribution"]].sum()
        firsts[["value", "contribution"]] = sums
        firsts["conditions"] = df.groupby(keys, sort=False, dropna=False).size()
        df = firsts.reset_index().drop(columns=["condition"])
    df["geometry"] = [{"type": "Point", "coordinates": [lon, lat]} for lon, lat in zip(df["lon"], df["lat"])]
    df.attrs.update({"units": _units_for(snum), "snum": snum, "wc": params["wc"], "note": PLOT_VALUES_NOTE})
    return df


# ---------------------------------------------------------------- Urban FIA

#: Urban FIA's estimates, beside the state inventory's
URBAN_BASE = f"{FIA_BASE}/urban"


@functools.lru_cache(maxsize=None)
def _urban_catalog(name: str) -> tuple:
    """Urban FIADB-API's list of ``name`` (geog, estnum, grps), fetched once
    a session. JSON here, as for the state parameters (NJSON is the
    estimates' format)."""
    rows = get_json(f"{URBAN_BASE}/fullreport/parameters/{name}", params={"outputFormat": "JSON"})
    return tuple(rows or [])


def _urban_search(name: str, query: str, fields: tuple[str, ...]) -> list[dict]:
    terms = str(query or "").lower().split()
    return [r for r in _urban_catalog(name)
            if all(any(t in str(r.get(f) or "").lower() for f in fields) for t in terms)]


def find_urban_areas(query: str = "") -> Any:
    """The cities Urban FIA has inventoried, and their evaluations.

    Urban FIA samples trees in cities (in and out of forest: street trees,
    yards, parks) the way FIA samples forests, and estimates them with
    their sampling errors. Each city's inventory has evaluations (the
    ``geog`` :func:`urban_estimate` takes) such as ``"BaltimoreMD2021Curr"``
    (the current inventory) and ``"BaltimoreMD2021All"`` (all its area).

    Args:
        query: Words that must all appear in the city's name or its
            evaluation's (``"baltimore"``, ``"TX 2014"``); all when empty.

    Returns:
        A ``pandas.DataFrame``: ``geog``, ``name``, ``city``, ``year``,
        ``plots``, ``description``.

    Example::

        from georest.usfs import fia
        fia.find_urban_areas("Baltimore")
    """
    rows = _urban_search("geog", query, ("EVALID", "EVAL_NAME", "EVAL_GRP_NAME", "ESTN_UNIT_NAME"))
    return _frame([{"geog": r.get("EVALID"), "name": r.get("EVAL_NAME"), "city": r.get("ESTN_UNIT_NAME"),
                    "year": r.get("REPORT_YEAR"), "plots": r.get("ESTN_UNIT_PLOT_COUNT"),
                    "description": r.get("DESCRIPTION")} for r in rows],
                  columns=["geog", "name", "city", "year", "plots", "description"])


def find_urban_attributes(query: str = "") -> Any:
    """What Urban FIA estimates (``estnum``, and ``estdenom`` for a ratio),
    by words in its name or description.

    Returns:
        A ``pandas.DataFrame``: ``name`` (what :func:`urban_estimate`
        takes), ``units``, ``group``, ``description``.

    Example::

        from georest.usfs import fia
        fia.find_urban_attributes("live trees")
    """
    rows = _urban_search("estnum", query, ("NAME", "DESCRIPTION", "EST_GROUP"))
    return _frame([{"name": r.get("NAME"), "units": r.get("UNIT"), "group": r.get("EST_GROUP"),
                    "description": r.get("DESCRIPTION")} for r in rows],
                  columns=["name", "units", "group", "description"])


def find_urban_groupings(query: str = "") -> Any:
    """How Urban FIA groups an estimate (``grps``), by words in its label or
    description.

    Returns:
        A ``pandas.DataFrame``: ``label`` (what :func:`urban_estimate`
        takes), ``group``, ``description``.

    Example::

        from georest.usfs import fia
        fia.find_urban_groupings("species")
    """
    rows = _urban_search("grps", query, ("LABEL_VAR", "DESCRIPTION", "VAR_GROUP"))
    return _frame([{"label": r.get("LABEL_VAR"), "group": r.get("VAR_GROUP"), "description": r.get("DESCRIPTION")}
                   for r in rows], columns=["label", "group", "description"])


def _urban_check(which: str, value: str, catalog: str, key: str) -> dict:
    rows = {str(r.get(key)): r for r in _urban_catalog(catalog)}
    if value in rows:
        return rows[value]
    near = difflib.get_close_matches(str(value), list(rows), n=3, cutoff=0.5)
    hint = f" Did you mean {', '.join(repr(n) for n in near)}?" if near else ""
    raise FIAValidationError(f"{which}={value!r} is not one of Urban FIA's (names are matched exactly).{hint}")


def urban_estimate(geog: str, estnum: str, grps: str, *,
                   estdenom: str | None = None,
                   str_filter: str = "",
                   num_filter: str = "",
                   max_se_pct: float = DEFAULT_MAX_SE_PCT,
                   min_plots: int = DEFAULT_MIN_PLOTS) -> Any:
    """An Urban FIA estimate for a city, tidy, with its sampling error.

    The Urban FIADB-API's ``/urban/fullreport``: the urban counterpart of
    :func:`estimate`, with the same reliability flags. Urban samples are
    small (a city has a few hundred plots), so many cells are flagged.

    Args:
        geog: The city's evaluation, from :func:`find_urban_areas`
            (``"BaltimoreMD2021Curr"``).
        estnum: What to estimate, a name from :func:`find_urban_attributes`
            (``"Number of live trees"``).
        grps: How to group it, a label from :func:`find_urban_groupings`
            (``"Land use (FIA)"``). The API requires one.
        estdenom: A second attribute's name, to estimate a ratio
            (live trees per acre: ``"Area of sampled land and water, in
            acres"``).
        str_filter: A filter on the estimate (``strFilter``), in Urban
            FIADB's own aliases (``cnd.``, ``tre.``).
        num_filter: A filter on a ratio's numerator only (``numFilter``).
        max_se_pct, min_plots: As for :func:`estimate`.

    Returns:
        A ``pandas.DataFrame`` as :func:`estimate` returns: ``row`` (the
        group, and ``"Total"``), ``estimate``, ``se_pct``, ``plots``,
        ``units``, ``unreliable``, ``unreliable_reason``, ``attribute``,
        ``evaluation``; ``df.attrs["sql"]`` and ``df.attrs["warnings"]``.

    Example::

        from georest.usfs import fia
        trees = fia.urban_estimate("BaltimoreMD2021Curr", "Number of live trees", "Land use (FIA)")
        trees[["row", "estimate", "se_pct", "plots", "unreliable"]]
    """
    if not grps:
        raise FIAValidationError("grps: Urban FIADB-API needs a grouping; find_urban_groupings() lists them "
                                 "(\"Land use (FIA)\", \"Species\", ...)")
    _urban_check("geog", geog, "geog", "EVALID")
    attr = _urban_check("estnum", estnum, "estnum", "NAME")
    _urban_check("grps", grps, "grps", "LABEL_VAR")
    params: dict[str, Any] = {"geog": geog, "estnum": estnum, "grps": grps, "outputFormat": "NJSON"}
    units = str(attr.get("UNIT") or "")
    if estdenom:
        den = _urban_check("estdenom", estdenom, "estnum", "NAME")
        params["estdenom"] = estdenom
        units = _ratio_units(units, str(den.get("UNIT") or ""))
    if str_filter:
        params["strFilter"] = str_filter
    if num_filter:
        if not estdenom:
            raise FIAValidationError("num_filter filters a ratio's numerator only, so it needs estdenom")
        params["numFilter"] = num_filter
    method = "POST" if len(str_filter) + len(num_filter) > _POST_FILTER_CHARS else "GET"
    payload = get_json(f"{URBAN_BASE}/fullreport", params=params, method=method) or {}
    meta = payload.get("metadata") or {}
    records = []
    for r in payload.get("estimates") or []:
        records.append((r.get("GRP1"), r))
    records += [("Total", r) for r in payload.get("totals") or []]
    rows = []
    for label, r in records:
        est, se, plots, extra = _cell(r)
        why = _reason(se, plots, max_se_pct, min_plots)
        rows.append({"row": label, "estimate": est, "se_pct": se, "plots": plots, "units": units,
                     "unreliable": bool(why), "unreliable_reason": why, "attribute": estnum,
                     "evaluation": geog, **extra})
    df = _estimate_frame(rows, _api_warnings(meta))
    df.attrs["sql"] = str(meta.get("sql") or "")
    return df
