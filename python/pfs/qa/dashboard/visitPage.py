"""The per-visit page: one visit over all its detectors (``/visit/<n>``).

Built from the dashboard's cached store, so it reads no database of its own: the
store already holds every visit's rows. It judges nothing — each detector's
verdict and reason are its ``qa_gate`` row, and the metric values are as the QA
tasks stored them. The grid shows the stored values coloured by the gate's
verdict and the gate's reason beside each flagged detector, rather than
re-deriving limits from the current registry (which may differ from the one a
visit was judged with).

The page shows the header, the per-detector verdicts, a metric grid and the
sky-line residual by species, and — when served with the Butler — each
detector's detector-map line-residual and extraction-QA plots.
"""

import html
from datetime import datetime
from typing import Any

import pandas as pd

from pfs.qa.dashboard.live import HST
from pfs.qa.dashboard.runReport import (
    ARMS,
    NO_RESULT,
    REDUCE_FAILED,
    SPECIES_LABEL,
    _calibrationOffsets,
    _fontFaces,
    _theme,
    kmsPerPixel,
    measure,
    visitTable,
)

__all__ = ["buildVisitPage"]

#: Each status's CSS class, as on the night page.
_CLASS = {
    "PASS": "pass",
    "WARN": "warn",
    "FAIL": "fail",
    "UNKNOWN": "unknown",
    REDUCE_FAILED: "redfail",
    NO_RESULT: "none",
    "AWAITING": "awaiting",
}

#: The metric grid's rows: label, the column in the per-camera table, and how to format a value.
_GRID = [
    ("medFWHM (px)", "medFwhm", "{:.2f}"),
    ("lines / fiber", "linesPerFiber", "{:.1f}"),
    ("flagged (%)", "pctFlagged", "{:.1f}"),
    ("trace centre Δx (px)", "medDxCenter", "{:+.3f}"),
    ("x offset from calib (px)", "xOffset", "{:+.3f}"),
    ("y offset from calib (px)", "yOffset", "{:+.3f}"),
    ("sky residual (km/s)", "kms", "{:+.2f}"),
]


def _chip(status: str, extra: str = "") -> str:
    return f"<span class='chip {extra}{_CLASS.get(status, 'unknown')}'>{status}</span>"


def _cameraKey(camera: str) -> tuple[int, int]:
    """Sort key for a camera name (``r3``): by arm in ``brnm`` order, then spectrograph."""
    arm = camera[0]
    return (ARMS.find(arm) if arm in ARMS else len(ARMS), int(camera[1:] or 0))


