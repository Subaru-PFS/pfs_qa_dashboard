"""Tests for the report on a ``fiberProfiles`` calibration (`profileReport`).

The report's text and the figures are drp_qa's (tested there); here: what is read from qadb, how the
Markdown is rendered, what the page asks for, and that the figures are drawn once and only for what a
collection holds.
"""

import re

import numpy as np
import pandas as pd
import pytest
from test_runReport import _fetch

from pfs.qa.dashboard import profileReport
from pfs.qa.dashboard.profileReport import (
    ProfileFigures,
    buildProfileIndex,
    buildProfilePage,
    listMeasured,
    markdownToHtml,
    readMeasured,
)

NEW, ASIS = "u/me/profiles/run31/new", "u/me/profiles/run31/asis"
RUN = "u/me/run31/fiberProfilesGen/1"
PNG = b"\x89PNG\r\n\x1a\n"

#: The detector metrics drp_qa's report reads.
METRICS = ("nProfiles", "nReplaced", "nMissing", "nUnmeasured", "medProfileFwhm", "medWingFrac")


def _measured(*cameras, excess=None, visit=156021, visit0=153013):
    """Return a measured calibration as `readMeasured` gives it: fibers 1-30 of each detector."""
    excess = excess or {}
    fibers, metrics = [], []
    for camera in cameras:
        arm, spectrograph = camera[0], int(camera[1])
        fiberId = np.arange(1, 31) + 651 * (spectrograph - 1)
        wing = np.array([excess.get(int(ff), 0.0005) for ff in fiberId])
        key = {
            "arm": arm,
            "spectrograph": spectrograph,
            "calibVisit0": visit0,
            "calibRun": RUN,
            "visit": visit,
        }
        fibers.append(
            pd.DataFrame(
                {
                    **key,
                    "fiberId": fiberId,
                    "fwhm": 3.04,
                    "wingFrac": 0.012 + wing,
                    "wingExcess": wing,
                    "minimum": -0.005,
                    "placeholder": False,
                    "replaced": False,
                    "donors": "",
                }
            )
        )
        values = dict.fromkeys(METRICS, 0.0) | {
            "nProfiles": 30.0,
            "medProfileFwhm": 3.04,
            "medWingFrac": 0.012,
        }
        metrics.append(pd.DataFrame([{**key, "metric": m, "value": v} for m, v in values.items()]))
    return pd.concat(fibers, ignore_index=True), pd.concat(metrics, ignore_index=True)


def _swaths(*cameras):
    """Return per-swath statistics as `readProfileSwaths` gives them: three swaths of each fiber."""
    from pfs.drp.qa.metrics.fiberProfiles import STELLA_STATISTICS

    rng = np.random.default_rng(3)
    frames = []
    for camera in cameras:
        fiberId = np.repeat(np.arange(1, 31) + 651 * (int(camera[1]) - 1), 3)
        frame = pd.DataFrame(
            {
                "arm": camera[0],
                "spectrograph": int(camera[1]),
                "fiberId": fiberId,
                "swath": np.tile(np.arange(3), 30),
                "row": np.tile([500.0, 2000.0, 3500.0], 30),
            }
        )
        for name in STELLA_STATISTICS:
            frame[name] = rng.random(len(frame))
        frames.append(frame)
    return pd.concat(frames, ignore_index=True)


