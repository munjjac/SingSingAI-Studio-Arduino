"""Explicit setup: parallel, resumable HTTP ranges with publisher SHA256 verification."""
from __future__ import annotations
import argparse
import concurrent.futures
import contextlib
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import sys
import threading
import time
import urllib.request
import zipfile
import zlib

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from hardware_studio.model_catalog import MODELS as CATALOG
RUNTIME = ROOT / ".runtime"
TAG = "b12774"
ASSETS = [f"llama-{TAG}-bin-win-cuda-12.4-x64.zip", "cudart-llama-bin-win-cuda-12.4-x64.zip"]
CPU_ASSET = f"llama-{TAG}-bin-win-cpu-x64.zip"
# SHA-256 values published with these exact b12774 release assets.
PINNED_ASSETS = {
    CPU_ASSET: (25288075, "44b70b20f3374eec3d16a002beceefef33cc3565678caeb3eea5f6cacba61836"),
    ASSETS[0]: (357985904, "7c2f8e99f7ffe244e5cba92e6c2b65f1d04fbabe8d4eb304d3fa200778ccf8f3"),
    ASSETS[1]: (391443627, "8c79a9b226de4b3cacfd1f83d24f962d0773be79f1e7b75c6af4ded7e32ae1d6"),
}
MODELS = {key: (model["repo"], model["filename"]) for key, model in CATALOG.items()}
NETWORK_SLOTS = threading.BoundedSemaphore(128)


def guarded(path):
    raw, runtime_raw = Path(path).absolute(), RUNTIME.absolute()
    if not raw.is_relative_to(runtime_raw):
        raise ValueError(f"Target is outside the named runtime: {path}")
    cursor = raw
    while cursor != runtime_raw.parent:
        if cursor.is_symlink() or (hasattr(cursor, "is_junction") and cursor.is_junction()):
            raise ValueError(f"Runtime target must not traverse a link: {path}")
        cursor = cursor.parent
    resolved, runtime = raw.resolve(), runtime_raw.resolve()
    if not runtime.is_relative_to(ROOT.resolve()) or resolved == runtime or not resolved.is_relative_to(runtime):
        raise ValueError(f"Target escapes private runtime: {path}")
    return resolved


