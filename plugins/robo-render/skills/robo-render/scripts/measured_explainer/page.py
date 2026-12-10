#!/usr/bin/env python3
"""One measured-explainer page, built in one place.

An `ExplainerPage` owns what every explainer build needs and none should wire up itself: the
page folder and the media folder inside it, the shared figure look (`style.apply`), where each
figure is written, one capture session for every viewer shot, and both page variants.

    with ExplainerPage(out, title=..., headline=..., standfirst=...) as page:
        result = panels.allowed_region(..., out=page.figure("result.png"))
        shot = page.viewer_still(parts, name="context.png", frame=frame, factsheet=sheet, camera=camera)
        s = page.section("1 · The finding", "...")
        s.figure(result, "caption", alt="...")
        s.figure(shot, "caption")
        index, single = page.write()

A figure builder returns the path it wrote; the page embeds that reference, made relative to the
page when it is written. Every refusal on the way is a `RenderRefusal` (errors.py): the fact
sheet's `MEASUREMENTS_INVALID`, `GEOMETRY_REFUSED`, `PAGE_INVALID`, the capture codes, and
`DEPENDENCY_MISSING`.

Reference: references/measured-explainer.md.
"""

from __future__ import annotations

from pathlib import Path, PurePosixPath
from typing import Any, Sequence

from errors import refuse

from . import assemble, style, viewer
from .geometry import Placed

MEDIA = "out"
SINGLE_FILE = "explainer-single-file.html"


class ExplainerPage:
    """A page being built in `root`: figures and viewer shots go to `root/out/`, the folder
    variant to `root/index.html`, the single-file variant beside it.

    `backend` is the capture backend for viewer shots (`gpu`, or `cpu`: SwiftShader, byte-stable
    on one machine); `dpi` is the figures' resolution.
    """

    def __init__(self, root: str | Path, *, title: str, headline: str, standfirst: str, analogy: str = "",
                 meta: str = "", dpi: int = 170, backend: str = "gpu") -> None:
        self.root = Path(root).expanduser().resolve()
        self.media = self.root / MEDIA
        self.media.mkdir(parents=True, exist_ok=True)
        style.apply(dpi)
        self.page = assemble.Page(title=title, headline=headline, standfirst=standfirst, analogy=analogy, meta=meta)
        self.backend = backend
        self._session: Any = None

    def __enter__(self) -> "ExplainerPage":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        """Stop the capture session's Chrome, if a viewer shot started one."""
        if self._session is not None:
            self._session.close()
            self._session = None

    # ---- figures

    def figure(self, name: str) -> Path:
        """Where the figure called `name` is written (inside the media folder); pass it to a builder's
        `out` and embed what the builder returns."""
        relative = PurePosixPath(name)
        if relative.is_absolute() or not relative.parts or ".." in relative.parts:
            refuse("PAGE_INVALID", assemble.STAGE, f"Figure name {name!r} is not a file name inside the page.",
                   "Name a figure like result.png or clips/insert.mp4.")
        path = self.media.joinpath(*relative.parts)
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    @property
    def session(self) -> Any:
        """The page's capture session: one Chrome for every viewer shot, started at the first."""
        if self._session is None:
            import capture

            self._session = capture.CaptureSession(self.backend)
        return self._session

    def viewer_still(self, parts: Sequence[Placed], *, name: str, **options: Any) -> viewer.ViewerShot:
        """`viewer.viewer_still` into the media folder, through the page's capture session."""
        return viewer.viewer_still(parts, out=self.figure(name), session=self.session, **options)

    def viewer_clip(self, parts: Sequence[Placed], *, name: str, animations: list, **options: Any) -> viewer.ViewerShot:
        """`viewer.viewer_clip` into the media folder, through the page's capture session."""
        return viewer.viewer_clip(parts, out=self.figure(name), animations=animations, session=self.session, **options)

    # ---- the page

    def section(self, kicker: str, heading: str) -> assemble.Section:
        return self.page.section(kicker, heading)

    def write(self) -> tuple[Path, Path]:
        """Write both variants: the folder page (open this one) and the single file. Returns both paths."""
        index = assemble.write_folder(self.page, root=self.root, assets=self.media)
        single = assemble.write_single_file(self.page, out=self.root / SINGLE_FILE, base=self.root)
        return index, single
