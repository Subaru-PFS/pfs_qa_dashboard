"""The run report's section on the ``fiberProfiles`` calibration in use.

Every exposure of a run is extracted with the profiles of one ``fiberProfiles`` calibration. drp_qa's
``fiberProfilesQa`` measures it on each quartz and ``drpQa.py load`` stores the numbers in qadb: the
detector metrics per image, with the calibration they are of, and the per-fiber rows once per calibration.
This module reads them (`readProfiles`), picks the calibration each detector's latest quartz measured and
the one before it in the run (`calibrationsInUse`), and renders the section (`renderProfiles`): drp_qa's
`pfs.drp.qa.plotting.fiberProfiles.plotWingExcess`, every fiber's wing light above its slit neighbors, one
panel per arm, with the fibers that were already over the limit in the calibration before ringed.

The figure is a PNG embedded in the page, so the page still fetches nothing. The limit drawn is drp_qa's
(`pfs.drp.qa.metrics.fiberProfiles.WING_EXCESS_LIMIT`); nothing is judged here.
"""

import base64
import html
import io
from collections import OrderedDict
from typing import Any

import pandas as pd

__all__ = ["calibrationsInUse", "readProfiles", "renderProfiles", "wingExcessPng"]

#: What identifies a detector's calibration.
_CALIBRATION = ["arm", "spectrograph", "calibVisit0", "calibRun"]

#: Detector order: arms as the figure's panels, then spectrograph.
_ARMS = ("b", "r", "n", "m")

#: Dots per inch of the figure: 12 in wide, so about 1150 px.
_DPI = 96

#: The figures drawn last, by the content of their fibers: a page is built again on every new visit, and the
#: calibration changes once a run.
_CACHE: OrderedDict[tuple, bytes] = OrderedDict()
_CACHE_SIZE = 4


def calibrationsInUse(metrics: pd.DataFrame) -> pd.DataFrame:
    """Return each detector's calibration in use, and the one before it in the visits read.

    Parameters
    ----------
    metrics : `pandas.DataFrame`
        `pfs.drp.qa.qadb.reader.readFiberProfiles`: ``visit``, ``arm``, ``spectrograph``, ``calibVisit0``
        and ``calibRun`` of each quartz image measured.

    Returns
    -------
    `pandas.DataFrame`
        ``arm``, ``spectrograph``, ``calibVisit0``, ``calibRun``, ``role`` (``current``: the calibration
        the detector's latest quartz measured; ``previous``: the one its latest quartz with another
        calibration measured), and ``firstVisit``, ``lastVisit`` and ``nVisits`` of the quartzes that
        measured it. One or two rows per detector, in detector order.
    """
    columns = [*_CALIBRATION, "role", "firstVisit", "lastVisit", "nVisits"]
    if metrics.empty:
        return pd.DataFrame(columns=columns)
    images = metrics[["visit", *_CALIBRATION]].drop_duplicates(["visit", "arm", "spectrograph"])
    rows = []
    for (arm, spectrograph), detector in images.groupby(["arm", "spectrograph"], sort=False):
        detector = detector.sort_values("visit", kind="stable")
        keys = list(zip(detector["calibVisit0"], detector["calibRun"], strict=True))
        current = keys[-1]
        earlier = [key for key in keys if key != current]
        for role, key in (("current", current), ("previous", earlier[-1] if earlier else None)):
            if key is None:
                continue
            visits = detector["visit"][[each == key for each in keys]]
            rows.append(
                {
                    "arm": str(arm),
                    "spectrograph": int(spectrograph),
                    "calibVisit0": int(key[0]),
                    "calibRun": str(key[1]),
                    "role": role,
                    "firstVisit": int(visits.min()),
                    "lastVisit": int(visits.max()),
                    "nVisits": len(visits),
                }
            )
    table = pd.DataFrame(rows, columns=columns)
    order = table["arm"].map({arm: index for index, arm in enumerate(_ARMS)}).fillna(len(_ARMS))
    return table.assign(_arm=order).sort_values(["_arm", "spectrograph", "role"]).drop(columns="_arm")


