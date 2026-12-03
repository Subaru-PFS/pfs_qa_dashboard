"""The report on a ``fiberProfiles`` calibration, from what was measured of it when it was built.

A calibration is measured once, before it is certified: ``drpQa.py calib fiberProfiles measure`` runs drp_qa's
``fiberProfilesQa`` on it and loads the numbers into qadb under the collection it was measured into.
This module lists those collections (`listMeasured`, the page at ``/profiles``) and reports on one
(`buildProfilePage`, ``/profiles?collection=...``), optionally against another, the calibration in
force (``&previous=...``).

The text is drp_qa's own report (`pfs.drp.qa.comparison.calibProfiles.buildProfileReport`: what to do
before certifying, the fibers over the limit, the detectors), rendered as HTML, so the dashboard and
``drpQa.py calib fiberProfiles report`` say the same thing. Under it are the figures a person checks, drawn by
drp_qa's `pfs.drp.qa.plotting.fiberProfiles` and fetched by the page as it is scrolled
(`ProfileFigures`): the wing excess along the slits; per arm, a mosaic of drp_stella's per-swath
statistics; per detector, each statistic as a histogram and a map; and, when the dashboard is served with
a Butler, each detector's profile shapes, which are the calibration itself and not in qadb.

Nothing is judged here: the limits are drp_qa's (`pfs.drp.qa.metrics.registry.PROFILE_LIMITS`).
"""

import html
import io
import re
import threading
from collections import OrderedDict
from collections.abc import Callable
from typing import Any
from urllib.parse import urlencode

import pandas as pd

__all__ = [
    "FIGURES",
    "ProfileFigures",
    "buildProfileIndex",
    "buildProfilePage",
    "listMeasured",
    "markdownToHtml",
    "readMeasured",
]

#: What identifies a detector's calibration.
_CALIBRATION = ["arm", "spectrograph", "calibVisit0", "calibRun"]

#: Arms in the order they are shown.
_ARMS = ("b", "r", "n", "m")

#: The figures of a calibration, by the first part of their name: ``wingExcess``, ``mosaic-<arm>``,
#: ``statistics-<detector>`` and ``shapes-<detector>``.
FIGURES = ("wingExcess", "mosaic", "statistics", "shapes")

#: Dots per inch of the figures.
_DPI = 100

_LIST_SQL = (
    "SELECT collection_name AS collection, count(DISTINCT camera_name) AS detectors, count(*) AS profiles,"
    " max(pfs_visit_id) AS visit FROM fiber_profiles_qa_fiber GROUP BY collection_name"
    " ORDER BY max(pfs_visit_id) DESC, collection_name"
)


def listMeasured(qadb: Any) -> pd.DataFrame:
    """Return the collections qadb holds a measured ``fiberProfiles`` calibration for.

    Parameters
    ----------
    qadb : `pfs.utils.database.qadb.QaDB`
        The qadb, read-only.

    Returns
    -------
    `pandas.DataFrame`
        ``collection``, ``detectors`` and ``profiles`` (how many it holds) and ``visit`` (the latest visit
        a calibration was resolved for), the latest first.
    """
    return qadb.query_dataframe(_LIST_SQL)