def _page(title: str, body: str) -> str:
    """Wrap a body in the stand-alone document skeleton with the shared theme (light)."""
    theme = _theme().replace("{{FONT_FACES}}", _fontFaces())
    return (
        '<!doctype html>\n<html lang="en" data-theme="light">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{html.escape(title)}</title>\n<style>\n{theme}"
        # The title carries the visit's identifying facts, so let the header use the full content
        # width (the shared theme caps it at a 68ch reading column, which wraps the longer title).
        "  header { max-width: none; }\n"
        "  .verdict { font-size: 1.05rem; padding: 2px 12px; }\n"
        "  td.cam, th.cam { text-align: center; }\n"
        "  thead th.camhead { text-align: center; }\n"
        "  thead th.camhead .chip { display: block; margin-top: 3px; }\n"
        "  nav.visitnav { display: flex; justify-content: space-between; gap: 12px;"
        " margin: 0 0 14px; font-size: 0.95rem; }\n"
        "  nav.visitnav .nolink { color: var(--fg-3); }\n"
        # The reduction-failed banner: a red-edged block so a failed reduction reads as an error at a glance.
        "  section.block.error { border-left: 4px solid var(--fail); padding-left: 14px; }\n"
        "  section.block.error h2 { color: var(--fail); margin-top: 0; }\n"
        "  section.block.error code { background: var(--fail-bg); color: var(--fail);"
        " padding: 1px 6px; border-radius: 4px; }\n"
        # The residual plots: each a full-width figure (the drawing is wide, two rows by three columns),
        # the image scaling to the column so it reads on a phone too.
        "  .residuals, .extraction { display: flex; flex-direction: column; gap: 20px; }\n"
        "  .residuals figure, .extraction figure { margin: 0; scroll-margin-top: 12px; }\n"
        "  .residuals figcaption, .extraction figcaption { font-weight: 600; margin: 0 0 4px; }\n"
        "  .extraction figcaption .pdf { font-weight: 400; font-size: 0.85rem; margin-left: 8px; }\n"
        # A 15:8 box (the figure's own shape) reserves the image's height before it loads, so a lazily
        # fetched plot does not shift the page; a spinner sits in the box until the opaque PNG covers it.
        "  .residuals .imgwrap, .extraction .imgwrap { position: relative; overflow: hidden; cursor: zoom-in;"
        " border: 1px solid var(--rule); border-radius: 4px; background: var(--surface); }\n"
        # The box reserves the image's height before it loads, so a lazily fetched plot does not shift the
        # page: a 15:8 box for the wide residual drawing, a 3:2 box for the square-ish extraction summary.
        "  .residuals .imgwrap { aspect-ratio: 15 / 8; }\n"
        "  .extraction .imgwrap { aspect-ratio: 3 / 2; }\n"
        "  .residuals .imgwrap::before, .extraction .imgwrap::before { content: ''; position: absolute;"
        " top: 50%; left: 50%; width: 34px;"
        " height: 34px; margin: -17px 0 0 -17px; border: 3px solid var(--rule); border-top-color: var(--fg-3);"
        " border-radius: 50%; animation: residual-spin 0.8s linear infinite; }\n"
        "  .residuals .imgwrap img, .extraction .imgwrap img { display: block; width: 100%; height: 100%;"
        " object-fit: contain; position: relative; z-index: 1; }\n"
        "  @keyframes residual-spin { to { transform: rotate(360deg); } }\n"
        "  @media (prefers-reduced-motion: reduce) { .residuals .imgwrap::before,"
        " .extraction .imgwrap::before { animation: none; } }\n"
        # Click a plot to enlarge it: a full-screen overlay, filled from the already-loaded image (no refetch).
        "  #lightbox { position: fixed; inset: 0; z-index: 50; display: flex; align-items: center;"
        " justify-content: center; padding: 20px; background: rgba(0, 0, 0, 0.85); cursor: zoom-out; }\n"
        "  #lightbox[hidden] { display: none; }\n"
        "  #lightbox img { max-width: 100%; max-height: 100%; object-fit: contain; }\n"
        "</style>\n</head>\n<body>\n<main>\n"
        f"{body}\n</main>\n</body>\n</html>\n"
    )


def _header(visit: int, vrow: pd.Series | None, info: pd.Series | None) -> str:
    """Return the page header: the visit and its identifying facts as the title, the sequence, and the verdict.

    The title carries the visit number and what identifies it — when it was taken, the exposure,
    the type and the arms — rather than relegating them to a byline under a bare "Visit N".
    """
    bits = []
    if vrow is not None:
        if vrow.get("hst"):
            bits.append(f"{html.escape(str(vrow['hst']))} HST")
        if not pd.isna(vrow.get("exptime")):
            bits.append(f"{round(float(vrow['exptime']))} s")
        if vrow.get("label"):
            bits.append(html.escape(str(vrow["label"])))
        if vrow.get("arms"):
            bits.append(f"arms {vrow['arms']}")
    elif info is not None:
        if not pd.isna(info.get("time")):
            bits.append(f"{pd.to_datetime(info['time']):%Y-%m-%d %H:%M} HST")
        if isinstance(info.get("cameras"), str):
            bits.append(html.escape(info["cameras"]))
    meta = []
    if info is not None:
        name = info.get("sequenceName") or info.get("sequenceType")
        ended = info.get("sequenceEnd")
        if isinstance(name, str) and name:
            sequence = f"Sequence: {html.escape(name)}"
            if isinstance(ended, str) and ended:
                sequence += f" ({html.escape(ended)})"
            meta.append(sequence)
    # The design name (the full opdb name; the dashboard is internal). From the visit row, else the info.
    design = (vrow.get("design") if vrow is not None else None) or (
        info.get("design") if info is not None else None
    )
    if isinstance(design, str) and design:
        meta.append(f"Design: {html.escape(design)}")
    verdict = ""
    if vrow is not None and vrow.get("status"):
        verdict = (
            f"<span class='chip verdict {_CLASS.get(vrow['status'], 'unknown')}'>{vrow['status']}</span>"
        )
    title = " · ".join([f"Visit {visit}", *bits])
    return (
        f"<header>\n<h1>{title}</h1>\n"
        + (f"<p class='meta'>{' · '.join(meta)}</p>\n" if meta else "")
        + (f"<p>{verdict}</p>\n" if verdict else "")
        + "</header>"
    )


