"""NVIDIA discovery and this application's conservative model-selection policy.

Reported total VRAM is a product tier, not a compatibility or free-memory
guarantee. CUDA loading and complete GPU offload still have to be verified.
"""
from __future__ import annotations

import csv
import io
import math
import re
import subprocess

MODEL_MIN_VRAM_MIB = {"qwen7b": 7680, "qwen1_5b": 3584}
UUID_PATTERN = re.compile(r"GPU-[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\Z")
QUERY = "index,uuid,name,memory.total,memory.used,memory.free,utilization.gpu,temperature.gpu,power.draw"
DETECTION_MESSAGES = {
    "ok": "NVIDIA GPU 정보를 확인했습니다.",
    "no_devices": "NVIDIA 도구에서 사용할 GPU를 확인하지 못했습니다. 장치와 드라이버 상태를 확인한 뒤 다시 확인하세요.",
    "tool_missing": "NVIDIA GPU 확인 도구(nvidia-smi)를 찾을 수 없습니다. NVIDIA 장치와 드라이버 설치 상태를 확인하세요.",
    "driver_error": "NVIDIA GPU 정보 조회에 실패했습니다. 드라이버와 장치 상태를 확인한 뒤 다시 확인하세요.",
    "timeout": "NVIDIA GPU 정보 조회가 제한시간을 넘었습니다. 잠시 후 다시 확인하세요.",
    "invalid_output": "NVIDIA GPU 응답을 안전하게 해석하지 못했습니다. 드라이버 상태를 확인한 뒤 다시 확인하세요.",
    "detection_error": "NVIDIA GPU 정보 조회를 실행하지 못했습니다. 장치·드라이버·실행 권한을 확인하세요.",
}


def _number(value):
    try:
        result = float(value.strip())
    except (ValueError, AttributeError):
        return None
    return result if math.isfinite(result) and result >= 0 else None


def _detection(status, devices=None, detail=None):
    return {"status": status, "devices": devices or [], "message": DETECTION_MESSAGES[status],
            "detail": str(detail)[:600] if detail else None}


