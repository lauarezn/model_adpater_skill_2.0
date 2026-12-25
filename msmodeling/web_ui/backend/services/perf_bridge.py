# -*- coding: utf-8 -*-
"""Bridge between msmodeling throughput_optimizer and the presales modeling layer.

Reuses the three business capabilities built for 场景化极致性能:
  1. measured DB hit (data/modeling_perf.db)
  2. optimization cache reuse (data/modeling_cache.db)
  3. LLM deployment-script generation

The helper is intentionally defensive: any failure falls back to the normal
simulation path, never breaking the core optimizer.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_BRIDGE_READY = False
_admin_modeling = None


def _ensure_admin_modeling():
    """Import admin.modeling from the workbench project root (idempotent)."""
    global _BRIDGE_READY, _admin_modeling
    if _BRIDGE_READY:
        return _admin_modeling
    # services/perf_bridge.py -> backend -> web_ui -> msmodeling -> project root
    project_root = Path(__file__).resolve().parents[4]
    if str(project_root) not in sys.path:
        sys.path.insert(0, str(project_root))
    from admin.modeling import store, engine, script_gen  # noqa: PLC0415

    _admin_modeling = {"store": store, "engine": engine, "script_gen": script_gen}
    _BRIDGE_READY = True
    return _admin_modeling


def _first(value: Any) -> Any:
    if isinstance(value, (list, tuple)):
        return value[0] if value else None
    return value


def _is_multi(value: Any) -> bool:
    if isinstance(value, (list, tuple)):
        return len(value) > 1
    if isinstance(value, str):
        parts = [p for p in value.replace(",", " ").split() if p.strip()]
        return len(parts) > 1
    return False


def _to_int(value: Any, default: int = 0) -> int:
    value = _first(value)
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _to_float(value: Any) -> float | None:
    value = _first(value)
    if value is None or value == "":
        return None
    try:
        f = float(value)
        return f if f > 0 else None
    except (TypeError, ValueError):
        return None


def is_simple_case(params: dict[str, Any]) -> bool:
    """Measured/cache lookups only apply to single-case submissions."""
    multi_fields = (
        "device", "input-length", "output-length", "quantize-linear-action",
        "ttft-limit", "tpot-limit", "ttft-limits", "tpot-limits",
        "num-devices", "tp-sizes", "ep-sizes", "moe-dp-sizes",
    )
    return not any(_is_multi(params.get(k)) for k in multi_fields)


def form_to_params(params: dict[str, Any]) -> dict[str, Any]:
    """Map msmodeling throughput_optimizer form fields to modeling-store params."""
    device = _first(params.get("device") or params.get("device-type") or "")
    if isinstance(device, dict):
        device = device.get("value") or device.get("id") or ""
    disagg = bool(params.get("disagg")) or bool(params.get("enable-optimize-prefill-decode-ratio"))
    priority = params.get("priority") or "高吞吐"
    ttft = _to_float(params.get("ttft-limit") or params.get("ttft-limits") or params.get("ttft_limit"))
    tpot = _to_float(params.get("tpot-limit") or params.get("tpot-limits") or params.get("tpot_limit"))
    prefix_cache = _first(params.get("prefix-cache-hit-rate") or params.get("prefix_cache_hit_rate"))
    if prefix_cache in (None, ""):
        prefix_cache = "0"
    return {
        "model": str(params.get("model-id") or params.get("model_id") or ""),
        "hardware": str(device or ""),
        "pdMode": "PD分离" if disagg else "PD混部",
        "quantize": str(params.get("quantize-linear-action") or params.get("quantize_linear_action") or "W8A8_DYNAMIC"),
        "inputLen": _to_int(params.get("input-length") or params.get("input_length"), 0),
        "outputLen": _to_int(params.get("output-length") or params.get("output_length"), 0),
        "numDevices": _to_int(params.get("num-devices") or params.get("num_devices"), 0),
        "priority": priority,
        "ttft": ttft,
        "tpot": tpot,
        "prefixCache": str(prefix_cache),
        "vllmVersion": str(params.get("vllm-version") or params.get("vllm_version") or "0.23.0"),
    }


def _parallel_str(tp: Any, dp: Any, pp: Any = 1, ep: Any = None) -> str:
    parts = [f"TP{_to_int(tp, 1)}", f"DP{_to_int(dp, 1)}"]
    if _to_int(pp, 1) > 1:
        parts.append(f"PP{_to_int(pp, 1)}")
    if _to_int(ep, 0) > 0:
        parts.append(f"EP{_to_int(ep, 0)}")
    return " ".join(parts)


def build_record(form_params: dict[str, Any], source: str, best: dict[str, Any]) -> dict[str, Any]:
    """Build a throughput_optimizer ResultRecord-compatible dict."""
    p = form_to_params(form_params)
    throughput = float(best.get("throughput") or best.get("throughput_token_s") or 0)
    input_len = p["inputLen"] or 1
    output_len = p["outputLen"] or 1
    qps = float(best.get("qps") or (throughput / output_len if throughput else 0) or 0)
    concurrency = _to_int(best.get("concurrency"), 0)
    num_devices = p["numDevices"] or _to_int(best.get("num_devices"), 1) or 1
    tp = _to_int(best.get("tp"), 1)
    dp = _to_int(best.get("dp"), 1)
    pp = _to_int(best.get("pp"), 1)
    ep = _to_int(best.get("ep") or best.get("moe_ep"), 0)
    batch_size = _to_int(best.get("batch_size"), concurrency or 1)
    input_tps = qps * input_len if qps else None
    config = {
        "device": p["hardware"],
        "model_id": p["model"],
        "input_length": p["inputLen"],
        "output_length": p["outputLen"],
        "prefix_cache_hit_rate": p["prefixCache"],
        "quantize_linear_action": p["quantize"],
        "quantize_attention_action": None,
        "num_devices": num_devices,
        "parallel": best.get("parallel_strategy") or _parallel_str(tp, dp, pp, ep),
        "concurrency": concurrency,
        "batch_size": batch_size,
        "mode": "aggregation",
        "ttft_limits": p["ttft"],
        "tpot_limits": p["tpot"],
    }
    summary = {
        "mode": "aggregation",
        "throughput_token_s": throughput,
        "qps": qps,
        "ttft_ms": float(best.get("ttft") or 0),
        "tpot_ms": float(best.get("tpot") or 0),
        "concurrency": concurrency,
        "batch_size": batch_size,
        "input_throughput_token_s": input_tps,
        "per_card_output_throughput_token_s": throughput / num_devices if throughput and num_devices else None,
        "per_card_input_throughput_token_s": input_tps / num_devices if input_tps and num_devices else None,
        "source": source,
    }
    return {"config": config, "summary": summary, "tables": {}}


def lookup_optimizer_hit(form_params: dict[str, Any]) -> dict[str, Any] | None:
    """Measured DB → optimization cache lookup for throughput_optimizer jobs."""
    if not is_simple_case(form_params):
        return None
    try:
        mods = _ensure_admin_modeling()
    except Exception:
        logger.exception("perf_bridge: admin.modeling unavailable; skipping measured/cache")
        return None

    p = form_to_params(form_params)
    if not p["model"] or not p["hardware"] or not p["inputLen"] or not p["outputLen"]:
        return None
    store = mods["store"]
    try:
        if p["pdMode"] == "PD混部" and p["vllmVersion"] != "0.30.0":
            row = store.query_database(p)
            if row:
                best = {
                    "throughput": row.get("output_tps") or row.get("single_card_output_tps") or 0,
                    "ttft": row.get("ttft_avg") or 0,
                    "tpot": row.get("tpot_avg") or 0,
                    "concurrency": row.get("max_concurrency") or row.get("system_concurrency") or 0,
                    "tp": row.get("tp") or 1,
                    "dp": row.get("dp") or 1,
                    "pp": 1,
                    "batch_size": row.get("max_concurrency") or 1,
                    "num_devices": p["numDevices"] or row.get("total_cards") or 1,
                    "parallel_strategy": row.get("parallel_strategy") or "",
                }
                record = build_record(form_params, "measured", best)
                return {
                    "source": "measured",
                    "records": [record],
                    "deploy_script": row.get("deploy_script") or "",
                    "log_text": f"[perf-bridge] measured DB hit (record id={row.get('id')})",
                }
        if p["vllmVersion"] != "0.30.0":
            cached = store.query_cache_database(p)
            if cached:
                ttft_limit = p["ttft"]
                tpot_limit = p["tpot"]
                actual_ttft = cached.get("ttft", 0) or 0
                actual_tpot = cached.get("tpot", 0) or 0
                meets = (
                    (ttft_limit is None or actual_ttft <= ttft_limit)
                    and (tpot_limit is None or actual_tpot <= tpot_limit)
                )
                if meets:
                    best = {
                        "throughput": cached.get("throughput", 0),
                        "ttft": actual_ttft,
                        "tpot": actual_tpot,
                        "concurrency": cached.get("concurrency", 0),
                        "tp": cached.get("tp", 1),
                        "dp": cached.get("dp_result", 1),
                        "pp": cached.get("pp", 1),
                        "batch_size": cached.get("batch_size", 1),
                        "num_devices": p["numDevices"] or 1,
                    }
                    record = build_record(form_params, "cache", best)
                    return {
                        "source": "cache",
                        "records": [record],
                        "deploy_script": cached.get("vllm_param_config") or "",
                        "log_text": f"[perf-bridge] optimization cache hit (id={cached.get('id')})",
                    }
    except Exception:
        logger.exception("perf_bridge: measured/cache lookup failed; fallback to simulation")
    return None


def save_optimizer_cache(form_params: dict[str, Any], records: list[Any]) -> None:
    """Write a single-case simulation result back to the optimization cache."""
    if not is_simple_case(form_params) or not records:
        return
    try:
        mods = _ensure_admin_modeling()
    except Exception:
        return
    p = form_to_params(form_params)
    if p["pdMode"] != "PD混部" or not p["model"] or not p["hardware"]:
        return
    summaries = [getattr(r, "summary", None) or {} for r in records]
    valid = [s for s in summaries if s.get("throughput_token_s")]
    if not valid:
        return
    valid.sort(key=lambda s: float(s.get("throughput_token_s") or 0), reverse=True)
    s = valid[0]
    # Recover parallel numbers from the best record's config.
    best_cfg = {}
    for r in records:
        rs = getattr(r, "summary", None) or {}
        if rs is s:
            best_cfg = getattr(r, "config", None) or {}
            break
    best = {
        "throughput": float(s.get("throughput_token_s") or 0),
        "ttft": float(s.get("ttft_ms") or 0),
        "tpot": float(s.get("tpot_ms") or 0),
        "concurrency": s.get("concurrency") or 0,
        "tp": 1,
        "dp": 1,
        "pp": 1,
        "batch_size": s.get("batch_size") or 1,
        "parallel_strategy": best_cfg.get("parallel") or "",
    }
    try:
        mods["store"].save_to_cache(
            p, {"performance_data": {"best": best, "candidates": [best]}},
            vllm_param_config="", is_disagg=False,
        )
    except Exception:
        logger.exception("perf_bridge: save_to_cache failed")


def generate_deploy_script(form_params: dict[str, Any], result_envelope: dict[str, Any] | None = None,
                           selected_plan: dict[str, Any] | None = None) -> dict[str, Any]:
    """Call the presales LLM deploy-script generator for a throughput job."""
    try:
        mods = _ensure_admin_modeling()
    except Exception as exc:
        return {"success": False, "error": f"script generator unavailable: {exc}"}
    p = form_to_params(form_params)
    user_config = {
        "model": p["model"],
        "hardware": p["hardware"],
        "pd_mode": p["pdMode"],
        "quantize": p["quantize"],
        "input_length": p["inputLen"],
        "output_length": p["outputLen"],
        "priority": p["priority"],
        "vllm_version": p["vllmVersion"],
        "num_devices": p["numDevices"],
        "ttft_limit": p["ttft"],
        "tpot_limit": p["tpot"],
        "prefix_cache": p["prefixCache"],
    }
    best = (result_envelope or {}).get("best_config") or selected_plan or {}
    analysis_result = {"best": best}
    try:
        return mods["script_gen"].generate_deploy_script(user_config, analysis_result, selected_plan)
    except Exception as exc:
        logger.exception("perf_bridge: generate_deploy_script failed")
        return {"success": False, "error": str(exc)}