def readMeasured(qadb: Any, collection: str) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Read a measured calibration from qadb: one calibration per detector.

    Parameters
    ----------
    qadb : `pfs.utils.database.qadb.QaDB`
        The qadb, read-only.
    collection : `str`
        The collection it was measured into, as loaded.

    Returns
    -------
    fibers, metrics : `pandas.DataFrame`
        ``fiberProfilesQaFibers`` and ``fiberProfilesQaMetrics`` as drp_qa's report takes them. A detector
        measured on several visits, or with several calibrations, has the rows of its latest visit.
    """
    from pfs.drp.qa.qadb.reader import FIRST_VISIT, LAST_VISIT, readFiberProfiles, readProfileFibers

    metrics = readFiberProfiles(qadb, collection, FIRST_VISIT, LAST_VISIT)
    if metrics.empty:
        return pd.DataFrame(columns=[*_CALIBRATION, "fiberId"]), metrics
    latest = metrics.sort_values("visit", kind="stable").drop_duplicates(
        ["arm", "spectrograph", "metric"], keep="last"
    )
    calibrations = latest.drop_duplicates(["arm", "spectrograph"])[["visit", *_CALIBRATION]]
    fibers = readProfileFibers(qadb, collection, calibrations)
    return fibers, latest.reset_index(drop=True)


#: The addresses the renderer makes into a link or an image: a path of this site, or a web address. Anything
#: else (``javascript:``, ``data:``) stays text.
_SAFE_URL = re.compile(r"(?:/(?!/)|https?://)[^\s<>\"']*\Z")


def _markup(text: str) -> str:
    """Return a stretch of Markdown outside code spans as HTML: escaped, with bold, images and links."""

    def image(match: re.Match) -> str:
        alt, url = match.group(1), html.unescape(match.group(2))
        if not _SAFE_URL.match(url):
            return match.group(0)
        return f'<img alt="{alt}" src="{html.escape(url)}" loading="lazy">'

    def link(match: re.Match) -> str:
        label, url = match.group(1), html.unescape(match.group(2))
        if not _SAFE_URL.match(url):
            return match.group(0)
        return f'<a href="{html.escape(url)}">{label}</a>'

    # Escaped first, quotes too: what a pattern then takes as an attribute's value cannot close the attribute.
    text = html.escape(text)
    text = re.sub(r"!\[([^\]]*)\]\(([^)\s]+)\)", image, text)
    text = re.sub(r"(?<!!)\[([^\]]+)\]\(([^)\s]+)\)", link, text)
    return re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", text)


def _inline(text: str) -> str:
    """Return one line of Markdown as HTML: escaped, with bold, code, images and links.

    The report's names (collections, RUNs) come from a query string and from qadb, so nothing of the
    line is trusted: a code span is literal text, an attribute's value is escaped, and only a path of
    this site or a web address becomes a link or an image.
    """
    parts = re.split(r"(`[^`]+`)", text)
    return "".join(
        f"<code>{html.escape(part[1:-1])}</code>" if index % 2 else _markup(part)
        for index, part in enumerate(parts)
    )


def markdownToHtml(markdown: str) -> str:
    """Return the Markdown drp_qa's reports are written in as HTML.

    Headings, paragraphs, lists, pipe tables, bold, code, images and links: what
    `pfs.drp.qa.comparison.calibProfiles.buildProfileReport` writes, and no more.
    """
    out: list[str] = []
    lines = markdown.splitlines()
    index = 0
    while index < len(lines):
        line = lines[index]
        if not line.strip():
            index += 1
        elif line.startswith("#"):
            level = len(line) - len(line.lstrip("#"))
            # The page's own title is the h1: the report's headings start one level down.
            out.append(f"<h{level + 1}>{_inline(line[level:].strip())}</h{level + 1}>")
            index += 1
        elif line.startswith("- "):
            out.append("<ul>")
            while index < len(lines) and lines[index].startswith("- "):
                out.append(f"<li>{_inline(lines[index][2:])}</li>")
                index += 1
            out.append("</ul>")
        elif line.startswith("|"):
            rows = []
            while index < len(lines) and lines[index].startswith("|"):
                rows.append([cell.strip() for cell in lines[index].strip().strip("|").split("|")])
                index += 1
            body = [row for row in rows[1:] if not all(set(cell) <= {"-", ":"} for cell in row)]
            out.append('<div class="tablewrap"><table><thead><tr>')
            out.append("".join(f"<th>{_inline(cell)}</th>" for cell in rows[0]))
            out.append("</tr></thead><tbody>")
            out += ["<tr>" + "".join(f"<td>{_inline(cell)}</td>" for cell in row) + "</tr>" for row in body]
            out.append("</tbody></table></div>")
        elif line.startswith("!["):
            out.append(f'<figure class="panel">{_inline(line)}</figure>')
            index += 1
        else:
            out.append(f"<p>{_inline(line)}</p>")
            index += 1
    return "\n".join(out)


def _figureUrl(name: str, collection: str, previous: str | None = None) -> str:
    """Return where the page fetches a figure from."""
    query = {"collection": collection, **({"previous": previous} if previous else {})}
    return f"/profiles/figure/{name}.png?{urlencode(query)}"


def _pageUrl(collection: str, previous: str | None = None) -> str:
    query = {"collection": collection, **({"previous": previous} if previous else {})}
    return f"/profiles?{urlencode(query)}"


def _detectors(fibers: pd.DataFrame) -> list[tuple[str, int]]:
    """Return the detectors of some fibers, by arm (b, r, n, m) and spectrograph."""
    found = fibers[["arm", "spectrograph"]].drop_duplicates()
    pairs = [(str(arm), int(sp)) for arm, sp in zip(found["arm"], found["spectrograph"], strict=True)]
    return sorted(pairs, key=lambda pair: (_ARMS.index(pair[0]) if pair[0] in _ARMS else len(_ARMS), pair[1]))


def _document(title: str, body: str) -> str:
    """Wrap a body in the dashboard's stand-alone document, with what the figures need."""
    from pfs.qa.dashboard.visitPage import _page

    style = (
        "<style>\n"
        "  .profiles figure { margin: 0 0 18px; }\n"
        "  .profiles figure img { display: block; width: 100%; height: auto; border: 1px solid var(--rule);"
        " border-radius: 4px; background: #fff; min-height: 120px; }\n"
        "  .profiles details { margin: 0 0 14px; }\n"
        "  .profiles summary { cursor: pointer; font-weight: 600; }\n"
        "  .profiles .tablewrap { overflow-x: auto; }\n"
        "  .profiles td, .profiles th { font-variant-numeric: tabular-nums; }\n"
        "  .profiles td:first-child, .profiles th:first-child { text-align: left; }\n"
        "  nav.profilenav { display: flex; gap: 18px; margin: 0 0 14px; font-size: 0.95rem; }\n"
        "</style>\n"
    )
    return _page(title, body).replace("</head>", f"{style}</head>", 1)


