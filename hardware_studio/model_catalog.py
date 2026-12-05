"""Curated GGUF revisions used by Hardware Studio, never the moving HF main branch."""
import os
from pathlib import Path

MODELS = {
    "qwen7b": {
        "name": "Qwen2.5 Coder 7B · Q4_K_M",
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
        "filename": "qwen2.5-coder-1.5b-instruct-q4_k_m.gguf",
        "repo": "Qwen/Qwen2.5-Coder-1.5B-Instruct-GGUF",
        "revision": "f86cb2c1fa58255f8052cc32aeede1b7482d4361",
        "sha256": "cc324af070c2ecbfd324a30884d2f951a7ff756aba85cb811a6ec436933bb046",
        "bytes": 1117320768,
        "memory_label": "GPU 메모리 4~6GB급",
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
