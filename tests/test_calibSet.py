"""Tests for the calibration-set section (`calibSet`): the go/no-go grid render and the run-report wiring.

The judging itself is `pfs.drp.qa.comparison.calibInputs` (tested in drp_qa); here we cover this module's
own code — grouping/rendering — and that `buildReport` includes the section only with an opdb listing.
"""

import pandas as pd
from test_runReport import _science, _tables

from pfs.qa.dashboard import calibSet, runReport
from pfs.qa.dashboard.calibSet import CalibSet, renderCalibSet

_DETECTORS = [f"{arm}{sp}" for arm in "brn" for sp in (1, 2, 3, 4)] + [f"m{sp}" for sp in (1, 2, 3, 4)]


def _event(cells: dict, visits: list[tuple], notes=()) -> CalibSet:
    """Return a CalibSet whose grid is all ``go`` except ``cells`` ({(detector, visit): value}); m not exposed."""
    frame = pd.DataFrame(visits, columns=["visit", "lamp", "k", "n"])
    frame["time_exp_start"] = pd.Timestamp("2026-10-31 03:30")
    grid = pd.DataFrame("go", index=_DETECTORS, columns=[int(v[0]) for v in visits])
    grid.loc[["m1", "m2", "m3", "m4"]] = ""  # the m arm did not expose on this set
    for (det, visit), value in cells.items():
        grid.loc[det, int(visit)] = value
    return CalibSet("2026-10-31 03:30", "halogen, neon", frame, grid, list(notes))


def testRenderShowsGoNoGoAndMissing():
    event = _event(
        {("n4", 1001): "no-go", ("n3", 1001): "missing"},
        [(1001, "halogen", 1, 3), (1002, "halogen", 2, 3)],
        notes=["Leave out: n4 1001 (reserved RMS off).", "**Leave out n4 on 1001**: gate FAIL."],
    )
    html = renderCalibSet([event])
    # A note's Markdown bold is drawn bold, not shown as asterisks.
    assert "<strong>Leave out n4 on 1001</strong>: gate FAIL." in html and "**" not in html
    assert "Calibration set: go/no-go per detector" in html
    assert "setcell nogo" in html and "✕" in html  # the no-go cell is marked
    assert "setcell miss" in html  # the missing cell
    assert "Leave out: n4 1001 (reserved RMS off)." in html  # the notes
    assert "1 no-go" in html  # the event's no-go chip
    assert '<a href="/visit/1001">1001</a>' in html  # the visit links to its page
    assert 'data-event="after" open>' in html  # an event with a no-go opens
    # Negative control: only the one cell is no-go, not the whole grid.
    assert html.count("setcell nogo") == 1


def testAllGoEventCollapsesByDefault():
    event = _event({}, [(1001, "halogen", 1, 3), (1002, "halogen", 2, 3)])
    html = renderCalibSet([event])
    assert 'data-event="after">' in html  # no " open": an all-go event starts collapsed
    assert "all go" in html


def _listing(rows):
    """Return an opdb visit listing, with ``design_name`` as ``qaDashboard.py`` reads it."""
    from pfs.drp.qa.comparison.queries import LISTING_COLUMNS

    frame = pd.DataFrame(rows).reindex(columns=[*LISTING_COLUMNS, "design_name"])
    for column in ("iic_sequence_id", "group_id", "pfs_design_id"):
        frame[column] = frame[column].astype("Int64")
    frame["time_exp_start"] = pd.to_datetime(frame["time_exp_start"])
    return frame


def _take(
    first,
    when,
    group,
    design=1,
    name="cobraHome",
    lamps=("halogen", "argon", "xenon", "krypton", "hgcd", "neon"),
):
    """Return two exposures of each lamp, a sequence per lamp, on every arm (the full-slit recipe)."""
    rows = []
    for k, lamp in enumerate(lamps):
        kind = "scienceTrace" if lamp == "halogen" else "scienceArc"
        for i in range(2):
            rows.append(
                {
                    "pfs_visit_id": first + 2 * k + i,
                    "time_exp_start": pd.Timestamp(when) + pd.Timedelta(minutes=2 * k + i),
                    "exptime": 30.0,
                    "exp_type": "flat" if lamp == "halogen" else "arc",
                    "iic_sequence_id": first + k,
                    "sequence_type": kind,
                    "sequence_name": "Trace" if lamp == "halogen" else f"Arc: {lamp}",
                    "group_id": group,
                    "cmd_str": f"iic {kind} {lamp}=5 duplicate=2",
                    "pfs_design_id": design,
                    "cameras": "b1,r1,n1",
                    "design_name": name,
                }
            )
    return rows


