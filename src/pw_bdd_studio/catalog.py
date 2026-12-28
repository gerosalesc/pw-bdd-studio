"""Gherkin feature & scenario catalog discovery via pytest-bdd's official parser."""

from __future__ import annotations

import os
from pathlib import Path
import re

from pytest_bdd.feature import get_features

from .annotations import AnnotationsStore
from .config import StudioConfig
from .models import CatalogFeature, CatalogResponse, CatalogScenario, CatalogStep

_TC_ID_RE = re.compile(r"^TC-[A-Z0-9-]+$")


def load_catalog(
    config: StudioConfig,
    annotations: AnnotationsStore | None = None,
) -> CatalogResponse:
    """Parse all .feature files under config.features_dir into a structured catalog."""
    if not config.features_dir.is_dir():
        return CatalogResponse(
            project_name=config.project_name,
            features_dir=str(config.features_dir),
            roles=[],
            all_tags=[],
            total_features=0,
            total_scenarios=0,
            ignored_count=0,
            features=[],
        )

    ignored_set = {t.lstrip("@") for t in config.ignored_tags}
    raw_features = get_features([str(config.features_dir)])
    features_out: list[CatalogFeature] = []
    roles_set: set[str] = set()
    tags_set: set[str] = set()
    total_scenarios = 0
    ignored_count = 0

    for feat in sorted(raw_features, key=lambda f: f.filename):
        rel_path = os.path.relpath(feat.filename, config.features_dir).replace("\\", "/")
        parts = Path(rel_path).parts
        role_group = parts[0] if len(parts) > 1 else "general"
        roles_set.add(role_group)
        feat_tags = sorted(t.lstrip("@") for t in feat.tags)
        tags_set.update(feat_tags)

        scenarios_out: list[CatalogScenario] = []
        for scen_name, tmpl in feat.scenarios.items():
            rule_tags = tmpl.rule.tags if tmpl.rule is not None else set()
            combined_tags = sorted(
                t.lstrip("@") for t in (feat.tags | tmpl.tags | rule_tags)
            )
            tags_set.update(combined_tags)

            tc_id = next((t for t in combined_tags if _TC_ID_RE.match(t)), "")
            is_ignored = bool(set(combined_tags) & ignored_set)
            if is_ignored:
                ignored_count += 1

            rendered = tmpl.render({})
            steps_out = [
                CatalogStep(
                    index=idx,
                    keyword=st.keyword,
                    name=st.name,
                    line_number=st.line_number,
                )
                for idx, st in enumerate(rendered.steps)
            ]

            example_rows: list[dict[str, str]] = []
            if tmpl.templated and tmpl.examples:
                for ex in tmpl.examples:
                    for ctx in ex.as_contexts():
                        example_rows.append({str(k): str(v) for k, v in ctx.items()})

            scenario_key = f"{rel_path}::{scen_name}"
            annotated_purposes = (
                annotations.get_annotated_purposes(scenario_key)
                if annotations is not None
                else []
            )

            scenarios_out.append(
                CatalogScenario(
                    scenario_key=scenario_key,
                    tc_id=tc_id,
                    role_group=role_group,
                    feature_name=feat.name or Path(rel_path).stem,
                    feature_rel_path=rel_path,
                    scenario_name=scen_name,
                    line_number=tmpl.line_number,
                    tags=combined_tags,
                    is_ignored=is_ignored,
                    templated=bool(tmpl.templated),
                    steps=steps_out,
                    example_rows=example_rows,
                    annotated_purposes=annotated_purposes,
                )
            )
            total_scenarios += 1

        features_out.append(
            CatalogFeature(
                feature_rel_path=rel_path,
                feature_name=feat.name or Path(rel_path).stem,
                role_group=role_group,
                tags=feat_tags,
                scenarios=scenarios_out,
            )
        )

    return CatalogResponse(
        project_name=config.project_name,
        features_dir=str(config.features_dir),
        roles=sorted(roles_set),
        all_tags=sorted(tags_set),
        total_features=len(features_out),
        total_scenarios=total_scenarios,
        ignored_count=ignored_count,
        features=features_out,
    )


def find_scenario_in_catalog(
    catalog: CatalogResponse, scenario_key: str
) -> CatalogScenario | None:
    """Look up a scenario by exact scenario_key (ignoring optional example suffix)."""
    base_key = scenario_key
    parts = scenario_key.split("::")
    if len(parts) > 2:
        base_key = f"{parts[0]}::{parts[1]}"
    for feat in catalog.features:
        for scen in feat.scenarios:
            if scen.scenario_key == scenario_key or scen.scenario_key == base_key:
                return scen
    return None
