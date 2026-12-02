"""The calibration set's go/no-go for the dashboard: which exposures to build the calibrations from.

A run's ``detectorMap_calib`` and fiber profiles are built per detector from its calibration set — the
calibration recipe, a few arc and quartz sequences taken within an hour — and a run can take the recipe
more than once (the run-start set, a lamp taken again, a later re-set). This module finds each of those
**set events** and judges its exposures per detector, reusing the stack-free judging of
`pfs.drp.qa.comparison.calibInputs` (the same code as ``drpQa.py calib inputs``, so the dashboard and
the command agree). Nothing is judged here; the inputs are read from qadb (the measured numbers and
the normal values) and the opdb (the visit listing, for which visits are a set).

An event's exposures are recipe exposures (`calibInputs.recipeSequences`): arcs and traces of the
recipe's lamps, on the home design, in one of its two camera configurations. Arcs behind the black dots,
with one fiber group lit or through the engineering fibers are no part of any. A run's calibration set
(`calibInputs.calibrationSet`: the first complete take of the recipe) is one event, its exposures and no
others, however long passed between its two configurations. The recipe exposures taken as a set besides
it are split into events where more than `_EVENT_GAP` passes, each said to be before or after the set:
they are no part of it unless a build names them. A run with no complete take has no set, and its events
are headed as recipe exposures only.

The go/no-go of an exposure's detector is ``go``, ``no-go`` (leave it out of that exposure's inputs),
``missing`` (exposed but not measured — not ingested or not reduced) or ``""`` (not exposed). It rests
on three rules in `calibInputs`: the gate against the camera's normal values, consistency within the
sequence (FWHM and reserved-line RMS), and each species' line count against the sequence's best
exposure. The reserved-RMS rule needs ``reductionStats`` (qadb's ``detector_health_qa``); until the
actor loads it, that rule is inert and the rest stand.
"""

import html
import inspect
import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import pandas as pd

from pfs.drp.qa.comparison.calibInputs import (
    calibrationSet,
    detectorTable,
    goNoGo,
    judge,
    recipeCounts,
    recipeSequences,
    setVisits,
    speciesTable,
    summary,
)
from pfs.drp.qa.comparison.classify import classifyVisits
from pfs.drp.qa.comparison.runs import Period, loadPeriods, nightOf

__all__ = ["KINDS", "CalibSet", "calibSetEvents", "renderCalibSet"]

_log = logging.getLogger(__name__)

#: What an event is to its run's calibration set, and its heading: the set itself, recipe exposures
#: taken before it (an attempt given up) or after it (a lamp taken again, a later set), or, in a run
#: with no complete take of the recipe, recipe exposures with no set to tell them by.
KINDS = {
    "set": "Calibration set",
    "before": "Before the set",
    "after": "Taken after the set",
    "other": "Recipe exposures",
}

#: Detector order across a row of the grid: b, r, n, then m (the medium-resolution red arm).
_ARMS = "brnm"

#: A new set event starts when the gap to the previous set exposure exceeds this: a set is taken within
#: an hour, so a few hours cleanly separates the run-start set from a later rebuild or re-set.
_EVENT_GAP = pd.Timedelta(hours=3)

#: ``reductionStats`` long-format columns, for an empty frame when qadb holds none yet.
_REDUCTION_COLUMNS = ["visit", "arm", "spectrograph", "amplifier", "metric", "value"]

#: Markdown bold, as `calibInputs.summary` marks what to leave out.
_BOLD = re.compile(r"\*\*(.+?)\*\*")

#: Each go/no-go value's CSS class and glyph (the cell colour carries the verdict; no-go is marked).
_CELL = {"go": ("go", ""), "no-go": ("nogo", "✕"), "missing": ("miss", "·"), "": ("na", "")}


@dataclass(frozen=True)
class CalibSet:
    """One set-building event: its visits, the go/no-go grid (detectors × visits), and the notes.

    ``kind`` is a key of `KINDS`: ``set`` for the run's calibration set, the first complete take of the
    recipe and what its calibrations are built from unless a build names other visits. ``shortfalls``
    are the set's lamps short of the recipe, each ``(configuration, lamp, exposures, nominal)``.
    """

    label: str
    lamps: str
    visits: pd.DataFrame
    grid: pd.DataFrame
    notes: list[str]
    kind: str = "other"
    shortfalls: tuple[tuple[str, str, int, int], ...] = ()


