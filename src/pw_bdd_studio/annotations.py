"""Persistent multi-purpose explanatory step annotations store."""

from __future__ import annotations

import json
from pathlib import Path
import re
import threading
from typing import Any

from .models import (
    CatalogStep,
    PurposeProfile,
    ScenarioPurposeAnnotation,
    StepAnnotation,
)

BUILTIN_PURPOSES: list[PurposeProfile] = [
    PurposeProfile(
        id="end_user",
        label="Manual de Usuario (Usuarios Finales)",
        badge_text="MANUAL DE USUARIO",
        accent_color="#10b981",
        description="Guía paso a paso en lenguaje claro para usuarios finales, sin jerga técnica de pruebas.",
        builtin=True,
    ),
    PurposeProfile(
        id="qa_training",
        label="Entrenamiento QA (QA Testers)",
        badge_text="ENTRENAMIENTO QA",
        accent_color="#f59e0b",
        description="Explica pasos Gherkin (Given/When/Then), validaciones esperadas, roles y criterios de prueba para QA.",
        builtin=True,
    ),
]


def _humanize_step_for_end_user(keyword: str, text: str) -> tuple[str, str]:
    clean = re.sub(r"\s+", " ", (text or "").strip())
    short_title = clean[:90] + ("…" if len(clean) > 90 else "")
    kw = (keyword or "").lower()
    if kw == "given":
        return f"Contexto inicial: {short_title}", "Estado previo necesario antes de iniciar la acción en pantalla."
    if kw == "when":
        return f"Acción: {short_title}", "Realiza esta interacción dentro de la aplicación."
    if kw == "then":
        return f"Resultado esperado: {short_title}", "Confirma que la pantalla muestra esta información o cambio."
    return short_title, "Paso de guía para completar el flujo."


def _humanize_step_for_qa(keyword: str, text: str) -> tuple[str, str]:
    kw = (keyword or "Step").strip()
    clean = re.sub(r"\s+", " ", (text or "").strip())
    title = f"[{kw}] {clean}"
    if kw.lower() == "given":
        body = "Precondición / fixture: verifica que el entorno, rol y datos de prueba estén listos antes de actuar."
    elif kw.lower() == "when":
        body = "Disparador (UI o API): ejecuta la acción bajo prueba y observa solicitudes de red o cambios de estado."
    elif kw.lower() == "then":
        body = "Aserción esperada: valida que el resultado visible, contrato HTTP o persistencia coincida con el criterio."
    else:
        body = "Paso adicional dentro del escenario automatizado de QA."
    return title[:180], body


def build_default_step_annotation(
    step: CatalogStep | dict[str, Any],
    purpose_id: str,
) -> StepAnnotation:
    """Create a sensible audience-aware draft annotation for a Gherkin step."""
    if isinstance(step, CatalogStep):
        idx, kw, name = step.index, step.keyword, step.name
    else:
        idx = int(step.get("index", 0))
        kw = str(step.get("keyword", "Step"))
        name = str(step.get("name", ""))
    sig = f"{kw} {name}"
    if purpose_id == "qa_training":
        title, body = _humanize_step_for_qa(kw, name)
        note = f"Criterio QA ({kw})"
    elif purpose_id == "end_user":
        title, body = _humanize_step_for_end_user(kw, name)
        note = ""
    else:
        title = name[:140]
        body = f"Paso ({kw}) del escenario."
        note = ""
    return StepAnnotation(
        step_index=idx,
        step_signature=sig,
        title=title,
        body=body,
        highlight_note=note,
        enabled=True,
    )