def detect_gpus():
    """One local query, with driver/tool failures distinct from no devices reported."""
    try:
        result = subprocess.run(["nvidia-smi", "--query-gpu=" + QUERY, "--format=csv,noheader,nounits"],
                                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=6,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except FileNotFoundError:
        return _detection("tool_missing")
    except subprocess.TimeoutExpired:
        return _detection("timeout")
    except (OSError, subprocess.SubprocessError) as exc:
        return _detection("detection_error", detail=exc)
    combined = (result.stdout or "") + "\n" + (result.stderr or "")
    if re.search(r"no devices (?:were )?found", combined, flags=re.IGNORECASE):
        return _detection("no_devices", detail=combined.strip())
    if result.returncode != 0:
        return _detection("driver_error", detail=combined.strip())
    if not (result.stdout or "").strip():
        return _detection("no_devices")
    devices, seen_indices, seen_uuids = [], set(), set()
    try:
        for row in csv.reader(io.StringIO(result.stdout), skipinitialspace=True, strict=True):
            if not row:
                continue
            if len(row) != 9:
                return _detection("invalid_output")
            row = [part.strip() for part in row]
            if not row[0].isdigit() or not UUID_PATTERN.fullmatch(row[1]) or not row[2]:
                return _detection("invalid_output")
            index = int(row[0])
            if index in seen_indices or row[1] in seen_uuids:
                return _detection("invalid_output")
            seen_indices.add(index)
            seen_uuids.add(row[1])
            devices.append({"index": index, "uuid": row[1], "name": row[2],
                            **{key: _number(value) for key, value in zip(
                                ("total_mib", "used_mib", "free_mib", "utilization_percent", "temperature_c", "power_w"), row[3:])}})
    except (csv.Error, ValueError):
        return _detection("invalid_output")
    return _detection("ok", devices) if devices else _detection("no_devices")


def _rank(device):
    return (device["total_mib"] if device.get("total_mib") is not None else -1,
            -device["index"])


def gpu_capability(model_id=None, detection=None):
    """Pure policy when detection is supplied; never starts a model or CPU fallback."""
    if model_id is not None and (not isinstance(model_id, str) or model_id not in MODEL_MIN_VRAM_MIB):
        raise ValueError("지원하지 않는 모델입니다.")
    detection = detect_gpus() if detection is None else detection
    detection_status = detection.get("status", "detection_error")
    devices = [dict(device) for device in detection.get("devices", [])]
    ranked = sorted(devices, key=_rank, reverse=True) if detection_status == "ok" else []
    selected = ranked[0] if ranked else None
    support = {}
    for identifier, minimum in MODEL_MIN_VRAM_MIB.items():
        eligible = [device for device in ranked if device.get("total_mib") is not None and device["total_mib"] >= minimum]
        if eligible:
            reason = "supported_by_vram_policy"
            message = "이 GPU는 앱의 모델 선택 기준을 충족합니다. 실제 적재 가능 여부는 드라이버와 사용 중인 메모리에 따라 달라집니다."
        elif detection_status != "ok":
            reason = detection_status
            message = detection.get("message") or DETECTION_MESSAGES.get(detection_status, DETECTION_MESSAGES["detection_error"])
        elif not any(device.get("total_mib") is not None for device in ranked):
            reason = "vram_unavailable"
            message = "GPU의 총 VRAM을 확인하지 못해 모델 실행을 허용하지 않았습니다. 드라이버 상태를 확인하세요."
        else:
            reason = "insufficient_vram"
            if identifier == "qwen7b":
                message = "7B 모델은 이 앱의 8GB급 기준(보고 총 VRAM 7,680MiB 이상)이 필요합니다. 4GB급 GPU에서는 1.5B 모델을 선택하세요."
            else:
                message = "1.5B 모델도 이 앱의 4GB급 기준(보고 총 VRAM 3,584MiB 이상)이 필요합니다. 현재 확인한 GPU에서는 로컬 모델 생성을 지원하지 않습니다."
        support[identifier] = {"supported": bool(eligible), "min_vram_mib": minimum,
                               "device_uuid": eligible[0]["uuid"] if eligible else None,
                               "reason": reason, "message": message}
    recommended = next((identifier for identifier in MODEL_MIN_VRAM_MIB if support[identifier]["supported"]), None)
    requested = support.get(model_id) if model_id is not None else support.get(recommended)
    if requested and requested["supported"]:
        status, reason = "supported", "supported_by_vram_policy"
        selected = next(device for device in ranked if device["uuid"] == requested["device_uuid"])
        message = ("8GB급 NVIDIA GPU를 확인해 7B 모델을 권장합니다." if recommended == "qwen7b" else
                   "4GB급 NVIDIA GPU를 확인해 1.5B 모델을 권장합니다. 1.5B는 코드 품질을 별도로 확인해야 하는 실험용 모델입니다.")
    elif detection_status != "ok":
        status, reason = ("unsupported" if detection_status == "no_devices" else "unavailable"), detection_status
        message = detection.get("message") or DETECTION_MESSAGES.get(detection_status, DETECTION_MESSAGES["detection_error"])
    elif requested:
        status, reason, message = "unsupported", requested["reason"], requested["message"]
        if reason == "vram_unavailable":
            status = "unavailable"
    else:
        reason = support["qwen1_5b"]["reason"]
        status = "unavailable" if reason == "vram_unavailable" else "unsupported"
        message = support["qwen1_5b"]["message"]
    return {"status": status, "reason": reason, "message": message,
            "detection_status": detection_status, "devices": devices, "selected_gpu": selected,
            "recommended_model": recommended, "model_support": support,
            "policy": {"basis": "reported_total_vram", "min_vram_mib": dict(MODEL_MIN_VRAM_MIB),
                       "compatibility_guarantee": False, "cpu_fallback": False,
                       "note": "보고된 총 VRAM에 따른 제품 선택 정책이며 실제 CUDA 호환성이나 실행 성공을 보장하지 않습니다."}}


def gpu_snapshot(selected_uuid=None, detection=None):
    """Backward-compatible metric fields, optionally pinned to the running UUID."""
    detection = detect_gpus() if detection is None else detection
    if selected_uuid is not None:
        device = next((item for item in detection.get("devices", []) if item.get("uuid") == selected_uuid), None)
    else:
        device = gpu_capability(detection=detection)["selected_gpu"]
    if device is not None and detection.get("status") == "ok":
        return {**device, "detection_status": "ok"}
    return {"index": None, "uuid": selected_uuid, "name": "GPU 정보를 읽을 수 없음",
            "total_mib": None, "used_mib": None, "free_mib": None, "utilization_percent": None,
            "temperature_c": None, "power_w": None,
            "detection_status": "selected_device_missing" if selected_uuid and detection.get("status") == "ok" else detection.get("status"),
            "message": detection.get("message")}