#: Whether this drp_qa's ``detectorTable`` takes ``reductionStats`` (PIPE2D-2016, drp_qa 0.10.0). Before that
#: it read the reserved-line RMS from ``iqQaMetrics`` and took no such argument; pass it only when accepted.
_DETECTOR_TABLE_TAKES_REDUCTION = "reductionStats" in inspect.signature(detectorTable).parameters


def _judgeSet(
    visits: pd.DataFrame,
    iqMetrics: pd.DataFrame,
    lineMetrics: pd.DataFrame,
    reductionStats: pd.DataFrame,
    normalValues: pd.DataFrame | None,
) -> pd.DataFrame:
    """Judge the set's detectors, adapting to drp_qa's ``detectorTable`` signature (pre-/post-PIPE2D-2016)."""
    if _DETECTOR_TABLE_TAKES_REDUCTION:
        return judge(detectorTable(visits, iqMetrics, lineMetrics, reductionStats, normalValues))
    return judge(detectorTable(visits, iqMetrics, lineMetrics, normalValues))


def _reductionStats(tables: Mapping[str, pd.DataFrame]) -> pd.DataFrame:
    """Return the read's ``reductionStats``, or an empty long-format frame when qadb holds none."""
    reduction = tables.get("reductionStats")
    if reduction is None or len(reduction) == 0:
        return pd.DataFrame(columns=_REDUCTION_COLUMNS)
    return reduction


def _hst(value: Any) -> str:
    """Return a timestamp as ``YYYY-MM-DD HH:MM`` (HST, as qadb/opdb store it), or ``?``."""
    return "?" if value is None or pd.isna(value) else pd.Timestamp(value).strftime("%Y-%m-%d %H:%M")


def _eventKey(times: pd.Series) -> pd.Series:
    """Return a 0, 1, 2 … id per row, stepping up where the gap to the previous exposure exceeds `_EVENT_GAP`.

    ``times`` must be in time order; `setVisits` sorts the set by visit id, which is chronological, so a
    rebuild set hours after the run-start set starts a new id and the two are reported as separate events.
    """
    times = pd.to_datetime(times)
    return (times - times.shift()).gt(_EVENT_GAP).fillna(False).cumsum()


def calibSetEvents(
    listing: pd.DataFrame,
    tables: Mapping[str, pd.DataFrame],
    normalValues: pd.DataFrame | None = None,
    periods: Mapping[str, Any] | None = None,
) -> list[CalibSet]:
    """Return the run's set-building events, each judged per detector.

    Parameters
    ----------
    listing : `pandas.DataFrame`
        The run's opdb visit listing (`pfs.drp.qa.comparison.queries.readVisitListing`), with the home
        and one-fiber-group designs' names in ``design_name``
        (`pfs.drp.qa.comparison.queries.readDesignNames`), as ``qaDashboard.py`` reads it. Without
        that column no exposure is known to be on the home design, and there is no event.
    tables : mapping
        A qadb read (`pfs.qa.dashboard.live.readCollection`): ``iqQaMetrics``,
        ``dmLineResidualMetrics`` and, when present, ``reductionStats``.
    normalValues : `pandas.DataFrame`, optional
        The collection's normal values (`pfs.drp.qa.qadb.reader.readNormalValues`); without them the
        gate rule gives no verdict and the go/no-go rests on the sequence rules, as in `calibInputs`.
    periods : mapping, optional
        The observing runs (`pfs.drp.qa.comparison.runs.loadPeriods`); read from the package by default.
    """
    periods = loadPeriods() if periods is None else periods
    classified = classifyVisits(listing, _withUnlisted(listing, periods), designNames=_designNames(listing))
    recipe = recipeSequences(classified)
    # Each run's set by itself: a listing can span two runs, and the first complete take is a run's.
    sets = {name: calibrationSet(ofPeriod) for name, ofPeriod in classified.groupby("period", sort=False)}
    inSet = {int(visit): name for name, theSet in sets.items() for visit in theSet["pfs_visit_id"]}
    # A set's exposures are shown whatever their cadence (a set can hold a one-exposure sequence); of
    # the others, those taken as a set.
    shown = recipe[(recipe["cadence"] == "set") | recipe["pfs_visit_id"].isin(list(inSet))]
    allSet = setVisits(listing, visits=shown["pfs_visit_id"])
    if allSet.empty:
        return []
    iq = tables["iqQaMetrics"]
    lines = tables["dmLineResidualMetrics"]
    reduction = _reductionStats(tables)
    # Judge the whole set once: the sequence rules group by IIC sequence, which lies within one event,
    # so this matches `calib inputs` and avoids judging a degenerate per-event subset. Slice per event.
    species = speciesTable(allSet, lines)
    judged = _judgeSet(allSet, iq, lines, reduction, normalValues)
    periodOfVisit = dict(zip(classified["pfs_visit_id"].astype(int), classified["period"], strict=True))
    ofSet = allSet["visit"].astype(int).map(inSet)
    groups = [(("set", name), rows) for name, rows in allSet.groupby(ofSet, sort=False)]
    others = allSet[ofSet.isna()].sort_values("time_exp_start")
    groups += [(("gap", key), rows) for key, rows in others.groupby(_eventKey(others["time_exp_start"]))]
    events: list[CalibSet] = []
    for (how, _), ofEvent in sorted(groups, key=lambda group: group[1]["time_exp_start"].min()):
        ofEvent = ofEvent.sort_values("visit")
        visitSet = set(ofEvent["visit"].astype(int))
        grid = goNoGo(judged[judged["visit"].isin(visitSet)], ofEvent)
        # Keep only the detectors the event exposed (a row that is all "" is not exposed at all).
        grid = grid[(grid != "").any(axis=1)]
        notes = summary(
            ofEvent, judged[judged["visit"].isin(visitSet)], species[species["visit"].isin(visitSet)]
        )
        lamps = ", ".join(dict.fromkeys(ofEvent["lamp"].dropna().astype(str)))
        theSet = sets.get(periodOfVisit.get(min(visitSet)))
        kind, shortfalls = _kindOf(how == "set", visitSet, theSet)
        label = _hst(ofEvent["time_exp_start"].min())
        events.append(CalibSet(label, lamps, ofEvent, grid, notes, kind, shortfalls))
    return events


