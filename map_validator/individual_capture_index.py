"""Common Link storage for independent input-tool and roadview captures.

Only source-local raw PNGs are analyzable. Legacy discovery is for warnings and revision reservation only.
"""
from __future__ import annotations

import re
from pathlib import Path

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


LEGACY_CAPTURE_MESSAGE = (
    "현재 폴더 구조에 맞는 촬영 데이터가 없습니다. "
    "이전 버전 촬영본으로 분석할 수 없습니다. 다시 촬영해 주세요."
)
MISSING_CAPTURE_MESSAGE = (
    "현재 폴더 구조에 맞는 촬영 데이터가 없습니다. 다시 촬영해 주세요."
)


def _scan_originals(folder: Path, directory: Path, prefix: str) -> dict[int, Path]:
    pattern = re.compile(rf"{prefix}_r([0-9]{{3,}})\.png\Z")
    if (folder.is_symlink() or directory.parent.is_symlink()
            or directory.is_symlink() or not directory.is_dir()):
        return {}
    captures = {}
    for path in directory.iterdir():
        if not path.is_file() or path.is_symlink():
            continue
        match = pattern.fullmatch(path.name)
        if match is None:
            continue
        revision = int(match.group(1))
        if revision < 1 or path.name != f"{prefix}_r{revision:03d}.png":
            continue
        captures[revision] = path
    return dict(sorted(captures.items()))


def list_individual_capture_files(folder: Path, *, source: str = "input_tool") -> dict[int, Path]:
    """Return only original PNGs in the current source directory."""
    _, prefix, _ = _SOURCES[source]
    return _scan_originals(folder, capture_directory(folder, source), prefix)


def list_legacy_capture_files(folder: Path, *, source: str = "input_tool") -> dict[int, Path]:
    """Discover unsupported originals for UI notices, never for analysis."""
    legacy, prefix, _ = _SOURCES[source]
    return _scan_originals(folder, folder / "captures" / legacy, prefix)


def capture_unavailable_reason(folder: Path, revision: int, *, source: str = "input_tool") -> str | None:
    if revision in list_individual_capture_files(folder, source=source):
        return None
    if revision in list_legacy_capture_files(folder, source=source):
        return LEGACY_CAPTURE_MESSAGE
    return MISSING_CAPTURE_MESSAGE


def require_capture_file(folder: Path, revision: int, *, source: str = "input_tool") -> Path:
    raw = list_individual_capture_files(folder, source=source).get(revision)
    if raw is None:
        reason = (LEGACY_CAPTURE_MESSAGE
                  if revision in list_legacy_capture_files(folder, source=source)
                  else MISSING_CAPTURE_MESSAGE)
        raise FileNotFoundError(reason)
    return raw


def analysis_report_path(folder: Path, revision: int, *, source: str = "input_tool",
                         existing: bool = False) -> Path:
    """Return the current source-local report path; never fall back to old reports."""
    _, _, prefix = _SOURCES[source]
    return capture_directory(folder, source) / f"{prefix}_r{revision:03d}.json"