def _links(residuals: bool = False, extraction: bool = False) -> str:
    # List what is not shown; extraction first, so the residual-only phrasing is unchanged.
    notShown = []
    if not extraction:
        notShown.append("the extraction-QA plots")
    if not residuals:
        notShown.append("the line-residual plots")
    tail = f" {' and '.join(notShown)} are not yet shown (served with the Butler)." if notShown else ""
    return (
        "<section class='text notes'><p class='meta'>Back to the "
        "<a href='/'>night page</a> or the <a href='/run'>run report</a>. "
        "Every verdict here is the gate's, read back from qadb; this page judges nothing."
        f"{tail}</p></section>"
    )


#: The inline script that enlarges a residual plot on click: a full-screen overlay filled from the
#: already-loaded image (its own ``src``), so no image is fetched twice. Closed by a click or Escape.
_LIGHTBOX_SCRIPT = (
    "<script>\n"
    "(function () {\n"
    "  var box = document.getElementById('lightbox'), big = box.querySelector('img');\n"
    "  document.querySelectorAll('.residuals .imgwrap img, .extraction .imgwrap img').forEach(function (img) {\n"
    "    img.addEventListener('click', function () {\n"
    "      big.src = img.currentSrc || img.src; big.alt = img.alt; box.hidden = false;\n"
    "    });\n"
    "  });\n"
    "  function close() { box.hidden = true; big.removeAttribute('src'); }\n"
    "  box.addEventListener('click', close);\n"
    "  document.addEventListener('keydown', function (e) { if (e.key === 'Escape') close(); });\n"
    "})();\n"
    "</script>"
)


def _residualSection(perCam: pd.DataFrame, visit: int) -> str:
    """Return the per-detector detector-map residual plots, in detector order.

    One ``<img>`` per detector, served by the dashboard at ``/visit/<n>/residual/<camera>.png`` and
    drawn on demand from the stored per-line data: the page carries no plot data itself, so it stays
    small and the browser pulls the images lazily and in parallel. Each figure has an ``id`` the
    Detectors table links to, and a click enlarges it (`_LIGHTBOX_SCRIPT`). ``perCam`` is already in
    detector order (``_cameraKey``).
    """
    figures = []
    for row in perCam.itertuples():
        figures.append(
            f"<figure id='resid-{row.camera}'><figcaption>{row.camera} {_chip(row.status)}</figcaption>"
            f"<div class='imgwrap'><img loading='lazy' src='/visit/{int(visit)}/residual/{row.camera}.png' "
            f"alt='DetectorMap line residuals for {row.camera}, visit {int(visit)}'></div></figure>"
        )
    return (
        "<section class='block'><h2>DetectorMap line residuals</h2>"
        "<p>Per detector, the line residuals against the calibration (drift) and against the visit's own "
        "adjusted detectorMap (scatter), drawn from the stored per-line data. Δx is in pixels (left two "
        "columns, per fiber); Δy in km/s where the collection stored it (lamp and sky lines, per wavelength); "
        "the dashed bands are the gate's warn/fail limits in force now. Click a plot to enlarge it.</p>"
        f"<div class='residuals'>\n{chr(10).join(figures)}\n</div></section>"
    )


