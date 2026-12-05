"""Request-scoped upload consent and guarded post-generation board operations.

No setting is persisted or restored with a project. The caller holds MODEL.lock;
the final source/head checks and upload run under BUILD_LOCK and STATE_LOCK.
"""
from __future__ import annotations

from contextlib import nullcontext

import time


def parse_upload_request(value=None):
    if value is None:
        return {"mode": "manual", "port": None}
    if not isinstance(value, dict) or value.get("mode") not in ("manual", "auto"):
        raise ValueError("업로드 모드는 manual 또는 auto여야 합니다.")
    port = value.get("port")
    if port is not None and (not isinstance(port, str) or len(port) > 128 or any(ord(char) < 32 for char in port)):
        raise ValueError("연결된 시리얼 포트를 명시하세요.")
    port = port.strip() if isinstance(port, str) else None
    if value["mode"] == "auto" and not port:
        raise ValueError("자동 업로드에는 직접 선택한 시리얼 포트가 필요합니다.")
    return {"mode": value["mode"], "port": port or None}


def port_identity(entry):
    nested = entry.get("port") if isinstance(entry.get("port"), dict) else {}
    address = entry.get("address") or nested.get("address") or (entry.get("port") if isinstance(entry.get("port"), str) else None)
    protocol = entry.get("protocol") or nested.get("protocol")
    identity = {"address": address, "protocol": protocol}
    sources = [entry, nested]
    sources += [source["properties"] for source in list(sources) if isinstance(source.get("properties"), dict)]
    aliases = {"serial": ("serialNumber", "serial_number", "serial", "serialnumber"),
               "vid": ("vid", "vendorId", "vendor_id"), "pid": ("pid", "productId", "product_id")}
    for name, keys in aliases.items():
        value = next((source[key] for source in sources for key in keys if source.get(key) not in (None, "")), None)
        if value is not None:
            value = str(value).strip()
            if name in ("vid", "pid"):
                try:
                    value = f"{int(value.removeprefix('0x').removeprefix('0X'), 16):04x}"
                except ValueError:
                    value = value.casefold()
            identity[name] = value
    return identity


def selected_identity(entries, port):
    matches = [port_identity(entry) for entry in entries if isinstance(entry, dict)]
    matches = [entry for entry in matches if entry["address"] == port and entry["protocol"] == "serial"]
    return matches[0] if len(matches) == 1 else None


def outcome(intent, status, reason, message, **details):
    return {"mode": intent["mode"], "port": intent["port"], "status": status,
            "reason": reason, "message": message, **details}


def capture_upload_request(value, builder, build_lock):
    intent = parse_upload_request(value)
    if intent["mode"] == "manual":
        return intent
    if not build_lock.acquire(blocking=False):
        return {**intent, "precheck_reason": "build_busy"}
    try:
        try:
            identity = selected_identity(builder.ports(), intent["port"])
            return {**intent, "identity": identity,
                    **({"precheck_reason": "port_not_connected"} if identity is None else {})}
        except Exception:
            return {**intent, "precheck_reason": "port_scan_failed"}
    finally:
        build_lock.release()


def finish_generation_upload(service, intent, *, saved, build=None, expected_fingerprint=None,
                             revision_id=None, build_lock_held=False, builder=None):
    """Upload at most once, returning a receipt even when board work fails."""
    if intent["mode"] == "manual":
        return outcome(intent, "not_requested", "manual", "수동 업로드 모드입니다.")
    if not saved:
        return outcome(intent, "skipped", "not_saved", "코드가 저장되지 않아 업로드하지 않았습니다.")
    if not isinstance(build, dict) or not build.get("success"):
        return outcome(intent, "skipped", "not_compiled", "현재 코드의 컴파일 성공을 확인하지 못해 업로드하지 않았습니다.")
    if intent.get("precheck_reason"):
        return outcome(intent, "skipped", intent["precheck_reason"], "생성 시작 시 선택한 보드를 확인하지 못해 업로드하지 않았습니다.")
    acquired = False
    if not build_lock_held:
        acquired = service.BUILD_LOCK.acquire(blocking=False)
        if not acquired:
            return outcome(intent, "skipped", "build_busy", "다른 빌드가 진행 중이어서 업로드하지 않았습니다.")
    started = time.perf_counter()
    attempted = False
    builder = builder if builder is not None else service.BUILDER
    try:
        with service.STATE_LOCK:
            current = service.read_project()
            if (not expected_fingerprint or service.LATEST_BUILD != expected_fingerprint or
                    service.fingerprint(current) != expected_fingerprint or
                    service.REVISIONS.state()["current_revision_id"] != revision_id):
                return outcome(intent, "skipped", "stale_build", "코드 또는 버전이 변경되어 이전 빌드를 업로드하지 않았습니다.")
            try:
                identity = selected_identity(builder.ports(), intent["port"])
            except Exception:
                return outcome(intent, "skipped", "port_scan_failed", "연결 상태를 확인하지 못해 업로드하지 않았습니다.")
            if identity is None:
                return outcome(intent, "skipped", "port_disconnected", "선택한 보드가 분리되어 업로드하지 않았습니다.")
            if identity != intent.get("identity"):
                return outcome(intent, "skipped", "port_identity_changed", "선택한 포트의 장치가 달라져 업로드하지 않았습니다.")
            attempted = True
            access = getattr(service, "serial_access", lambda builder, port: nullcontext())
            with access(builder, intent["port"]):
                result = builder.upload(intent["port"])
            success = isinstance(result, dict) and result.get("success") is True
            details = {key: result[key] for key in ("elapsed_seconds", "stdout", "stderr", "timed_out", "returncode")
                       if isinstance(result, dict) and key in result}
            details.setdefault("elapsed_seconds", round(time.perf_counter() - started, 3))
            return outcome(intent, "uploaded" if success else "failed", "uploaded" if success else "upload_failed",
                           "선택한 보드에 업로드했습니다." if success else "코드는 저장되었지만 보드 업로드에 실패했습니다.",
                           success=success, attempted=True, port_identity=identity, **details)
    except Exception as exc:
        return outcome(intent, "failed" if attempted else "skipped", "upload_error" if attempted else "precheck_failed",
                       "코드는 저장되었지만 업로드를 완료하지 못했습니다.", success=False, attempted=attempted,
                       elapsed_seconds=round(time.perf_counter() - started, 3), stderr=str(exc))
    finally:
        if acquired:
            service.BUILD_LOCK.release()