class TestMarkdown:
    def testTheReportsMarkdownBecomesHtml(self):
        page = markdownToHtml(
            "# Title\n\nResolved for `u/me` & more.\n\n## new: what to do\n\n- **Do not certify:** 2 < 3\n- fine\n\n"
            "![Wing light (new)](/profiles/figure/wingExcess.png?collection=a&previous=b)\n\n"
            "| fiber | r | copy of |\n|---|---|---|\n| 9 | 0.190 |  |\n"
        )
        # Headings sit one level under the page's own title.
        assert "<h2>Title</h2>" in page and "<h3>new: what to do</h3>" in page
        assert "<p>Resolved for <code>u/me</code> &amp; more.</p>" in page
        assert "<li><strong>Do not certify:</strong> 2 &lt; 3</li>" in page and "<li>fine</li>" in page
        assert (
            '<img alt="Wing light (new)" src="/profiles/figure/wingExcess.png?collection=a&amp;previous=b"'
            in page
        )
        assert "<th>fiber</th><th>r</th><th>copy of</th>" in page
        assert "<tr><td>9</td><td>0.190</td><td></td></tr>" in page
        # Negative control: the separator row of a table is not a row of it, and nothing is left unescaped.
        assert "---" not in page and "2 < 3" not in page

    def testNothingOfALineIsTrusted(self):
        """A name from the query string or qadb cannot become markup, an attribute or a script address."""
        attack = '![x](missing"onerror="document.body.dataset.pwned=1)'
        page = markdownToHtml(
            f"| candidate | `{attack}` |\n|---|---|\n\n{attack}\n\n[go](javascript:alert(1)) [ok](/run)"
        )
        # Inside a code span it is literal text; outside one the quote cannot close the attribute.
        assert "<code>![x](missing&quot;onerror=&quot;document.body.dataset.pwned=1)</code>" in page
        assert 'onerror="' not in page and "<img" not in page
        # Only a path of this site or a web address becomes a link.
        assert 'href="javascript' not in page and "[go](javascript:alert(1))" in page
        assert '<a href="/run">ok</a>' in page
        assert '<a href="https://example.org/a?b=1&amp;c=2">w</a>' in markdownToHtml(
            "[w](https://example.org/a?b=1&c=2)"
        )
        # Negative control: a protocol-relative address is another site's, and stays text.
        assert "<a" not in markdownToHtml("[w](//example.org/x)")

    def testACollectionNamedToAttackIsShownAsItsName(self):
        fibers, metrics = _measured("r4", excess={1960: 0.19})
        attack = 'u/me/![x](missing"onerror="alert(1))`**b**|c'
        page = buildProfilePage(attack, fibers, metrics, ASIS, *_measured("r4", visit0=149068))
        body = page.split("<main", 1)[1]
        assert 'onerror="' not in body and "<strong>b</strong>" not in body
        # The figures are still asked for, by the name's encoded form.
        assert re.findall(r'data-figure="([^"]+)"', body) == ["mosaic-r", "statistics-r4"]
        assert "collection=u%2Fme%2F%21%5Bx%5D" in body


class TestRead:
    def testOneCalibrationPerDetectorTheLatestVisits(self, monkeypatch):
        from pfs.drp.qa.qadb import reader

        _, early = _measured("r4", visit=150146, visit0=149068)
        fibers, late = _measured("r4", visit=156021)
        asked = {}

        def readProfileFibers(qadb, collection, calibrations):
            asked["calibrations"] = calibrations
            return fibers

        monkeypatch.setattr(reader, "readFiberProfiles", lambda *a, **k: pd.concat([late, early]))
        monkeypatch.setattr(reader, "readProfileFibers", readProfileFibers)
        got, metrics = readMeasured(object(), NEW)
        assert set(metrics["visit"]) == {156021} and len(metrics) == len(METRICS)
        assert asked["calibrations"]["calibVisit0"].tolist() == [153013]
        assert got is fibers

    def testNothingMeasured(self, monkeypatch):
        from pfs.drp.qa.qadb import reader

        monkeypatch.setattr(reader, "readFiberProfiles", lambda *a, **k: pd.DataFrame(columns=["visit"]))
        fibers, metrics = readMeasured(object(), NEW)
        assert fibers.empty and metrics.empty

    def testTheListingIsOneQuery(self):
        class Qadb:
            def query_dataframe(self, sql, params=None):
                assert "fiber_profiles_qa_fiber" in sql and "GROUP BY collection_name" in sql
                return pd.DataFrame(
                    {"collection": [NEW], "detectors": [16], "profiles": [9576], "visit": [156021]}
                )

        assert listMeasured(Qadb())["collection"].tolist() == [NEW]


