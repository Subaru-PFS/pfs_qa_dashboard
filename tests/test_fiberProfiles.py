"""Tests for the run report's section on the fiber profiles in use (`fiberProfiles`).

The measurement and the figure are drp_qa's (tested there); here: which calibration is in use, what is read
and drawn, and that `buildReport` includes the section only with a reader and survives its failures.
"""

import base64
import re

import pandas as pd
from test_runReport import _science, _tables

from pfs.qa.dashboard import fiberProfiles, runReport
from pfs.qa.dashboard.fiberProfiles import calibrationsInUse, readProfiles, renderProfiles, wingExcessPng

RUN30, RUN31 = "PFS/calib/run30/fiberProfiles", "PFS/calib/run31/fiberProfiles"
VISIT0_30, VISIT0_31 = 149068, 153013

#: A fiber over drp_qa's limit of 0.01, and one under it.
OVER, UNDER = 0.056, 0.002


def _metrics(*images) -> pd.DataFrame:
    """Return `readFiberProfiles` rows for ``(visit, camera, calibVisit0, calibRun)`` images."""
    rows = [
        {
            "visit": visit,
            "arm": camera[0],
            "spectrograph": int(camera[1]),
            "calibVisit0": visit0,
            "calibRun": run,
            "metric": metric,
            "value": 1.0,
        }
        for visit, camera, visit0, run in images
        for metric in ("nProfiles", "maxWingExcess")
    ]
    return pd.DataFrame(rows)


def _fibers(camera: str, visit0: int, run: str, excess: dict | None = None) -> pd.DataFrame:
    """Return `readProfileFibers` rows of one detector's calibration: fibers 1-6, the sixth a copy."""
    excess = excess or {}
    return pd.DataFrame(
        {
            "arm": camera[0],
            "spectrograph": int(camera[1]),
            "calibVisit0": visit0,
            "calibRun": run,
            "fiberId": range(1, 7),
            "wingExcess": [excess.get(fiberId, UNDER) for fiberId in range(1, 7)],
            "replaced": [fiberId == 6 for fiberId in range(1, 7)],
        }
    )


def _image(html: str) -> bytes:
    """Return the bytes of the figure embedded in the section."""
    (encoded,) = re.findall(r'src="data:image/png;base64,([^"]+)"', html)
    return base64.b64decode(encoded)


class TestCalibrationsInUse:
    def testTheLatestQuartzSaysWhichIsInUse(self):
        metrics = _metrics(
            (1001, "r4", VISIT0_30, RUN30),
            (1002, "r4", VISIT0_30, RUN30),
            (1005, "r4", VISIT0_31, RUN31),
            (1001, "b4", VISIT0_30, RUN30),
        )
        inUse = calibrationsInUse(metrics).set_index(["arm", "spectrograph", "role"])
        current = inUse.loc[("r", 4, "current")]
        assert (current["calibRun"], current["calibVisit0"]) == (RUN31, VISIT0_31)
        assert (current["firstVisit"], current["lastVisit"], current["nVisits"]) == (1005, 1005, 1)
        previous = inUse.loc[("r", 4, "previous")]
        assert (previous["calibRun"], previous["firstVisit"], previous["lastVisit"]) == (RUN30, 1001, 1002)
        assert previous["nVisits"] == 2
        # Negative control: a detector measured with one calibration has none before it.
        assert ("b", 4, "previous") not in inUse.index
        assert inUse.loc[("b", 4, "current"), "calibRun"] == RUN30

    def testDetectorsComeInPanelOrder(self):
        metrics = _metrics(*((1001, camera, VISIT0_30, RUN30) for camera in ("n2", "m1", "b3", "r1", "b1")))
        inUse = calibrationsInUse(metrics)
        assert list(inUse["arm"] + inUse["spectrograph"].astype(str)) == ["b1", "b3", "r1", "n2", "m1"]

    def testNothingMeasured(self):
        assert calibrationsInUse(_metrics()).empty


