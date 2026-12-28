"""Configuration loader for pw-bdd-studio (supports pw_bdd_studio.toml or pyproject.toml)."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
import tomllib


@dataclass
class StudioConfig:
    """Resolved project configuration for discovering, running, and recording BDD scenarios."""

    project_root: Path
    project_name: str
    features_dir: Path
    pytest_target: str
    storage_dir: Path
    annotations_file: Path
    ignored_tags: list[str] = field(default_factory=lambda: ["ignore"])
    include_ignored_flag: str = "--include-ignored"
    extra_pytest_args: list[str] = field(default_factory=list)
    default_video_width: int = 1280
    default_video_height: int = 800


def _auto_detect_features_dir(root: Path) -> Path:
    for rel in ("tests/e2e/features", "features", "tests/features"):
        candidate = root / rel
        if candidate.is_dir():
            return candidate
    return root / "tests/e2e/features"


def _auto_detect_pytest_target(root: Path) -> str:
    for rel in ("tests/e2e", "tests"):
        candidate = root / rel
        if candidate.is_dir():
            return rel
    return "tests"


def _read_raw_config(root: Path) -> tuple[dict[str, Any], str]:
    studio_toml = root / "pw_bdd_studio.toml"
    pyproject_toml = root / "pyproject.toml"
    project_name_hint = root.name

    if pyproject_toml.is_file():
        try:
            py_data = tomllib.loads(pyproject_toml.read_text(encoding="utf-8"))
            project_name_hint = str(
                py_data.get("project", {}).get("name") or project_name_hint
            )
        except Exception:
            py_data = {}
    else:
        py_data = {}

    if studio_toml.is_file():
        data = tomllib.loads(studio_toml.read_text(encoding="utf-8"))
        section = data.get("pw_bdd_studio", data)
        return dict(section if isinstance(section, dict) else {}), project_name_hint

    tool_section = py_data.get("tool", {}).get("pw_bdd_studio", {})
    return dict(tool_section if isinstance(tool_section, dict) else {}), project_name_hint


def load_config(
    project_root: Path | str | None = None,
    *,
    features_dir: Path | str | None = None,
    pytest_target: str | None = None,
    storage_dir: Path | str | None = None,
    annotations_file: Path | str | None = None,
    ignored_tags: list[str] | None = None,
    include_ignored_flag: str | None = None,
    extra_pytest_args: list[str] | None = None,
    default_video_width: int | None = None,
    default_video_height: int | None = None,
) -> StudioConfig:
    """Load StudioConfig from pw_bdd_studio.toml or [tool.pw_bdd_studio] in pyproject.toml."""
    root = Path(project_root or Path.cwd()).resolve()
    raw, name_hint = _read_raw_config(root)

    def _resolve_path(val: Path | str | None, fallback: Path) -> Path:
        if val is None or str(val).strip() == "":
            return fallback.resolve()
        p = Path(val)
        return p.resolve() if p.is_absolute() else (root / p).resolve()

    eff_features = _resolve_path(
        features_dir or raw.get("features_dir"),
        _auto_detect_features_dir(root),
    )
    eff_target = str(
        pytest_target or raw.get("pytest_target") or _auto_detect_pytest_target(root)
    )
    eff_storage = _resolve_path(
        storage_dir or raw.get("storage_dir"),
        root / "tests/e2e/.studio",
    )
    eff_annotations = _resolve_path(
        annotations_file or raw.get("annotations_file"),
        root / "tests/e2e/studio_annotations.json",
    )
    eff_ignored = (
        list(ignored_tags)
        if ignored_tags is not None
        else [str(t).lstrip("@") for t in raw.get("ignored_tags", ["ignore"])]
    )
    eff_flag = str(
        include_ignored_flag
        if include_ignored_flag is not None
        else raw.get("include_ignored_flag", "--include-ignored")
    )
    eff_extra = (
        list(extra_pytest_args)
        if extra_pytest_args is not None
        else [str(a) for a in raw.get("extra_pytest_args", [])]
    )
    eff_w = int(default_video_width or raw.get("default_video_width") or 1280)
    eff_h = int(default_video_height or raw.get("default_video_height") or 800)

    # Ensure even dimensions for H.264 yuv420p compatibility
    eff_w = max(320, (eff_w // 2) * 2)
    eff_h = max(240, (eff_h // 2) * 2)

    return StudioConfig(
        project_root=root,
        project_name=str(raw.get("project_name") or name_hint),
        features_dir=eff_features,
        pytest_target=eff_target,
        storage_dir=eff_storage,
        annotations_file=eff_annotations,
        ignored_tags=eff_ignored,
        include_ignored_flag=eff_flag,
        extra_pytest_args=eff_extra,
        default_video_width=eff_w,
        default_video_height=eff_h,
    )