class TestPages:
    def testTheIndexLinksEachCollection(self):
        listing = pd.DataFrame(
            {
                "collection": [NEW, ASIS],
                "detectors": [16, 16],
                "profiles": [9576, 9576],
                "visit": [156021, 156021],
            }
        )
        page = buildProfileIndex(listing)
        assert re.findall(r'<tr data-collection="([^"]+)"', page) == [NEW, ASIS]
        assert 'href="/profiles?collection=u%2Fme%2Fprofiles%2Frun31%2Fnew"' in page
        assert 'id="compare"' in page
        # Negative control: collections not named as the command names them are not paired.
        assert set(re.findall(r'data-against="([^"]*)"', page)) == {""}
        empty = buildProfileIndex(listing.iloc[0:0])
        assert "data-collection" not in empty and 'id="compare"' not in empty and 'id="measured"' in empty

    def testACandidateIsLinkedAgainstWhatWasMeasuredBesideIt(self):
        names = [
            "u/me/a/candidate",
            "u/me/a/inForce",
            "u/me/b/candidate",
            "u/me/b/inForce",
            "u/me/b/previous",
        ]
        names += ["u/me/c/candidate"]
        listing = pd.DataFrame({"collection": names, "detectors": 16, "profiles": 9576, "visit": 156021})
        page = buildProfileIndex(listing)
        against = dict(re.findall(r'<tr data-collection="([^"]+)" data-against="([^"]*)"', page))
        # The calibration in force; a collection named in its place comes first; nothing beside it, nothing.
        assert against["u/me/a/candidate"] == "u/me/a/inForce"
        assert against["u/me/b/candidate"] == "u/me/b/previous"
        assert against["u/me/c/candidate"] == "" and against["u/me/a/inForce"] == ""
        assert 'href="/profiles?collection=u%2Fme%2Fa%2Fcandidate&amp;previous=u%2Fme%2Fa%2FinForce"' in page

    def testTheReportAsksForAFigurePerArmAndDetector(self):
        fibers, metrics = _measured("b1", "r3", "r4", excess={1960: 0.19})
        page = buildProfilePage(NEW, fibers, metrics)
        figures = re.findall(r'data-figure="([^"]+)"', page)
        assert figures == ["mosaic-b", "statistics-b1", "mosaic-r", "statistics-r3", "statistics-r4"]
        assert re.findall(r'<details data-detector="([^"]+)"', page) == ["b1", "r3", "r4"]
        assert "/profiles/figure/wingExcess.png?collection=u%2Fme%2Fprofiles%2Frun31%2Fnew" in page
        # drp_qa's report is on the page: the fiber over the limit is named.
        assert "1960" in page
        # Without a Butler no shapes are asked for, and the page says why.
        assert "shapes-" not in page and 'id="no-shapes"' in page
        withButler = buildProfilePage(NEW, fibers, metrics, shapes=True)
        assert "shapes-r4" in withButler and 'id="no-shapes"' not in withButler

    def testSetAgainstTheCalibrationInForce(self):
        fibers, metrics = _measured("r4", excess={1960: 0.19})
        before = _measured("r4", visit0=149068)
        page = buildProfilePage(NEW, fibers, metrics, ASIS, *before)
        # The wing-excess figure is asked for against it, and the report names both by their labels.
        assert "previous=u%2Fme%2Fprofiles%2Frun31%2Fasis" in page
        assert "new: what to do" in page and "asis (in force)" in page
        # Negative control: a collection with nothing measured is no reference.
        alone = buildProfilePage(NEW, fibers, metrics, ASIS, *(frame.iloc[0:0] for frame in before))
        assert "previous=" not in alone and "(in force)" not in alone

    def testNothingMeasuredSaysSo(self):
        fibers, metrics = _measured("r4")
        page = buildProfilePage(NEW, fibers.iloc[0:0], metrics.iloc[0:0])
        assert 'id="nothing"' in page and "data-figure" not in page


