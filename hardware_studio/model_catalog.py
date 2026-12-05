"""Curated GGUF revisions used by Hardware Studio, never the moving HF main branch."""
import json
import os
from pathlib import Path

MODELS = {
    "qwen32b": {
        "name": "Qwen2.5 Coder 32B · Q4_K_M", "size_label": "32B", "vram_class_gib": 24,
        "filename": "qwen2.5-coder-32b-instruct-q4_k_m.gguf",
        "repo": "Qwen/Qwen2.5-Coder-32B-Instruct-GGUF",
        "revision": "9d3053fce650fe1cdbdb75998c2a87add9d178ef",
        "sha256": "4d64b316b5e6319d9613e0d97935d9ebd631fc7e334da400d00085eca749d085",
        "bytes": 19851335872, "memory_label": "GPU 메모리 24GB급 이상",
        "validation": "다운로드 경로·GPU 추천 검증 · 실물 GPU 생성 미검증",
        "description": "고용량 NVIDIA GPU에서 복잡한 코드 작성과 수정을 시도할 수 있는 모델입니다.",
        "experimental": True,
    },
    "qwen14b": {
        "name": "Qwen2.5 Coder 14B · Q4_K_M", "size_label": "14B", "vram_class_gib": 12,
        "filename": "qwen2.5-coder-14b-instruct-q4_k_m.gguf",
        "repo": "Qwen/Qwen2.5-Coder-14B-Instruct-GGUF",
        "revision": "d0a692ef765eefbf2fabb130b3cb2e8917e3d225",
        "sha256": "c1e659736d89ac1065fb495330fb824d94001974a4bfa78e7270e43476a8d940",
        "bytes": 8988110272, "memory_label": "GPU 메모리 12GB급 이상",
        "validation": "다운로드 경로·GPU 추천 검증 · 실물 GPU 생성 미검증",
        "description": "7B보다 큰 모델로 여러 조건이 있는 스케치 작성을 시도할 수 있습니다.",
        "experimental": True,
    },
    "qwen7b": {
        "name": "Qwen2.5 Coder 7B · Q4_K_M",
        "size_label": "7B", "vram_class_gib": 8,
        "filename": "qwen2.5-coder-7b-instruct-q4_k_m.gguf",
        "repo": "Qwen/Qwen2.5-Coder-7B-Instruct-GGUF",
        "revision": "13fb94bfda8c8cf22497dc57b78f391a9acb426a",
        "sha256": "509287f78cb4d4cf6b3843734733b914b2c158e43e22a7f4bf5e963800894d3c",
        "bytes": 4683073536,
        "memory_label": "GPU 메모리 8GB 이상",
        "validation": "생성·컴파일·호스트 동작 검사 완료",
        "description": "복합 장치 제어와 큰 프로젝트의 부분 수정에 권장합니다. RTX 4060 Laptop 8GB에서 시험했습니다.",
        "experimental": False,
    },
    "qwen1_5b": {
        "name": "Qwen2.5 Coder 1.5B · Q4_K_M · 실험용",
        "size_label": "1.5B", "vram_class_gib": 4,
        "filename": "qwen2.5-coder-1.5b-instruct-q4_k_m.gguf",
        "repo": "Qwen/Qwen2.5-Coder-1.5B-Instruct-GGUF",
        "revision": "f86cb2c1fa58255f8052cc32aeede1b7482d4361",
        "sha256": "cc324af070c2ecbfd324a30884d2f951a7ff756aba85cb811a6ec436933bb046",
        "bytes": 1117320768,
        "memory_label": "CPU 또는 GPU 메모리 4GB급",
        "validation": "기존 생성 시험 모델 · 실험용",
        "description": "메모리가 적을 때 사용하는 경량 모델입니다. 7B와 같은 최신 복합 요청 검증을 통과한 모델은 아닙니다.",
        "experimental": True,
    },
}


def model_directory(root):
    return Path(os.environ.get("HARDWARE_STUDIO_MODEL_DIR") or Path(root) / ".runtime" / "models")


def model_path(root, model_id):
    return model_directory(root) / MODELS[model_id]["filename"]


def model_installed(root, model_id):
    path = model_path(root, model_id)
    try:
        return path.is_file() and path.stat().st_size == MODELS[model_id]["bytes"]
    except OSError:
        return False


def download_url(model):
    return f"https://huggingface.co/{model['repo']}/resolve/{model['revision']}/{model['filename']}"


def cpu_runtime(root):
    return Path(root) / ".runtime" / "llama-cpu" / "llama-server.exe"


def cuda_runtime_available(root):
    runtime = Path(root) / ".runtime"
    if not (runtime / "llama" / "llama-server.exe").is_file():
        return False
    try:
        return json.loads((runtime / "local-ai-ready.json").read_text("utf-8")).get("cuda") is True
    except FileNotFoundError:
        return True  # Bundled and development installations predate the online installer.
    except (OSError, ValueError):
        return False
