"""Docker runtime and per-wave execution helpers."""

from __future__ import annotations

import json
import math
import os
import shutil
import time
from pathlib import Path
from typing import Any, Optional

from rich import print
from rich.progress import (
    BarColumn,
    Progress,
    TaskID,
    TaskProgressColumn,
    TextColumn,
    TimeElapsedColumn,
)

from andrea.core.shared.container_runtime import (
    docker_image_exists as _docker_image_exists,
)
from andrea.core.shared.container_runtime import (
    ensure_docker_cli as _shared_ensure_docker_cli,
)
from andrea.core.shared.container_runtime import (
    pull_docker_image,
)
from andrea.core.shared.container_runtime import (
    run_cmd as _run_cmd,
)
from andrea.core.shared.json_io import write_json as _write_json

from .resources import docker_cpuset
from .shared import (
    DatasetContext,
    PlanWave,
    RunningTool,
    SchemaConstraints,
    ToolExecutionResult,
    ToolRuntimeIO,
    _write_text,
)
from .telemetry import ContainerTelemetrySampler, not_started_measurement, utc_now


def _clip_progress_text(value: str, *, max_length: int = 72) -> str:
    text = " ".join(str(value).split())
    if len(text) <= max_length:
        return text
    return text[: max_length - 1].rstrip() + "..."


class _WaveProgress:
    def __init__(self, wave: PlanWave) -> None:
        self._wave = wave
        self._progress: Progress | None = None
        self._progress_tasks: dict[str, TaskID] = {}

    def __enter__(self) -> "_WaveProgress":
        self._progress = Progress(
            TextColumn("[bold]{task.fields[tool_id]}[/bold]"),
            BarColumn(),
            TaskProgressColumn(),
            TextColumn("{task.fields[status]}"),
            TextColumn("{task.fields[phase]}"),
            TextColumn("{task.fields[message]}"),
            TimeElapsedColumn(),
            transient=False,
        )
        self._progress.start()
        for task in self._wave.tasks:
            self._progress_tasks[task.tool_id] = self._progress.add_task(
                "",
                total=100,
                completed=0,
                tool_id=task.tool_id,
                status="queued",
                phase="queued",
                message="Queued",
            )
        return self

    def __exit__(self, *_exc: object) -> None:
        if self._progress is not None:
            self._progress.stop()
            self._progress = None

    def update(
        self,
        tool_id: str,
        *,
        percent: int,
        status: str,
        phase: str,
        message: str,
    ) -> None:
        if self._progress is None or tool_id not in self._progress_tasks:
            return
        self._progress.update(
            self._progress_tasks[tool_id],
            completed=max(0, min(100, int(percent))),
            status=status,
            phase=phase,
            message=_clip_progress_text(message),
        )


def _tail_lines(text: str, max_lines: int = 40) -> str:
    lines = [line.rstrip() for line in text.splitlines()]
    if len(lines) <= max_lines:
        return "\n".join(lines)
    return "\n".join(lines[-max_lines:])


def _ensure_docker_cli() -> None:
    _shared_ensure_docker_cli(check_daemon=False)


def _ensure_docker_image(
    *,
    image: str,
    pulled_images: set[str],
) -> str:
    if _docker_image_exists(image):
        return "local"

    if image in pulled_images:
        if _docker_image_exists(image):
            return "pulled"
        raise RuntimeError(
            f"Docker image marked as pulled but missing locally: {image}"
        )

    pull_docker_image(image)
    pulled_images.add(image)
    return "pulled"