def readProfiles(
    qadb: Any, collection: str, first: int | None = None, last: int | None = None
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Read what the section draws from qadb.

    Parameters
    ----------
    qadb : `pfs.utils.database.qadb.QaDB`
        The qadb, read-only.
    collection : `str`
        The collection, as loaded.
    first, last : `int`, optional
        The visit range, inclusive; every visit by default.

    Returns
    -------
    metrics : `pandas.DataFrame`
        `pfs.drp.qa.qadb.reader.readFiberProfiles` for the visit range.
    fibers : `pandas.DataFrame`
        `pfs.drp.qa.qadb.reader.readProfileFibers` of the calibrations in use and those before them
        (`calibrationsInUse`), as this collection measured them, and of no other the range measured.
    """
    from pfs.drp.qa.qadb.reader import FIRST_VISIT, LAST_VISIT, readFiberProfiles, readProfileFibers

    metrics = readFiberProfiles(qadb, collection, first or FIRST_VISIT, last or LAST_VISIT)
    return metrics, readProfileFibers(qadb, collection, calibrationsInUse(metrics))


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


def _calibrationList(inUse: pd.DataFrame) -> str:
    """Return the calibrations in use as list items: the Butler RUN, its detectors, and the quartzes."""
    items = []
    current = inUse[inUse["role"] == "current"]
    for (run, visit0), rows in current.groupby(["calibRun", "calibVisit0"], sort=False):
        built = f", built from visit {int(visit0)} on" if int(visit0) >= 0 else ""
        first, last, count = (
            int(rows["firstVisit"].min()),
            int(rows["lastVisit"].max()),
            int(rows["nVisits"].max()),
        )
        measured = (
            f'quartz <a href="/visit/{first}">{first}</a>'
            if first == last
            else f'{count} quartzes, <a href="/visit/{first}">{first}</a> to <a href="/visit/{last}">{last}</a>'
        )
        items.append(
            f"<li><code>{html.escape(str(run) or 'unknown RUN')}</code>{built}: {html.escape(_detectors(rows))};"
            f" measured on {measured}</li>"
        )
    return "\n".join(items)


def renderProfiles(metrics: pd.DataFrame, fibers: pd.DataFrame) -> str:
    """Return the section on the fiber profiles in use, or ``""`` when qadb holds none for the visits.

    Parameters
    ----------
    metrics, fibers : `pandas.DataFrame`
        From `readProfiles`.

    Returns
    -------
    `str`
        A collapsible block: what the figure shows, the calibrations in use with the quartzes that
        measured them, and the figure. The heading counts the measured profiles and the copies over
        the limit.
    """
    from pfs.drp.qa.metrics.fiberProfiles import WING_EXCESS_LIMIT

    inUse = calibrationsInUse(metrics)
    if inUse.empty or fibers.empty:
        return ""
    current = fibers.merge(inUse.loc[inUse["role"] == "current", _CALIBRATION], on=_CALIBRATION)
    previous = fibers.merge(inUse.loc[inUse["role"] == "previous", _CALIBRATION], on=_CALIBRATION)
    if current.empty:
        return ""
    over = current["wingExcess"] > WING_EXCESS_LIMIT
    copies = current["replaced"].astype(bool)
    measured, copied = int((over & ~copies).sum()), int((over & copies).sum())
    png = base64.b64encode(wingExcessPng(current, previous if len(previous) else None)).decode("ascii")
    before = (
        " A ring marks a fiber that was already over the limit in the calibration the run used before."
        if len(previous)
        else ""
    )
    alt = (
        f"Wing light above the neighboring fibers along the slits, one panel per arm: {measured} measured "
        f"profiles and {copied} copies over {WING_EXCESS_LIMIT:g}."
    )
    return (
        '  <details class="block" id="fiber-profiles">\n'
        "    <summary><h2>Fiber profiles in use: wing light along the slits</h2>"
        f'<span class="sub" data-over-measured="{measured}" data-over-copies="{copied}">{measured} measured'
        f" profiles and {copied} copies over {WING_EXCESS_LIMIT:g}</span></summary>\n"
        "    <p>Every exposure is extracted with the profiles of the <code>fiberProfiles</code> calibration,"
        " so a profile that carries another fiber's light biases that fiber's spectrum all run. Each point"
        " is one fiber: its wing fraction (the share of its profile's light 4 px or more from the center)"
        " minus the median of the measured fibers beside it on the slit. A fiber standing above the line"
        f" at {WING_EXCESS_LIMIT:g} has that much more of its light in the wings than its neighbors. A copy"
        " is a profile the build filled in with the mean of nearby fibers' profiles, not a measurement: it"
        f" clears when the fibers it was made from do.{before}</p>\n"
        f"    <ul class='setnotes'>\n{_calibrationList(inUse)}\n    </ul>\n"
        f'    <figure class="panel"><img alt="{html.escape(alt)}" style="display:block;width:100%;height:auto"'
        f' src="data:image/png;base64,{png}"></figure>\n'
        "  </details>"
    )
