"""The run report's section on the ``fiberProfiles`` calibration in use.

Every exposure of a run is extracted with the profiles of one ``fiberProfiles`` calibration. Which one
comes from the Butler: the calibration the collection resolves for the run's latest visit, per detector
(a lookup the server passes in; without ``--butler`` there is no section). What it measures comes from
qadb, where drp_qa's ``drpQa.py calib fiberProfiles`` loaded it when the calibration was built, under the
collection it was measured into. This module reads the latest measurement of each calibration in use
(`readInUse`) and renders the section (`renderProfiles`): drp_qa's
`pfs.drp.qa.plotting.fiberProfiles.plotWingExcess`, every fiber's wing light above its slit neighbors,
one panel per arm, with a link to the full report on the calibration; and it names every detector whose
calibration in use was never measured.

The figure is a PNG embedded in the page, so the page still fetches nothing. The limit drawn is drp_qa's
(`pfs.drp.qa.metrics.fiberProfiles.WING_EXCESS_LIMIT`); nothing is judged here.
"""

import base64
import html
import io
from collections import OrderedDict
from typing import Any
from urllib.parse import urlencode

import pandas as pd

__all__ = ["readInUse", "renderProfiles", "wingExcessPng"]

#: What identifies a detector's calibration in use: the Butler RUN it is read from.
_CALIBRATION = ["arm", "spectrograph", "calibRun"]

_IN_USE_SQL = "SELECT * FROM fiber_profiles_qa_fiber WHERE calib_run = ANY(:runs)"

#: Detector order: arms as the figure's panels, then spectrograph.
_ARMS = ("b", "r", "n", "m")

#: Dots per inch of the figure: 12 in wide, so about 1150 px.
_DPI = 96

#: The figures drawn last, by the content of their fibers: a page is built again on every new visit, and the
#: calibration changes once a run.
_CACHE: OrderedDict[tuple, bytes] = OrderedDict()
_CACHE_SIZE = 4


def readInUse(qadb: Any, calibrations: pd.DataFrame) -> pd.DataFrame:
    """Read from qadb the latest measurement of each detector's calibration in use.

    Parameters
    ----------
    qadb : `pfs.utils.database.qadb.QaDB`
        The qadb, read-only.
    calibrations : `pandas.DataFrame`
        The calibrations in use, per detector: ``arm``, ``spectrograph`` and ``calibRun`` (the Butler RUN
        the calibration is read from).

    Returns
    -------
    `pandas.DataFrame`
        `pfs.drp.qa.qadb.tables.profileFiberFrame` rows of those calibrations, with ``collection``, the
        collection they were measured into. A calibration measured into several collections has the rows
        of the one loaded last. No rows for a calibration that was never measured.
    """
    from pfs.drp.qa.qadb.tables import PROFILE_FIBER_COLUMNS, profileFiberFrame

    runs = sorted({str(run) for run in calibrations.get("calibRun", []) if str(run)})
    if not runs:
        return profileFiberFrame(pd.DataFrame(columns=list(PROFILE_FIBER_COLUMNS))).assign(collection="")
    rows = qadb.query_dataframe(_IN_USE_SQL, params={"runs": runs})
    fibers = profileFiberFrame(rows).assign(
        collection=rows["collection_name"].astype(str).to_numpy(),
        _loaded=pd.to_numeric(rows["processing_id"], errors="coerce").fillna(-1).to_numpy(),
    )
    wanted = calibrations[_CALIBRATION].drop_duplicates().astype({"spectrograph": "int64"})
    wanted = wanted.assign(arm=wanted["arm"].astype(str), calibRun=wanted["calibRun"].astype(str))
    fibers = fibers.merge(wanted, on=_CALIBRATION, how="inner")
    if fibers.empty:
        return fibers.drop(columns="_loaded")
    # One measurement per detector: the collection loaded last.
    last = fibers.groupby(["arm", "spectrograph", "collection"], as_index=False)["_loaded"].max()
    last = last.sort_values("_loaded", kind="stable").drop_duplicates(["arm", "spectrograph"], keep="last")
    kept = fibers.merge(last[["arm", "spectrograph", "collection"]], on=["arm", "spectrograph", "collection"])
    return kept.drop(columns="_loaded").reset_index(drop=True)


def _signature(fibers: pd.DataFrame | None) -> tuple:
    """Return what tells one set of fibers from another, for the figure cache."""
    if fibers is None or fibers.empty:
        return ()
    drawn = fibers[["arm", "fiberId", "wingExcess", "replaced"]]
    return (len(drawn), int(pd.util.hash_pandas_object(drawn, index=False).sum()))


def wingExcessPng(fibers: pd.DataFrame, previous: pd.DataFrame | None = None) -> bytes:
    """Return drp_qa's wing-excess figure of some calibrations' fibers as PNG bytes.

    Parameters
    ----------
    fibers : `pandas.DataFrame`
        The fibers of the calibrations in use: ``arm``, ``fiberId``, ``wingExcess`` and ``replaced``.
    previous : `pandas.DataFrame`, optional
        The same of the calibrations before them: their fibers over the limit are ringed.

    Returns
    -------
    `bytes`
        The PNG. The same fibers give the cached figure.
    """
    key = (_signature(fibers), _signature(previous))
    if key in _CACHE:
        _CACHE.move_to_end(key)
        return _CACHE[key]
    # Imported here, not at module scope: matplotlib is needed only when a figure is drawn. The lock is the
    # one every figure of the server is drawn under: matplotlib is not thread-safe.
    from pfs.drp.qa.plotting.fiberProfiles import plotWingExcess
    from pfs.qa.dashboard.visitResiduals import _RENDER_LOCK

    buffer = io.BytesIO()
    with _RENDER_LOCK:
        fig = plotWingExcess(fibers, previous, previousLabel="the calibration before")
        fig.savefig(buffer, format="png", dpi=_DPI)
    _CACHE[key] = buffer.getvalue()
    while len(_CACHE) > _CACHE_SIZE:
        _CACHE.popitem(last=False)
    return _CACHE[key]