def _extractionSection(perCam: pd.DataFrame, visit: int) -> str:
    """Return the per-detector extraction-QA summary plots, in detector order.

    One ``<img>`` per detector, served at ``/visit/<n>/extraction/<camera>.png`` and drawn on demand from
    the stored ``extQaImage_pickle`` (`ExtractionImages`); beside each, a link to the task's ``extQaImage``
    detail PDF (the 2-D image pages, which cannot be redrawn from the pickle). Extraction QA is not gated,
    so there is no verdict chip. ``perCam`` is already in detector order (``_cameraKey``).
    """
    figures = []
    for row in perCam.itertuples():
        figures.append(
            f"<figure id='extract-{row.camera}'><figcaption>{row.camera}"
            f" <a class='pdf' href='/visit/{int(visit)}/extraction/{row.camera}.pdf'>detail (PDF)</a>"
            "</figcaption>"
            f"<div class='imgwrap'><img loading='lazy' src='/visit/{int(visit)}/extraction/{row.camera}.png' "
            f"alt='Extraction QA summary for {row.camera}, visit {int(visit)}'></div></figure>"
        )
    return (
        "<section class='block'><h2>Extraction QA</h2>"
        "<p>Per detector, the fiber-extraction residual summary from the stored per-fiber statistics: the "
        "chi of (image − reconstruction) / √variance — its median, spread and value at the profile peak — "
        "and the residual fraction, per GOOD fiber against fiberId, coloured by mean extracted flux. "
        "Extraction QA carries no gate verdict. The ‘detail (PDF)’ link opens the task's full image pages "
        "(2-D calexp, residual and chi images). Click a plot to enlarge it.</p>"
        f"<div class='extraction'>\n{chr(10).join(figures)}\n</div></section>"
    )


def _lightbox() -> str:
    """Return the shared click-to-enlarge overlay and its script, added once for either plot section."""
    return f"<div id='lightbox' hidden><img alt=''></div>\n{_LIGHTBOX_SCRIPT}"


def _nav(visit: int, night: str = "") -> str:
    """Navigation row: the previous visit left, the run report and night links centre, the next visit right.

    The centre links to the run report, the current (live) night page, and — when the visit's own night
    (HST evening date) is known — that night's page (``/night/<date>``), so a visit taken on a past night
    links to its own night, not only to the current one.

    The previous/next links are deliberately dumb: the neighbours are ``visit - 1``
    and ``visit + 1`` with no check that either exists, so a gap in the numbering
    lands on a no-result page. The previous link is dropped below visit 1 so it never
    points at visit 0.
    """
    prev = (
        f"<a href='/visit/{visit - 1}' rel='prev'>&larr; Visit {visit - 1}</a>"
        if visit > 1
        else "<span class='nolink'>&larr; Visit</span>"
    )
    links = ["<a href='/run'>Run report</a>", "<a href='/'>Current night</a>"]
    if isinstance(night, str) and len(night) == 10 and night[4] == "-":
        links.append(f"<a href='/night/{night}'>{night}</a>")
    middle = f"<span class='mid'>{' · '.join(links)}</span>"
    nxt = f"<a href='/visit/{visit + 1}' rel='next'>Visit {visit + 1} &rarr;</a>"
    return f"<nav class='visitnav'>{prev}{middle}{nxt}</nav>"