def atomic_json(path, value):
    path = guarded(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = guarded(path.with_name(path.name + ".tmp"))
    temporary.write_text(json.dumps(value, indent=2), encoding="utf-8")
    # Antivirus/indexer readers can briefly deny rename on Windows. Retry the
    # metadata commit itself, never recount or redownload a completed fragment.
    for attempt in range(8):
        try:
            temporary.replace(path)
            return
        except PermissionError:
            if attempt == 7:
                raise
            time.sleep(0.05 * (attempt + 1))


def remote_json(url):
    request = urllib.request.Request(url, headers={"User-Agent": "HardwareStudio-Setup/0.2"})
    with urllib.request.urlopen(request, timeout=40) as response:
        return json.load(response)


def file_hash(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


@contextlib.contextmanager
def range_response(url, start, end, total):
    request = urllib.request.Request(url, headers={"User-Agent": "HardwareStudio-Setup/0.2",
        "Range": f"bytes={start}-{end}", "Accept-Encoding": "identity"})
    with NETWORK_SLOTS:
        with urllib.request.urlopen(request, timeout=45) as response:
            content_range = response.headers.get("Content-Range", "")
            if response.status != 206 or content_range != f"bytes {start}-{end}/{total}":
                raise ValueError(f"Exact Range unsupported ({response.status}, {content_range!r}); full response discarded")
            if int(response.headers.get("Content-Length", end-start+1)) != end-start+1:
                raise ValueError("Range Content-Length mismatch")
            if response.headers.get("Content-Encoding", "identity") not in ("", "identity"):
                raise ValueError("Encoded range body cannot be resumed")
            yield response


def download(url, dest, expected_size, expected_sha256, workers=24, chunk_bytes=8*1048576, source=""):
    dest = guarded(dest)
    if not re.fullmatch("[a-f0-9]{64}", expected_sha256) or expected_size <= 0:
        raise ValueError("Publisher SHA256 and positive size are required")
    dest.parent.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    def result(resumed=0):
        return {"file": str(dest.relative_to(ROOT)), "url": url, "bytes": expected_size,
                "sha256": expected_sha256, "expected_sha256": expected_sha256, "digest_source": source,
                "verified": True, "download_seconds": round(time.monotonic()-started, 2), "resumed_bytes": resumed}
    if dest.exists():
        if dest.stat().st_size != expected_size or file_hash(dest) != expected_sha256:
            raise ValueError(f"Existing artifact failed publisher hash; preserved: {dest}")
        print(f"verified cached: {dest.name}", flush=True)
        return result(expected_size)
    with range_response(url, 0, 0, expected_size) as probe:
        if len(probe.read(2)) != 1:
            raise ValueError("Range probe body length mismatch")
    parts = guarded(dest.with_name(dest.name + ".parts"))
    parts.mkdir(parents=True, exist_ok=True)
    state_path = parts / "state.json"
    identity = {"url": url, "bytes": expected_size, "sha256": expected_sha256, "chunk_bytes": chunk_bytes}
    state = {**identity, "complete": {}}
    if state_path.exists():
        state = json.loads(state_path.read_text(encoding="utf-8"))
        if any(state.get(key) != value for key, value in identity.items()):
            raise ValueError(f"Fragment metadata differs; old fragments preserved: {parts}")
    lock, stop = threading.Lock(), threading.Event()
    progress = {"completed": 0, "received": 0, "active": 0}
    count = (expected_size + chunk_bytes - 1) // chunk_bytes
    pending = []
    resumed_partial = 0
    for index in range(count):
        start, end = index*chunk_bytes, min(expected_size, (index+1)*chunk_bytes)-1
        fragment = guarded(parts / f"{index:06d}.part")
        recorded = state["complete"].get(str(index))
        if fragment.exists() and fragment.stat().st_size == end-start+1 and recorded == file_hash(fragment):
            progress["completed"] += end-start+1
        else:
            pending.append((index, start, end))
            temporary = guarded(parts / f"{index:06d}.downloading")
            if temporary.exists():
                resumed_partial += min(temporary.stat().st_size, end-start+1)
    resumed = progress["completed"] + resumed_partial
    print(f"download: {dest.name} {expected_size/1048576:.1f} MiB; workers={workers}; resume={resumed/1048576:.1f} MiB", flush=True)
    def fetch(spec):
        index, start, end = spec
        fragment = guarded(parts / f"{index:06d}.part")
        temporary = guarded(parts / f"{index:06d}.downloading")
        for attempt in range(6):
            if stop.is_set():
                return
            try:
                offset = temporary.stat().st_size if temporary.exists() else 0
                size = end-start+1
                if offset > size:
                    raise ValueError("Partial fragment is oversized")
                if offset < size:
                    with range_response(url, start+offset, end, expected_size) as response:
                        with lock:
                            progress["active"] += 1
                        try:
                            with temporary.open("ab") as output:
                                while True:
                                    chunk = response.read(min(128*1024, size-offset+1))
                                    if not chunk:
                                        break
                                    if len(chunk) > size-offset:
                                        raise ValueError("Range body exceeded declared size")
                                    output.write(chunk)
                                    offset += len(chunk)
                                    with lock:
                                        progress["received"] += len(chunk)
                                    if stop.is_set():
                                        return
                        finally:
                            with lock:
                                progress["active"] -= 1
                    if offset != size:
                        raise OSError(f"Short range body {offset}/{size}")
                digest = file_hash(temporary)
                temporary.replace(fragment)
                with lock:
                    state["complete"][str(index)] = digest
                    atomic_json(state_path, state)
                    progress["completed"] += size
                return
            except Exception as exc:
                print(f"range retry {attempt+1}/6 {dest.name}[{index}]: {exc}", flush=True)
                if attempt == 5 or isinstance(exc, ValueError):
                    stop.set()
                    raise
                stop.wait(min(2**attempt, 12))
    def report():
        previous_bytes, previous_time = 0, time.monotonic()
        while not stop.wait(10):
            now = time.monotonic()
            with lock:
                snapshot = progress.copy()
            rate = (snapshot["received"]-previous_bytes)/max(now-previous_time, 0.001)
            previous_bytes, previous_time = snapshot["received"], now
            transferred = min(expected_size, resumed + snapshot["received"])
            print(f"progress: {dest.name} transferred={transferred/expected_size:.1%} parts={snapshot['completed']/expected_size:.1%} ({snapshot['completed']/1048576:.1f}/{expected_size/1048576:.1f} MiB) network={rate/1048576:.2f} MiB/s active={snapshot['active']}", flush=True)
    reporter = threading.Thread(target=report, daemon=True)
    reporter.start()
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as executor:
            futures = [executor.submit(fetch, spec) for spec in pending]
            for future in concurrent.futures.as_completed(futures):
                future.result()
    finally:
        stop.set()
        reporter.join(timeout=1)
    if progress["completed"] != expected_size:
        raise ValueError("Not all verified ranges are available")
    assembled = guarded(dest.with_name(dest.name + ".assembling"))
    digest = hashlib.sha256()
    with assembled.open("wb") as output:
        for index in range(count):
            with guarded(parts / f"{index:06d}.part").open("rb") as fragment:
                while chunk := fragment.read(1048576):
                    digest.update(chunk)
                    output.write(chunk)
    if assembled.stat().st_size != expected_size or digest.hexdigest() != expected_sha256:
        raise ValueError("Publisher SHA256 mismatch; assembled file and fragments preserved")
    assembled.replace(dest)
    for index in range(count):
        guarded(parts / f"{index:06d}.part").unlink(missing_ok=True)
    complete = result(resumed)
    print(json.dumps(complete), flush=True)
    return complete


def extract_asset(path, directory="llama"):
    target = guarded(RUNTIME / directory)
    target.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(guarded(path)) as archive:
        seen = set()
        for entry in archive.infolist():
            if entry.is_dir():
                continue
            pure = PurePosixPath(entry.filename.replace("\\", "/"))
            if pure.is_absolute() or ".." in pure.parts or ":" in entry.filename or pure.name.casefold() in seen:
                raise ValueError("Unsafe or duplicate release archive path")
            seen.add(pure.name.casefold())
            target_file = guarded(target / pure.name)
            # An inference server may already be using the verified binaries.
            # Skip matching contents rather than replacing loaded executables.
            if target_file.is_file() and target_file.stat().st_size == entry.file_size:
                crc = 0
                with target_file.open("rb") as current:
                    while chunk := current.read(1048576):
                        crc = zlib.crc32(chunk, crc)
                if crc == entry.CRC:
                    continue
            temporary = guarded(target_file.with_name(target_file.name + ".extracting"))
            with archive.open(entry) as source_file, temporary.open("wb") as output:
                shutil.copyfileobj(source_file, output, 1048576)
            temporary.replace(target_file)
    print(f"extracted: {path.name}", flush=True)


def prepare_desktop(workers, chunk_bytes, *, retry_gpu=False):
    """Install a CPU baseline first. CUDA is an optional acceleration package."""
    from hardware_studio.gpu import gpu_capability

    stamp = guarded(RUNTIME / "local-ai-ready.json")
    try:
        previous = json.loads(stamp.read_text("utf-8"))
    except (OSError, ValueError):
        previous = {}

    def installed(directory, names):
        return all(guarded(RUNTIME / directory / name).is_file() for name in names)

    def install_asset(name, directory):
        size, sha = PINNED_ASSETS[name]
        url = f"https://github.com/ggml-org/llama.cpp/releases/download/{TAG}/{name}"
        archive = guarded(RUNTIME / "downloads" / name)
        download(url, archive, size, sha, workers, chunk_bytes, url)
        extract_asset(archive, directory)

    files = ("llama-server.exe", "llama-server-impl.dll", "llama-common.dll", "llama.dll",
             "ggml.dll", "ggml-base.dll", "ggml-cpu-x64.dll", "libomp.dll")
    cpu_ready = previous.get("tag") == TAG and installed("llama-cpu", files)
    if not cpu_ready:
        print("Preparing the local CPU inference engine.", flush=True)
        install_asset(CPU_ASSET, "llama-cpu")
        if not installed("llama-cpu", files):
            raise RuntimeError("The CPU package is incomplete.")
        previous = {"tag": TAG}
        atomic_json(stamp, previous)
    elif not retry_gpu:
        # Opening a ready editor must not wait for an optional online download.
        return
    if gpu_capability("qwen1_5b")["status"] != "supported":
        return
    if previous.get("cuda") and installed("llama", (*files, "ggml-cuda.dll", "cudart64_12.dll", "cublas64_12.dll", "cublasLt64_12.dll")):
        return
    print("Preparing optional NVIDIA acceleration. CPU mode is ready.", flush=True)
    try:
        for name in ASSETS:
            install_asset(name, "llama")
        atomic_json(stamp, {**previous, "cuda": True})
    except (OSError, ValueError, RuntimeError, zipfile.BadZipFile) as exc:
        print(f"GPU download incomplete. Using CPU mode. {exc}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers", type=int, default=128)
    parser.add_argument("--chunk-mib", type=int, default=8)
    parser.add_argument("--models", choices=("all", "small"), default="all")
    parser.add_argument("--desktop", action="store_true", help="Prepare the automatic Windows starter installation")
    parser.add_argument("--retry-gpu", action="store_true", help="Check optional CUDA components during installation or repair")
    args = parser.parse_args()
    if not 1 <= args.workers <= 128 or not 1 <= args.chunk_mib <= 64:
        parser.error("workers must be 1..128 and chunk-mib must be 1..64")
    global NETWORK_SLOTS
    NETWORK_SLOTS = threading.BoundedSemaphore(args.workers)
    RUNTIME.mkdir(parents=True, exist_ok=True)
    if args.desktop:
        prepare_desktop(args.workers, args.chunk_mib * 1048576, retry_gpu=args.retry_gpu)
        return
    release_url = f"https://api.github.com/repos/ggml-org/llama.cpp/releases/tags/{TAG}"
    assets = {asset["name"]: asset for asset in remote_json(release_url)["assets"]}
    manifest_path = RUNTIME / "setup-manifest.json"
    manifest = {"llama_cpp_tag": TAG, "models": {}, "downloads": [], "status": "downloading"}
    if manifest_path.exists():
        previous = json.loads(manifest_path.read_text(encoding="utf-8"))
        if previous.get("llama_cpp_tag") == TAG:
            manifest = previous
            manifest["status"] = "downloading"
    manifest_lock = threading.Lock()
    def record(result):
        with manifest_lock:
            manifest["downloads"] = [item for item in manifest["downloads"] if item["file"] != result["file"]] + [result]
            atomic_json(manifest_path, manifest)
    def get_asset(name):
        asset = assets[name]
        digest = asset.get("digest", "")
        if not digest.startswith("sha256:"):
            raise ValueError(f"Official release has no publisher SHA256: {name}")
        destination = RUNTIME / "downloads" / name
        record(download(asset["browser_download_url"], destination, asset["size"], digest[7:], args.workers, args.chunk_mib*1048576, release_url))
        extract_asset(destination)
    def get_model(key):
        repo, filename = MODELS[key]
        expected = CATALOG[key]
        revision = expected["revision"]
        metadata_url = f"https://huggingface.co/api/models/{repo}/revision/{revision}?blobs=true"
        metadata = remote_json(metadata_url)
        lfs = next(item for item in metadata["siblings"] if item["rfilename"] == filename)["lfs"]
        if metadata["sha"] != revision or lfs["sha256"] != expected["sha256"] or lfs["size"] != expected["bytes"]:
            raise ValueError(f"Pinned model metadata differs from the tested catalog: {key}")
        with manifest_lock:
            manifest["models"][key] = {"repo": repo, "revision": revision, "filename": filename, "sha256": lfs["sha256"], "bytes": lfs["size"]}
            atomic_json(manifest_path, manifest)
        record(download(f"https://huggingface.co/{repo}/resolve/{revision}/{filename}", RUNTIME / "models" / filename,
                        lfs["size"], lfs["sha256"], args.workers, args.chunk_mib*1048576, metadata_url))
    # Three essential artifacts share one connection budget. A large file can
    # take newly freed slots immediately; 7B cannot delay the first benchmark.
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as executor:
        futures = [executor.submit(get_asset, name) for name in ASSETS]
        futures.append(executor.submit(get_model, "qwen1_5b"))
        for future in concurrent.futures.as_completed(futures):
            future.result()
    manifest["runtime_ready"] = True
    manifest["small_model_ready"] = True
    atomic_json(manifest_path, manifest)
    print("SMALL MODEL + CUDA RUNTIME READY: benchmarks can start now", flush=True)
    if args.models != "small":
        get_model("qwen7b")
    manifest["status"] = "ready"
    atomic_json(manifest_path, manifest)
    print("Runtime ready", flush=True)


if __name__ == "__main__":
    main()

