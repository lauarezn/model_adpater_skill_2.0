# -*- coding: utf-8 -*-
"""On-demand LLM deployment script generation for throughput_optimizer jobs."""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from services.job_deploy_script import ensure_deploy_script
from services.repositories import JobRepository

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/jobs", tags=["jobs"])


class DeployScriptRequest(BaseModel):
    selected_plan: dict[str, Any] | None = None


@router.post("/{job_id}/deploy-script")
def generate_job_deploy_script(job_id: str, body: DeployScriptRequest | None = None):
    """Generate a vLLM deployment script for a finished throughput job."""
    job = JobRepository().get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    selected_plan = body.selected_plan if body else None
    return ensure_deploy_script(job_id, selected_plan)