def _reduceFailedBanner(perCam: pd.DataFrame) -> str:
    """Return the reduction-failed error banner for a visit with detectors marked REDUCE FAILED.

    When every detector is marked it stands in place of the (empty) metric grid and plot sections, so the
    page says plainly why there is nothing to measure. When only some are, it names them, and the sections
    below show the detectors that were judged. The detector table lists each verdict and reason either way.
    """
    failed = perCam[perCam["status"] == REDUCE_FAILED]
    cameras = [str(camera) for camera in failed["camera"]]
    reasons = [str(reason) for reason in failed["reason"].dropna().unique() if str(reason)]
    detail = f" The reduction reported: <code>{html.escape(reasons[0])}</code>." if reasons else ""
    if len(failed) == len(perCam):
        text = (
            "reduceExposure failed for this visit and left nothing to judge — there are no measurements "
            "or plots below. Every detector is marked REDUCE FAILED."
        )
    else:
        text = (
            f"reduceExposure failed for this visit. {len(failed)} of {len(perCam)} detectors "
            f"({html.escape(', '.join(cameras))}) are marked REDUCE FAILED and have no measurements; the "
            "others are shown below."
        )
    return (
        f"<section class='block error' data-reduce-failed='{html.escape(' '.join(cameras))}'>"
        "<h2>Reduction failed</h2>"
        f"<p>{text}{detail}</p>"
        "</section>"
    )


def _detectorTable(perCam: pd.DataFrame, residuals: bool = False) -> str:
    """Return the per-detector verdicts and the gate's reason.

    With ``residuals``, each detector name links to its residual plot below (``#resid-<camera>``), so the
    table at the top of the page is also the way to jump to a detector's plot.
    """
    rows = []
    for row in perCam.itertuples():
        reason = html.escape(row.reason) if isinstance(row.reason, str) and row.reason else ""
        # A detector marked REDUCE FAILED has no residual plot to link to.
        linked = residuals and row.status != REDUCE_FAILED
        name = f"<a href='#resid-{row.camera}'>{row.camera}</a>" if linked else row.camera
        rows.append(
            f"<tr><th scope='row'>{name}</th><td class='l'>{_chip(row.status)}</td>"
            f"<td class='l'>{html.escape(str(row.frameType)) if isinstance(row.frameType, str) else '–'}</td>"
            f"<td class='l why'>{reason or '–'}</td></tr>"
        )
    which = "judged detector" if (perCam["status"] == REDUCE_FAILED).any() else "detector"
    jump = f" Each {which} links to its residual plot below." if residuals else ""
    return (
        "<section class='block'><h2>Detectors</h2>"
        f"<p>Each detector's verdict and the gate's reason, as stored in qadb.{jump}</p>"
        "<div class='tablewrap'><table><thead><tr><th scope='col' class='l'>Detector</th>"
        "<th scope='col' class='l'>Verdict</th><th scope='col' class='l'>Frame type</th>"
        "<th scope='col' class='l'>Reason</th></tr></thead><tbody>\n"
        + "\n".join(rows)
        + "\n</tbody></table></div></section>"
    )


def _grid(perCam: pd.DataFrame) -> str:
    """Return the metric × camera grid: stored values per detector, columns coloured by verdict."""
    cameras = sorted(perCam["camera"], key=_cameraKey)
    byCam = perCam.set_index("camera")
    head = "".join(
        f"<th scope='col' class='camhead'>{camera}{_chip(byCam.loc[camera, 'status'])}</th>"
        for camera in cameras
    )
    body = []
    for label, column, fmt in _GRID:
        if column not in perCam.columns or perCam[column].isna().all():
            continue
        cells = []
        for camera in cameras:
            value = byCam.loc[camera, column]
            cells.append(f"<td class='cam'>{fmt.format(value) if pd.notna(value) else '–'}</td>")
        body.append(f"<tr><th scope='row' class='l'>{label}</th>{''.join(cells)}</tr>")
    if not body:
        return ""
    return (
        "<section class='block'><h2>Measurements by detector</h2>"
        "<p>The values the QA stored for this visit, as measured; each column is coloured by the detector's "
        "verdict. The limits that decided a flag are in the detector's reason above (a visit may have been "
        "judged with a different threshold set than the one in force now).</p>"
        f"<div class='tablewrap'><table><thead><tr><th scope='col' class='l'>Metric</th>{head}</tr></thead>"
        "<tbody>\n" + "\n".join(body) + "\n</tbody></table></div></section>"
    )