class AnnotationsStore:
    """JSON-backed store for audience purpose profiles and per-scenario step explanations."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()
        self._data: dict[str, Any] = {"version": 1, "purposes": [], "scenarios": {}}
        self._load()

    def _load(self) -> None:
        with self._lock:
            if self.path.is_file():
                try:
                    raw = json.loads(self.path.read_text(encoding="utf-8"))
                    if isinstance(raw, dict):
                        self._data = {
                            "version": 1,
                            "purposes": list(raw.get("purposes") or []),
                            "scenarios": dict(raw.get("scenarios") or {}),
                        }
                except Exception:
                    self._data = {"version": 1, "purposes": [], "scenarios": {}}
            self._ensure_builtin_purposes_unlocked()

    def _ensure_builtin_purposes_unlocked(self) -> None:
        by_id: dict[str, dict[str, Any]] = {}
        for p in self._data.get("purposes", []):
            if isinstance(p, dict) and p.get("id"):
                by_id[str(p["id"])] = p
        merged: list[dict[str, Any]] = []
        for bp in BUILTIN_PURPOSES:
            if bp.id in by_id:
                existing = dict(by_id.pop(bp.id))
                existing["builtin"] = True
                merged.append(existing)
            else:
                merged.append(bp.model_dump())
        for extra in by_id.values():
            extra_copy = dict(extra)
            extra_copy["builtin"] = False
            merged.append(extra_copy)
        self._data["purposes"] = merged

    def _save_unlocked(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(
            json.dumps(self._data, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        tmp.replace(self.path)

    def reload(self) -> None:
        self._load()

    def list_purposes(self) -> list[PurposeProfile]:
        with self._lock:
            self._ensure_builtin_purposes_unlocked()
            return [PurposeProfile(**p) for p in self._data["purposes"]]

    def get_purpose(self, purpose_id: str) -> PurposeProfile:
        for p in self.list_purposes():
            if p.id == purpose_id:
                return p
        return BUILTIN_PURPOSES[0]

    def upsert_purpose(self, profile: PurposeProfile) -> PurposeProfile:
        with self._lock:
            self._ensure_builtin_purposes_unlocked()
            purposes = self._data["purposes"]
            for i, existing in enumerate(purposes):
                if existing["id"] == profile.id:
                    updated = profile.model_dump()
                    updated["builtin"] = bool(existing.get("builtin", False))
                    purposes[i] = updated
                    self._save_unlocked()
                    return PurposeProfile(**updated)
            new_obj = profile.model_dump()
            new_obj["builtin"] = False
            purposes.append(new_obj)
            self._save_unlocked()
            return PurposeProfile(**new_obj)

    def delete_purpose(self, purpose_id: str) -> bool:
        with self._lock:
            self._ensure_builtin_purposes_unlocked()
            for existing in self._data["purposes"]:
                if existing["id"] == purpose_id:
                    if existing.get("builtin"):
                        raise ValueError("Cannot delete a built-in purpose profile.")
                    self._data["purposes"] = [
                        p for p in self._data["purposes"] if p["id"] != purpose_id
                    ]
                    self._save_unlocked()
                    return True
            return False

    def get_annotated_purposes(self, scenario_key: str) -> list[str]:
        with self._lock:
            entry = self._data.get("scenarios", {}).get(scenario_key, {})
            if not isinstance(entry, dict):
                return []
            return sorted(k for k, v in entry.items() if isinstance(v, dict) and v.get("steps"))

    def get_scenario_annotations(self, scenario_key: str) -> dict[str, ScenarioPurposeAnnotation]:
        with self._lock:
            entry = self._data.get("scenarios", {}).get(scenario_key, {})
            out: dict[str, ScenarioPurposeAnnotation] = {}
            if isinstance(entry, dict):
                for pid, payload in entry.items():
                    if isinstance(payload, dict):
                        out[pid] = ScenarioPurposeAnnotation(
                            purpose_id=pid,
                            intro_title=str(payload.get("intro_title") or ""),
                            intro_body=str(payload.get("intro_body") or ""),
                            steps=[
                                StepAnnotation(**st)
                                for st in (payload.get("steps") or [])
                                if isinstance(st, dict)
                            ],
                        )
            return out

    def save_scenario_purpose(
        self, scenario_key: str, annotation: ScenarioPurposeAnnotation
    ) -> ScenarioPurposeAnnotation:
        with self._lock:
            scenarios = self._data.setdefault("scenarios", {})
            entry = scenarios.setdefault(scenario_key, {})
            entry[annotation.purpose_id] = annotation.model_dump()
            self._save_unlocked()
            return annotation

    def resolve_steps_for_purpose(
        self,
        scenario_key: str,
        steps: list[CatalogStep] | list[dict[str, Any]],
        purpose_id: str,
    ) -> dict[str, Any]:
        """Merge saved step annotations (by index or signature) with audience-aware drafts."""
        saved_map = self.get_scenario_annotations(scenario_key)
        saved = saved_map.get(purpose_id)
        by_index: dict[int, StepAnnotation] = {}
        by_sig: dict[str, StepAnnotation] = {}
        if saved is not None:
            for st in saved.steps:
                by_index[st.step_index] = st
                if st.step_signature:
                    by_sig[st.step_signature] = st

        resolved_steps: list[dict[str, Any]] = []
        for idx, step in enumerate(steps):
            if isinstance(step, CatalogStep):
                s_idx, kw, name = step.index, step.keyword, step.name
            else:
                s_idx = int(step.get("index", idx))
                kw = str(step.get("keyword", "Step"))
                name = str(step.get("name", ""))
            sig = f"{kw} {name}"
            matched = by_index.get(s_idx) or by_sig.get(sig)
            if matched is not None:
                is_custom = True
                ann = matched.model_copy(
                    update={"step_index": s_idx, "step_signature": sig}
                )
            else:
                is_custom = False
                ann = build_default_step_annotation(
                    CatalogStep(index=s_idx, keyword=kw, name=name, line_number=0),
                    purpose_id,
                )
            resolved_steps.append(
                {
                    **ann.model_dump(),
                    "keyword": kw,
                    "gherkin_text": name,
                    "is_custom": is_custom,
                }
            )

        return {
            "purpose_id": purpose_id,
            "intro_title": saved.intro_title if saved else "",
            "intro_body": saved.intro_body if saved else "",
            "is_customized": saved is not None and bool(saved.steps),
            "steps": resolved_steps,
        }
