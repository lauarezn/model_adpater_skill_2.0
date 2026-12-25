# -*- coding: utf-8 -*-
"""Per-job vLLM deploy-script cache + background auto-generation."""

from __future__ import annotations

import json
import logging
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from services.capture import msmodeling_ui_dir
from services.perf_bridge import generate_deploy_script
from services.repositories import JobRepository, ResultRepository
from services.result_view import assemble_result_envelope

logger = logging.getLogger(__name__)

_LOCK = threading.Lock()
_INFLIGHT: dict[str, threading.Event] = {}
_WAIT_TIMEOUT_S = 960.0


def _script_path(job_id: str) -> Path:
    return msmodeling_ui_dir() / "deploy_scripts" / f"{job_id}.json"


def read_cached_script(job_id: str) -> dict[str, Any] | None:
    """Return the cached successful script for a job, if any."""
    try:
        data = json.loads(_script_path(job_id).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except Exception:
        logger.warning("Ignoring unreadable deploy-script cache for job %s", job_id)
        return None
    if isinstance(data, dict) and data.get("success") and data.get("deploy_script"):
        return data
    return None


def _write_cache(job_id: str, out: dict[str, Any]) -> None:
    path = _script_path(job_id)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = dict(out)
        payload.setdefault(
            "generated_at",
            datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
        )
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    except Exception:
        logger.exception("Failed to cache deploy script for job %s", job_id)


def _claim(job_id: str) -> tuple[threading.Event, bool]:
    """Register a single-flight slot for ``job_id``; returns (event, is_leader)."""
    with _LOCK:
        existing = _INFLIGHT.get(job_id)
        if existing is not None:
            return existing, False
        evt = threading.Event()
        _INFLIGHT[job_id] = evt
        return evt, True


def _release(job_id: str, evt: threading.Event) -> None:
    with _LOCK:
        if _INFLIGHT.get(job_id) is evt:
            _INFLIGHT.pop(job_id, None)
    evt.set()


def _generate(job_id: str, selected_plan: dict[str, Any] | None) -> dict[str, Any]:
    job = JobRepository().get(job_id)
    if job is None:
        return {"success": False, "error": "Job not found"}
    records = ResultRepository().list_for_job(job_id)
    record_dicts = [
        {
            "config": r.config,
            "summary": r.summary,
            "tables": r.tables,
            "rank": r.rank,
        }
        for r in records
    ]
    envelope = assemble_result_envelope(
        module_id=job.module_id,
        records=record_dicts,
        form_schema_version=job.form_schema_version,
        input_config=job.params,
        job_id=job.id,
    )
    out = generate_deploy_script(job.params, envelope, selected_plan)
    if out.get("success"):
        _write_cache(job_id, out)
    else:
        logger.warning("Job %s: deploy script generation failed: %s", job_id, out.get("error"))
    return out


def ensure_deploy_script(job_id: str, selected_plan: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return cached script or generate it; concurrent callers share one LLM call."""
    if selected_plan is None:
        cached = read_cached_script(job_id)
        if cached is not None:
            return cached
    evt, leader = _claim(job_id)
    if not leader:
        evt.wait(timeout=_WAIT_TIMEOUT_S)
        if selected_plan is not None:
            return _generate(job_id, selected_plan)
        cached = read_cached_script(job_id)
        return cached or {"success": False, "error": "部署脚本生成中或生成失败，请稍后重试"}
    try:
        if selected_plan is None:
            cached = read_cached_script(job_id)
            if cached is not None:
                return cached
        return _generate(job_id, selected_plan)
    finally:
        _release(job_id, evt)


def trigger_auto_generation(job_id: str) -> None:
    """Kick off script generation in the background after a throughput job succeeds."""
    if read_cached_script(job_id) is not None:
        return
    evt, leader = _claim(job_id)
    if not leader:
        return

    def _worker() -> None:
        try:
            if read_cached_script(job_id) is None:
                _generate(job_id, None)
        except Exception:
            logger.exception("Job %s: background deploy-script generation failed", job_id)
        finally:
            _release(job_id, evt)

    try:
        threading.Thread(
            target=_worker,
            name=f"deploy-script-{job_id[:8]}",
            daemon=True,
        ).start()
    except Exception:
        _release(job_id, evt)
        logger.exception("Job %s: failed to start deploy-script generation thread", job_id)