#: How the per-visit page writes each species name.
_SPECIES = {**SPECIES_LABEL, "O2": "O₂", "NaI": "Na I", "NeI": "Ne I", "ArI": "Ar I", "KrI": "Kr I"}


def _speciesSection(tables: Any, cameras: Any) -> str:
    """Return the held-back sky-line residual after the visit's adjustment, per detector and species (km/s).

    Only for ``cameras``, the judged detectors: one marked REDUCE FAILED can still hold numbers from an
    earlier reduction, which are not this visit's result.
    """
    offsets = _calibrationOffsets(tables)
    if offsets.empty:
        return ""
    held = offsets[
        (offsets["reference"] == "visit")
        & (offsets["statusType"] == "RESERVED")
        & (offsets["metric"] == "medianDeltaY")
        & offsets["camera"].isin(set(cameras))
    ]
    scale = kmsPerPixel().rename(columns={"species": "description"})[["camera", "description", "kmsPerPixel"]]
    km = held.merge(scale, on=["camera", "description"])
    if km.empty:
        return ""
    km = km.assign(kms=km["value"] * km["kmsPerPixel"])
    cameras = sorted(km["camera"].unique(), key=_cameraKey)
    species = sorted(km["description"].unique())
    pivot = km.pivot_table(index="camera", columns="description", values="kms", aggfunc="first")
    head = "".join(f"<th scope='col' class='cam'>{_SPECIES.get(s, s)}</th>" for s in species)
    rows = []
    for camera in cameras:
        cells = []
        for name in species:
            value = pivot.loc[camera, name] if (camera in pivot.index and name in pivot.columns) else None
            cells.append(f"<td class='cam'>{f'{value:+.2f}' if pd.notna(value) else '–'}</td>")
        rows.append(f"<tr><th scope='row'>{camera}</th>{''.join(cells)}</tr>")
    return (
        "<section class='block species'><h2>Sky-line residual by species (km/s)</h2>"
        "<p>The held-back sky lines' median residual after the visit's own detectorMap adjustment, per "
        "species, in km/s. The gate judges the arm's best-measured species (OH on r, n and m; [O I] on b); "
        "the others are shown for context.</p>"
        f"<div class='tablewrap'><table><thead><tr><th scope='col' class='l'>Detector</th>{head}</tr></thead>"
        "<tbody>\n" + "\n".join(rows) + "\n</tbody></table></div></section>"
    )


