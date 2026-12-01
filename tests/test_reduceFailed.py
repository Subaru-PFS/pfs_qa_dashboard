"""A reduceExposure failure shows as a distinct REDUCE FAILED verdict, not AWAITING / NO RESULT."""

import json
import re

from test_nightReport import _info
from test_runReport import _science, _tables

from pfs.qa.dashboard.nightReport import _flaggedText, buildNightReport
from pfs.qa.dashboard.runReport import (
    REDUCE_FAILED,
    STATUS_RANK,
    _foldedCounts,
    buildReport,
    imageTable,
    visitTable,
    worst,
)
from pfs.qa.dashboard.visitPage import buildVisitPage

_FAILED = (REDUCE_FAILED, "reduceExposure failed (returnCode 1: FAILED)")


def testOutranksAFailAndIsKeptAsAVerdict():
    # Ranked worst, so a visit with any REDUCE FAILED detector reads REDUCE FAILED.
    assert STATUS_RANK[REDUCE_FAILED] > STATUS_RANK["FAIL"]
    assert worst(["PASS", "FAIL", REDUCE_FAILED]) == REDUCE_FAILED
    # The status is kept, not coerced to UNKNOWN the way an unknown string is.
    tables = _tables((1, "r1", "science", _science(), {"gate": _FAILED}))
    assert imageTable(tables).set_index("visit").loc[1, "status"] == REDUCE_FAILED
    assert visitTable(imageTable(tables)).set_index("visit").loc[1, "status"] == REDUCE_FAILED


def testFoldedIntoFailForAggregateCounts():
    tables = _tables(
        (1, "r1", "science", _science(), {"gate": _FAILED}),
        (2, "r1", "science", _science(), {"gate": ("FAIL", "OH residual high")}),
    )
    # The per-visit verdicts stay distinct, but the aggregate counts a reduce failure as a failure.
    counts = _foldedCounts(visitTable(imageTable(tables)))
    assert counts.get("FAIL") == 2 and REDUCE_FAILED not in counts


def testRunReportShowsADistinctRedfailChipAndNotAwaiting():
    tables = _tables((1, "r1", "science", _science(), {"gate": _FAILED}))
    page = buildReport(tables, info=_info([1], ["2026-11-04 22:00"])).html
    # The "Visits that do not pass" table carries a distinct redfail chip (not the pale FAIL chip).
    assert "<span class='chip redfail'>REDUCE FAILED</span>" in page
    # Negative control: redfail is its own class, and no visit is rendered as awaiting (the labels in the
    # clock legend are always there; a visit classed awaiting/no-result would carry an 'awaiting'/'none' chip).
    assert "chip redfail" != "chip fail"
    assert "chip awaiting" not in page
    # The Every-visit table data carries the verdict (JS colours it via the CLS map).
    data = re.search(r"const DATA = (\[.*?\]);\n", page).group(1)
    assert "REDUCE FAILED" in data


def testNightPageShowsReduceFailedInTheFeed():
    tables = _tables((1, "r1", "science", _science(), {"gate": _FAILED}))
    page = buildNightReport(tables, info=_info([1], ["2026-11-04 22:00"])).html
    assert "redfail" in page and "REDUCE FAILED" in page
    # The latest-visit tile reads the failure plainly.
    assert "reduceExposure failed" in page


def testVisitPageShowsTheReduceFailedVerdict():
    tables = _tables(
        (7, "r1", "science", _science(), {"gate": _FAILED}),
        (7, "b1", "science", _science(), {"gate": _FAILED}),
    )
    page = buildVisitPage(tables, _info([7], ["2026-11-04 22:00"]), 7)
    # The visit verdict and each detector read REDUCE FAILED with the redfail class.
    assert "chip verdict redfail" in page and page.count("chip redfail") >= 1
    assert "REDUCE FAILED" in page


def testVisitPageShowsAnErrorBannerAndNoEmptyPlots():
    tables = _tables(
        (7, "r1", "science", _science(), {"gate": _FAILED}),
        (7, "b1", "science", _science(), {"gate": _FAILED}),
    )
    # Even with the Butler serving plots, a failed reduction shows the error, not empty plot placeholders.
    page = buildVisitPage(tables, _info([7], ["2026-11-04 22:00"]), 7, residuals=True, extraction=True)
    assert "<section class='block error'" in page and "Reduction failed" in page
    assert "reduceExposure failed (returnCode 1: FAILED)" in page
    # Negative control: the (empty) plot sections and metric grid are suppressed for a failed reduction.
    assert "class='residuals'" not in page and "class='extraction'" not in page

    # A visit that reduced normally still shows its plot sections (the banner is only for a failure).
    ok = _tables((8, "r1", "science", _science(), {"gate": ("PASS", "")}))
    okPage = buildVisitPage(ok, _info([8], ["2026-11-04 22:00"]), 8, residuals=True, extraction=True)
    assert "block error" not in okPage and "class='residuals'" in okPage


def _marked(tables, camera):
    """Return ``tables`` with ``camera`` as the marker leaves it: a gate row and no measurements."""
    arm, spectrograph = camera[0], int(camera[1])
    out = {}
    for name, frame in tables.items():
        here = (frame["arm"] == arm) & (frame["spectrograph"] == spectrograph)
        out[name] = frame if name == "qaGate" else frame[~here].reset_index(drop=True)
    return out


#: A marked detector's gate row, as `markReduceFailed` writes it: no frame type.
_MARKER = {"gate": _FAILED, "frameType": None}