def _detectors(rows: pd.DataFrame) -> str:
    """Return the detectors of some rows as text: ``b1 b2 r1``."""
    return " ".join(f"{arm}{sp}" for arm, sp in zip(rows["arm"], rows["spectrograph"], strict=True))


def _order(rows: pd.DataFrame) -> pd.DataFrame:
    """Return rows in detector order: arms as the figure's panels, then spectrograph."""
    arm = rows["arm"].astype(str).map({name: index for index, name in enumerate(_ARMS)}).fillna(len(_ARMS))
    return rows.assign(_arm=arm).sort_values(["_arm", "spectrograph"], kind="stable").drop(columns="_arm")


def _calibrationList(calibrations: pd.DataFrame, fibers: pd.DataFrame) -> str:
    """Return the calibrations in use as list items: the Butler RUN, its detectors, and where it was measured."""
    measured = fibers.drop_duplicates(["arm", "spectrograph"])[["arm", "spectrograph", "collection"]]
    table = _order(calibrations[_CALIBRATION].drop_duplicates()).merge(
        measured, on=["arm", "spectrograph"], how="left"
    )
    items = []
    for run, rows in table.groupby("calibRun", sort=False):
        parts = []
        for collection, group in rows[rows["collection"].notna()].groupby("collection", sort=False):
            link = f"/profiles?{urlencode({'collection': collection})}"
            parts.append(
                f'{html.escape(_detectors(group))}, measured into <a href="{html.escape(link)}">'
                f"<code>{html.escape(str(collection))}</code></a>"
            )
        missing = rows[rows["collection"].isna()]
        if len(missing):
            parts.append(f"<strong>not measured: {html.escape(_detectors(missing))}</strong>")
        items.append(f"<li><code>{html.escape(str(run) or 'unknown RUN')}</code>: {'; '.join(parts)}</li>")
    return "\n".join(items)


def renderProfiles(calibrations: pd.DataFrame, fibers: pd.DataFrame) -> str:
    """Return the section on the fiber profiles in use, or ``""`` when the Butler resolves none.

    Parameters
    ----------
    calibrations : `pandas.DataFrame`
        The calibrations in use, per detector: ``arm``, ``spectrograph`` and ``calibRun``.
    fibers : `pandas.DataFrame`
        `readInUse` of them.

    Returns
    -------
    `str`
        A collapsible block: what the figure shows, the calibrations in use with the collection each was
        measured into (a link to the full report on it) and the detectors whose calibration was never
        measured, and the figure. The heading counts the measured profiles and the copies over the
        limit, and the detectors not measured.
    """
    from pfs.drp.qa.metrics.fiberProfiles import WING_EXCESS_LIMIT

    if calibrations.empty:
        return ""
    detectors = calibrations.drop_duplicates(["arm", "spectrograph"])
    held = fibers.drop_duplicates(["arm", "spectrograph"]) if len(fibers) else fibers
    unmeasured = len(detectors) - len(held)
    over = fibers["wingExcess"] > WING_EXCESS_LIMIT
    copies = fibers["replaced"].astype(bool)
    measured, copied = int((over & ~copies).sum()), int((over & copies).sum())
    counts = f"{measured} measured profiles and {copied} copies over {WING_EXCESS_LIMIT:g}"
    if unmeasured:
        counts = (
            f"{unmeasured} of {len(detectors)} detectors not measured"
            if fibers.empty
            else f"{counts}; {unmeasured} of {len(detectors)} detectors not measured"
        )
    figure = ""
    if len(fibers):
        png = base64.b64encode(wingExcessPng(fibers)).decode("ascii")
        alt = (
            f"Wing light above the neighboring fibers along the slits, one panel per arm: {measured} measured "
            f"profiles and {copied} copies over {WING_EXCESS_LIMIT:g}."
        )
        figure = (
            f'    <figure class="panel"><img alt="{html.escape(alt)}"'
            f' style="display:block;width:100%;height:auto" src="data:image/png;base64,{png}"></figure>\n'
        )
    never = (
        " A calibration that is in use and was never measured has no figure: measure it with"
        " <code>drpQa.py calib fiberProfiles measure</code>."
        if unmeasured
        else ""
    )
    return (
        '  <details class="block" id="fiber-profiles">\n'
        "    <summary><h2>Fiber profiles in use: wing light along the slits</h2>"
        f'<span class="sub" data-over-measured="{measured}" data-over-copies="{copied}"'
        f' data-unmeasured="{unmeasured}">{counts}</span></summary>\n'
        "    <p>Every exposure is extracted with the profiles of the <code>fiberProfiles</code> calibration,"
        " so a profile that carries another fiber's light biases that fiber's spectrum all run. The"
        " calibration in use is the one the collection resolves for the latest visit; it was measured when"
        " it was built, and each link below opens the full report on it. Each point is one fiber: its wing"
        " fraction (the share of its profile's light 4 px or more from the center) minus the median of the"
        f" measured fibers beside it on the slit. A fiber standing above the line at {WING_EXCESS_LIMIT:g}"
        " has that much more of its light in the wings than its neighbors. A copy is a profile the build"
        " filled in with the mean of nearby fibers' profiles, not a measurement: it clears when the fibers"
        f" it was made from do.{never}</p>\n"
        f"    <ul class='setnotes'>\n{_calibrationList(calibrations, fibers)}\n    </ul>\n"
        f"{figure}"
        "  </details>"
    )