def buildVisitPage(
    tables: Any,
    info: pd.DataFrame | None,
    visit: int,
    now: datetime | None = None,
    residuals: bool = False,
    extraction: bool = False,
) -> str:
    """Return the per-visit page for ``visit`` as one stand-alone HTML document.

    Parameters
    ----------
    tables : mapping
        The store's tables (``iqQaMetrics``, ``dmLineResidualSummary``,
        ``dmLineResidualMetrics``, ``qaGate``), the whole collection or a slice;
        only ``visit``'s rows are used.
    info : `pandas.DataFrame`, optional
        The opdb's visit information (`runReport.readVisitInfo`), for the time,
        exposure, sequence and cameras; None without the opdb.
    visit : `int`
        The visit to show.
    now : `datetime.datetime`, optional
        The time the page was made (HST); unused for now, kept for symmetry.
    residuals : `bool`, optional
        Whether detector-map residual plots are served (`ResidualImages`, the
        live ``--butler`` mode): when so, the page shows an ``<img>`` per detector
        pointing at ``/visit/<n>/residual/<camera>.png``. Off by default, so a
        snapshot or a server without the Butler shows no plot.
    extraction : `bool`, optional
        Whether extraction-QA plots are served (`ExtractionImages`, the live
        ``--butler`` mode): when so, the page shows an ``<img>`` per detector
        pointing at ``/visit/<n>/extraction/<camera>.png``, with a link to the
        detector's detail PDF. Off by default.
    """
    now = datetime.now(HST) if now is None else now
    # Normalise to the tables `measure` needs, so a slice missing one (before the first read) still renders.
    tables = {
        name: tables.get(name, pd.DataFrame())
        for name in ("iqQaMetrics", "dmLineResidualSummary", "dmLineResidualMetrics", "qaGate")
    }
    # Scope to the visit, so the whole-collection tables (an offline render) give one visit's page.
    tables = {
        name: (frame[frame["visit"] == int(visit)] if "visit" in frame.columns else frame)
        for name, frame in tables.items()
    }
    images = measure(tables)
    images = images[images["visit"] == int(visit)]
    infoRow = None
    if info is not None and "visit" in info.columns:
        match = info[info["visit"] == int(visit)]
        infoRow = match.iloc[0] if len(match) else None

    if images.empty:
        # No QA rows: an engineering or not-yet-reduced visit. Show what the opdb knows.
        note = (
            "<section class='block'><p>No QA result for this visit: it has not been reduced, or the "
            "reduction stored nothing. The night page shows it as awaiting QA.</p></section>"
        )
        night = ""
        if infoRow is not None and not pd.isna(infoRow.get("time")):
            night = (pd.to_datetime(infoRow["time"]) - pd.Timedelta(hours=12)).strftime("%Y-%m-%d")
        body = (
            _nav(int(visit), night)
            + "\n"
            + _header(int(visit), None, infoRow)
            + "\n"
            + note
            + "\n"
            + _links(residuals, extraction)
        )
        return _page(f"Visit {visit}", body)

    infoForTable = info[info["visit"] == int(visit)] if infoRow is not None else None
    vrow = visitTable(images, infoForTable).iloc[0]

    iq = tables["iqQaMetrics"].copy()
    iq = iq[iq["visit"] == int(visit)]
    iq["camera"] = iq["arm"].astype(str) + iq["spectrograph"].astype(str)
    keep = [c for c in ("medFwhm", "linesPerFiber", "pctFlagged", "medDxCenter") if c in iq.columns]
    metrics = iq[["camera", *keep]].drop_duplicates("camera")
    perCam = (
        images[["camera", "status", "frameType", "reason", "xOffset", "yOffset", "kms"]]
        .merge(metrics, on="camera", how="left")
        .sort_values("camera", key=lambda s: s.map(_cameraKey))
        .reset_index(drop=True)
    )

    # A detector marked REDUCE FAILED has nothing to measure or plot. When every detector is, show the error
    # in place of empty metric cells and plot placeholders; when only some are (the reduction failed after
    # part of the visit was reduced), show the error and the judged detectors' sections.
    failed = perCam["status"] == REDUCE_FAILED
    reduceFailed = bool(failed.all())
    judged = perCam[~failed].reset_index(drop=True)
    plots = []
    if not reduceFailed:
        if residuals:
            plots.append(_residualSection(judged, int(visit)))
        if extraction:
            plots.append(_extractionSection(judged, int(visit)))
    body = "\n".join(
        [
            _nav(int(visit), str(vrow.get("night", "") or "")),
            _header(int(visit), vrow, infoRow),
            *([_reduceFailedBanner(perCam)] if failed.any() else []),
            _detectorTable(perCam, residuals and not reduceFailed),
            *([_grid(judged), _speciesSection(tables, judged["camera"])] if not reduceFailed else []),
            *plots,
            *([_lightbox()] if (not reduceFailed and (residuals or extraction)) else []),
            _links(residuals, extraction),
        ]
    )
    title = f"Visit {visit}"
    if vrow is not None and vrow.get("label"):
        title = f"Visit {visit} — {vrow['label']}"
    return _page(title, body)
