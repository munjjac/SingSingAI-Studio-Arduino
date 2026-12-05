"""Local Arduino builds with private native toolchains and explicit uploads.

No package install, core upgrade, or global CLI configuration is performed here.
Building a user library executes its native toolchain; this is not a sandbox for
untrusted compiler inputs or libraries.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
import tempfile
import time
from typing import Any



PINNED_ESP32_CORE = "3.3.12"
APP_ROOT = Path(__file__).resolve().parents[1]
_LOCKS: dict[str, threading.RLock] = {}
_LOCKS_GUARD = threading.Lock()


@contextlib.contextmanager
def toolchain_lock(cli):
    """Coordinate core installation and builds across this app's project windows."""
    key = hashlib.sha256(str(Path(cli).resolve()).casefold().encode()).hexdigest()[:24]
    path = Path(tempfile.gettempdir()) / ("hardware-studio-toolchain-" + key + ".lock")
    with _LOCKS_GUARD:
        lock = _LOCKS.setdefault(str(path), threading.RLock())
    with lock, path.open("a+b") as file:
        if file.tell() == 0: file.write(b"0"); file.flush()
        if os.name == "nt":
            import msvcrt
            while True:
                try:
                    file.seek(0); msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1); break
                except OSError: time.sleep(0.05)
            try: yield
            finally:
                file.seek(0); msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(file, fcntl.LOCK_EX)
            try: yield
            finally: fcntl.flock(file, fcntl.LOCK_UN)


def _json_payload(text: str) -> dict[str, Any]:
    """Tolerate CLI warnings before the single JSON response."""
    decoder = json.JSONDecoder()
    for match in re.finditer(r"\{", text):
        try:
            value, _ = decoder.raw_decode(text[match.start():])
            if isinstance(value, dict):
                return value
        except json.JSONDecodeError:
            continue
    return {}


def _integer(value: Any) -> int | None:
    try:
        return int(value)
    except (ValueError, TypeError):
        return None


def _memory_usage(payload: dict[str, Any], output: str) -> dict[str, int | None]:
    result: dict[str, int | None] = {
        "flash_bytes": None, "ram_bytes": None,
        "flash_max": None, "ram_max": None,
    }
    builder = payload.get("builder_result", payload)
    sections = builder.get("executable_sections", []) if isinstance(builder, dict) else []
    for section in sections or []:
        name = str(section.get("name", "")).lower()
        if name in {"text", "flash", "program"}:
            result["flash_bytes"] = _integer(section.get("size"))
            result["flash_max"] = _integer(section.get("max_size"))
        elif name in {"data", "ram", "dynamic"}:
            result["ram_bytes"] = _integer(section.get("size"))
            result["ram_max"] = _integer(section.get("max_size"))
    patterns = {
        "flash_bytes": r"Sketch uses\s+([\d,]+)\s+bytes",
        "flash_max": r"Sketch uses[^\r\n]*Maximum is\s+([\d,]+)\s+bytes",
        "ram_bytes": r"Global variables use\s+([\d,]+)\s+bytes",
        "ram_max": r"Global variables use[^\r\n]*Maximum is\s+([\d,]+)\s+bytes",
    }
    for field, pattern in patterns.items():
        if result[field] is None:
            match = re.search(pattern, output, re.IGNORECASE)
            if match:
                result[field] = int(match.group(1).replace(",", ""))
    return result