def _docker_run_detached(
    *,
    image: str,
    io_dir: Path,
    threads: int,
    ram_gb: float,
    cpuset_cpus: tuple[int, ...] | None = None,
    network_disabled: bool = False,
) -> str:
    if isinstance(threads, bool) or not isinstance(threads, int) or threads < 1:
        raise ValueError("threads must be an integer >= 1")
    if (
        isinstance(ram_gb, bool)
        or not isinstance(ram_gb, (int, float))
        or not math.isfinite(float(ram_gb))
        or ram_gb <= 0
    ):
        raise ValueError("ram_gb must be a finite number greater than zero")
    memory_limit_bytes = round(float(ram_gb) * 1024**3)
    if memory_limit_bytes < 1:
        raise ValueError("ram_gb must resolve to at least one byte")
    cmd = ["docker", "run", "-d"]
    resolved_io_dir = io_dir.resolve()
    resolved_out_dir = (io_dir / "out").resolve()

    if hasattr(os, "getuid") and hasattr(os, "getgid"):
        cmd.extend(["--user", f"{os.getuid()}:{os.getgid()}"])
    if network_disabled:
        cmd.extend(["--network", "none"])
    if cpuset_cpus is not None:
        cmd.extend(["--cpuset-cpus", docker_cpuset(cpuset_cpus)])

    cmd.extend(
        [
            "--cpus",
            str(threads),
            "--memory",
            str(memory_limit_bytes),
            "-v",
            f"{resolved_io_dir}:/io:ro",
            "-v",
            f"{resolved_out_dir}:/io/out:rw",
            image,
            "--input",
            "/io/expression.tsv",
            "--params",
            "/io/params.json",
            "--extra",
            "/io/extra",
            "--output-dir",
            "/io/out",
            "--threads",
            str(threads),
        ]
    )

    result = _run_cmd(cmd)
    if result.returncode != 0:
        details = (result.stderr or result.stdout or "").strip()
        raise RuntimeError(f"docker run failed for image '{image}': {details}")

    container_id = (result.stdout or "").strip()
    if not container_id:
        raise RuntimeError(
            f"docker run returned empty container id for image '{image}'"
        )
    return container_id


def _docker_inspect_status(container_id: str) -> str:
    result = _run_cmd(["docker", "inspect", "-f", "{{.State.Status}}", container_id])
    if result.returncode != 0:
        return "unknown"
    return (result.stdout or "").strip().lower()


def _docker_wait_exit_code(container_id: str) -> int:
    result = _run_cmd(["docker", "wait", container_id])
    if result.returncode != 0:
        details = (result.stderr or result.stdout or "").strip()
        raise RuntimeError(f"docker wait failed for {container_id}: {details}")
    tail = (result.stdout or "").strip().splitlines()
    if not tail:
        raise RuntimeError(f"docker wait returned empty output for {container_id}")
    return int(tail[-1].strip())


def _docker_logs(container_id: str) -> str:
    result = _run_cmd(["docker", "logs", container_id])
    logs = (result.stdout or "").strip()
    err = (result.stderr or "").strip()
    if err:
        if logs:
            logs = f"{logs}\n{err}"
        else:
            logs = err
    return logs


def _docker_kill(container_id: str) -> None:
    result = _run_cmd(["docker", "kill", container_id])
    if result.returncode == 0:
        return
    # The container may have exited between the status poll and the kill.
    if _docker_inspect_status(container_id) in {"exited", "dead"}:
        return
    details = (result.stderr or result.stdout or "").strip()
    raise RuntimeError(f"docker kill failed for {container_id}: {details}")


def _docker_rm(container_id: str) -> None:
    _ = _run_cmd(["docker", "rm", "-f", container_id])


def _parse_progress_snapshot(path: Path) -> tuple[int, str, str, str]:
    with path.open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    percent = int(data.get("percent", 0))
    status = str(data.get("status", "unknown"))
    phase = str(data.get("phase", "unknown"))
    message = str(data.get("message", ""))
    return percent, status, phase, message


def _read_progress_warnings(path: Path) -> tuple[str, ...]:
    if not path.exists():
        return ()
    with path.open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    raw_warnings = data.get("warnings", [])
    if isinstance(raw_warnings, str):
        raw_warnings = [raw_warnings]
    if not isinstance(raw_warnings, list):
        return ()
    warnings: list[str] = []
    for item in raw_warnings:
        text = str(item).strip()
        if text and text not in warnings:
            warnings.append(text)
    return tuple(warnings)


