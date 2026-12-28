"""Explicitly-loaded pytest plugin invoked by pw-bdd-studio (-p pw_bdd_studio.pytest_plugin).

Not registered as an auto-loaded pytest11 entry point so ordinary pytest runs have zero overhead.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import time
from typing import Any

import pytest

from .annotations import AnnotationsStore
from .models import PurposeProfile
from .video_processor import (
    assemble_screencast_mp4,
    compute_step_video_timings,
    export_annotated_mp4,
    is_ffmpeg_available,
    probe_duration_sec,
    stitch_or_prepare_raw_video,
    write_webvtt,
)


@dataclass
class _SegmentRecord:
    context: Any
    opened_at: float
    pages: list[Any] = field(default_factory=list)
    closed_at: float | None = None
    saved_path: Path | None = None
    duration_sec: float = 0.0


@dataclass
class _ScenarioRecorder:
    index: int
    scenario_key: str
    nodeid: str
    tc_id: str
    feature_name: str
    feature_rel_path: str
    scenario_name: str
    scenario_dir: Path
    raw_videos_dir: Path
    steps_dir: Path
    started_at: float
    example_id: str = ""
    segments: list[_SegmentRecord] = field(default_factory=list)
    screencast_frames: list[dict[str, Any]] = field(default_factory=list)
    cdp_sessions: list[Any] = field(default_factory=list)
    current_page: Any = None
    steps: list[dict[str, Any]] = field(default_factory=list)
    active_step: dict[str, Any] | None = None
    outcome: str = "passed"
    error_message: str = ""
    ended_at: float | None = None
    finalized: bool = False


class _StudioState:
    def __init__(self, job: dict[str, Any]) -> None:
        self.job = job
        self.run_dir = Path(job["run_dir"])
        self.events_file = self.run_dir / "events.jsonl"
        self.live_frame_file = self.run_dir / "live_frame.jpg"
        self.features_dir = Path(job["features_dir"])
        self.annotations = AnnotationsStore(Path(job["annotations_file"]))
        self.purpose_id = str(job.get("purpose_id") or "end_user")
        self.record_video = bool(job.get("record_video", True))
        self.burn_captions = bool(job.get("burn_captions", True))
        self.caption_layout = str(job.get("caption_layout") or "bottom_bar")
        self.headed = bool(job.get("headed", False))
        self.slow_mo_ms = int(job.get("slow_mo_ms", 0))
        self.step_pause_ms = int(job.get("step_pause_ms", 0))
        self.video_speed_factor = float(job.get("video_speed_factor", 1.0))
        self.video_width = int(job.get("video_width", 1280))
        self.video_height = int(job.get("video_height", 800))
        self.include_ignored = bool(job.get("include_ignored", False))
        self.selected_keys: list[str] = list(job.get("scenario_keys") or [])
        self.item_key_map: dict[str, str] = {}
        self.current: _ScenarioRecorder | None = None
        self.scenario_counter = 0
        self.results: list[dict[str, Any]] = []
        self._patched = False
        self._orig_launch: Any = None
        self._orig_new_context: Any = None
        self._orig_new_page: Any = None
        self._orig_ctx_close: Any = None

    def emit(self, event: dict[str, Any]) -> None:
        payload = {"ts": time.time(), **event}
        self.events_file.parent.mkdir(parents=True, exist_ok=True)
        with self.events_file.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(payload, ensure_ascii=False) + "\n")

    def record_screencast_bytes(self, jpg_bytes: bytes, ts: float | None = None) -> None:
        rec = self.current
        if rec is None or not jpg_bytes:
            return
        frames_dir = rec.scenario_dir / "screencast_frames"
        frames_dir.mkdir(parents=True, exist_ok=True)
        idx = len(rec.screencast_frames)
        frame_path = frames_dir / f"f_{idx:05d}.jpg"
        frame_path.write_bytes(jpg_bytes)
        rec.screencast_frames.append({"ts": ts if ts is not None else time.monotonic(), "path": str(frame_path)})
        try:
            self.live_frame_file.write_bytes(jpg_bytes)
        except Exception:
            pass

    def capture_frame(self, dest: Path | None = None) -> str | None:
        rec = self.current
        if rec is None or rec.current_page is None:
            return None
        page = rec.current_page
        try:
            if page.is_closed():
                return None
            jpg = page.screenshot(type="jpeg", quality=76, animations="allow", timeout=4000)
            self.live_frame_file.write_bytes(jpg)
            if self.record_video:
                self.record_screencast_bytes(jpg, ts=time.monotonic())
            if dest is not None:
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(jpg)
                return str(dest.relative_to(self.run_dir)).replace("\\", "/")
        except Exception:
            return None
        return None

    def install_playwright_hooks(self) -> None:
        if self._patched:
            return
        try:
            from playwright.sync_api._generated import (
                Browser,
                BrowserContext,
                BrowserType,
            )
        except ImportError:
            return

        state = self
        self._orig_launch = BrowserType.launch
        self._orig_new_context = Browser.new_context
        self._orig_new_page = BrowserContext.new_page
        self._orig_ctx_close = BrowserContext.close

        def _wrapped_launch(self_bt: Any, *args: Any, **kwargs: Any) -> Any:
            kwargs["headless"] = not state.headed
            kwargs["slow_mo"] = state.slow_mo_ms
            return state._orig_launch(self_bt, *args, **kwargs)

        def _wrapped_new_context(self_browser: Any, *args: Any, **kwargs: Any) -> Any:
            rec = state.current
            ctx = state._orig_new_context(self_browser, *args, **kwargs)
            if rec is not None:
                rec.segments.append(_SegmentRecord(context=ctx, opened_at=time.monotonic()))
            return ctx

        def _wrapped_new_page(self_ctx: Any, *args: Any, **kwargs: Any) -> Any:
            import base64

            page = state._orig_new_page(self_ctx, *args, **kwargs)
            rec = state.current
            if rec is not None:
                rec.current_page = page
                for seg in reversed(rec.segments):
                    if seg.context is self_ctx:
                        seg.pages.append(page)
                        break
                if state.record_video:
                    try:
                        cdp = self_ctx.new_cdp_session(page)

                        def _on_frame(event: dict[str, Any], _cdp: Any = cdp, _rec: Any = rec) -> None:
                            try:
                                if state.current is _rec and event.get("data"):
                                    raw = base64.b64decode(event["data"])
                                    state.record_screencast_bytes(raw, ts=time.monotonic())
                                _cdp.send("Page.screencastFrameAck", {"sessionId": event["sessionId"]})
                            except Exception:
                                pass

                        cdp.on("Page.screencastFrame", _on_frame)
                        cdp.send(
                            "Page.startScreencast",
                            {
                                "format": "jpeg",
                                "quality": 78,
                                "maxWidth": state.video_width,
                                "maxHeight": state.video_height,
                            },
                        )
                        rec.cdp_sessions.append(cdp)
                    except Exception:
                        pass
            return page

        def _wrapped_ctx_close(self_ctx: Any, *args: Any, **kwargs: Any) -> Any:
            rec = state.current
            if rec is not None:
                for cdp in list(rec.cdp_sessions):
                    try:
                        cdp.send("Page.stopScreencast")
                    except Exception:
                        pass
                rec.cdp_sessions.clear()
                for seg in reversed(rec.segments):
                    if seg.context is self_ctx and seg.closed_at is None:
                        seg.closed_at = time.monotonic()
                        break
            return state._orig_ctx_close(self_ctx, *args, **kwargs)

        BrowserType.launch = _wrapped_launch  # type: ignore[method-assign]
        Browser.new_context = _wrapped_new_context  # type: ignore[method-assign]
        BrowserContext.new_page = _wrapped_new_page  # type: ignore[method-assign]
        BrowserContext.close = _wrapped_ctx_close  # type: ignore[method-assign]
        self._patched = True

    def uninstall_playwright_hooks(self) -> None:
        if not self._patched:
            return
        try:
            from playwright.sync_api._generated import (
                Browser,
                BrowserContext,
                BrowserType,
            )

            BrowserType.launch = self._orig_launch  # type: ignore[method-assign]
            Browser.new_context = self._orig_new_context  # type: ignore[method-assign]
            BrowserContext.new_page = self._orig_new_page  # type: ignore[method-assign]
            BrowserContext.close = self._orig_ctx_close  # type: ignore[method-assign]
        except Exception:
            pass
        self._patched = False


_STATE_KEY = pytest.StashKey[_StudioState]()


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("pw-bdd-studio")
    group.addoption(
        "--studio-job",
        action="store",
        default="",
        help="Path to pw-bdd-studio job JSON file.",
    )


def _get_state(config: pytest.Config) -> _StudioState | None:
    return config.stash.get(_STATE_KEY, None)


def pytest_sessionstart(session: pytest.Session) -> None:
    job_path = str(session.config.getoption("--studio-job") or "").strip()
    if not job_path:
        return
    job = json.loads(Path(job_path).read_text(encoding="utf-8"))
    state = _StudioState(job)
    state.install_playwright_hooks()
    session.config.stash[_STATE_KEY] = state
    state.emit({"type": "run_started", "run_id": job.get("run_id"), "total_selected": len(state.selected_keys)})


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    state = _get_state(session.config)
    if state is None:
        return
    state.uninstall_playwright_hooks()
    passed = sum(1 for r in state.results if r.get("status") == "passed")
    failed = sum(1 for r in state.results if r.get("status") == "failed")
    state.emit(
        {
            "type": "run_finished",
            "exitstatus": int(exitstatus),
            "passed": passed,
            "failed": failed,
            "total": len(state.results),
        }
    )


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    state = _get_state(config)
    if state is None:
        return
    from pytest_bdd.scenario import (
        registry_get_safe,
        scenario_wrapper_template_registry,
    )

    wanted_index = {key: i for i, key in enumerate(state.selected_keys)}
    selected: list[tuple[int, int, pytest.Item]] = []
    deselected: list[pytest.Item] = []

    for orig_pos, item in enumerate(items):
        tmpl = registry_get_safe(scenario_wrapper_template_registry, getattr(item, "obj", None))
        if tmpl is None:
            deselected.append(item)
            continue
        rel_feature = os.path.relpath(tmpl.feature.filename, state.features_dir).replace("\\", "/")
        base_key = f"{rel_feature}::{tmpl.name}"
        call_id = ""
        if hasattr(item, "callspec") and getattr(item.callspec, "id", None):
            call_id = str(item.callspec.id)
        full_key = f"{base_key}::{call_id}" if call_id else base_key

        matched_key = None
        if full_key in wanted_index:
            matched_key = full_key
        elif base_key in wanted_index:
            matched_key = base_key

        if matched_key is None:
            deselected.append(item)
            continue

        if state.include_ignored:
            item.own_markers = [m for m in item.own_markers if m.name != "skip"]

        state.item_key_map[item.nodeid] = base_key
        selected.append((wanted_index[matched_key], orig_pos, item))

    selected.sort(key=lambda t: (t[0], t[1]))
    items[:] = [t[2] for t in selected]
    if deselected:
        config.hook.pytest_deselected(items=deselected)


def pytest_bdd_before_scenario(request: pytest.FixtureRequest, feature: Any, scenario: Any) -> None:
    state = _get_state(request.config)
    if state is None:
        return
    idx = state.scenario_counter
    state.scenario_counter += 1
    rel_feature = os.path.relpath(feature.filename, state.features_dir).replace("\\", "/")
    base_key = f"{rel_feature}::{scenario.name}"
    tags = sorted(feature.tags | scenario.tags)
    tc_id = next((t for t in tags if t.startswith("TC-")), "")
    example_id = ""
    if hasattr(request.node, "callspec") and getattr(request.node.callspec, "id", None):
        example_id = str(request.node.callspec.id)

    scen_dir = state.run_dir / "scenarios" / f"{idx:03d}"
    raw_dir = scen_dir / "raw_videos"
    steps_dir = scen_dir / "steps"
    scen_dir.mkdir(parents=True, exist_ok=True)
    steps_dir.mkdir(parents=True, exist_ok=True)

    state.current = _ScenarioRecorder(
        index=idx,
        scenario_key=base_key,
        nodeid=request.node.nodeid,
        tc_id=tc_id,
        feature_name=feature.name or Path(rel_feature).stem,
        feature_rel_path=rel_feature,
        scenario_name=scenario.name,
        scenario_dir=scen_dir,
        raw_videos_dir=raw_dir,
        steps_dir=steps_dir,
        started_at=time.monotonic(),
        example_id=example_id,
    )
    state.emit(
        {
            "type": "scenario_started",
            "scenario_idx": idx,
            "scenario_key": base_key,
            "tc_id": tc_id,
            "scenario_name": scenario.name,
            "example_id": example_id,
            "step_count": len(scenario.steps),
        }
    )


def pytest_bdd_before_step_call(
    request: pytest.FixtureRequest,
    feature: Any,
    scenario: Any,
    step: Any,
    step_func: Any,
    step_func_args: dict[str, Any],
) -> None:
    state = _get_state(request.config)
    if state is None or state.current is None:
        return
    rec = state.current
    step_idx = len(rec.steps)
    resolved = state.annotations.resolve_steps_for_purpose(
        rec.scenario_key,
        [{"index": step_idx, "keyword": step.keyword, "name": step.name}],
        state.purpose_id,
    )
    caption = resolved["steps"][0] if resolved["steps"] else {}
    step_rec = {
        "index": step_idx,
        "keyword": step.keyword,
        "name": step.name,
        "line_number": step.line_number,
        "started_at": time.monotonic(),
        "ended_at": time.monotonic(),
        "status": "running",
        "error": "",
        "screenshot_rel": "",
        "caption_title": caption.get("title", ""),
        "caption_body": caption.get("body", ""),
    }
    rec.active_step = step_rec
    state.emit(
        {
            "type": "step_started",
            "scenario_idx": rec.index,
            "step_index": step_idx,
            "keyword": step.keyword,
            "name": step.name,
            "caption_title": caption.get("title", ""),
            "caption_body": caption.get("body", ""),
            "highlight_note": caption.get("highlight_note", ""),
        }
    )


def pytest_bdd_after_step(
    request: pytest.FixtureRequest,
    feature: Any,
    scenario: Any,
    step: Any,
    step_func: Any,
    step_func_args: dict[str, Any],
) -> None:
    state = _get_state(request.config)
    if state is None or state.current is None or state.current.active_step is None:
        return
    rec = state.current
    st = rec.active_step

    # Capture frame after step completes, then hold pause inside browser for readable video frames
    shot_rel = state.capture_frame(rec.steps_dir / f"step_{st['index']:02d}.jpg")
    if state.step_pause_ms > 0:
        page = rec.current_page
        try:
            if page is not None and not page.is_closed():
                page.wait_for_timeout(state.step_pause_ms)
            else:
                time.sleep(state.step_pause_ms / 1000.0)
        except Exception:
            time.sleep(state.step_pause_ms / 1000.0)
        if not shot_rel:
            shot_rel = state.capture_frame(rec.steps_dir / f"step_{st['index']:02d}.jpg")

    st["ended_at"] = time.monotonic()
    st["status"] = "passed"
    st["screenshot_rel"] = shot_rel or ""
    rec.steps.append(st)
    rec.active_step = None

    state.emit(
        {
            "type": "step_passed",
            "scenario_idx": rec.index,
            "step_index": st["index"],
            "keyword": st["keyword"],
            "name": st["name"],
            "duration_ms": int((st["ended_at"] - st["started_at"]) * 1000),
            "screenshot_rel": st["screenshot_rel"],
        }
    )


def pytest_bdd_step_error(
    request: pytest.FixtureRequest,
    feature: Any,
    scenario: Any,
    step: Any,
    step_func: Any,
    step_func_args: dict[str, Any],
    exception: Exception,
) -> None:
    state = _get_state(request.config)
    if state is None or state.current is None:
        return
    rec = state.current
    rec.outcome = "failed"
    rec.error_message = f"{type(exception).__name__}: {exception}"
    st = rec.active_step or {
        "index": len(rec.steps),
        "keyword": step.keyword,
        "name": step.name,
        "line_number": step.line_number,
        "started_at": time.monotonic(),
    }
    shot_rel = state.capture_frame(rec.steps_dir / f"step_{st['index']:02d}.jpg")
    st["ended_at"] = time.monotonic()
    st["status"] = "failed"
    st["error"] = rec.error_message
    st["screenshot_rel"] = shot_rel or ""
    rec.steps.append(st)
    rec.active_step = None
    state.emit(
        {
            "type": "step_failed",
            "scenario_idx": rec.index,
            "step_index": st["index"],
            "keyword": st["keyword"],
            "name": st["name"],
            "error": rec.error_message,
            "screenshot_rel": st["screenshot_rel"],
        }
    )


def _finalize_scenario_recording(state: _StudioState, rec: _ScenarioRecorder) -> None:
    if rec.finalized:
        return
    rec.finalized = True

    # Safety net: close any BrowserContext that wasn't closed by fixture teardown
    for seg in rec.segments:
        if seg.closed_at is None:
            try:
                seg.context.close()
            except Exception:
                seg.closed_at = time.monotonic()

    ended_at = rec.ended_at or time.monotonic()
    rec.ended_at = ended_at

    # Compute exact step timings from the scenario's screencast timeline (or wall clock)
    if rec.screencast_frames:
        first_ts = min(float(f["ts"]) for f in rec.screencast_frames)
        t_origin = min(rec.started_at, first_ts)
        # If first frame arrived after scenario started, align origin to first frame so captions match video
        t_origin = first_ts
        total_duration = max(0.5, round(ended_at - t_origin, 3))
        timed_steps = []
        for st in rec.steps:
            s_rel = max(0.0, float(st.get("started_at", t_origin)) - t_origin)
            e_rel = max(s_rel + 0.3, float(st.get("ended_at", t_origin)) - t_origin)
            timed_steps.append(
                {
                    **st,
                    "start_sec": round(min(s_rel, total_duration), 3),
                    "end_sec": round(min(e_rel, total_duration), 3),
                }
            )
    else:
        seg_dicts = [
            {
                "path": str(seg.saved_path) if seg.saved_path else "",
                "opened_at": seg.opened_at,
                "closed_at": seg.closed_at or ended_at,
                "duration_sec": seg.duration_sec,
            }
            for seg in rec.segments
        ]
        timed_steps, total_duration = compute_step_video_timings(rec.steps, seg_dicts)

    raw_video_rel = ""
    raw_video_path: Path | None = None
    if state.record_video:
        if rec.screencast_frames:
            raw_video_path = assemble_screencast_mp4(
                rec.scenario_dir,
                rec.screencast_frames,
                scenario_started_at=float(rec.screencast_frames[0]["ts"]),
                scenario_ended_at=ended_at,
                width=state.video_width,
                height=state.video_height,
            )
        if raw_video_path is None:
            raw_video_path = stitch_or_prepare_raw_video(
                rec.scenario_dir,
                [],
                timed_steps,
                scenario_title=rec.scenario_name,
                width=state.video_width,
                height=state.video_height,
            )
        if raw_video_path is not None and raw_video_path.is_file():
            raw_video_rel = str(raw_video_path.relative_to(state.run_dir)).replace("\\", "/")
            probed = probe_duration_sec(raw_video_path, fallback=total_duration)
            if probed > 0:
                total_duration = round(probed, 3)

    # Generate WebVTT tracks for all configured purposes, plus MP4 burn-in for the active purpose
    tracks: dict[str, str] = {}
    exports: dict[str, str] = {}
    purposes = state.annotations.list_purposes()

    for purpose in purposes:
        resolved = state.annotations.resolve_steps_for_purpose(
            rec.scenario_key,
            [
                {"index": st["index"], "keyword": st["keyword"], "name": st["name"]}
                for st in timed_steps
            ],
            purpose.id,
        )
        merged_timed = []
        for st, r_st in zip(timed_steps, resolved["steps"]):
            merged_timed.append({**st, **r_st})

        vtt_path = rec.scenario_dir / f"captions_{purpose.id}.vtt"
        write_webvtt(vtt_path, merged_timed, speed_factor=state.video_speed_factor)
        tracks[purpose.id] = str(vtt_path.relative_to(state.run_dir)).replace("\\", "/")

        if (
            state.record_video
            and state.burn_captions
            and purpose.id == state.purpose_id
            and raw_video_path is not None
            and is_ffmpeg_available()
        ):
            mp4_path = export_annotated_mp4(
                rec.scenario_dir,
                raw_video_path=raw_video_path,
                timed_steps=merged_timed,
                purpose=PurposeProfile(**purpose.model_dump()),
                scenario_title=rec.scenario_name,
                tc_id=rec.tc_id,
                width=state.video_width,
                height=state.video_height,
                caption_layout=state.caption_layout,
                video_speed_factor=state.video_speed_factor,
            )
            if mp4_path is not None and mp4_path.is_file():
                exports[purpose.id] = str(mp4_path.relative_to(state.run_dir)).replace("\\", "/")

    result = {
        "index": rec.index,
        "scenario_key": rec.scenario_key,
        "tc_id": rec.tc_id,
        "feature_name": rec.feature_name,
        "feature_rel_path": rec.feature_rel_path,
        "scenario_name": rec.scenario_name,
        "example_id": rec.example_id,
        "status": rec.outcome,
        "error": rec.error_message,
        "duration_sec": total_duration,
        "wall_duration_sec": round(time.monotonic() - rec.started_at, 3),
        "raw_video_rel": raw_video_rel,
        "tracks": tracks,
        "exports": exports,
        "caption_layout": state.caption_layout,
        "video_speed_factor": state.video_speed_factor,
        "video_width": state.video_width,
        "video_height": state.video_height,
        "steps": [
            {
                "index": st["index"],
                "keyword": st["keyword"],
                "name": st["name"],
                "status": st["status"],
                "error": st.get("error", ""),
                "start_sec": st["start_sec"],
                "end_sec": st["end_sec"],
                "screenshot_rel": st.get("screenshot_rel", ""),
            }
            for st in timed_steps
        ],
    }
    (rec.scenario_dir / "scenario_result.json").write_text(
        json.dumps(result, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    state.results.append(result)
    state.emit(
        {
            "type": "scenario_finished",
            "scenario_idx": rec.index,
            "scenario_key": rec.scenario_key,
            "status": rec.outcome,
            "duration_sec": total_duration,
            "raw_video_rel": raw_video_rel,
            "exports": exports,
        }
    )


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_teardown(item: pytest.Item) -> Any:
    """Finalize recorded .webm files and burn captions AFTER host fixtures close contexts."""
    yield
    state = _get_state(item.config)
    if state is None or state.current is None:
        return
    rec = state.current
    if rec.nodeid == item.nodeid:
        _finalize_scenario_recording(state, rec)
        state.current = None