def testEventsAreTheCalibrationSetAndWhatWasTakenAfterIt():
    """The recipe on the home design: the run's first complete take is the set, later takes are after it."""
    listing = _listing(
        [
            *_take(1000, "2026-10-31 03:30", group=1),  # the calibration set
            *_take(1100, "2026-10-31 19:00", group=2, lamps=("hgcd",)),  # HgCd taken again that evening
            *_take(
                1200, "2026-11-20 19:00", group=3, design=2, name=None
            ),  # the recipe behind the black dots
            *_take(1300, "2026-11-26 04:00", group=4),  # a second complete take
        ]
    )
    tables = _tables((1000, "b1", "trace", _science()))
    # One trace of the set has its lines counted, as a measured exposure does.
    counted = {"visit": 1000, "arm": "b", "spectrograph": 1, "reference": "visit", "description": "Trace"}
    lines = pd.DataFrame([counted | {"statusType": "BOTH", "metric": "nLines", "value": 2.0e6}])
    tables["dmLineResidualMetrics"] = pd.concat([tables["dmLineResidualMetrics"], lines], ignore_index=True)
    events = calibSet.calibSetEvents(listing, tables)
    assert [(event.isCalibrationSet, sorted(event.visits["visit"])) for event in events] == [
        (True, list(range(1000, 1012))),
        (False, [1100, 1101]),
        (False, list(range(1300, 1312))),
    ]
    # The set is two traces short of the recipe's ten, and one exposure short per lamp: its event says so.
    assert any("2 of 10" in note for note in events[0].notes)
    assert not any("of 10" in note for note in events[1].notes + events[2].notes)
    html = renderCalibSet(events)
    assert html.count('data-event="set"') == 1 and html.count('data-event="after"') == 2
    # Negative control: the black-dot exposures are arcs and traces taken as a set, and were an event of
    # their own before; on the home design they are one again.
    asHome = listing.assign(design_name="cobraHome")
    assert len(calibSet.calibSetEvents(asHome, tables)) == 4
    # Without the designs' names nothing is known to be on the home design: no event.
    assert calibSet.calibSetEvents(listing.drop(columns="design_name"), tables) == []


def testRenderEmptyIsBlank():
    assert renderCalibSet([]) == ""


def testBuildReportIncludesSetOnlyWithAListing(monkeypatch):
    event = _event({("b1", 1001): "no-go"}, [(1001, "halogen", 1, 3)])
    monkeypatch.setattr(calibSet, "calibSetEvents", lambda listing, tables, normalValues: [event])
    tables = _tables((1001, "b1", "trace", _science()))

    without = runReport.buildReport(tables)
    assert "Calibration set: go/no-go per detector" not in without.html

    withListing = runReport.buildReport(tables, listing=pd.DataFrame({"pfs_visit_id": [1001]}))
    assert "Calibration set: go/no-go per detector" in withListing.html


def testBuildReportSurvivesACalibSetFailure(monkeypatch):
    def boom(listing, tables, normalValues):
        raise ValueError("no data")

    monkeypatch.setattr(calibSet, "calibSetEvents", boom)
    tables = _tables((1001, "b1", "trace", _science()))
    report = runReport.buildReport(tables, listing=pd.DataFrame({"pfs_visit_id": [1001]}))
    # The section is dropped, not fatal: the rest of the page is still there.
    assert "Calibration set: go/no-go per detector" not in report.html
    assert "Every visit" in report.html


def testEventKeySplitsSetsOnTheGap():
    base = pd.Timestamp("2026-11-04 03:00")
    times = pd.Series(
        [
            base,
            base + pd.Timedelta(minutes=5),
            base + pd.Timedelta(minutes=10),  # one set, taken within minutes
            base + pd.Timedelta(hours=5),
            base + pd.Timedelta(hours=5, minutes=5),  # a rebuild hours later: a second event
        ]
    )
    assert list(calibSet._eventKey(times)) == [0, 0, 0, 1, 1]
    # Negative control: a gap just under the threshold does not start a new event.
    near = pd.Series([base, base + calibSet._EVENT_GAP - pd.Timedelta(minutes=1)])
    assert list(calibSet._eventKey(near)) == [0, 0]