def buildProfileIndex(listing: pd.DataFrame) -> str:
    """Return the page that lists the calibrations measured: ``/profiles``.

    Parameters
    ----------
    listing : `pandas.DataFrame`
        `listMeasured`.

    Returns
    -------
    `str`
        A stand-alone HTML document: a row per collection, linking to its report, with a form to set
        one against another. A candidate (``<prefix>/candidate``, as ``drpQa.py calib fiberProfiles measure``
        names it) links to its report set against what was measured beside it: ``<prefix>/previous``,
        or else ``<prefix>/inForce``.
    """
    from pfs.drp.qa.comparison.candidates import CANDIDATE, IN_FORCE, PREVIOUS

    measured = {str(name) for name in listing["collection"]}
    rows = []
    for row in listing.itertuples():
        collection = str(row.collection)
        name = html.escape(collection)
        # A candidate is set against what the command measured beside it under the same prefix: the
        # collection named for that, or else the calibration in force.
        prefix, _, last = collection.rpartition("/")
        siblings = [f"{prefix}/{other}" for other in (PREVIOUS, IN_FORCE)] if last == CANDIDATE else []
        against = next((other for other in siblings if other in measured), None)
        reference = f"<code>{html.escape(against)}</code>" if against else ""
        rows.append(
            f'<tr data-collection="{name}" data-against="{html.escape(against or "")}"><td>'
            f'<a href="{html.escape(_pageUrl(collection, against))}"><code>{name}</code></a></td>'
            f"<td>{reference}</td><td>{int(row.detectors)}</td><td>{int(row.profiles)}</td>"
            f'<td><a href="/visit/{int(row.visit)}">{int(row.visit)}</a></td></tr>'
        )
    options = "".join(
        f'<option value="{html.escape(str(name))}">{html.escape(str(name))}</option>'
        for name in listing["collection"]
    )
    table = (
        '<div class="tablewrap"><table id="measured"><thead><tr><th>measured into</th><th>set against</th><th>detectors</th>'
        "<th>profiles</th><th>resolved for visit</th></tr></thead><tbody>"
        + "".join(rows)
        + "</tbody></table></div>"
        if rows
        else '<p id="measured">qadb holds no measured <code>fiberProfiles</code> calibration.</p>'
    )
    compare = (
        '<form method="get" action="/profiles" id="compare"><p>Set <select name="collection">'
        f'{options}</select> against <select name="previous"><option value="">nothing</option>{options}'
        '</select> <button type="submit">Open the report</button></p></form>'
        if rows
        else ""
    )
    body = (
        '<main class="profiles">\n<header><h1>Fiber profiles: calibrations measured</h1>'
        '<p class="sub">Each <code>fiberProfiles</code> calibration measured when it was built'
        " (<code>drpQa.py calib fiberProfiles measure</code>), by the collection it was measured into.</p></header>\n"
        '<nav class="profilenav"><a href="/">night</a><a href="/run">run report</a></nav>\n'
        f"{table}\n{compare}\n</main>"
    )
    return _document("Fiber profiles", body)


