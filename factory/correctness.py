"""Objective, injectable correctness evaluators for the benchmark.

These replace the placeholder evaluator so ``factory benchmark`` measures real
solution correctness rather than a fixed score. Two evaluators are provided, both
reading the model's response from a file so large outputs are judged on disk
instead of in memory.

``CommandEvaluator``
    Runs a shell command per task. The command template may contain ``{output}``
    (the path to the model's response file). Exit code 0 => 1.0, nonzero => 0.0;
    if the command prints a single float between 0 and 1, that is used as the
    score, so fractional pass rates (``passed/total``) are supported.

``StagePatchEvaluator``
    The real correctness signal for a coding factory: does the change the model
    proposes keep the stage's own test suite green? It copies the stage folder to
    a scratch dir, applies the model's unified diff, runs the suite, and returns
    ``passed/total``. It never touches the graded stage folders, only the scratch.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Protocol


class Evaluator(Protocol):
    def evaluate(self, output_path: str | Path, task: dict[str, Any]) -> float: ...


def _extract_patch(text: str) -> str:
    """Isolate a unified diff from model output.

    Strips markdown fences and leading prose, then keeps the contiguous block
    from the first diff header line onward (including context lines), until a
    closing fence or the end of the text. This preserves the context lines that
    ``patch`` needs, unlike a per-line filter that would drop them.
    """
    lines = text.splitlines()
    out: list[str] = []
    started = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("```"):
            if started:
                break
            continue
        if not started:
            if re.match(r"^(diff --git |Index: |\*\*\* |--- )", line) or re.match(
                r"^--- ", line
            ):
                started = True
            else:
                continue
        if started:
            out.append(line)
    return "\n".join(out)


def _parse_unittest(output: str) -> tuple[int, int]:
    """Return (passed, total) from a unittest/pytest text runner summary.

    Handles both ``OK`` and ``FAILED`` forms, including
    ``FAILED (failures=N)``, ``FAILED (errors=N)`` and
    ``FAILED (failures=N, errors=M)``.
    """
    total = 0
    m = re.search(r"Ran (\d+) tests", output)
    if m:
        total = int(m.group(1))
    m = re.search(r"FAILED \(failures=(\d+)(?:, errors=(\d+))?\)", output)
    if m:
        failures = int(m.group(1))
        errors = int(m.group(2) or 0) if m.group(2) else 0
        return max(0, total - failures - errors), total
    m = re.search(r"FAILED \(errors=(\d+)\)", output)
    if m:
        errors = int(m.group(1))
        return max(0, total - errors), total
    if "OK" in output:
        return total, total
    return 0, total


class CommandEvaluator:
    def __init__(self, command_template: str, shell: bool = True) -> None:
        self.command_template = command_template
        self.shell = shell

    def evaluate(self, output_path: str | Path, task: dict[str, Any]) -> float:
        cmd = self.command_template.format(output=str(output_path))
        proc = subprocess.run(cmd, shell=self.shell, text=True, capture_output=True)
        if proc.returncode != 0:
            return 0.0
        for line in proc.stdout.splitlines():
            line = line.strip()
            try:
                value = float(line)
            except ValueError:
                continue
            if 0.0 <= value <= 1.0:
                return value
        return 1.0


class StagePatchEvaluator:
    def __init__(
        self,
        *,
        source_dir: str | Path,
        stage: int,
        suite_cmd: list[str] | None = None,
        scratch_root: str | Path | None = None,
    ) -> None:
        self.source_dir = Path(source_dir)
        self.stage = stage
        self.suite_cmd = suite_cmd or [
            "python3", "-m", "unittest", "discover", "-s", ".", "-p", "test_*.py",
        ]
        self.scratch_root = Path(scratch_root) if scratch_root else None

    def evaluate(self, output_path: str | Path, task: dict[str, Any]) -> float:
        patch_text = Path(output_path).read_text(encoding="utf-8")
        patch = _extract_patch(patch_text)
        if not patch.strip():
            return 0.0
        with tempfile.TemporaryDirectory() as td:
            base = self.scratch_root if self.scratch_root else Path(td)
            base.mkdir(parents=True, exist_ok=True)
            repo_dir = base / "repo"
            # Copy the whole tree so sibling folders referenced by the suite
            # (e.g. an earlier stage used by a transfer test) resolve.
            shutil.copytree(
                self.source_dir,
                repo_dir,
                ignore=shutil.ignore_patterns(".git", "__pycache__", "*.pyc", "*.sqlite3*"),
            )
            stage_dir = repo_dir / f"stage-{self.stage}"
            if not stage_dir.is_dir():
                return 0.0
            apply = None
            for p in ("-p1", "-p0"):
                proc = subprocess.run(
                    ["patch", p, "-d", str(stage_dir)],
                    input=patch,
                    text=True,
                    capture_output=True,
                )
                if proc.returncode == 0:
                    apply = proc
                    break
            if apply is None:
                return 0.0
            proc = subprocess.run(
                self.suite_cmd, cwd=stage_dir, text=True, capture_output=True
            )
            passed, total = _parse_unittest(proc.stdout + proc.stderr)
            return (passed / total) if total else 0.0
