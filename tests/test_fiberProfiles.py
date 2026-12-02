"""Tests for the run report's section on the fiber profiles in use (`fiberProfiles`).

The measurement and the figure are drp_qa's (tested there); here: what is read of the calibrations the
Butler says are in use, what is drawn and said of them, and that `buildReport` includes the section only
with a reader and survives its failures.
"""

import base64
import re

import pandas as pd
from test_runReport import _science, _tables

from pfs.qa.dashboard import fiberProfiles, runReport
from pfs.qa.dashboard.fiberProfiles import readInUse, renderProfiles, wingExcessPng

RUN30, RUN31 = "PFS/calib/run30/fiberProfilesGen/1", "PFS/calib/run31/fiberProfilesGen/1"
BUILD, LATER = "u/me/profiles/run31/new", "u/me/profiles/run32/asis"

#: A fiber over drp_qa's limit of 0.01, and one under it.
OVER, UNDER = 0.056, 0.002


def _inUse(*detectors) -> pd.DataFrame:
    """Return the calibrations in use, as the Butler lookup gives them, for ``(camera, calibRun)`` pairs."""
    rows = [{"arm": camera[0], "spectrograph": int(camera[1]), "calibRun": run} for camera, run in detectors]
    return pd.DataFrame(rows, columns=["arm", "spectrograph", "calibRun"])


def _fibers(camera: str, run: str, excess: dict | None = None, collection: str = BUILD) -> pd.DataFrame:
    """Return `readInUse` rows of one detector's calibration: fibers 1-6, the sixth a copy."""
    excess = excess or {}
    return pd.DataFrame(
        {
            "arm": camera[0],
            "spectrograph": int(camera[1]),
            "calibVisit0": 153013,
            "calibRun": run,
            "fiberId": range(1, 7),
            "wingExcess": [excess.get(fiberId, UNDER) for fiberId in range(1, 7)],
            "replaced": [fiberId == 6 for fiberId in range(1, 7)],
            "collection": collection,
        }
    )


def _image(html: str) -> bytes:
    """Return the bytes of the figure embedded in the section."""
    (encoded,) = re.findall(r'src="data:image/png;base64,([^"]+)"', html)
    return base64.b64decode(encoded)


def _counts(html: str) -> dict:
    """Return the section's counts from its heading."""
    return {name: int(value) for name, value in re.findall(r'data-(over-\w+|unmeasured)="(\d+)"', html)}


class _Qadb:
    """A qadb holding ``fiber_profiles_qa_fiber`` rows of ``(collection, camera, run, processing)`` measurements."""

    def __init__(self, *measurements):
        from pfs.drp.qa.qadb.tables import PROFILE_FIBER_COLUMNS

        rows = []
        for collection, camera, run, processing in measurements:
            for fiberId in range(1, 7):
                row = dict.fromkeys(PROFILE_FIBER_COLUMNS)
                row |= {
                    "collection_name": collection,
                    "camera_name": camera,
                    "calib_visit0": 153013,
                    "calib_run": run,
                    "fiber_id": fiberId,
                    "processing_id": processing,
                    "pfs_visit_id": 156021,
                    "wing_excess": UNDER,
                    "replaced": False,
                    "placeholder": False,
                }
                rows.append(row)
        self.rows = pd.DataFrame(rows, columns=list(PROFILE_FIBER_COLUMNS))
        self.asked = []

    def query_dataframe(self, sql, params=None):
        self.asked.append(params)
        return self.rows[self.rows["calib_run"].isin(params["runs"])].reset_index(drop=True)


class TestReadInUse:
    def testTheLatestMeasurementOfEachCalibrationInUse(self):
        qadb = _Qadb(
            (BUILD, "r4", RUN31, 7), (LATER, "r4", RUN31, 9), (BUILD, "b1", RUN31, 7), (BUILD, "r4", RUN30, 3)
        )
        fibers = readInUse(qadb, _inUse(("r4", RUN31), ("b1", RUN31)))
        assert qadb.asked == [{"runs": [RUN31]}]
        byDetector = fibers.groupby(["arm", "spectrograph"])["collection"].agg(
            lambda names: sorted(set(names))
        )
        # r4's calibration was measured twice: the rows are those loaded last. b1's once.
        assert byDetector[("r", 4)] == [LATER] and byDetector[("b", 1)] == [BUILD]
        assert len(fibers) == 12 and set(fibers["calibRun"]) == {RUN31}

    def testACalibrationNeverMeasuredHasNoRows(self):
        qadb = _Qadb((BUILD, "r4", RUN30, 3))
        assert readInUse(qadb, _inUse(("r4", RUN31))).empty
        # Negative control: another detector's measurement of the same RUN is not this detector's.
        assert readInUse(_Qadb((BUILD, "b1", RUN31, 7)), _inUse(("r4", RUN31))).empty
        # Nothing in use: nothing asked of qadb.
        empty = _Qadb()
        assert readInUse(empty, _inUse()).empty and empty.asked == []