def buildProfilePage(
    collection: str,
    fibers: pd.DataFrame,
    metrics: pd.DataFrame,
    previous: str | None = None,
    previousFibers: pd.DataFrame | None = None,
    previousMetrics: pd.DataFrame | None = None,
    shapes: bool = False,
) -> str:
    """Return the report on one measured calibration: ``/profiles?collection=...``.

    Parameters
    ----------
    collection : `str`
        The collection the calibration was measured into.
    fibers, metrics : `pandas.DataFrame`
        `readMeasured` of it.
    previous : `str`, optional
        The collection the calibration in force was measured into, to set this one against.
    previousFibers, previousMetrics : `pandas.DataFrame`, optional
        `readMeasured` of ``previous``.
    shapes : `bool`
        Whether the profile shapes can be drawn: the dashboard has a Butler.

    Returns
    -------
    `str`
        A stand-alone HTML document: drp_qa's report, then the figures per arm and detector, each an
        ``<img>`` fetched as the page is scrolled.
    """
    from pfs.drp.qa.comparison.calibProfiles import buildProfileReport

    title = f"Fiber profiles: {collection}"
    nav = (
        '<nav class="profilenav"><a href="/profiles">all calibrations</a><a href="/run">run report</a></nav>'
    )
    if fibers.empty:
        body = (
            f'<main class="profiles">\n<header><h1>{html.escape(title)}</h1></header>\n{nav}\n'
            f'<p id="nothing">qadb holds no measured calibration for <code>{html.escape(collection)}</code>.</p>'
            "\n</main>"
        )
        return _document(title, body)
    against = previous if previous and previousFibers is not None and not previousFibers.empty else None
    # The report names each calibration by a label: the last part of its collection, which is the command's
    # own name for it (candidate, inForce, previous), or the whole name when the two end alike.
    label, before = collection.rstrip("/").rsplit("/", 1)[-1], (against or "").rstrip("/").rsplit("/", 1)[-1]
    if not against or label == before or not label or not before:
        label, before = collection, against

    def literal(name: str) -> str:
        # A backtick would end the code span the name is shown in, and a pipe the table cell.
        return name.replace("`", "'").replace("|", "/")

    def plain(name: str) -> str:
        # A label is read as Markdown in the report's headings: only what a collection's name is made of.
        return re.sub(r"[^\w./+-]", "_", name)

    label, before = plain(label), plain(before) if before else before
    tables = {label: (fibers, metrics)}
    shown = {label: f"`{literal(collection)}`"}
    if against:
        tables = {before: (previousFibers, previousMetrics), **tables}
        shown[before] = f"`{literal(against)}`"
    report = buildProfileReport(
        tables,
        shown,
        literal(title),
        previous=before if against else None,
        figures={label: _figureUrl("wingExcess", collection, against)},
    )
    # The page has its own title; the report's first line is the same.
    text = markdownToHtml(report.split("\n", 1)[1])
    arms: dict[str, list[int]] = {}
    for arm, spectrograph in _detectors(fibers):
        arms.setdefault(arm, []).append(spectrograph)
    figures = [
        '<h2 id="statistics">Statistics of each swath</h2>',
        "<p>drp_stella's own statistics of each swath of each fiber (<code>FiberProfile.calculateStatistics</code>)."
        " Its width is a second moment and its wings start 3 px from the center, so they are not the FWHM"
        " and wing fraction of the tables above. The panels of an arm's mosaic share one range per statistic,"
        " so its detectors can be set side by side; a detector's own figure is drawn on its own ranges."
        " The values outside a range are counted in the histograms' end bins. An arrow marks a fiber over"
        " the wing-excess limit.</p>",
    ]
    for arm, spectrographs in arms.items():
        figures.append(
            f'<figure data-figure="mosaic-{arm}"><img loading="lazy" alt="Statistics of each swath, arm {arm}:'
            f' a statistic per column, a spectrograph per row" src="{html.escape(_figureUrl(f"mosaic-{arm}", collection))}">'
            "</figure>"
        )
        for spectrograph in spectrographs:
            detector = f"{arm}{spectrograph}"
            parts = [
                f'<figure data-figure="statistics-{detector}"><img loading="lazy" alt="{detector}: each statistic'
                f' as a histogram and a map with one cell per fiber and swath" src="'
                f'{html.escape(_figureUrl(f"statistics-{detector}", collection))}"></figure>'
            ]
            if shapes:
                parts.append(
                    f'<figure data-figure="shapes-{detector}"><img loading="lazy" alt="{detector}: every fiber\'s'
                    f' profile, and a sample of fibers swath by swath" src="'
                    f'{html.escape(_figureUrl(f"shapes-{detector}", collection))}"></figure>'
                )
            what = "statistics and profile shapes" if shapes else "statistics"
            figures.append(
                f'<details data-detector="{detector}"><summary>{detector}: {what}</summary>\n'
                + "\n".join(parts)
                + "\n</details>"
            )
    if not shapes:
        figures.append(
            '<p class="sub" id="no-shapes">The profile shapes are the calibration itself and are read from the'
            " Butler: serve the dashboard with <code>--butler</code> to see them.</p>"
        )
    body = (
        f'<main class="profiles">\n<header><h1>{html.escape(title)}</h1></header>\n{nav}\n{text}\n'
        + "\n".join(figures)
        + "\n</main>"
    )
    return _document(title, body)


