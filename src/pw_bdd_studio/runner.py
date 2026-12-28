"""Subprocess run manager for executing, monitoring, stopping, and re-exporting BDD video runs."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time
from typing import Any
import uuid

from .annotations import AnnotationsStore
from .config import StudioConfig
from .models import ExportVideoRequest, RunCreateRequest
from .video_processor import export_annotated_mp4, is_ffmpeg_available, write_webvtt


class RunManager:
    """Manages Studio test runs persisted under config.storage_dir/runs/."""

    def __init__(self, config: StudioConfig, annotations: AnnotationsStore) -> None:
        self.config = config
        self.annotations = annotations
        self.runs_dir = self.config.storage_dir / "runs"
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._procs: dict[str, subprocess.Popen[str]] = {}
        self._active_run_id: str | None = None
        self._supports_ignore_flag: bool | None = None

    def _check_include_ignored_supported(self) -> bool:
        if self._supports_ignore_flag is not None:
            return self._supports_ignore_flag
        flag = (self.config.include_ignored_flag or "").strip()
        if not flag:
            self._supports_ignore_flag = False
            return False
        try:
            proc = subprocess.run(
                [sys.executable, "-m", "pytest", self.config.pytest_target, "--help"],
                cwd=str(self.config.project_root),
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            self._supports_ignore_flag = flag in (proc.stdout or "")
        except Exception:
            self._supports_ignore_flag = False
        return self._supports_ignore_flag

    def start_run(self, req: RunCreateRequest) -> dict[str, Any]:
        with self._lock:
            if self._active_run_id and self._active_run_id in self._procs:
                proc = self._procs[self._active_run_id]
                if proc.poll() is None:
                    raise RuntimeError(
                        f"Ya hay una ejecución activa ({self._active_run_id}). Detenla o espera a que termine."
                    )

            run_id = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_") + uuid.uuid4().hex[:6]
            run_dir = self.runs_dir / run_id
            run_dir.mkdir(parents=True, exist_ok=True)

            job = {
                "run_id": run_id,
                "created_at": datetime.now(timezone.utc).isoformat(),
                "project_name": self.config.project_name,
                "features_dir": str(self.config.features_dir),
                "annotations_file": str(self.config.annotations_file),
                "run_dir": str(run_dir),
                "scenario_keys": list(req.scenario_keys),
                "purpose_id": req.purpose_id,
                "preset": req.speed.preset,
                "slow_mo_ms": int(req.speed.slow_mo_ms),
                "step_pause_ms": int(req.speed.step_pause_ms),
                "video_speed_factor": float(req.speed.video_speed_factor),
                "record_video": bool(req.record_video),
                "burn_captions": bool(req.burn_captions),
                "caption_layout": req.caption_layout,
                "headed": bool(req.headed),
                "include_ignored": bool(req.include_ignored),
                "video_width": (int(req.video_width) // 2) * 2,
                "video_height": (int(req.video_height) // 2) * 2,
            }
            job_file = run_dir / "job.json"
            job_file.write_text(json.dumps(job, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

            summary = {
                "run_id": run_id,
                "status": "running",
                "created_at": job["created_at"],
                "finished_at": None,
                "exit_code": None,
                "purpose_id": req.purpose_id,
                "speed": req.speed.model_dump(),
                "record_video": req.record_video,
                "burn_captions": req.burn_captions,
                "caption_layout": req.caption_layout,
                "headed": req.headed,
                "include_ignored": req.include_ignored,
                "selected_count": len(req.scenario_keys),
                "scenario_keys": list(req.scenario_keys),
                "scenarios": [],
            }
            (run_dir / "run_summary.json").write_text(
                json.dumps(summary, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )

            cmd = [
                sys.executable,
                "-m",
                "pytest",
                self.config.pytest_target,
                "-p",
                "pw_bdd_studio.pytest_plugin",
                f"--studio-job={job_file}",
                "-W",
                "ignore::pytest.PytestUnknownMarkWarning",
                "-q",
                "--tb=short",
                "--no-header",
            ]
            if req.include_ignored and self._check_include_ignored_supported():
                cmd.append(self.config.include_ignored_flag)
            cmd.extend(self.config.extra_pytest_args)

            env = dict(os.environ)
            env["PYTHONUNBUFFERED"] = "1"
            log_file = run_dir / "pytest.log"
            log_fh = log_file.open("w", encoding="utf-8")
            proc = subprocess.Popen(
                cmd,
                cwd=str(self.config.project_root),
                stdout=log_fh,
                stderr=subprocess.STDOUT,
                text=True,
                env=env,
            )
            self._procs[run_id] = proc
            self._active_run_id = run_id

            watcher = threading.Thread(
                target=self._watch_run,
                args=(run_id, proc, log_fh, run_dir),
                daemon=True,
            )
            watcher.start()
            return summary

    def _watch_run(
        self,
        run_id: str,
        proc: subprocess.Popen[str],
        log_fh: Any,
        run_dir: Path,
    ) -> None:
        exit_code = proc.wait()
        try:
            log_fh.close()
        except Exception:
            pass

        scenarios = self._load_scenarios_from_dir(run_dir)
        summary_file = run_dir / "run_summary.json"
        try:
            summary = json.loads(summary_file.read_text(encoding="utf-8"))
        except Exception:
            summary = {"run_id": run_id}

        was_stopped = summary.get("status") == "stopped"
        if was_stopped:
            final_status = "stopped"
        elif exit_code == 0 and all(s.get("status") == "passed" for s in scenarios):
            final_status = "passed"
        elif scenarios and any(s.get("status") == "failed" for s in scenarios):
            final_status = "failed"
        else:
            final_status = "passed" if exit_code == 0 else "failed"

        summary.update(
            {
                "status": final_status,
                "exit_code": int(exit_code),
                "finished_at": datetime.now(timezone.utc).isoformat(),
                "scenarios": scenarios,
            }
        )
        summary_file.write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

        events_file = run_dir / "events.jsonl"
        with events_file.open("a", encoding="utf-8") as efh:
            efh.write(
                json.dumps(
                    {
                        "ts": time.time(),
                        "type": "run_closed",
                        "run_id": run_id,
                        "status": final_status,
                        "exit_code": int(exit_code),
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )

        with self._lock:
            self._procs.pop(run_id, None)
            if self._active_run_id == run_id:
                self._active_run_id = None

    def _load_scenarios_from_dir(self, run_dir: Path) -> list[dict[str, Any]]:
        scen_root = run_dir / "scenarios"
        if not scen_root.is_dir():
            return []
        results: list[dict[str, Any]] = []
        for sub in sorted(scen_root.iterdir()):
            res_file = sub / "scenario_result.json"
            if res_file.is_file():
                try:
                    results.append(json.loads(res_file.read_text(encoding="utf-8")))
                except Exception:
                    continue
        return results

    def stop_run(self, run_id: str) -> bool:
        with self._lock:
            proc = self._procs.get(run_id)
            if proc is None or proc.poll() is not None:
                return False
            summary_file = self.runs_dir / run_id / "run_summary.json"
            if summary_file.is_file():
                try:
                    summary = json.loads(summary_file.read_text(encoding="utf-8"))
                    summary["status"] = "stopped"
                    summary_file.write_text(
                        json.dumps(summary, indent=2, ensure_ascii=False) + "\n",
                        encoding="utf-8",
                    )
                except Exception:
                    pass
            proc.terminate()
            return True

    def list_runs(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        if not self.runs_dir.is_dir():
            return items
        for sub in sorted(self.runs_dir.iterdir(), reverse=True):
            summary_file = sub / "run_summary.json"
            if not summary_file.is_file():
                continue
            try:
                data = json.loads(summary_file.read_text(encoding="utf-8"))
                if data.get("status") == "running" and not self.is_active(sub.name):
                    data["scenarios"] = self._load_scenarios_from_dir(sub)
                    data["status"] = "stopped"
                items.append(data)
            except Exception:
                continue
        return items

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        run_dir = self.runs_dir / run_id
        summary_file = run_dir / "run_summary.json"
        if not summary_file.is_file():
            return None
        data = json.loads(summary_file.read_text(encoding="utf-8"))
        data["scenarios"] = self._load_scenarios_from_dir(run_dir)
        log_file = run_dir / "pytest.log"
        data["log_tail"] = (
            log_file.read_text(encoding="utf-8", errors="replace")[-3000:]
            if log_file.is_file()
            else ""
        )
        return data

    def is_active(self, run_id: str) -> bool:
        with self._lock:
            proc = self._procs.get(run_id)
            return proc is not None and proc.poll() is None

    def delete_run(self, run_id: str) -> bool:
        if self.is_active(run_id):
            raise RuntimeError("No puedes eliminar una ejecución en curso.")
        run_dir = (self.runs_dir / run_id).resolve()
        if not str(run_dir).startswith(str(self.runs_dir.resolve())):
            raise ValueError("Invalid run_id")
        if not run_dir.is_dir():
            return False
        shutil.rmtree(run_dir)
        return True

    def reexport_scenario_video(
        self,
        run_id: str,
        scenario_idx: int,
        req: ExportVideoRequest,
    ) -> dict[str, Any]:
        """Re-render MP4 captions + WebVTT for any purpose without re-running Playwright."""
        run_dir = self.runs_dir / run_id
        scen_dir = run_dir / "scenarios" / f"{scenario_idx:03d}"
        res_file = scen_dir / "scenario_result.json"
        if not res_file.is_file():
            raise FileNotFoundError(f"Scenario recording {run_id}/{scenario_idx} not found.")

        result = json.loads(res_file.read_text(encoding="utf-8"))
        raw_rel = result.get("raw_video_rel") or ""
        raw_path = (run_dir / raw_rel).resolve() if raw_rel else None
        if raw_path is None or not raw_path.is_file():
            raise FileNotFoundError("Este escenario no tiene video base grabado.")

        purpose = self.annotations.get_purpose(req.purpose_id)
        steps = result.get("steps") or []
        resolved = self.annotations.resolve_steps_for_purpose(
            result["scenario_key"],
            [{"index": s["index"], "keyword": s["keyword"], "name": s["name"]} for s in steps],
            purpose.id,
        )
        merged = [{**s, **r} for s, r in zip(steps, resolved["steps"])]

        vtt_path = scen_dir / f"captions_{purpose.id}.vtt"
        write_webvtt(vtt_path, merged, speed_factor=req.video_speed_factor)
        vtt_rel = str(vtt_path.relative_to(run_dir)).replace("\\", "/")
        result.setdefault("tracks", {})[purpose.id] = vtt_rel

        mp4_rel = ""
        if is_ffmpeg_available():
            mp4_path = export_annotated_mp4(
                scen_dir,
                raw_video_path=raw_path,
                timed_steps=merged,
                purpose=purpose,
                scenario_title=result["scenario_name"],
                tc_id=result.get("tc_id", ""),
                width=int(result.get("video_width") or self.config.default_video_width),
                height=int(result.get("video_height") or self.config.default_video_height),
                caption_layout=req.caption_layout,
                video_speed_factor=req.video_speed_factor,
            )
            if mp4_path is not None and mp4_path.is_file():
                mp4_rel = str(mp4_path.relative_to(run_dir)).replace("\\", "/")
                result.setdefault("exports", {})[purpose.id] = mp4_rel

        res_file.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

        summary_file = run_dir / "run_summary.json"
        if summary_file.is_file():
            try:
                summary = json.loads(summary_file.read_text(encoding="utf-8"))
                summary["scenarios"] = self._load_scenarios_from_dir(run_dir)
                summary_file.write_text(
                    json.dumps(summary, indent=2, ensure_ascii=False) + "\n",
                    encoding="utf-8",
                )
            except Exception:
                pass

        return {
            "purpose_id": purpose.id,
            "track_rel": vtt_rel,
            "export_rel": mp4_rel,
            "ffmpeg_available": is_ffmpeg_available(),
            "scenario": result,
        }
