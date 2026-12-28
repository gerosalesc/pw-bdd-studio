# Playwright BDD Studio (`pw-bdd-studio`)

Paquete reutilizable independiente para **cualquier proyecto con `pytest-bdd` + `playwright` (`sync_playwright`)** que agrega una interfaz web para:

- Explorar, buscar y filtrar escenarios `.feature` por rol/carpeta y etiquetas (`@TC-*`, `@ignore`, etc.).
- Configurar la **velocidad de cada ejecución** (`slow_mo`, pausa de lectura por paso y factor de velocidad del video).
- Ejecutar escenarios en vivo con vista previa del navegador y progreso por paso en tiempo real (SSE).
- **Grabar video** (`.webm` / `.mp4`) incluso cuando un escenario abre múltiples contextos de navegador o es solo API.
- Gestionar **textos explicativos por paso según el propósito del video**:
  - `end_user` — **Manual de Usuario** (usuarios finales, lenguaje claro)
  - `qa_training` — **Entrenamiento QA** (QA testers, Given/When/Then y criterios de prueba)
  - Propósitos personalizados (ej. Soporte Nivel 1, Ventas, Onboarding interno)
- Exportar / **re-renderizar MP4 con textos incrustados (burn-in)** y pistas **WebVTT** sin volver a ejecutar Playwright.

> No registra un entry-point automático de `pytest11`: tu `pytest` normal no cambia ni pierde velocidad. El Studio carga `-p pw_bdd_studio.pytest_plugin` únicamente cuando ejecutas desde la web.

## Requisitos

- Python `>=3.11`
- `pytest`, `pytest-bdd`, `playwright` (`sync_playwright`)
- `ffmpeg` y `ffprobe` (opcionales; necesarios para exportar MP4 con textos incrustados y unir múltiples segmentos)

## Integración en cualquier proyecto Playwright + `pytest-bdd`

### 1. Instalar como dependencia dev

Con **uv**:
```bash
uv add --dev git+https://github.com/gerosalesc/pw-bdd-studio.git
# o en modo editable local:
# uv add --dev --editable ./packages/playwright-bdd-studio
```

Con **pip**:
```bash
pip install git+https://github.com/gerosalesc/pw-bdd-studio.git
# o en modo editable local:
# pip install -e ./packages/playwright-bdd-studio
```

### 2. Inicializar configuración

```bash
pw-bdd-studio init
```

Esto crea `pw_bdd_studio.toml` (o puedes declararlo bajo `[tool.pw_bdd_studio]` en `pyproject.toml`):

```toml
[tool.pw_bdd_studio]
project_name = "Mi App"
features_dir = "tests/e2e/features"
pytest_target = "tests/e2e"
storage_dir = "tests/e2e/.studio"
annotations_file = "tests/e2e/studio_annotations.json"
ignored_tags = ["ignore"]
include_ignored_flag = "--include-ignored"
default_video_width = 1280
default_video_height = 800
```

### 3. Comandos CLI

```bash
pw-bdd-studio list                  # Lista features, escenarios y textos detectados
pw-bdd-studio serve                 # Inicia Web UI en http://127.0.0.1:8765
pw-bdd-studio serve --port 9000     # Puerto personalizado
```

### 4. Flujo recomendado para videos

1. Selecciona un escenario y abre la pestaña **Textos Explicativos por Paso**.
2. Edita el texto para **Manual de Usuario** y/o **Entrenamiento QA** (puedes ocultar pasos internos de fixture en el manual desmarcando *"Mostrar en video"*).
3. En **Ejecutar y Grabar**, elige un preset de velocidad o ajusta los sliders y pulsa **Ejecutar y Grabar Seleccionados**.
4. En **Grabaciones y Videos**, salta por capítulo de paso, cambia entre MP4 incrustado y WebM + WebVTT interactivo, o edita un texto y pulsa **Renderizar MP4 con textos actuales** sin re-ejecutar el navegador.
