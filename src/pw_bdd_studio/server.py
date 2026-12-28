"""FastAPI server exposing the pw-bdd-studio Web UI and REST/SSE APIs."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Response
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .annotations import AnnotationsStore
from .catalog import find_scenario_in_catalog, load_catalog
from .config import StudioConfig, load_config
from .models import (
    ExportVideoRequest,
    PurposeProfile,
    RunCreateRequest,
    ScenarioAnnotationSaveRequest,
    ScenarioPurposeAnnotation,
)
from .runner import RunManager
from .video_processor import is_ffmpeg_available, is_ffprobe_available

_STATIC_DIR = Path(__file__).parent / "static"


def create_studio_app(config: StudioConfig | None = None) -> FastAPI:
    """Create a standalone FastAPI app wired to a target pytest-bdd + Playwright project."""
    cfg = config or load_config()
    annotations = AnnotationsStore(cfg.annotations_file)
    runner = RunManager(cfg, annotations)

    app = FastAPI(title=f"Playwright BDD Studio — {cfg.project_name}", version="0.1.0")
    app.mount("/static", StaticFiles(directory=str(_STATIC_DIR)), name="static")

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(str(_STATIC_DIR / "index.html"))

    @app.get("/api/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/studio/info")
    def studio_info() -> dict[str, Any]:
        return {
            "project_name": cfg.project_name,
            "project_root": str(cfg.project_root),
            "features_dir": str(cfg.features_dir),
            "pytest_target": cfg.pytest_target,
            "ignored_tags": cfg.ignored_tags,
            "default_video_width": cfg.default_video_width,
            "default_video_height": cfg.default_video_height,
            "ffmpeg_available": is_ffmpeg_available(),
            "ffprobe_available": is_ffprobe_available(),
            "headed_available": bool(os.getenv("DISPLAY") or os.getenv("WAYLAND_DISPLAY")),
        }

    @app.get("/api/catalog")
    def get_catalog() -> dict[str, Any]:
        annotations.reload()
        return load_catalog(cfg, annotations).model_dump()

    @app.get("/api/purposes")
    def list_purposes() -> list[dict[str, Any]]:
        annotations.reload()
        return [p.model_dump() for p in annotations.list_purposes()]

    @app.post("/api/purposes")
    def upsert_purpose(profile: PurposeProfile) -> dict[str, Any]:
        saved = annotations.upsert_purpose(profile)
        return saved.model_dump()

    @app.delete("/api/purposes/{purpose_id}")
    def delete_purpose(purpose_id: str) -> dict[str, Any]:
        try:
            removed = annotations.delete_purpose(purpose_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not removed:
            raise HTTPException(status_code=404, detail="Propósito no encontrado.")
        return {"deleted": purpose_id}

    @app.get("/api/annotations/{scenario_key:path}")
    def get_annotations(scenario_key: str) -> dict[str, Any]:
        annotations.reload()
        cat = load_catalog(cfg, annotations)
        scen = find_scenario_in_catalog(cat, scenario_key)
        if scen is None:
            raise HTTPException(status_code=404, detail="Escenario no encontrado.")
        purposes = annotations.list_purposes()
        by_purpose = {
            p.id: annotations.resolve_steps_for_purpose(
                scen.scenario_key, scen.steps, p.id
            )
            for p in purposes
        }
        return {
            "scenario_key": scen.scenario_key,
            "tc_id": scen.tc_id,
            "scenario_name": scen.scenario_name,
            "feature_name": scen.feature_name,
            "steps": [s.model_dump() for s in scen.steps],
            "purposes": [p.model_dump() for p in purposes],
            "annotations_by_purpose": by_purpose,
        }

    @app.put("/api/annotations/{scenario_key:path}")
    def save_annotations(
        scenario_key: str,
        payload: ScenarioAnnotationSaveRequest,
    ) -> dict[str, Any]:
        cat = load_catalog(cfg, annotations)
        scen = find_scenario_in_catalog(cat, scenario_key)
        if scen is None:
            raise HTTPException(status_code=404, detail="Escenario no encontrado.")
        saved = annotations.save_scenario_purpose(
            scen.scenario_key,
            ScenarioPurposeAnnotation(
                purpose_id=payload.purpose_id,
                intro_title=payload.intro_title,
                intro_body=payload.intro_body,
                steps=payload.steps,
            ),
        )
        return {
            "saved": True,
            "scenario_key": scen.scenario_key,
            "purpose_id": saved.purpose_id,
            "resolved": annotations.resolve_steps_for_purpose(
                scen.scenario_key, scen.steps, saved.purpose_id
            ),
        }

    @app.post("/api/runs")
    def create_run(req: RunCreateRequest) -> dict[str, Any]:
        try:
            return runner.start_run(req)
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.get("/api/runs")
    def list_runs() -> list[dict[str, Any]]:
        return runner.list_runs()

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: str) -> dict[str, Any]:
        data = runner.get_run(run_id)
        if data is None:
            raise HTTPException(status_code=404, detail="Ejecución no encontrada.")
        return data

    @app.post("/api/runs/{run_id}/stop")
    def stop_run(run_id: str) -> dict[str, Any]:
        stopped = runner.stop_run(run_id)
        if not stopped:
            raise HTTPException(status_code=404, detail="La ejecución no está activa.")
        return {"stopped": True, "run_id": run_id}

    @app.delete("/api/runs/{run_id}")
    def delete_run(run_id: str) -> dict[str, Any]:
        try:
            deleted = runner.delete_run(run_id)
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not deleted:
            raise HTTPException(status_code=404, detail="Ejecución no encontrada.")
        return {"deleted": True, "run_id": run_id}

    @app.get("/api/runs/{run_id}/events")
    async def stream_events(run_id: str) -> StreamingResponse:
        run_dir = runner.runs_dir / run_id
        if not run_dir.is_dir():
            raise HTTPException(status_code=404, detail="Ejecución no encontrada.")
        events_file = run_dir / "events.jsonl"

        async def _gen():
            offset = 0
            idle_after_done = 0
            while True:
                if events_file.is_file():
                    with events_file.open("r", encoding="utf-8") as fh:
                        fh.seek(offset)
                        lines = fh.readlines()
                        offset = fh.tell()
                    for line in lines:
                        line = line.strip()
                        if line:
                            yield f"data: {line}\n\n"
                            try:
                                evt = json.loads(line)
                                if evt.get("type") == "run_closed":
                                    return
                            except Exception:
                                pass
                if not runner.is_active(run_id):
                    idle_after_done += 1
                    if idle_after_done > 15:
                        yield f"data: {json.dumps({'type': 'stream_eof', 'run_id': run_id})}\n\n"
                        return
                await asyncio.sleep(0.25)

        return StreamingResponse(
            _gen(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.get("/api/runs/{run_id}/live-frame")
    def get_live_frame(run_id: str) -> Response:
        frame_path = (runner.runs_dir / run_id / "live_frame.jpg").resolve()
        if not str(frame_path).startswith(str(runner.runs_dir.resolve())):
            raise HTTPException(status_code=400, detail="Ruta inválida.")
        if not frame_path.is_file():
            return Response(status_code=204)
        return FileResponse(
            str(frame_path),
            media_type="image/jpeg",
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/api/runs/{run_id}/scenarios/{scenario_idx}/export")
    def export_video(
        run_id: str,
        scenario_idx: int,
        req: ExportVideoRequest,
    ) -> dict[str, Any]:
        try:
            return runner.reexport_scenario_video(run_id, scenario_idx, req)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/runs/{run_id}/media/{rel_path:path}")
    def get_media(run_id: str, rel_path: str) -> FileResponse:
        run_root = (runner.runs_dir / run_id).resolve()
        target = (run_root / rel_path).resolve()
        if not str(target).startswith(str(run_root)) or not target.is_file():
            raise HTTPException(status_code=404, detail="Archivo no encontrado.")
        suffix = target.suffix.lower()
        media_type = {
            ".mp4": "video/mp4",
            ".webm": "video/webm",
            ".vtt": "text/vtt; charset=utf-8",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".png": "image/png",
            ".json": "application/json",
        }.get(suffix, "application/octet-stream")
        return FileResponse(str(target), media_type=media_type)

    return app