def _materialize_runtime_input(src: Path, dst: Path) -> None:
    """Materialize immutable runtime input efficiently, copying across filesystems."""

    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.is_symlink() or dst.exists():
        dst.unlink()
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def _prepare_shared_inputs(
    *,
    run_dir: Path,
    dataset: DatasetContext,
    constraints: SchemaConstraints,
) -> tuple[Path, dict[str, Path]]:
    shared_dir = run_dir / "shared"
    shared_dir.mkdir(parents=True, exist_ok=True)

    shared_expression = shared_dir / "expression.tsv"
    _materialize_runtime_input(dataset.expression_matrix_path, shared_expression)

    extras_dir = shared_dir / "extra"
    extras_dir.mkdir(parents=True, exist_ok=True)
    shared_extras: dict[str, Path] = {}

    for key, source in dataset.extras.items():
        if source is None:
            continue
        filename = constraints.extra_input_filenames.get(key, key)
        dest = extras_dir / filename
        _materialize_runtime_input(source, dest)
        shared_extras[key] = dest

    return shared_expression, shared_extras


def _prepare_tool_runtime_io(
    *,
    run_dir: Path,
    tool_id: str,
    run_id: str,
    output_dir: str,
    resolved_params: dict[str, Any],
    resolved_execution: dict[str, Any],
    shared_expression: Path,
    shared_extras: dict[str, Path],
    extra_input_keys: set[str],
    expression_source: Optional[Path] = None,
) -> ToolRuntimeIO:
    relative_output_dir = Path(output_dir)
    if (
        relative_output_dir.is_absolute()
        or not relative_output_dir.parts
        or any(part in {"", ".", ".."} for part in relative_output_dir.parts)
    ):
        raise ValueError(
            f"Tool output_dir must be a non-empty safe path relative to run_dir: {output_dir!r}"
        )
    resolved_run_dir = run_dir.resolve()
    tool_dir = (resolved_run_dir / relative_output_dir).resolve()
    try:
        tool_dir.relative_to(resolved_run_dir)
    except ValueError as exc:
        raise ValueError(
            f"Tool output_dir escapes run_dir: {output_dir!r}"
        ) from exc
    io_dir = tool_dir / "io"
    extra_dir = io_dir / "extra"
    out_dir = io_dir / "out"
    if io_dir.is_symlink() or io_dir.is_file():
        io_dir.unlink()
    elif io_dir.exists():
        shutil.rmtree(io_dir)
    io_dir.mkdir(parents=True, exist_ok=False)
    extra_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)

    expression_dst = io_dir / "expression.tsv"
    _materialize_runtime_input(expression_source or shared_expression, expression_dst)

    params_file = io_dir / "params.json"
    _write_json(params_file, resolved_params)
    _write_json(io_dir / "execution.json", resolved_execution)

    extra_items = (
        (key, path) for key, path in shared_extras.items() if key in extra_input_keys
    )
    for _key, extra_path in extra_items:
        dest = extra_dir / extra_path.name
        _materialize_runtime_input(extra_path, dest)

    return ToolRuntimeIO(
        tool_id=tool_id,
        run_id=run_id,
        tool_dir=tool_dir,
        io_dir=io_dir,
        out_dir=out_dir,
        progress_file=out_dir / "progress.json",
        params_file=params_file,
    )