class TestRender:
    def testTheHeadingCountsMeasuredProfilesAndCopiesOverTheLimit(self):
        fibers = pd.concat([_fibers("r4", RUN31, {2: OVER, 6: OVER}), _fibers("b1", RUN31, {3: OVER})])
        html = renderProfiles(_inUse(("r4", RUN31), ("b1", RUN31)), fibers)
        assert _counts(html) == {"over-measured": 2, "over-copies": 1, "unmeasured": 0}
        assert _image(html).startswith(b"\x89PNG")
        # Each calibration links to the full report on the collection it was measured into.
        assert 'href="/profiles?collection=u%2Fme%2Fprofiles%2Frun31%2Fnew"' in html

    def testADetectorWhoseCalibrationWasNeverMeasuredIsNamed(self):
        html = renderProfiles(_inUse(("r4", RUN31), ("b1", RUN30)), _fibers("r4", RUN31, {2: OVER}))
        assert _counts(html) == {"over-measured": 1, "over-copies": 0, "unmeasured": 1}
        (item,) = [line for line in html.splitlines() if RUN30 in line]
        assert "b1" in item and "<strong>" in item and "r4" not in item

    def testNothingMeasuredHasNoFigure(self):
        html = renderProfiles(_inUse(("r4", RUN31)), _fibers("r4", RUN31).head(0))
        assert _counts(html) == {"over-measured": 0, "over-copies": 0, "unmeasured": 1}
        assert "data:image/png" not in html

    def testNothingInUseIsBlank(self):
        assert renderProfiles(_inUse(), _fibers("r4", RUN31).head(0)) == ""

    def testTheSameFibersAreDrawnOnce(self, monkeypatch):
        from pfs.drp.qa.plotting import fiberProfiles as plotting

        calls = []
        plot = plotting.plotWingExcess

        def counting(*args, **kwargs):
            calls.append(1)
            return plot(*args, **kwargs)

        monkeypatch.setattr(plotting, "plotWingExcess", counting)
        fiberProfiles._CACHE.clear()
        fibers = _fibers("r4", RUN31, {2: OVER})
        first = wingExcessPng(fibers)
        assert wingExcessPng(fibers.copy()) == first and len(calls) == 1
        # Negative control: other fibers are another figure.
        wingExcessPng(_fibers("r4", RUN31, {3: OVER}))
        assert len(calls) == 2


class TestBuildReport:
    def read(self):
        return _inUse(("r4", RUN31)), _fibers("r4", RUN31, {2: OVER})

    def testTheSectionNeedsAReader(self):
        tables = _tables((1001, "r4", "trace", _science()))
        assert 'id="fiber-profiles"' in runReport.buildReport(tables, readProfiles=self.read).html
        # Negative control: a snapshot has no reader, and no section.
        assert 'id="fiber-profiles"' not in runReport.buildReport(tables).html

    def testAReadThatFailsLeavesThePage(self, caplog):
        def boom():
            raise RuntimeError('relation "fiber_profiles_qa" does not exist\nLINE 3: FROM fiber_profiles_qa')

        tables = _tables((1001, "r4", "trace", _science()))
        report = runReport.buildReport(tables, readProfiles=boom)
        assert 'id="fiber-profiles"' not in report.html and "Every visit" in report.html
        # One line, not a traceback: a qadb without the tables fails on every build.
        (record,) = [record for record in caplog.records if "fiber profiles" in record.getMessage()]
        assert record.exc_info is None and "LINE 3" not in record.getMessage()

    def testAFigureThatFailsLeavesThePage(self, monkeypatch):
        def boom(calibrations, fibers):
            raise ValueError("no figure")

        monkeypatch.setattr(fiberProfiles, "renderProfiles", boom)
        tables = _tables((1001, "r4", "trace", _science()))
        report = runReport.buildReport(tables, readProfiles=self.read)
        assert 'id="fiber-profiles"' not in report.html and "Every visit" in report.html