class ProfileFigures:
    """Draw and keep the figures of measured calibrations, on demand.

    Parameters
    ----------
    qadb : `pfs.utils.database.qadb.QaDB`
        The qadb, read-only: a connection of this object's own, read under its lock.
    readShapes : callable, optional
        ``readShapes(collection, visit, arm, spectrograph)`` returns the detector's profiles as
        `pfs.drp.qa.metrics.fiberProfiles.iterProfiles` yields them, or None when the Butler holds none.
        The only Butler-bound part; without it no shapes are drawn.
    limit : `int`, optional
        How many drawn figures to keep.

    Notes
    -----
    A figure is kept by collection, name and what it is set against, and not redrawn: a calibration
    measured again under the same collection keeps its old figures until a restart.
    """

    def __init__(
        self,
        qadb: Any,
        readShapes: Callable[[str, int, str, int], Any] | None = None,
        *,
        limit: int = 64,
    ):
        self._qadb = qadb
        self._readShapes = readShapes
        self._limit = limit
        self._cache: OrderedDict[tuple, bytes] = OrderedDict()
        self._swaths: OrderedDict[tuple[str, str], pd.DataFrame] = OrderedDict()
        self._lock = threading.Lock()
        self._read = threading.Lock()

    @property
    def shapes(self) -> bool:
        """Whether the profile shapes can be drawn."""
        return self._readShapes is not None

    def measured(self, collection: str) -> tuple[pd.DataFrame, pd.DataFrame]:
        """Return `readMeasured` of a collection, read under this object's lock."""
        with self._read:
            return readMeasured(self._qadb, collection)

    def listing(self) -> pd.DataFrame:
        """Return `listMeasured`, read under this object's lock."""
        with self._read:
            return listMeasured(self._qadb)

    def png(self, collection: str, name: str, previous: str | None = None) -> bytes | None:
        """Return a figure as PNG bytes, or None for a name that is no figure of the collection.

        Parameters
        ----------
        collection : `str`
            The collection the calibration was measured into.
        name : `str`
            ``wingExcess``, ``mosaic-<arm>``, ``statistics-<detector>`` or ``shapes-<detector>``.
        previous : `str`, optional
            For ``wingExcess``: the collection of the calibration in force, whose fibers over the limit
            are ringed.
        """
        kind, _, part = name.partition("-")
        if kind not in FIGURES or (kind == "wingExcess") == bool(part):
            return None
        key = (collection, name, previous if kind == "wingExcess" else None)
        with self._lock:
            cached = self._cache.get(key)
            if cached is not None:
                self._cache.move_to_end(key)
                return cached
        fibers, metrics = self.measured(collection)
        detectors = _detectors(fibers) if not fibers.empty else []
        if kind in ("statistics", "shapes"):
            held = bool(re.fullmatch(r"[brnm][1-4]", part)) and (part[0], int(part[1])) in detectors
        elif kind == "mosaic":
            held = part in {arm for arm, _ in detectors}
        else:
            held = bool(detectors)
        if not held:
            return None
        if kind == "shapes" and self._readShapes is None:
            return None
        draw = self._prepare(kind, part, collection, previous, fibers, metrics)
        if draw is None:
            return None
        from pfs.qa.dashboard.visitResiduals import _RENDER_LOCK

        # Built and saved under the lock every figure of the server is drawn under: matplotlib is not
        # thread-safe, and this runs on a pool of its own beside the run report's drawing. The reads are done.
        buffer = io.BytesIO()
        with _RENDER_LOCK:
            draw().savefig(buffer, format="png", dpi=_DPI)
        with self._lock:
            self._cache[key] = buffer.getvalue()
            while len(self._cache) > self._limit:
                self._cache.popitem(last=False)
        return buffer.getvalue()

    def _armSwaths(self, collection: str, arm: str, metrics: pd.DataFrame) -> pd.DataFrame:
        """Return the per-swath statistics of an arm's detectors, read once and kept for its figures."""
        from pfs.drp.qa.qadb.reader import readProfileSwaths

        key = (collection, arm)
        with self._lock:
            held = self._swaths.get(key)
            if held is not None:
                self._swaths.move_to_end(key)
                return held
        calibrations = metrics[metrics["arm"].astype(str) == arm].drop_duplicates(["arm", "spectrograph"])
        with self._read:
            swaths = readProfileSwaths(self._qadb, collection, calibrations[_CALIBRATION])
        with self._lock:
            self._swaths[key] = swaths
            while len(self._swaths) > 4:
                self._swaths.popitem(last=False)
        return swaths

    def _prepare(
        self,
        kind: str,
        part: str,
        collection: str,
        previous: str | None,
        fibers: pd.DataFrame,
        metrics: pd.DataFrame,
    ):
        """Read what a figure needs and return the call that draws it, or None when qadb (or the Butler) lacks it.

        The reads happen here, outside the drawing lock; the returned call only draws.
        """
        from pfs.drp.qa.comparison.calibProfiles import sampleFibers
        from pfs.drp.qa.metrics.fiberProfiles import WING_EXCESS_LIMIT
        from pfs.drp.qa.plotting.fiberProfiles import (
            plotProfileShapes,
            plotStatistics,
            plotStatisticsMosaic,
            plotWingExcess,
        )

        if kind == "wingExcess":
            before = self.measured(previous)[0] if previous else None
            return lambda: plotWingExcess(
                fibers,
                before if before is not None and not before.empty else None,
                title="Wing light above the neighboring fibers",
                previousLabel="the calibration in force",
            )
        arm = part[0]
        over = fibers[(fibers["arm"].astype(str) == arm) & (fibers["wingExcess"] > WING_EXCESS_LIMIT)]
        flagged = [int(fiberId) for fiberId in over.sort_values("wingExcess", ascending=False)["fiberId"]]
        if kind == "shapes":
            spectrograph = int(part[1])
            rows = metrics[(metrics["arm"].astype(str) == arm) & (metrics["spectrograph"] == spectrograph)]
            profiles = self._readShapes(collection, int(rows["visit"].iloc[0]), arm, spectrograph)
            if profiles is None:
                return None
            profiles = list(profiles)
            mine = over[over["spectrograph"] == spectrograph].sort_values("wingExcess", ascending=False)
            worst = [int(fiberId) for fiberId in mine["fiberId"]]
            named = {
                int(row.fiberId): f"fiber {int(row.fiberId)} (wing excess {row.wingExcess:.3f})"
                for row in mine.head(6).itertuples()
            }
            return lambda: plotProfileShapes(
                profiles,
                sample=sampleFibers([fiberId for fiberId, *_ in profiles], worst),
                named=named,
                flagged=worst,
                title=f"{part}: profile shapes",
            )
        swaths = self._armSwaths(collection, arm, metrics)
        if swaths.empty:
            return None
        if kind == "mosaic":
            return lambda: plotStatisticsMosaic(
                swaths, arm=arm, flagged=flagged, title=f"Statistics of each swath, arm {arm}"
            )
        # On the detector's own ranges, for its detail; the mosaic sets it beside the arm's others.
        detector = swaths[swaths["spectrograph"] == int(part[1])]
        return lambda: plotStatistics(
            detector,
            flagged=flagged,
            title=f"{part}: statistics of each swath",
        )