def _run_wave(
    *,
    wave: PlanWave,
    runtime_io_by_tool: dict[str, ToolRuntimeIO],
    pulled_images: set[str],
    poll_interval_s: float,
    warnings: list[str],
    state_writer: Any = None,
) -> dict[str, ToolExecutionResult]:
    results: dict[str, ToolExecutionResult] = {}
    running: dict[str, RunningTool] = {}
    observed_warnings: dict[str, list[str]] = {}

    def publish_progress_warnings(
        tool_id: str, messages: tuple[str, ...]
    ) -> tuple[str, ...]:
        observed = observed_warnings.setdefault(tool_id, [])
        for message in messages:
            if message in observed:
                continue
            observed.append(message)
            warning = f"[{tool_id}] {message}"
            if warning not in warnings:
                warnings.append(warning)
            if state_writer is not None:
                state_writer.update_tool(tool_id, warning=message)
        return tuple(observed)

    print(
        f"[bold cyan]wave {wave.index}[/bold cyan]: starting {len(wave.tasks)} tool(s), "
        f"planned cores={wave.threads_used}, planned ram={wave.ram_gb_used}GB"
    )

    with _WaveProgress(wave) as progress:
        for task in wave.tasks:
            tool_io = runtime_io_by_tool[task.tool_id]
            logs_path = tool_io.tool_dir / "container.log"
            container_id: str | None = None
            try:
                progress.update(
                    task.tool_id,
                    percent=1,
                    status="running",
                    phase="prepare_image",
                    message=task.image,
                )
                if state_writer is not None:
                    state_writer.update_tool(
                        task.tool_id,
                        status="running",
                        phase="prepare_image",
                        percent=1,
                        message=task.image,
                    )
                image_source = _ensure_docker_image(
                    image=task.image, pulled_images=pulled_images
                )
                if image_source == "pulled":
                    warning = (
                        f"[{task.tool_id}] docker image was not local and was pulled: {task.image}"
                    )
                    warnings.append(warning)
                    if state_writer is not None:
                        state_writer.record_warning_message(warning)

                task_started_monotonic_ns = time.perf_counter_ns()
                task_started_at_utc = utc_now()
                container_id = _docker_run_detached(
                    image=task.image,
                    io_dir=tool_io.io_dir,
                    threads=task.threads,
                    ram_gb=task.ram_gb,
                    cpuset_cpus=task.cpuset_cpus,
                    network_disabled=task.network_disabled,
                )
                telemetry_sampler = ContainerTelemetrySampler.attach(
                    container_id=container_id,
                    assigned_threads=task.threads,
                    assigned_ram_gb=task.ram_gb,
                    requested_cpuset_cpus=task.cpuset_cpus,
                    task_started_monotonic_ns=task_started_monotonic_ns,
                    task_started_at_utc=task_started_at_utc,
                )
                running[task.tool_id] = RunningTool(
                    tool_id=task.tool_id,
                    container_id=container_id,
                    telemetry_sampler=telemetry_sampler,
                    progress_file=tool_io.progress_file,
                    timeout_seconds=task.timeout_seconds,
                    deadline_monotonic_ns=(
                        task_started_monotonic_ns
                        + round(float(task.timeout_seconds) * 1_000_000_000)
                        if task.timeout_seconds is not None
                        else None
                    ),
                )

                progress.update(
                    task.tool_id,
                    percent=3,
                    status="running",
                    phase="container_started",
                    message=(
                        f"threads={task.threads}, ram={task.ram_gb}GB"
                        + (
                            f", timeout={task.timeout_seconds:g}s"
                            if task.timeout_seconds is not None
                            else ""
                        )
                    ),
                )
                if state_writer is not None:
                    state_writer.update_tool(
                        task.tool_id,
                        status="running",
                        phase="container_started",
                        percent=3,
                        message=(
                            f"threads={task.threads}, ram={task.ram_gb}GB"
                            + (
                                f", timeout={task.timeout_seconds:g}s"
                                if task.timeout_seconds is not None
                                else ""
                            )
                        ),
                    )
            except Exception as exc:  # noqa: BLE001
                if container_id is not None:
                    _docker_rm(container_id)
                error = str(exc)
                _write_text(logs_path, f"{error}\n")
                progress.update(
                    task.tool_id,
                    percent=100,
                    status="failed",
                    phase="failed",
                    message=error,
                )
                if state_writer is not None:
                    state_writer.update_tool(
                        task.tool_id,
                        status="failed",
                        phase="failed",
                        percent=100,
                        message=error,
                        error=error,
                    )
                results[task.tool_id] = ToolExecutionResult(
                    tool_id=task.tool_id,
                    status="failed",
                    exit_code=127,
                    measurement=not_started_measurement(
                        threads=task.threads,
                        ram_gb=task.ram_gb,
                        requested_cpuset_cpus=task.cpuset_cpus,
                    ),
                    network_path=None,
                    progress_path=None,
                    logs_path=str(logs_path.resolve()),
                    error=error,
                )

        while running:
            for tool_id in list(running.keys()):
                state = running[tool_id]
                tool_io = runtime_io_by_tool[tool_id]
                state.telemetry_sampler.sample()

                if state.progress_file.exists():
                    try:
                        snapshot = _parse_progress_snapshot(state.progress_file)
                    except Exception:  # noqa: BLE001
                        snapshot = None
                    # Warnings can change without a new progress percentage or
                    # message. Publish them before terminal status, while peers
                    # in this wave may still be running.
                    try:
                        snapshot_warnings = _read_progress_warnings(state.progress_file)
                    except Exception:  # noqa: BLE001
                        # A wrapper can be replacing its progress file. Retry on
                        # the next poll; a final unreadable file is reported below.
                        snapshot_warnings = ()
                    publish_progress_warnings(tool_id, snapshot_warnings)
                    if snapshot is not None and snapshot != state.last_snapshot:
                        percent, status, phase, message = snapshot
                        progress.update(
                            tool_id,
                            percent=max(0, min(100, int(percent))),
                            status=status,
                            phase=phase,
                            message=message,
                        )
                        if state_writer is not None:
                            state_writer.update_tool(
                                tool_id,
                                status=status,
                                phase=phase,
                                percent=max(0, min(100, int(percent))),
                                message=message,
                            )
                        state.last_snapshot = snapshot

                status = _docker_inspect_status(state.container_id)
                timed_out = (
                    status not in {"exited", "dead"}
                    and state.deadline_monotonic_ns is not None
                    and time.perf_counter_ns() >= state.deadline_monotonic_ns
                )
                if timed_out:
                    logs_path = tool_io.tool_dir / "container.log"
                    timeout_text = f"{float(state.timeout_seconds):g}"
                    error = f"Execution timed out after {timeout_text} seconds."
                    logs = ""
                    try:
                        _docker_kill(state.container_id)
                        _docker_wait_exit_code(state.container_id)
                    except Exception as exc:  # noqa: BLE001
                        error = f"{error} Container termination error: {exc}"
                    try:
                        logs = _docker_logs(state.container_id)
                    except Exception as exc:  # noqa: BLE001
                        error = f"{error} Log collection error: {exc}"
                    log_payload = error
                    if logs:
                        log_payload = f"{log_payload}\n{logs}"
                    _write_text(logs_path, f"{log_payload}\n")

                    task_finished_monotonic_ns = time.perf_counter_ns()
                    task_finished_at_utc = utc_now()
                    try:
                        measurement = state.telemetry_sampler.finish(
                            task_finished_monotonic_ns=task_finished_monotonic_ns,
                            task_finished_at_utc=task_finished_at_utc,
                            output_dir=tool_io.out_dir,
                        )
                    finally:
                        _docker_rm(state.container_id)

                    progress_warnings: tuple[str, ...] = ()
                    if tool_io.progress_file.exists():
                        try:
                            progress_warnings = _read_progress_warnings(
                                tool_io.progress_file
                            )
                        except Exception as exc:  # noqa: BLE001
                            progress_warnings = (
                                "could not read wrapper warnings from progress.json: "
                                f"{exc}",
                            )
                    progress_warnings = publish_progress_warnings(
                        tool_id, progress_warnings
                    )
                    results[tool_id] = ToolExecutionResult(
                        tool_id=tool_id,
                        status="failed",
                        exit_code=124,
                        measurement=measurement,
                        network_path=None,
                        progress_path=(
                            str(tool_io.progress_file.resolve())
                            if tool_io.progress_file.exists()
                            else None
                        ),
                        logs_path=str(logs_path.resolve()),
                        error=error,
                        warnings=progress_warnings,
                    )
                    duration = float(measurement["wall_time_seconds"])
                    progress.update(
                        tool_id,
                        percent=100,
                        status="failed",
                        phase="timed_out",
                        message=f"{duration:.2f}s (limit {timeout_text}s)",
                    )
                    if state_writer is not None:
                        state_writer.update_tool(
                            tool_id,
                            status="failed",
                            phase="timed_out",
                            percent=100,
                            message=error,
                            error=error,
                        )
                    del running[tool_id]
                    continue

                if status not in {"exited", "dead"}:
                    continue

                logs_path = tool_io.tool_dir / "container.log"
                exit_code = -1
                logs = ""
                error: Optional[str] = None
                network_path: Optional[str] = None
                try:
                    exit_code = _docker_wait_exit_code(state.container_id)
                    logs = _docker_logs(state.container_id)
                    _write_text(logs_path, f"{logs}\n" if logs else "")
                except Exception as exc:  # noqa: BLE001
                    error = f"Failed while collecting container outputs: {exc}"
                    _write_text(logs_path, f"{error}\n")
                task_finished_monotonic_ns = time.perf_counter_ns()
                task_finished_at_utc = utc_now()
                try:
                    measurement = state.telemetry_sampler.finish(
                        task_finished_monotonic_ns=task_finished_monotonic_ns,
                        task_finished_at_utc=task_finished_at_utc,
                        output_dir=tool_io.out_dir,
                    )
                finally:
                    _docker_rm(state.container_id)

                duration = float(measurement["wall_time_seconds"])
                network_file = tool_io.out_dir / "network.csv"
                progress_warnings: tuple[str, ...] = ()
                if tool_io.progress_file.exists():
                    try:
                        progress_warnings = _read_progress_warnings(tool_io.progress_file)
                    except Exception as exc:  # noqa: BLE001
                        progress_warnings = (
                            f"could not read wrapper warnings from progress.json: {exc}",
                        )
                progress_warnings = publish_progress_warnings(
                    tool_id, progress_warnings
                )

                if error is None and exit_code == 0 and network_file.exists():
                    network_path = str(network_file.resolve())
                    final_status = (
                        "completed_with_warnings"
                        if progress_warnings
                        else "completed"
                    )
                else:
                    final_status = "failed"
                    if error is None:
                        if exit_code != 0:
                            error = (
                                f"Container exited with non-zero status ({exit_code})."
                            )
                        else:
                            error = "Container exited successfully but network.csv is missing."
                    if logs:
                        logs_tail = _tail_lines(logs, max_lines=20)
                        if logs_tail:
                            error = f"{error}\nContainer logs tail:\n{logs_tail}"

                results[tool_id] = ToolExecutionResult(
                    tool_id=tool_id,
                    status=final_status,
                    exit_code=exit_code,
                    measurement=measurement,
                    network_path=network_path,
                    progress_path=(
                        str(tool_io.progress_file.resolve())
                        if tool_io.progress_file.exists()
                        else None
                    ),
                    logs_path=str(logs_path.resolve()),
                    error=error,
                    warnings=progress_warnings,
                )

                progress.update(
                    tool_id,
                    percent=100,
                    status=final_status,
                    phase=(
                        "done"
                        if final_status in {"completed", "completed_with_warnings"}
                        else "failed"
                    ),
                    message=f"{duration:.2f}s",
                )
                if state_writer is not None:
                    state_writer.update_tool(
                        tool_id,
                        status=final_status,
                        phase=(
                            "done"
                            if final_status
                            in {"completed", "completed_with_warnings"}
                            else "failed"
                        ),
                        percent=100,
                        message=(
                            (
                                f"{duration:.2f}s"
                                if final_status == "completed"
                                else f"{duration:.2f}s with warning(s)"
                            )
                            if final_status
                            in {"completed", "completed_with_warnings"}
                            else error or "Execution failed"
                        ),
                        error=(
                            error
                            if final_status
                            not in {"completed", "completed_with_warnings"}
                            else None
                        ),
                    )

                del running[tool_id]

            if running:
                time.sleep(max(0.05, float(poll_interval_s)))

    return results
