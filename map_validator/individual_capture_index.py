"""Common Link storage for independent input-tool and roadview captures.

Raw PNGs remain authoritative; legacy originals are readable in place.
"""
from __future__ import annotations

import logging
import re
from pathlib import Path

APP_LOG = logging.getLogger(__name__)
_SOURCES = {
    "input_tool": ("individual", "input_tool", "individual_analysis"),
    "roadview": ("individual_roadview", "roadview", "roadview_analysis"),
}


def capture_directory(folder: Path, source: str, *, create: bool = False) -> Path:
    """Return the new source directory inside the shared Polygon/Link folder."""
    _SOURCES[source]
    directory = folder / source
    if create:
        # Both assigned sources share one Link; unassigned captures remain
        # separate and are never automatically associated with another ID.
        sources = (source,) if folder.parent.name.startswith("_unassigned_") else tuple(_SOURCES)
        if folder.is_symlink() or any((folder / name).is_symlink() for name in sources):
            raise ValueError("심볼릭 링크 촬영 폴더는 저장할 수 없습니다.")
        for name in sources:
            (folder / name).mkdir(parents=True, exist_ok=True)
    return directory


def list_individual_capture_files(folder: Path, *, source: str = "input_tool") -> dict[int, Path]:
    """Read new and legacy originals, allocating one revision sequence per source."""
    legacy, prefix, _ = _SOURCES[source]
    pattern = re.compile(rf"{prefix}_r([0-9]{{3,}})\.png\Z")
    if folder.is_symlink():
        return {}
    captures: dict[int, Path] = {}
    # New layout takes precedence if manually copied legacy revisions coexist.
    for directory in (folder / "captures" / legacy, capture_directory(folder, source)):
        if directory.parent.is_symlink() or directory.is_symlink() or not directory.is_dir():
            continue
        for path in directory.iterdir():
            if not path.is_file() or path.is_symlink():
                continue
            match = pattern.fullmatch(path.name)
            if match is None:
                continue
            revision = int(match.group(1))
            if revision < 1 or path.name != f"{prefix}_r{revision:03d}.png":
                continue
            if revision in captures:
                APP_LOG.warning("[CAPTURE_STORAGE] source=%s revision=%d duplicate_layout; new path preferred", source, revision)
            captures[revision] = path
    return dict(sorted(captures.items()))


def analysis_report_path(folder: Path, revision: int, *, source: str = "input_tool",
                         existing: bool = False) -> Path:
    """Use a source-local report; read an old report only for a legacy original."""
    _, _, prefix = _SOURCES[source]
    name = f"{prefix}_r{revision:03d}.json"
    directory = capture_directory(folder, source)
    target = directory / name
    if existing and not (target.is_file() and not target.is_symlink()):
        raw = list_individual_capture_files(folder, source=source).get(revision)
        legacy = folder / name
        if (raw is not None and raw.parent != directory
                and legacy.is_file() and not legacy.is_symlink()):
            return legacy
    return target
