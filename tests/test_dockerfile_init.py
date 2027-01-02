"""Runtime image contents, process ownership and health checks."""

import json
from pathlib import Path


DOCKERFILE = Path(__file__).resolve().parents[1] / "Dockerfile"


def test_image_runs_python_under_an_init_process():
    lines = DOCKERFILE.read_text(encoding="utf-8").splitlines()
    entrypoints = [line for line in lines if line.startswith("ENTRYPOINT ")]
    commands = [line for line in lines if line.startswith("CMD ")]

    assert len(entrypoints) == 1
    assert json.loads(entrypoints[0].removeprefix("ENTRYPOINT ")) == ["/sbin/tini", "-s", "--"]
    assert json.loads(commands[-1].removeprefix("CMD ")) == ["python", "main.py"]
    assert any("apk add" in line and "tini" in line.split() for line in lines)


def test_healthcheck_timeout_cannot_orphan_its_probe():
    lines = DOCKERFILE.read_text(encoding="utf-8").splitlines()
    probe = next(line.strip() for line in lines if "/healthz" in line)

    # Shell form would make the timed-out shell's python child an orphan.
    assert json.loads(probe.removeprefix("CMD "))[:2] == ["python", "-c"]


def test_runtime_image_includes_the_project_license():
    runtime = DOCKERFILE.read_text(encoding="utf-8").rsplit("\nFROM ", 1)[-1].splitlines()
    assert "COPY LICENSE /app/LICENSE" in runtime


def test_image_holds_bytecode_for_the_standard_library_and_the_application():
    steps = DOCKERFILE.read_text(encoding="utf-8").replace("\\\n", " ").splitlines()
    compiled = [i for i, step in enumerate(steps) if step.startswith("RUN ") and "compileall" in step]
    copied = steps.index("COPY src/ ./src/")

    # The base image has no bytecode and PYTHONDONTWRITEBYTECODE stops Python from adding it.
    assert any('get_path("stdlib")' in steps[i] for i in compiled)
    assert any(i > copied and "compileall -q src" in steps[i] for i in compiled)