def _kindOf(isSet: bool, visits: set[int], theSet: pd.DataFrame | None) -> tuple[str, tuple]:
    """Return an event's kind (`KINDS`) and, for a set, its shortfalls against the recipe."""
    if isSet:
        return "set", _recipeShortfalls(theSet)
    if theSet is None or theSet.empty:
        return "other", ()
    return ("before" if max(visits) < int(theSet["pfs_visit_id"].min()) else "after"), ()


def _withUnlisted(listing: pd.DataFrame, periods: Mapping[str, Any]) -> list:
    """Return the periods, with one for the listing's own nights where the run table has none.

    A visit outside every period is not classified as a calibration exposure, so a run not yet in
    drp_qa's run table would have no events. The period made here covers the listing and goes first,
    so that a listed period still names its own visits.
    """
    known = list(periods.values())
    times = pd.to_datetime(listing["time_exp_start"]).dropna()
    if times.empty:
        return known
    inside = pd.Series(False, index=times.index)
    for period in known:
        inside |= (times >= period.start) & (times < period.end)
    if inside.all():
        return known
    nights = nightOf(times[~inside])
    first, last = min(nights), max(nights)
    _log.warning(
        "Visits of %s to %s are in no period of drp_qa's run table; taking them for one run", first, last
    )
    unlisted = Period(name="unlisted", run="unlisted", firstNight=first, lastNight=last)
    return [unlisted, *known]


def _designNames(listing: pd.DataFrame) -> pd.Series | None:
    """Return the designs' names by ``pfs_design_id`` from the listing's ``design_name``, or None without it."""
    if "design_name" not in listing:
        return None
    named = listing.dropna(subset=["pfs_design_id", "design_name"]).drop_duplicates("pfs_design_id")
    return named.set_index("pfs_design_id")["design_name"]


def _recipeShortfalls(theSet: pd.DataFrame) -> tuple[tuple[str, str, int, int], ...]:
    """Return the set's lamps short of the recipe: ``(configuration, lamp, exposures, nominal)`` each."""
    counts = recipeCounts(theSet)
    short = counts[counts["exposures"] < counts["nominal"]]
    return tuple(
        (str(r.configuration), str(r.lamp), int(r.exposures), int(r.nominal)) for r in short.itertuples()
    )


def _shortfallLines(shortfalls: tuple[tuple[str, str, int, int], ...]) -> list[str]:
    """Return a line per configuration short of the recipe: none of its exposures, or fewer than it takes."""
    byConfiguration: dict[str, list[tuple[str, int, int]]] = {}
    for configuration, lamp, exposures, nominal in shortfalls:
        byConfiguration.setdefault(configuration, []).append((lamp, exposures, nominal))
    lines = []
    for configuration, lamps in byConfiguration.items():
        if not any(exposures for _, exposures, _ in lamps):
            lines.append(f"No {configuration} exposures in the set.")
        else:
            listed = ", ".join(f"{lamp} {exposures} of {nominal}" for lamp, exposures, nominal in lamps)
            lines.append(f"Fewer exposures than the recipe takes ({configuration}): {listed}.")
    return lines