class TestRender:
    def testTheHeadingCountsMeasuredProfilesAndCopiesOverTheLimit(self):
        metrics = _metrics((1001, "r4", VISIT0_31, RUN31), (1001, "b4", VISIT0_31, RUN31))
        fibers = pd.concat(
            [
                _fibers("r4", VISIT0_31, RUN31, {2: OVER, 3: OVER, 6: OVER}),
                _fibers("b4", VISIT0_31, RUN31, {1: OVER}),
            ]
        )
        section = renderProfiles(metrics, fibers)
        assert 'id="fiber-profiles"' in section
        assert 'data-over-measured="3"' in section and 'data-over-copies="1"' in section
        assert _image(section)[:4] == b"\x89PNG"
        assert 'href="/visit/1001"' in section  # the quartz that measured it links to its page
        # Negative control: with every fiber under the limit none is counted.
        clean = renderProfiles(
            metrics, pd.concat([_fibers("r4", VISIT0_31, RUN31), _fibers("b4", VISIT0_31, RUN31)])
        )
        assert 'data-over-measured="0"' in clean and 'data-over-copies="0"' in clean

    def testOnlyTheCalibrationInUseIsCounted(self):
        metrics = _metrics((1001, "r4", VISIT0_30, RUN30), (1005, "r4", VISIT0_31, RUN31))
        fibers = pd.concat(
            [_fibers("r4", VISIT0_30, RUN30, {1: OVER, 2: OVER}), _fibers("r4", VISIT0_31, RUN31, {2: OVER})]
        )
        assert 'data-over-measured="1"' in renderProfiles(metrics, fibers)

    def testTheCalibrationBeforeIsDrawnBesideTheOneInUse(self, monkeypatch):
        drawn = {}

        def draw(fibers, previous=None):
            drawn["fibers"], drawn["previous"] = fibers, previous
            return b"\x89PNG figure"

        monkeypatch.setattr(fiberProfiles, "wingExcessPng", draw)
        metrics = _metrics((1001, "r4", VISIT0_30, RUN30), (1005, "r4", VISIT0_31, RUN31))
        fibers = pd.concat([_fibers("r4", VISIT0_30, RUN30), _fibers("r4", VISIT0_31, RUN31)])
        renderProfiles(metrics, fibers)
        assert set(drawn["fibers"]["calibRun"]) == {RUN31} and set(drawn["previous"]["calibRun"]) == {RUN30}
        # Negative control: with one calibration in the run there is none before to draw.
        renderProfiles(_metrics((1005, "r4", VISIT0_31, RUN31)), _fibers("r4", VISIT0_31, RUN31))
        assert drawn["previous"] is None

    def testNothingToDrawIsBlank(self):
        metrics = _metrics((1001, "r4", VISIT0_31, RUN31))
        assert renderProfiles(_metrics(), _fibers("r4", VISIT0_31, RUN31)) == ""
        assert renderProfiles(metrics, _fibers("r4", VISIT0_31, RUN31).head(0)) == ""
        # The fibers of another calibration than the one in use.
        assert renderProfiles(metrics, _fibers("r4", VISIT0_30, RUN30)) == ""

    def testTheSameFibersAreDrawnOnce(self, monkeypatch):
        from pfs.drp.qa.plotting import fiberProfiles as plotting

        calls = []
        plot = plotting.plotWingExcess

        def counting(*args, **kwargs):
            calls.append(1)
            return plot(*args, **kwargs)

        monkeypatch.setattr(plotting, "plotWingExcess", counting)
        fiberProfiles._CACHE.clear()
        fibers = _fibers("r4", VISIT0_31, RUN31, {2: OVER})
        first = wingExcessPng(fibers)
        assert wingExcessPng(fibers.copy()) == first and len(calls) == 1
        # Negative control: other fibers are another figure.
        wingExcessPng(_fibers("r4", VISIT0_31, RUN31, {3: OVER}))
        assert len(calls) == 2


def testReadProfilesReadsTheFibersOfTheCalibrationsInUse(monkeypatch):
    from pfs.drp.qa.qadb import reader

    metrics = _metrics((1001, "r4", VISIT0_30, RUN30), (1005, "r4", VISIT0_31, RUN31))
    asked = {}

    def readFiberProfiles(qadb, collection, first, last):
        asked["metrics"] = (qadb, collection, first, last)
        return metrics

    def readProfileFibers(qadb, collection, calibrations):
        asked["fibers"] = (qadb, collection)
        asked["calibrations"] = calibrations
        return _fibers("r4", VISIT0_31, RUN31)

    monkeypatch.setattr(reader, "readFiberProfiles", readFiberProfiles)
    monkeypatch.setattr(reader, "readProfileFibers", readProfileFibers)
    read, fibers = readProfiles("qadb", "qaActor/reductions", 1000, None)
    assert asked["metrics"] == ("qadb", "qaActor/reductions", 1000, reader.LAST_VISIT)
    assert read is metrics and len(fibers) == 6
    assert asked["fibers"] == ("qadb", "qaActor/reductions")  # the fibers as this collection measured them
    assert sorted(asked["calibrations"]["calibRun"]) == [RUN30, RUN31]
    # No range given: every visit.
    readProfiles("qadb", "qaActor/reductions")
    assert asked["metrics"][2:] == (reader.FIRST_VISIT, reader.LAST_VISIT)


class TestBuildReport:
    def read(self):
        return _metrics((1001, "r4", VISIT0_31, RUN31)), _fibers("r4", VISIT0_31, RUN31, {2: OVER})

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
        def boom(metrics, fibers):
            raise ValueError("no figure")

        monkeypatch.setattr(fiberProfiles, "renderProfiles", boom)
        tables = _tables((1001, "r4", "trace", _science()))
        report = runReport.buildReport(tables, readProfiles=self.read)
        assert 'id="fiber-profiles"' not in report.html and "Every visit" in report.html
