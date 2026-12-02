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
    assert 'data-event="other" open>' in html  # an event with a no-go opens
    # Negative control: only the one cell is no-go, not the whole grid.
    assert html.count("setcell nogo") == 1


def testAllGoEventCollapsesByDefault():
    event = _event({}, [(1001, "halogen", 1, 3), (1002, "halogen", 2, 3)])
    html = renderCalibSet([event])
    assert 'data-event="other">' in html  # no " open": an all-go event starts collapsed
    assert "all go" in html


def _listing(rows):
    """Return an opdb visit listing, with ``design_name`` as ``qaDashboard.py`` reads it."""
    from pfs.drp.qa.comparison.queries import LISTING_COLUMNS

    frame = pd.DataFrame(rows).reindex(columns=[*LISTING_COLUMNS, "design_name"])
    for column in ("iic_sequence_id", "group_id", "pfs_design_id"):
        frame[column] = frame[column].astype("Int64")
    frame["time_exp_start"] = pd.to_datetime(frame["time_exp_start"])
    return frame


FULL = ("halogen", "argon", "xenon", "krypton", "hgcd", "neon")
MEDIUM = ("halogen", "argon", "xenon", "krypton", "neon")


def _take(first, when, group, design=1, name="cobraHome", lamps=FULL, cameras="b1,r1,n1", count=2):
    """Return ``count`` exposures of each lamp, a sequence per lamp: the full-slit recipe unless told otherwise."""
    rows = []
    for k, lamp in enumerate(lamps):
        kind = "scienceTrace" if lamp == "halogen" else "scienceArc"
        for i in range(count):
            rows.append(
                {
                    "pfs_visit_id": first + count * k + i,
                    "time_exp_start": pd.Timestamp(when) + pd.Timedelta(minutes=count * k + i),
                    "exptime": 30.0,
                    "exp_type": "flat" if lamp == "halogen" else "arc",
                    "iic_sequence_id": first + k,
                    "sequence_type": kind,
                    "sequence_name": "Trace" if lamp == "halogen" else f"Arc: {lamp}",
                    "group_id": group,
                    "cmd_str": f"iic {kind} {lamp}=5 duplicate={count}",
                    "pfs_design_id": design,
                    "cameras": cameras,
                    "design_name": name,
                }
            )
    return rows


def _measured(*visits):
    """Return a qadb read in which each of ``visits`` (traces on b1) has its lines counted."""
    tables = _tables(*((visit, "b1", "trace", _science()) for visit in visits))
    counted = [
        {"visit": visit, "arm": "b", "spectrograph": 1, "reference": "visit", "description": "Trace"}
        | {"statusType": "BOTH", "metric": "nLines", "value": 2.0e6}
        for visit in visits
    ]
    tables["dmLineResidualMetrics"] = pd.concat(
        [tables["dmLineResidualMetrics"], pd.DataFrame(counted)], ignore_index=True
    )
    return tables


def _kinds(events):
    return [(event.kind, sorted(int(v) for v in event.visits["visit"])) for event in events]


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
    tables = _measured(1000)
    events = calibSet.calibSetEvents(listing, tables)
    assert _kinds(events) == [
        ("set", list(range(1000, 1012))),
        ("after", [1100, 1101]),
        ("after", list(range(1300, 1312))),
    ]
    # The set has two of the recipe's ten traces and two of three exposures of each lamp: its event says so,
    # and no other event does.
    assert ("full slit", "halogen", 2, 10) in events[0].shortfalls
    assert ("full slit", "hgcd", 2, 3) in events[0].shortfalls
    assert events[1].shortfalls == () and events[2].shortfalls == ()
    html = renderCalibSet(events)
    assert html.count('data-event="set"') == 1 and html.count('data-event="after"') == 2
    assert html.count("data-note='recipe'") == 2  # one line for the full slit, one for b+m (none taken)
    # Negative control: the black-dot exposures are arcs and traces taken as a set, and were an event of
    # their own before; on the home design they are one again.
    asHome = listing.assign(design_name="cobraHome")
    assert len(calibSet.calibSetEvents(asHome, tables)) == 4
    # Without the designs' names nothing is known to be on the home design: no event.
    assert calibSet.calibSetEvents(listing.drop(columns="design_name"), tables) == []


def testAnAttemptBeforeTheSetIsNotTakenAfterIt():
    listing = _listing(
        [
            *_take(900, "2026-10-30 21:00", group=5, lamps=("halogen", "argon", "xenon")),  # given up
            *_take(1000, "2026-10-31 03:30", group=1),
        ]
    )
    assert _kinds(calibSet.calibSetEvents(listing, _measured(1000))) == [
        ("before", list(range(900, 906))),
        ("set", list(range(1000, 1012))),
    ]