def testAPartlyFailedVisitShowsTheBannerAndTheJudgedDetectors():
    # The reduction failed after r1 was reduced: r1 is judged, r2 keeps the marker.
    tables = _marked(
        _tables(
            (7, "r1", "science", _science(heldBack=0.1), {"gate": ("PASS", "")}),
            (7, "r2", "science", _science(), _MARKER),
        ),
        "r2",
    )
    page = buildVisitPage(tables, _info([7], ["2026-11-04 22:00"]), 7, residuals=True, extraction=True)
    # The banner names the marked detector only, and the visit still reads REDUCE FAILED (its worst).
    assert "data-reduce-failed='r2'" in page and "chip verdict redfail" in page
    # The judged detector has its plots, its grid column and its link; the marked one has none of them.
    for present in ("id='resid-r1'", "id='extract-r1'", "class='camhead'>r1", "href='#resid-r1'"):
        assert present in page, present
    for absent in ("id='resid-r2'", "id='extract-r2'", "class='camhead'>r2", "href='#resid-r2'"):
        assert absent not in page, absent
    # Negative control: with every detector marked, the sections are suppressed and both are named.
    allFailed = _tables((7, "r1", "science", _science(), _MARKER), (7, "r2", "science", _science(), _MARKER))
    failedPage = buildVisitPage(
        allFailed, _info([7], ["2026-11-04 22:00"]), 7, residuals=True, extraction=True
    )
    assert "data-reduce-failed='r1 r2'" in failedPage
    assert "id='resid-r1'" not in failedPage and "class='camhead'>r1" not in failedPage


def testAMarkedDetectorsEarlierNumbersStayOffTheSpeciesTable():
    # A re-reduction that fails leaves r2's numbers from the earlier one in the store: not this visit's.
    tables = _tables(
        (7, "r1", "science", _science(heldBack=0.1), {"gate": ("PASS", "")}),
        (7, "r2", "science", _science(heldBack=0.2), _MARKER),
    )
    page = buildVisitPage(tables, _info([7], ["2026-11-04 22:00"]), 7)
    species = page[page.index("class='block species'") :]
    species = species[: species.index("</section>")]
    assert "<th scope='row'>r1</th>" in species and "<th scope='row'>r2</th>" not in species
    # Negative control: judged, r2 is on the table.
    judged = _tables(
        (7, "r1", "science", _science(heldBack=0.1), {"gate": ("PASS", "")}),
        (7, "r2", "science", _science(heldBack=0.2), {"gate": ("PASS", "")}),
    )
    judgedPage = buildVisitPage(judged, _info([7], ["2026-11-04 22:00"]), 7)
    assert "<th scope='row'>r2</th>" in judgedPage[judgedPage.index("class='block species'") :]


def testAMostlyFailedVisitKeepsTheKindOfItsJudgedDetector():
    # One judged science detector beside three marked ones (no frame type, no measurements).
    images = [(7, "r1", "science", _science(), {"gate": ("PASS", "")})]
    images += [(7, camera, "science", _science(), _MARKER) for camera in ("b1", "n1", "r2")]
    tables = _tables(*images)
    for camera in ("b1", "n1", "r2"):
        tables = _marked(tables, camera)
    visit = visitTable(imageTable(tables)).set_index("visit").loc[7]
    assert visit["kind"] == "science" and visit["status"] == REDUCE_FAILED
    # Negative control: the marked detectors alone give no kind, which is why the judged one decides.
    onlyMarked = _marked(_tables((8, "b1", "science", _science(), _MARKER)), "b1")
    assert visitTable(imageTable(onlyMarked)).set_index("visit").loc[8, "kind"] != "science"


def testTheNightPageSpellsOutAMarkedDetector():
    assert _flaggedText("b1 R r1 W") == f"b1 {REDUCE_FAILED}, r1 WARN"
    # Negative control: the bare letter is not what a reader sees.
    assert "b1 R," not in _flaggedText("b1 R r1 W")


def testTheReasonReachesThePerVisitTables():
    # Regression (review finding): visitTable's bad filter must include REDUCE FAILED, or the returnCode
    # reason is blank in every table row (it only survived on the visit page before).
    tables = _tables((1, "r1", "science", _science(), {"gate": _FAILED}))
    vrow = visitTable(imageTable(tables)).set_index("visit").loc[1]
    assert "reduceExposure failed (returnCode 1: FAILED)" in vrow["why"]
    assert vrow["flagged"] == "r1 R"
    # It reaches the run report's "Visits that do not pass" table, not just the visit page.
    page = buildReport(tables, info=_info([1], ["2026-11-04 22:00"])).html
    assert "reduceExposure failed (returnCode 1: FAILED)" in page
    assert "r1 REDUCE FAILED" in page  # flaggedDetectors expands the R letter


def testTheClockKnowsTheReduceFailedLetter():
    # Regression (review finding): the clock derives each visit's verdict from the per-detector letters;
    # a REDUCE FAILED detector is the letter R. Without R in the clock's maps / CSS the square rendered
    # "undefined", uncoloured.
    tables = _tables((1, "r1", "science", _science(), {"gate": _FAILED}))
    page = buildReport(tables, info=_info([1], ["2026-11-04 22:00"])).html
    data = json.loads(re.search(r"const DATA = (\[.*?\]);\n", page).group(1))
    # detectorsStatus (DATA idx 10) encodes the REDUCE FAILED detector as the letter R.
    assert data[0][10] == "r1R"
    # The inlined clock script resolves R to a verdict and a class; the CSS colours the square.
    assert 'R: "REDUCE FAILED"' in page and "R: 4" in page
    assert ".sq.redfail" in page
    # Negative control: R outranks F in the clock too, so a mixed visit does not read as a plain FAIL.
    assert re.search(r"RANK = \{[^}]*F: 3, R: 4", page)