class BuildManager:
    """Serialize build/upload operations for one project directory."""

    def __init__(self, root: Path, cli: str = "arduino-cli",
                 fqbn: str = "esp32:esp32:esp32s3"):
        self.root = Path(root).expanduser().resolve()
        self.fqbn = fqbn
        if not re.fullmatch(r"[A-Za-z0-9_.-]+:[A-Za-z0-9_.-]+:[A-Za-z0-9_.-]+(?::[A-Za-z0-9_=,.-]+)?", fqbn):
            raise ValueError("Invalid Arduino FQBN")
        self.cli = self._resolve_cli(cli)
        self.work = self.root / ".hardware_studio" / "arduino"
        self.sketch = self.work / "sketch"
        self.build_path = self.work / "build"
        self.cache_path = self.work / "cache"
        self.artifact_path = self.work / "artifacts"
        for directory in (self.sketch, self.build_path, self.cache_path, self.artifact_path):
            directory.mkdir(parents=True, exist_ok=True)
        with _LOCKS_GUARD:
            self._lock = _LOCKS.setdefault(str(self.work).casefold(), threading.RLock())
        self._last_build: dict[str, Any] | None = None
        self.last_ports_error: str | None = None
        self.include_embedded_tools = True
        self._path_aliases: list[tuple[Path, Path]] = []

    @staticmethod
    def _resolve_cli(cli: str) -> str:
        from .embedded_packages import EmbeddedPackages
        return str(EmbeddedPackages().root)

    @contextlib.contextmanager
    def _serialized(self):
        # The file lock also prevents two application processes sharing the root
        # from editing the same sketch/cache while another build is running.
        with self._lock, toolchain_lock(self.cli):
            lock_path = self.work / "build.lock"
            with lock_path.open("a+b") as lock_file:
                if lock_file.tell() == 0:
                    lock_file.write(b"0")
                    lock_file.flush()
                if os.name == "nt":
                    import msvcrt
                    while True:
                        try:
                            lock_file.seek(0)
                            msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
                            break
                        except OSError:
                            time.sleep(0.05)
                    try:
                        yield
                    finally:
                        lock_file.seek(0)
                        msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(lock_file, fcntl.LOCK_EX)
                    try:
                        yield
                    finally:
                        fcntl.flock(lock_file, fcntl.LOCK_UN)

    def _run(self, arguments: list[str], timeout: int = 180) -> subprocess.CompletedProcess[str]:
        from .native_arduino import NativeArduino
        return NativeArduino(self).dispatch(arguments, timeout)

    def _cli_path(self, value: str | Path) -> str:
        path = Path(value)
        if path.is_absolute():
            for original, alias in sorted(self._path_aliases, key=lambda item: len(str(item[0])), reverse=True):
                try:
                    return str(alias / path.relative_to(original))
                except ValueError:
                    continue
        return str(value)

    @contextlib.contextmanager
    def _ascii_paths(self, libraries: list[Path] | None = None):
        """Give Windows GCC ASCII paths without moving files out of the project.

        ESP32's Windows linker does not reliably accept Unicode paths. SUBST
        aliases are temporary, owned by this context, and never replace an
        existing DOS device. Directories, artifacts and caches stay in place.
        """
        if os.name != "nt":
            yield
            return
        import ctypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        query = kernel.QueryDosDeviceW
        query.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint32]
        query.restype = ctypes.c_uint32
        def device_target(drive: str) -> str | None:
            buffer = ctypes.create_unicode_buffer(32768)
            return buffer.value if query(drive, buffer, len(buffer)) else None
        owned: list[tuple[str, str]] = []
        try:
            path_roots = [self.root, *(libraries or [])]
            from .embedded_packages import EmbeddedPackages
            if self.include_embedded_tools:
                path_roots.extend(p for p in EmbeddedPackages().roots if p.is_dir())
            try:
                common = Path(os.path.commonpath([str(path) for path in path_roots]))
                path_roots.insert(0, common)
            except ValueError:
                # Libraries on another drive get their own alias below.
                pass
            for original in path_roots:
                if self._cli_path(original).isascii():
                    continue
                for letter in reversed("DEFGHIJKLMNOPQRSTUVWXYZ"):
                    drive = letter + ":"
                    if device_target(drive) is not None:
                        continue
                    completed = subprocess.run(["subst", drive, str(original)],
                        capture_output=True, text=True, encoding="utf-8", errors="replace",
                        creationflags=subprocess.CREATE_NO_WINDOW, shell=False, check=False)
                    if completed.returncode:
                        continue
                    target = device_target(drive)
                    expected = "\\??\\" + str(original)
                    if not target or target.casefold().rstrip("\\") != expected.casefold().rstrip("\\"):
                        raise RuntimeError(f"Could not verify ownership of build path alias {drive}")
                    owned.append((drive, target))
                    self._path_aliases.append((original, Path(drive + "\\")))
                    break
                else:
                    raise RuntimeError("No free drive letter for the Windows compiler's Unicode-path alias")
            yield
        finally:
            self._path_aliases.clear()
            for drive, target in reversed(owned):
                # Never remove a device that no longer belongs to this context.
                if device_target(drive) == target:
                    subprocess.run(["subst", drive, "/D"], capture_output=True,
                        creationflags=subprocess.CREATE_NO_WINDOW, shell=False, check=False)

    def toolchain_info(self) -> dict[str, Any]:
        version = self._run(["version", "--format", "json"], timeout=20)
        core_list = self._run(["core", "list", "--format", "json"], timeout=30)
        if version.returncode or core_list.returncode:
            raise RuntimeError(core_list.stderr or version.stderr or "Cannot inspect Arduino toolchain")
        package_id = ":".join(self.fqbn.split(":")[:2])
        platforms = _json_payload(core_list.stdout).get("platforms", [])
        platform = next((entry for entry in platforms if entry.get("id") == package_id), {})
        installed = platform.get("installed_version")
        if not installed:
            raise RuntimeError(f"Required core {package_id} is not installed; no installation was attempted")
        if package_id == "esp32:esp32" and installed != PINNED_ESP32_CORE:
            raise RuntimeError(f"Core version mismatch: expected {PINNED_ESP32_CORE}, installed {installed}")
        return {"engine": "hardware-studio-native", "engine_version": _json_payload(version.stdout).get("VersionString"),
                "core": package_id, "core_version": installed, "fqbn": self.fqbn}

    @staticmethod
    def _validate_code(code: str) -> None:
        if not isinstance(code, str) or not code.strip():
            raise ValueError("Sketch code must be non-empty text")
        if len(code.encode("utf-8")) > 2_000_000:
            raise ValueError("Sketch exceeds the 2 MB source limit")
        if "\x00" in code:
            raise ValueError("Sketch contains a NUL byte")
        # Reject direct filesystem includes while allowing normal library paths.
        # This is a guardrail, not a security boundary against malicious C++.
        for include in re.findall(r'^\s*#\s*include\s*[<"]([^>"\r\n]+)[>"]', code, re.MULTILINE):
            normalized = include.replace("\\", "/")
            if normalized.startswith("/") or ":" in normalized or ".." in normalized.split("/"):
                raise ValueError(f"Include must refer to an installed library, not an arbitrary file: {include}")

    @staticmethod
    def _validate_sources(source_files: dict[str, str] | None) -> dict[str, str]:
        if source_files is None:
            return {}
        if not isinstance(source_files, dict) or len(source_files) > 64:
            raise ValueError("Additional sources must be a mapping of at most 64 files")
        result, seen, total = {}, set(), 0
        for name, content in source_files.items():
            if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_./-]*", name):
                raise ValueError("Source paths must use relative ASCII file names")
            parts = name.split("/")
            if len(parts) > 8 or any(not part or part in {".", ".."} or part.endswith(".") for part in parts):
                raise ValueError("Invalid source path")
            if any(re.fullmatch(r"(?:con|prn|aux|nul|com[1-9]|lpt[1-9])", part.split(".")[0], re.IGNORECASE) for part in parts):
                raise ValueError("Reserved Windows source path")
            if Path(name).suffix.lower() not in {".h", ".hpp", ".c", ".cpp", ".ino"}:
                raise ValueError("Additional sources must be .ino, .h, .hpp, .c, or .cpp files")
            if name.casefold() == "sketch.ino" or (Path(name).suffix.lower() == ".ino" and len(parts) > 1):
                raise ValueError("Additional sketch tabs must have distinct names in the sketch folder")
            if len(parts) > 1 and parts[0] != "src":
                raise ValueError("Nested sources must be under src/ for Arduino compilation")
            if name.casefold() in seen:
                raise ValueError("Source paths collide on a case-insensitive filesystem")
            if not isinstance(content, str) or "\x00" in content:
                raise ValueError("Source contents must be text without NUL bytes")
            total += len(content.encode("utf-8"))
            if total > 2_000_000:
                raise ValueError("Additional sources exceed the 2 MB limit")
            if content.strip():
                BuildManager._validate_code(content)
            seen.add(name.casefold())
            result[name] = content
        return result

    def _stage_sources(self, code: str, sources: dict[str, str]) -> None:
        """Synchronize only our private compiler staging directory, not user files."""
        expected = self.root / ".hardware_studio" / "arduino" / "sketch"
        if self.sketch != expected or self.sketch.resolve() != expected or not expected.is_relative_to(self.root):
            raise ValueError("Compiler staging directory is outside the owned workspace")
        entries = list(self.sketch.rglob("*"))
        for path in [self.work, self.sketch.parent, self.sketch, *entries]:
            if path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction()):
                raise ValueError("Links are not allowed in compiler staging")
            if not path.resolve().is_relative_to(self.root):
                raise ValueError("Compiler staging path escaped the workspace")
        wanted = {"sketch.ino": code, **sources}
        for path in entries:
            if path.is_file() and path.relative_to(self.sketch).as_posix() not in wanted:
                path.unlink()
        for path in sorted((p for p in entries if p.is_dir()), key=lambda p: len(p.parts), reverse=True):
            if not any(path.iterdir()):
                path.rmdir()
        for name, content in wanted.items():
            path = self.sketch / name
            path.parent.mkdir(parents=True, exist_ok=True)
            if not path.exists() or path.read_text(encoding="utf-8") != content:
                path.write_text(content, encoding="utf-8")

    def compile(self, code: str, library_paths: list[str] | None = None,
                timeout: int = 180, *, source_files: dict[str, str] | None = None) -> dict[str, Any]:
        start = time.perf_counter()
        result: dict[str, Any] = {
            "success": False, "elapsed_seconds": 0.0, "stdout": "", "stderr": "",
            "flash_bytes": None, "ram_bytes": None, "flash_max": None, "ram_max": None,
            "artifact_dir": None, "fqbn": self.fqbn, "fingerprint": None,
        }
        with self._serialized():
            self._last_build = None
            try:
                self._validate_code(code)
                sources = self._validate_sources(source_files)
                if sum(len(value.encode("utf-8")) for value in sources.values()) + len(code.encode("utf-8")) > 2_000_000:
                    raise ValueError("Combined sketch sources exceed the 2 MB limit")
                if timeout <= 0:
                    raise ValueError("Build timeout must be positive")
                libraries = [Path(path).expanduser().resolve() for path in (library_paths or [])]
                for library in libraries:
                    if not library.is_dir():
                        raise ValueError(f"Library directory does not exist: {library}")
                info = self.toolchain_info()
                result.update(info)
                fingerprint_data = json.dumps({"code": code, "fqbn": self.fqbn,
                    "source_files": sources,
                    "core_version": info["core_version"], "libraries": [str(p) for p in libraries]},
                    sort_keys=True, ensure_ascii=False).encode("utf-8")
                fingerprint = hashlib.sha256(fingerprint_data).hexdigest()
                # Each attempt has its own immutable artifact directory. A failed
                # attempt never leaves a previous binary looking like new output.
                artifact_dir = self.artifact_path / f"{fingerprint[:16]}-{time.time_ns()}"
                artifact_dir.mkdir(parents=True, exist_ok=False)
                result.update(fingerprint=fingerprint, artifact_dir=str(artifact_dir), source_files_sha256={
                    name: hashlib.sha256(content.encode("utf-8")).hexdigest() for name, content in sorted(sources.items())})
                self._stage_sources(code, sources)
                (artifact_dir / "source.ino").write_text(code, encoding="utf-8")
                for name, content in sources.items():
                    archived = artifact_dir / "sources" / name
                    archived.parent.mkdir(parents=True, exist_ok=True)
                    archived.write_text(content, encoding="utf-8")
                arguments = ["compile", "--fqbn", self.fqbn, "--build-path", str(self.build_path),
                             "--output-dir", str(artifact_dir), "--warnings", "all", "--format", "json"]
                for library in libraries:
                    is_library = (library / "library.properties").is_file() or any(
                        path.is_file() and path.suffix.lower() in {".h", ".hpp", ".hh", ".hxx"}
                        for path in library.iterdir())
                    if not is_library and (library / "src").is_dir():
                        is_library = any(path.is_file() and path.suffix.lower() in {".h", ".hpp", ".hh", ".hxx"}
                                         for path in (library / "src").rglob("*"))
                    arguments.extend(["--library" if is_library else "--libraries", str(library)])
                arguments.append(str(self.sketch))
                with self._ascii_paths(libraries):
                    completed = self._run(arguments, timeout=timeout)
                    path_aliases = list(self._path_aliases)
                payload = _json_payload(completed.stdout)
                builder = payload.get("builder_result", payload)
                if not isinstance(builder, dict):
                    builder = {}
                stdout = str(builder.get("compiler_out", payload.get("compiler_out", "")))
                stderr = str(builder.get("compiler_err", payload.get("compiler_err", "")))
                if not payload:
                    stdout = completed.stdout
                if payload.get("error"):
                    stderr += "\n" + str(payload["error"])
                if completed.stderr:
                    stderr += "\n" + completed.stderr
                for original, alias in path_aliases:
                    for separator in ("\\", "/"):
                        alias_text = str(alias).replace("\\", separator).rstrip(separator) + separator
                        original_text = str(original).replace("\\", separator).rstrip(separator) + separator
                        stdout = stdout.replace(alias_text, original_text)
                        stderr = stderr.replace(alias_text, original_text)
                result.update(stdout=stdout, stderr=stderr.strip(), returncode=completed.returncode)
                result.update(_memory_usage(payload, stdout + "\n" + stderr))
                result["used_libraries"] = builder.get("used_libraries", [])
                has_binary = any(artifact_dir.glob("*.bin")) or any(artifact_dir.glob("*.hex"))
                result["success"] = completed.returncode == 0 and has_binary
                if completed.returncode == 0 and not has_binary:
                    result["stderr"] += "\nCompiler returned success without a firmware binary"
                (artifact_dir / "compiler-response.json").write_text(
                    json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
                (artifact_dir / "stdout.log").write_text(completed.stdout, encoding="utf-8")
                (artifact_dir / "stderr.log").write_text(completed.stderr, encoding="utf-8")
                if result["success"]:
                    # Hash the actual bytes as source/library paths alone do not
                    # uniquely identify the contents of user-provided libraries.
                    result["binary_sha256"] = {
                        path.name: hashlib.sha256(path.read_bytes()).hexdigest()
                        for path in sorted([*artifact_dir.glob("*.bin"), *artifact_dir.glob("*.hex")])
                    }
                    self._last_build = dict(result)
            except subprocess.TimeoutExpired as exc:
                result.update(stderr=f"Build timed out after {exc.timeout} seconds.\n{exc.stderr or ''}",
                              stdout=str(exc.output or ""), timed_out=True)
            except (OSError, ValueError, RuntimeError) as exc:
                result["stderr"] = str(exc)
            finally:
                result["elapsed_seconds"] = round(time.perf_counter() - start, 3)
                if result["artifact_dir"]:
                    (Path(result["artifact_dir"]) / "build-result.json").write_text(
                        json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
        return result

    def ports(self) -> list[dict[str, Any]]:
        self.last_ports_error = None
        try:
            completed = self._run(["board", "list", "--format", "json"], timeout=20)
            if completed.returncode:
                raise RuntimeError(completed.stderr or completed.stdout or "Board discovery failed")
            detected = _json_payload(completed.stdout).get("detected_ports", [])
            return [{**entry, "address": entry.get("port", {}).get("address", ""),
                     "protocol": entry.get("port", {}).get("protocol", ""),
                     "label": entry.get("port", {}).get("label", "")}
                    for entry in detected]
        except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
            self.last_ports_error = str(exc)
            return []

    def upload(self, port: str) -> dict[str, Any]:
        """Upload only when explicitly called, to an actually detected serial port."""
        start = time.perf_counter()
        with self._serialized():
            result: dict[str, Any] = {"success": False, "stdout": "", "stderr": "", "port": port}
            try:
                if not self._last_build:
                    raise ValueError("Compile successfully in this session before uploading")
                if not isinstance(port, str) or not port.strip():
                    raise ValueError("An explicit serial port is required")
                detected = self.ports()
                if not any(item["address"] == port and item["protocol"] == "serial" for item in detected):
                    raise ValueError(self.last_ports_error or f"Serial port is not currently detected: {port}")
                if self._last_build.get("fqbn") != self.fqbn:
                    raise ValueError("Board options changed; compile again before upload")
                artifact_dir = Path(self._last_build["artifact_dir"])
                for name, expected in self._last_build.get("binary_sha256", {}).items():
                    if hashlib.sha256((artifact_dir / name).read_bytes()).hexdigest() != expected:
                        raise ValueError("Compiled firmware changed on disk; compile again before upload")
                self.toolchain_info()
                with self._ascii_paths():
                    completed = self._run(["upload", "--fqbn", self.fqbn, "--port", port,
                        "--input-dir", str(artifact_dir), "--format", "json", str(self.sketch)], timeout=120)
                payload = _json_payload(completed.stdout)
                result.update(success=completed.returncode == 0, stdout=completed.stdout,
                              stderr=completed.stderr, fingerprint=self._last_build["fingerprint"],
                              artifact_dir=str(artifact_dir), response=payload)
            except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
                result["stderr"] = str(exc)
            result["elapsed_seconds"] = round(time.perf_counter() - start, 3)
            return result
