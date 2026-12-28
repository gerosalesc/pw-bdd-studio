"""Command-line interface for pw-bdd-studio (serve, init, list)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

import uvicorn

from .annotations import AnnotationsStore
from .catalog import load_catalog
from .config import load_config
from .server import create_studio_app

_STARTER_CONFIG = """[pw_bdd_studio]
project_name = "{name}"
features_dir = "tests/e2e/features"
pytest_target = "tests/e2e"
storage_dir = "tests/e2e/.studio"
annotations_file = "tests/e2e/studio_annotations.json"
ignored_tags = ["ignore"]
include_ignored_flag = "--include-ignored"
default_video_width = 1280
default_video_height = 800
"""


def _cmd_serve(args: argparse.Namespace) -> int:
    cfg = load_config(
        args.project_root,
        features_dir=args.features_dir,
        pytest_target=args.pytest_target,
    )
    app = create_studio_app(cfg)
    print(f"🎬 Playwright BDD Studio iniciado para: {cfg.project_name}")
    print(f"   Features: {cfg.features_dir}")
    print(f"   Web UI:   http://{args.host}:{args.port}")
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    return 0


def _cmd_init(args: argparse.Namespace) -> int:
    root = Path(args.project_root).resolve()
    toml_path = root / "pw_bdd_studio.toml"
    if not toml_path.exists():
        toml_path.write_text(_STARTER_CONFIG.format(name=root.name), encoding="utf-8")
        print(f"Creado: {toml_path}")
    else:
        print(f"Ya existe: {toml_path}")

    cfg = load_config(root)
    if not cfg.annotations_file.exists():
        store = AnnotationsStore(cfg.annotations_file)
        cfg.annotations_file.parent.mkdir(parents=True, exist_ok=True)
        cfg.annotations_file.write_text(
            json.dumps(
                {
                    "version": 1,
                    "purposes": [p.model_dump() for p in store.list_purposes()],
                    "scenarios": {},
                },
                indent=2,
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )
        print(f"Creado: {cfg.annotations_file}")
    else:
        print(f"Ya existe: {cfg.annotations_file}")
    return 0


def _cmd_list(args: argparse.Namespace) -> int:
    cfg = load_config(
        args.project_root,
        features_dir=args.features_dir,
        pytest_target=args.pytest_target,
    )
    store = AnnotationsStore(cfg.annotations_file)
    cat = load_catalog(cfg, store)
    print(f"Proyecto: {cat.project_name}")
    print(
        f"Features: {cat.total_features}  |  Escenarios: {cat.total_scenarios}  |  Ignorados: {cat.ignored_count}"
    )
    print(f"Roles:    {', '.join(cat.roles) or '(ninguno)'}")
    for feat in cat.features:
        print(f"\n[{feat.role_group}] {feat.feature_rel_path} — {feat.feature_name}")
        for sc in feat.scenarios:
            flags = []
            if sc.tc_id:
                flags.append(sc.tc_id)
            if sc.is_ignored:
                flags.append("IGNORED")
            if sc.annotated_purposes:
                flags.append("textos:" + ",".join(sc.annotated_purposes))
            tag_str = f" ({', '.join(flags)})" if flags else ""
            print(f"  - {sc.scenario_name}{tag_str}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="pw-bdd-studio",
        description="Web Studio para ejecutar, grabar video y anotar escenarios pytest-bdd + Playwright.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_serve = sub.add_parser("serve", help="Inicia la interfaz web del Studio.")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8765)
    p_serve.add_argument("--project-root", default=".")
    p_serve.add_argument("--features-dir", default=None)
    p_serve.add_argument("--pytest-target", default=None)
    p_serve.set_defaults(func=_cmd_serve)

    p_init = sub.add_parser("init", help="Genera configuración inicial para integrar un proyecto.")
    p_init.add_argument("--project-root", default=".")
    p_init.set_defaults(func=_cmd_init)

    p_list = sub.add_parser("list", help="Lista features y escenarios detectados.")
    p_list.add_argument("--project-root", default=".")
    p_list.add_argument("--features-dir", default=None)
    p_list.add_argument("--pytest-target", default=None)
    p_list.set_defaults(func=_cmd_list)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