def _detectorOrder(grid: pd.DataFrame) -> list[str]:
    """Return the grid's detectors in b, r, n, m then spectrograph order."""
    return sorted(grid.index, key=lambda name: (_ARMS.find(name[0]) % 9, name))


def _rowLabel(row: Any) -> str:
    """Return a set visit's label for the grid: its lamp and place in its sequence."""
    lamp = html.escape(str(row.lamp)) if isinstance(row.lamp, str) and row.lamp else "?"
    return f"{lamp} {int(row.k)}/{int(row.n)}" if pd.notna(row.k) and pd.notna(row.n) else lamp


def _noteHtml(line: str) -> str:
    """Return a note for the page: drp_qa writes them for a Markdown report, and its bold is the page's."""
    return _BOLD.sub(r"<strong>\1</strong>", html.escape(line))


def _renderEvent(event: CalibSet) -> str:
    """Return one set event as a heading, a visits × detectors go/no-go grid and its notes."""
    grid = event.grid
    detectors = _detectorOrder(grid)
    visitRow = {int(r.visit): r for r in event.visits.itertuples()}
    headCells = "".join(f"<th scope='col'>{det}</th>" for det in detectors)
    rows = []
    for visit in grid.columns:
        row = visitRow.get(int(visit))
        cells = []
        for det in detectors:
            value = str(grid.at[det, visit]) if det in grid.index else ""
            klass, text = _CELL.get(value, _CELL[""])
            title = f"{det} {int(visit)}: {value}" if value else f"{det} {int(visit)}: not exposed"
            cells.append(f"<td class='setcell {klass}' title='{html.escape(title)}'>{text}</td>")
        label = _rowLabel(row) if row is not None else ""
        rows.append(
            f'<tr><th scope="row"><a href="/visit/{int(visit)}">{int(visit)}</a></th>'
            f"<td class='l'>{label}</td>{''.join(cells)}</tr>"
        )
    notes = "".join(
        f"<li data-note='recipe'>{html.escape(line)}</li>" for line in _shortfallLines(event.shortfalls)
    )
    notes += "".join(f"<li>{_noteHtml(line)}</li>" for line in event.notes)
    flat = grid.to_numpy().astype(str)
    nogo = int((flat == "no-go").sum())
    measured = int((flat == "go").sum()) + nogo
    if nogo:
        state = f'<span class="chip fail">{nogo} no-go</span>'
    elif measured == 0:
        state = '<span class="setstate">not yet measured</span>'
    else:
        state = '<span class="setstate">all go</span>'
    # Open an event with something to act on (a no-go); collapse the rest so the section stays short.
    count = len(event.visits)
    heading = (
        f"{KINDS[event.kind]} — {html.escape(event.label)} HST · {count} visit{'' if count == 1 else 's'} · "
        f"{html.escape(event.lamps)} · {state}"
    )
    return (
        f'<details class="setevent" data-event="{event.kind}"{" open" if nogo else ""}>\n'
        f"  <summary>{heading}</summary>\n"
        "  <div class='tablewrap tall'><table class='setgrid'><thead><tr>"
        "<th scope='col'>Visit</th><th scope='col' class='l'>Exposure</th>"
        f"{headCells}</tr></thead><tbody>\n"
        + "\n".join(rows)
        + "\n</tbody></table></div>"
        + (f"<ul class='setnotes'>{notes}</ul>" if notes else "")
        + "\n</details>"
    )


def renderCalibSet(events: list[CalibSet]) -> str:
    """Return the whole calibration-set section (heading and each event's go/no-go grid), or ``""`` when none."""
    if not events:
        return ""
    body = "\n".join(_renderEvent(event) for event in events)
    return (
        '  <details class="block">\n'
        "    <summary><h2>Calibration set: go/no-go per detector</h2></summary>\n"
        "    <p>The run's calibration set (its first complete take of the calibration recipe, on the home "
        "design) and the recipe exposures taken as a set before or after it, judged per detector image, reusing "
        "<code>calib inputs</code>. A green cell is go, a red cell a detector to leave out of that exposure's "
        "inputs, a dot exposed but not measured, blank not exposed. The gate rule needs the collection's normal "
        "values and the reserved-RMS rule needs <code>reductionStats</code>, so a sparse run shows mostly go "
        "and missing.</p>\n"
        f"{body}\n  </details>"
    )