def testARunWithNoCompleteTakeHasNoSet():
    """Without its HgCd no group holds the recipe: the exposures are shown, and none is called the set."""
    listing = _listing(_take(1000, "2026-10-31 03:30", group=1, lamps=MEDIUM))
    events = calibSet.calibSetEvents(listing, _measured(1000))
    assert _kinds(events) == [("other", list(range(1000, 1010)))]
    html = renderCalibSet(events)
    assert (
        'data-event="other"' in html and 'data-event="set"' not in html and 'data-event="after"' not in html
    )
    assert "data-note='recipe'" not in html  # no set to be short of the recipe


def testTheSetIsOneEventOfItsOwnExposures():
    """Its two configurations hours apart are one event; a lamp taken again an hour later is not part of it."""
    listing = _listing(
        [
            *_take(1000, "2026-10-31 03:30", group=1),
            *_take(1050, "2026-10-31 04:30", group=2, lamps=("hgcd",)),  # taken again, within the gap
            *_take(1100, "2026-10-31 09:00", group=3, lamps=MEDIUM, cameras="b1,m1"),  # b+m, hours later
        ]
    )
    events = calibSet.calibSetEvents(listing, _measured(1000))
    assert _kinds(events) == [
        ("set", [*range(1000, 1012), *range(1100, 1110)]),
        ("after", [1050, 1051]),
    ]
    # The set's shortfalls are of both configurations, once.
    configurations = {configuration for configuration, *_ in events[0].shortfalls}
    assert configurations == {"full slit", "b+m"}
    assert renderCalibSet(events).count('data-event="set"') == 1


def testASetsOneExposureSequenceIsShown():
    """A set can hold a sequence of one exposure: it is counted for the set, and it is in its grid."""
    lamps = tuple(lamp for lamp in FULL if lamp != "halogen")
    listing = _listing(
        [
            *_take(1000, "2026-10-31 03:30", group=1, lamps=lamps),
            *_take(1020, "2026-10-31 03:50", group=1, lamps=("halogen",), count=1),
        ]
    )
    (event,) = calibSet.calibSetEvents(listing, _measured(1020))
    assert event.kind == "set" and 1020 in set(event.visits["visit"])
    assert ("full slit", "halogen", 1, 10) in event.shortfalls


def testEachRunHasItsOwnSet():
    """A listing over two runs: the first complete take of each is that run's set."""
    listing = _listing([*_take(500, "2026-09-01 00:30", group=1), *_take(1000, "2026-10-31 03:30", group=2)])
    assert [kind for kind, _ in _kinds(calibSet.calibSetEvents(listing, _measured(500, 1000)))] == [
        "set",
        "set",
    ]


def testARunTheRunTableDoesNotHoldStillHasItsSet(caplog):
    """drp_qa's run table is package data: a run begun before it is updated keeps its section."""
    listing = _listing(_take(1000, "2031-03-01 03:30", group=1))
    with caplog.at_level("WARNING"):
        events = calibSet.calibSetEvents(listing, _measured(1000))
    assert _kinds(events) == [("set", list(range(1000, 1012)))]
    assert any("run table" in record.message for record in caplog.records)
    # Negative control: a run the table holds is not remarked on.
    caplog.clear()
    with caplog.at_level("WARNING"):
        calibSet.calibSetEvents(_listing(_take(1000, "2026-10-31 03:30", group=1)), _measured(1000))
    assert not caplog.records


def testASetNotYetMeasuredIsShownAsNotMeasured():
    """Before QA has run on a set no line of it is in qadb: the section shows it, and does not vanish.

    Needs drp_qa 0.24.1, whose ``speciesTable`` returns an empty table there and raised before.
    """
    listing = _listing(_take(1000, "2026-10-31 03:30", group=1))
    (event,) = calibSet.calibSetEvents(listing, _measured(5000))  # the collection holds another visit only
    assert event.kind == "set" and set(event.grid.to_numpy().ravel()) == {"missing"}


def testTheListingIsReadWithTheDesignsNames():
    from test_cli import _cli

    listing = _listing(_take(1000, "2026-10-31 03:30", group=1)).drop(columns="design_name")
    listing.loc[listing.index[-1], "pfs_design_id"] = 2  # a design the opdb gives no name for
    names = pd.DataFrame({"pfs_design_id": pd.array([1], dtype="Int64"), "design_name": ["cobraHome"]})
    asked = []

    class Opdb:
        def query_dataframe(self, sql, /, *, params=None, conn=None):
            asked.append(params)
            return names.copy() if "pfs_design" in sql and "design_name" in sql else listing.copy()

    read = _cli().readListingWithDesigns(Opdb(), pd.Timestamp("2026-10-30"), pd.Timestamp("2026-11-30"))
    assert len(read) == len(listing) and list(read["pfs_visit_id"]) == list(listing["pfs_visit_id"])
    assert set(read["design_name"].dropna()) == {"cobraHome"} and read["design_name"].isna().sum() == 1
    assert asked[1] == {"designs": [1, 2]}  # the names are asked for the listing's designs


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