class TestFigures:
    @pytest.fixture
    def figures(self, monkeypatch):
        from pfs.drp.qa.qadb import reader

        reads = {"measured": 0, "swaths": 0}

        def measured(qadb, collection):
            reads["measured"] += 1
            both = _measured("r3", "r4", excess={1960: 0.19})
            return both if collection in (NEW, ASIS) else tuple(frame.iloc[0:0] for frame in both)

        def swaths(qadb, collection, calibrations):
            reads["swaths"] += 1
            return _swaths(
                *(f"{a}{s}" for a, s in zip(calibrations["arm"], calibrations["spectrograph"], strict=True))
            )

        monkeypatch.setattr(profileReport, "readMeasured", measured)
        monkeypatch.setattr(reader, "readProfileSwaths", swaths)
        made = ProfileFigures(object())
        made.reads = reads
        return made

    def testEachKindIsDrawn(self, figures):
        for name in ("wingExcess", "mosaic-r", "statistics-r4"):
            assert figures.png(NEW, name).startswith(PNG), name
        assert figures.png(NEW, "wingExcess", ASIS).startswith(PNG)

    def testOnlyWhatTheCollectionHolds(self, figures):
        # A detector or an arm it did not measure, a name that is no figure, a collection with nothing.
        for name in ("statistics-b1", "mosaic-n", "bogus", "wingExcess-r4", "statistics", "mosaic-r4x"):
            assert figures.png(NEW, name) is None, name
        assert figures.png("u/other", "wingExcess") is None
        # Negative control: without a Butler reader no shapes are drawn.
        assert not figures.shapes and figures.png(NEW, "shapes-r4") is None

    def testAFigureIsDrawnOnceAndAnArmsSwathsReadOnce(self, figures):
        first = figures.png(NEW, "statistics-r4")
        reads = dict(figures.reads)
        assert figures.png(NEW, "statistics-r4") is first and figures.reads == reads
        figures.png(NEW, "statistics-r3")
        figures.png(NEW, "mosaic-r")
        assert figures.reads["swaths"] == 1

    def testAFigureIsBuiltUnderTheDrawingLock(self, figures, monkeypatch):
        """The figure is made, not only saved, while the server's one drawing lock is held; the reads are not."""
        from pfs.drp.qa.plotting import fiberProfiles as plotting
        from pfs.qa.dashboard import visitResiduals

        held = {}
        plot = plotting.plotStatisticsMosaic
        measured = profileReport.readMeasured

        def building(*args, **kwargs):
            held["build"] = visitResiduals._RENDER_LOCK.locked()
            return plot(*args, **kwargs)

        def reading(*args, **kwargs):
            held["read"] = visitResiduals._RENDER_LOCK.locked()
            return measured(*args, **kwargs)

        monkeypatch.setattr(plotting, "plotStatisticsMosaic", building)
        monkeypatch.setattr(profileReport, "readMeasured", reading)
        assert figures.png(NEW, "mosaic-r").startswith(PNG)
        assert held == {"read": False, "build": True}

    def testShapesComeFromTheButlerReader(self, monkeypatch):
        monkeypatch.setattr(profileReport, "readMeasured", lambda q, c: _measured("r4", excess={1960: 0.19}))
        asked = []

        def readShapes(collection, visit, arm, spectrograph):
            asked.append((collection, visit, arm, spectrograph))
            if spectrograph != 4:
                return None
            index = np.linspace(-10, 10, 41)
            core = np.tile(np.exp(-0.5 * (index / 1.3) ** 2), (3, 1))
            return [(ff, index, np.array([500.0, 2000.0, 3500.0]), core) for ff in range(1954, 1984)]

        figures = ProfileFigures(object(), readShapes)
        assert figures.shapes and figures.png(NEW, "shapes-r4").startswith(PNG)
        assert asked == [(NEW, 156021, "r", 4)]


def testRoutesServeTheIndexTheReportAndItsFigures(tmp_path):
    from test_runReport import _snapshot
    from tornado.httpclient import HTTPClientError
    from tornado.web import Application

    from pfs.qa.dashboard.live import QadbStore
    from pfs.qa.dashboard.qadbSource import readSnapshot
    from pfs.qa.dashboard.runReport import ReportCache, infoFromTables, routes

    tables, _ = readSnapshot(_snapshot(tmp_path / "snap"))
    cache = ReportCache(QadbStore.fromTables(tables), info=infoFromTables(tables))
    cache.update()
    asked = []

    def profiles(collection, previous):
        asked.append((collection, previous))
        return f"<html>{collection} against {previous}</html>"

    def figure(collection, name, previous):
        asked.append((collection, name, previous))
        return PNG if name == "mosaic-r" else None

    app = Application(routes(cache, {"/": cache.primary}, profiles=profiles, profileFigure=figure))
    assert _fetch(app, "/profiles").body == b"<html>None against None</html>"
    served = _fetch(app, "/profiles?collection=u%2Fme%2Fnew&previous=u%2Fme%2Fasis")
    assert served.body == b"<html>u/me/new against u/me/asis</html>"
    png = _fetch(app, "/profiles/figure/mosaic-r.png?collection=u%2Fme%2Fnew")
    assert png.body == PNG and png.headers["Content-Type"] == "image/png"
    assert asked[-1] == ("u/me/new", "mosaic-r", None)
    # A figure the collection does not hold, and one asked for without a collection, are 404s.
    for path in ("/profiles/figure/mosaic-b.png?collection=u%2Fme%2Fnew", "/profiles/figure/mosaic-r.png"):
        with pytest.raises(HTTPClientError, match="404"):
            _fetch(app, path)
    # Negative control: without the callables there is no such page.
    bare = Application(routes(cache, {"/": cache.primary}))
    with pytest.raises(HTTPClientError, match="404"):
        _fetch(bare, "/profiles")
