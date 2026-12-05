"""Native, offline ESP-IDF builds using a bundled SDK or development install.

Only child-process environments are changed. Compiler staging is private ASCII
storage; original project sources are never rewritten. Components are trusted
native build inputs, not a sandbox. Upload always requires an explicit caller.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
import threading

from .build import BuildManager

APP_ROOT = Path(__file__).resolve().parents[1]
SDKCONFIG_DEFAULTS = '''CONFIG_IDF_TARGET="esp32s3"
CONFIG_ESPTOOLPY_FLASHSIZE_8MB=y
CONFIG_ESPTOOLPY_FLASHSIZE="8MB"
# CONFIG_SPIRAM is not set
CONFIG_FREERTOS_HZ=1000
CONFIG_PARTITION_TABLE_SINGLE_APP_LARGE=y
'''


def _hash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _linked(path):
    return path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction())


class EspIdfBuildManager:
    def __init__(self, root, config_path=None, *, stage_root=None, target="esp32s3"):
        if target not in ("esp32s3", "esp32"):
            raise ValueError("Unsupported ESP-IDF target")
        self.target = target
        self.flash_mb = 4 if target == "esp32" else 8
        self.defaults = SDKCONFIG_DEFAULTS if target == "esp32s3" else SDKCONFIG_DEFAULTS.replace("esp32s3", "esp32").replace("8MB", "4MB")
        self.root = Path(root).expanduser().resolve()
        bundled = APP_ROOT / ".runtime" / "espidf" / "manifest.json"
        self.config_path = Path(config_path) if config_path else bundled if bundled.is_file() else Path("C:/Espressif/esp_idf.json")
        self.work = self.root / ".hardware_studio" / "espidf"
        self.artifact_path = self.work / "artifacts"
        self.artifact_path.mkdir(parents=True, exist_ok=True)
        # SDK objects belong to the compiler configuration, not to a project.
        # A stable workspace lets Ninja reuse them when a new project is opened.
        # Keep it out of project archives and outside the disposable temp folder.
        identity = hashlib.sha256(("shared-build-v1\n" + str(self.config_path.resolve()).casefold() +
            "\n" + (self.config_path.read_text(encoding="utf-8-sig") if self.config_path.is_file() else "") +
            "\n" + self.defaults).encode()).hexdigest()[:24]
        base = Path(stage_root) if stage_root else Path(os.environ.get("LOCALAPPDATA", tempfile.gettempdir())) / "HardwareStudio" / "cache" / "espidf"
        self.stage = (base / identity).resolve()
        self.stage.mkdir(parents=True, exist_ok=True)
        self.build_path = self.stage / "build"
        self.fqbn = "espidf:" + self.target
        self.cli = "idf.py"
        self.last_ports_error = None
        self._last_build = None
        self._header_components = None
        self._progress_lock = threading.Lock()
        self._progress = {"active": False}
        self._progress_started = None
        # Use the shared workspace's thread AND process lock for compile/flash.
        # Firmware archives still live under each project's private root.
        self._ports = BuildManager(self.stage / "build-tools")
        self._ports.include_embedded_tools = False

    @classmethod
    def from_bundle(cls, root, bundle_root, **kwargs):
        return cls(root, Path(bundle_root) / "manifest.json", **kwargs)

    def _configuration(self):
        if not self.config_path.is_file():
            raise RuntimeError("내장 ESP-IDF 실행 환경을 찾지 못했습니다. SDK가 포함된 설치본을 복구하거나 다시 설치하세요.")
        value = json.loads(self.config_path.read_text(encoding="utf-8-sig"))
        if "idfInstalled" in value:
            selected = value.get("idfInstalled", {}).get(value.get("idfSelectedId"), {})
            data = {"idf_path": selected.get("path"), "python": selected.get("python"),
                    "idf_tools_path": value.get("idfToolsPath"), "git": value.get("gitPath")}
        else:
            data = value
        result = {}
        for key in ("idf_path", "python", "idf_tools_path", "git"):
            entry = data.get(key)
            if key == "git" and not entry:
                continue
            if not isinstance(entry, str) or not entry:
                raise RuntimeError("ESP-IDF SDK manifest에 필요한 경로가 없습니다: " + key)
            path = Path(entry).expanduser()
            result[key] = (path if path.is_absolute() else self.config_path.parent / path).resolve()
        if not result["python"].is_file() or not (result["idf_path"] / "tools" / "idf.py").is_file():
            raise RuntimeError("내장 ESP-IDF/Python 파일이 누락되었습니다. SDK가 포함된 설치본을 복구하세요.")
        return result

    def toolchain_info(self):
        configuration = self._configuration()
        version_file = configuration["idf_path"] / "tools" / "cmake" / "version.cmake"
        numbers = dict(re.findall(r"set\(IDF_VERSION_(MAJOR|MINOR|PATCH)\s+(\d+)\)", version_file.read_text(encoding="utf-8")))
        version = ".".join(numbers.get(key, "?") for key in ("MAJOR", "MINOR", "PATCH"))
        if version != "5.5.4":
            raise RuntimeError("ESP-IDF version mismatch: expected 5.5.4, installed " + version)
        return {"framework": "espidf", "target": self.target, "idf_version": version,
                "core": "espidf", "core_version": version, "fqbn": self.fqbn,
                "cli": str(configuration["idf_path"] / "tools" / "idf.py"),
                "config_path": str(self.config_path.resolve()), "bundled": "idfInstalled" not in json.loads(self.config_path.read_text(encoding="utf-8-sig"))}

    def progress(self):
        with self._progress_lock:
            value = dict(self._progress)
            if value.get("active"):
                value["elapsed_seconds"] = round(time.perf_counter() - self._progress_started, 1)
            return value

    def _build_line(self, line):
        line = line.strip()
        if not line:
            return
        with self._progress_lock:
            if not self._progress.get("active"):
                return
            self._progress["last_line"] = line[-350:]
            self._progress["log_tail"] = (self._progress.get("log_tail", "") + line + "\n")[-5000:]
            step = re.search(r"\[(\d+)/(\d+)\]", line)
            if step:
                self._progress.update(phase="컴파일·링크", current=int(step[1]), total=int(step[2]))
            elif "Running cmake" in line or "Configuring" in line:
                self._progress.update(phase="빌드 설정", current=None, total=None)
            elif "Project build complete" in line:
                self._progress["phase"] = "펌웨어 결과 확인"

    def _execute(self, command, *, env, cwd, timeout):
        process = subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), shell=False,
            start_new_session=os.name != "nt")
        outputs = [[], []]
        def read_output(stream, destination):
            try:
                for line in iter(stream.readline, ""):
                    destination.append(line)
                    self._build_line(line)
            finally:
                stream.close()
        readers = [threading.Thread(target=read_output, args=(stream, output), daemon=True)
                   for stream, output in zip((process.stdout, process.stderr), outputs)]
        for reader in readers: reader.start()
        timed_out = False
        try:
            process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True,
                               creationflags=subprocess.CREATE_NO_WINDOW, check=False)
            else:
                import signal
                os.killpg(process.pid, signal.SIGKILL)
            process.wait()
        finally:
            for reader in readers: reader.join()
        stdout, stderr = ("".join(output) for output in outputs)
        if timed_out:
            raise subprocess.TimeoutExpired(command, timeout, output=stdout, stderr=stderr)
        return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)

    @contextmanager
    def _environment(self, components=()):
        config = self._configuration()
        # Bundles may live under a Unicode project path during development.
        # Temporary owned aliases give the compiler ASCII SDK/component paths.
        with self._ports._ascii_paths([config["idf_tools_path"].parent, config["idf_path"], config["idf_tools_path"], config["python"].parent, self.stage, *components]):
            paths = {key: Path(self._ports._cli_path(path)) for key, path in config.items()}
            env = os.environ.copy()
            env.pop("PYTHONHOME", None)
            env.pop("PYTHONPATH", None)
            base_python_home = paths["python"].parent
            if paths["python"].parent.name.lower() == "scripts":
                python_home = paths["python"].parent.parent
            else:
                # Official idf_tools dependency checks require a Windows venv
                # Scripts/python.exe. Use CPython's shipped venv redirector,
                # not a copied base exe (which cannot find its stdlib/DLLs).
                redirector = config["python"].parent / "Lib" / "venv" / "scripts" / "nt" / "python.exe"
                if os.name != "nt" or not redirector.is_file():
                    raise RuntimeError("내장 Python의 표준 venv 실행 파일이 누락되었습니다. 설치본을 복구하세요.")
                local_env = self.stage / "python-env"
                destination = local_env / "Scripts" / "python.exe"
                for target in (local_env, destination.parent, destination, local_env / "pyvenv.cfg"):
                    if _linked(target) or not target.resolve().is_relative_to(self.stage):
                        raise ValueError("Unsafe private Python environment path")
                destination.parent.mkdir(parents=True, exist_ok=True)
                if not destination.exists() or destination.read_bytes() != redirector.read_bytes():
                    shutil.copyfile(redirector, destination)
                (local_env / "pyvenv.cfg").write_text("home = " + str(base_python_home) +
                    "\ninclude-system-site-packages = true\n", encoding="utf-8")
                python_home = Path(self._ports._cli_path(local_env))
                paths["python"] = python_home / "Scripts" / "python.exe"
            env.update(IDF_PATH=str(paths["idf_path"]), IDF_TOOLS_PATH=str(paths["idf_tools_path"]),
                       IDF_PYTHON_ENV_PATH=str(python_home), IDF_TARGET=self.target, IDF_COMPONENT_MANAGER="0",
                       IDF_SKIP_CHECK_SUBMODULES="1", PYTHONUTF8="1")
            old_path = env.get("PATH", env.get("Path", ""))
            tool_spec = json.loads((config["idf_path"] / "tools" / "tools.json").read_text(encoding="utf-8"))
            tool_spec["tools"] = [tool for tool in tool_spec["tools"] if any(target in tool.get("supported_targets", []) for target in (self.target, "all"))]
            selected_tools = self.stage / "esp32s3-tools.json"
            selected_tools.write_text(json.dumps(tool_spec), encoding="utf-8")
            exported = self._execute([str(paths["python"]), str(paths["idf_path"] / "tools" / "idf_tools.py"),
                                      "--tools-json", self._ports._cli_path(selected_tools), "export", "--format", "key-value"], env=env, cwd=self.stage, timeout=30)
            if exported.returncode:
                raise RuntimeError("ESP-IDF 실행 환경을 준비하지 못했습니다: " + exported.stderr[-1800:])
            for line in exported.stdout.splitlines():
                key, separator, value = line.partition("=")
                if separator and re.fullmatch(r"[A-Z_][A-Z_0-9]*", key):
                    env[key] = value.replace("%PATH%", old_path).replace("${PATH}", old_path).replace("$PATH", old_path)
            extra = [str(python_home), str(python_home / "Scripts"), str(base_python_home), str(base_python_home / "Scripts")]
            if "git" in paths:
                extra.append(str(paths["git"].parent))
            effective = env.get("PATH", old_path)
            for key in list(env):
                if key.lower() == "path":
                    del env[key]
            env["PATH"] = os.pathsep.join(extra + [effective])
            yield paths, env

    def _components(self, library_paths):
        components = []
        for raw in library_paths or []:
            path = Path(raw).expanduser().resolve()
            if not path.is_dir() or _linked(Path(raw)):
                raise ValueError("Local component folder is missing or linked")
            if (path / "library.properties").is_file():
                raise ValueError("Arduino 라이브러리는 ESP-IDF와 직접 호환되지 않습니다. ESP-IDF component를 사용하거나 Arduino 프로젝트에서 여세요.")
            if not (path / "CMakeLists.txt").is_file():
                raise ValueError("ESP-IDF local components require a CMakeLists.txt; automatic library conversion is not supported")
            if (path / "idf_component.yml").is_file():
                raise ValueError("Managed component manifests are not enabled in offline builds. Provide complete local components without registry dependencies.")
            components.append(path)
        if len(components) > 32:
            raise ValueError("At most 32 local components are supported")
        return components

    def _component_snapshots(self, components):
        """Keep imported component names and exact contents in private staging."""
        snapshots, names, total, file_count = [], set(), 0, 0
        for source in components:
            metadata_path = source / ".hardware-studio.json"
            metadata = json.loads(metadata_path.read_text(encoding="utf-8")) if metadata_path.is_file() else {}
            name = metadata.get("component_name") or source.name
            if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*", name) or name.casefold() in names:
                raise ValueError("ESP-IDF component names must be unique safe ASCII identifiers")
            if name.casefold() in {"main", "con", "prn", "aux", "nul"} or re.fullmatch(r"(?:com|lpt)[1-9]", name, re.I):
                raise ValueError("Reserved ESP-IDF component name")
            names.add(name.casefold())
            digest, contents = hashlib.sha256(), {}
            for path in sorted(source.rglob("*")):
                if _linked(path) or not path.resolve().is_relative_to(source):
                    raise ValueError("Links are not allowed inside local components")
                relative = path.relative_to(source)
                if not path.is_file() or ".git" in relative.parts or relative.as_posix() == ".hardware-studio.json":
                    continue
                if path.suffix.lower() in {".cpp", ".cc", ".cxx", ".hpp", ".ino"}:
                    raise ValueError("ESP-IDF C 전용 프로젝트에는 C++/Arduino component 소스를 사용할 수 없습니다.")
                if not all(re.fullmatch(r"[A-Za-z0-9_.-]+", part) and part not in {".", ".."} for part in relative.parts):
                    raise ValueError("Component source paths must be relative ASCII paths")
                size = path.stat().st_size
                total += size
                file_count += 1
                if size > 8 * 1024 * 1024 or total > 64 * 1024 * 1024 or file_count > 4000:
                    raise ValueError("Selected local components exceed the bounded source size")
                data = path.read_bytes()
                contents[relative.as_posix()] = data
                digest.update(relative.as_posix().encode() + b"\0" + data + b"\0")
            snapshots.append({"name": name, "sha256": digest.hexdigest(), "files": contents, "original_path": str(source)})
        return snapshots

    def _stage_components(self, snapshots):
        staged = []
        for snapshot in snapshots:
            target = self.stage / "components" / snapshot["sha256"][:24] / snapshot["name"]
            for relative, data in snapshot["files"].items():
                destination = target / relative
                if not destination.resolve().is_relative_to(self.stage):
                    raise ValueError("Component staging escaped the owned workspace")
                for parent in (destination, *destination.parents):
                    if parent == self.stage.parent:
                        break
                    if _linked(parent):
                        raise ValueError("Links are not allowed in private component staging")
                destination.parent.mkdir(parents=True, exist_ok=True)
                if not destination.exists() or destination.read_bytes() != data:
                    destination.write_bytes(data)
            staged.append(target)
        return staged

    def _requirements(self, code, sources, components):
        """Resolve literal SDK includes to their real component directories."""
        if self._header_components is None:
            root = self._configuration()["idf_path"] / "components"
            self._header_components = {}
            for header in root.rglob("*.h"):
                parts = header.relative_to(root).parts
                if len(parts) > 2 and "include" in parts:
                    index = parts.index("include")
                    public_name = "/".join(parts[index + 1:])
                    self._header_components.setdefault(public_name, set()).add(parts[0])
        required = {"freertos", *[path.name for path in components]}
        for content in [code, *sources.values()]:
            for include in re.findall(r'^\s*#\s*include\s*[<"]([^>"\r\n]+)[>"]', content, re.M):
                required.update(self._header_components.get(include, set()))
        return sorted(required)

    def _stage(self, code, sources, components):
        for path in (self.stage, self.stage.parent, self.stage / "main", self.build_path):
            if _linked(path) or not path.resolve().is_relative_to(self.stage.parent):
                raise ValueError("Linked or escaped private ESP-IDF staging path")
        main = self.stage / "main"
        main.mkdir(exist_ok=True)
        wanted = {"main.c": code, **sources}
        for path in main.rglob("*"):
            if _linked(path) or not path.resolve().is_relative_to(main):
                raise ValueError("Links are not allowed in private ESP-IDF source staging")
        previous = self.stage / "owned-sources.json"
        old_names = json.loads(previous.read_text()) if previous.exists() else []
        for name in old_names:
            path = main / name
            if not path.resolve().is_relative_to(main):
                raise ValueError("Invalid prior ESP-IDF source manifest")
            if name not in wanted and path.is_file():
                path.unlink()
        for name, text in wanted.items():
            path = main / name
            path.parent.mkdir(parents=True, exist_ok=True)
            if not path.exists() or path.read_text(encoding="utf-8") != text:
                path.write_text(text, encoding="utf-8")

        previous.write_text(json.dumps(sorted(wanted)), encoding="utf-8")
        def cmake_quote(value):
            return '"' + str(value).replace("\\", "/").replace('"', '\\"').replace(";", "\\;").replace("$", "\\$") + '"'
        project = 'cmake_minimum_required(VERSION 3.16)\n'
        if components:
            project += "set(EXTRA_COMPONENT_DIRS " + " ".join(cmake_quote(self._ports._cli_path(path)) for path in components) + ")\n"
        project += 'include($ENV{IDF_PATH}/tools/cmake/project.cmake)\nidf_build_set_property(MINIMAL_BUILD ON)\nproject(hardware_studio)\n'
        project_cmake = self.stage / "CMakeLists.txt"
        if project_cmake.exists() and project_cmake.read_text(encoding="utf-8") != project:
            # Components may provide Kconfig defaults/selects. Do not carry one
            # project's generated settings into another component selection.
            # CMake regenerates this file from our fixed defaults and libraries.
            config = self.stage / "sdkconfig"
            if _linked(config) or not config.resolve().is_relative_to(self.stage):
                raise ValueError("Unsafe generated ESP-IDF configuration")
            config.unlink(missing_ok=True)
        source_units = [name for name in wanted if Path(name).suffix.lower() == ".c"]
        component = "idf_component_register(SRCS " + " ".join(cmake_quote(name) for name in source_units) + ' INCLUDE_DIRS "." "src" REQUIRES ' + " ".join(self._requirements(code, sources, components)) + ')\n'
        (main / "src").mkdir(exist_ok=True)
        for path, text in ((self.stage / "CMakeLists.txt", project), (main / "CMakeLists.txt", component),
                           (self.stage / "sdkconfig.defaults", self.defaults)):
            if not path.exists() or path.read_text(encoding="utf-8") != text:
                path.write_text(text, encoding="utf-8")

    def _build_command(self, paths, env):
        """Use the existing dependency graph, never skip compilation checks.

        Ninja checks changed C files, headers, components and CMake inputs itself.
        idf.py is needed to configure a fresh or changed compiler environment;
        invoking its Python dependency checks on every edit adds seconds.
        """
        ninja = shutil.which("ninja", path=env.get("PATH"))
        context = {"paths": {key: str(value) for key, value in paths.items()},
                   "defaults": self.defaults, "ninja": ninja, "tools": {}}
        for name in ("ninja", "cmake", "xtensa-esp-elf-gcc"):
            executable = shutil.which(name, path=env.get("PATH"))
            if executable:
                stat = Path(executable).stat()
                context["tools"][name] = [executable, stat.st_size, stat.st_mtime_ns]
        marker = self.stage / "build-context.json"
        try:
            previous = json.loads(marker.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            previous = None
        incremental = bool(ninja and previous == context and (self.build_path / "build.ninja").is_file())
        command = ([ninja, "-C", self._ports._cli_path(self.build_path)] if incremental else
                   [str(paths["python"]), str(paths["idf_path"] / "tools" / "idf.py"),
                    "-C", self._ports._cli_path(self.stage), "-B", self._ports._cli_path(self.build_path),
                    "-DIDF_TARGET=" + self.target, "build"])
        return command, context, incremental

    def compile(self, code, library_paths=None, timeout=300, *, source_files=None):
        started = time.perf_counter()
        result = {"success": False, "framework": "espidf", "target": self.target, "fqbn": self.fqbn,
                  "stdout": "", "stderr": "", "artifact_dir": None, "fingerprint": None,
                  "flash_bytes": None, "ram_bytes": None, "flash_max": None, "ram_max": None}
        with self._ports._serialized():
            with self._progress_lock:
                self._progress_started = started
                self._progress = {"active": True, "phase": "컴파일 환경 준비", "elapsed_seconds": 0,
                                  "current": None, "total": None, "log_tail": "", "last_line": ""}
            self._last_build = None
            try:
                BuildManager._validate_code(code)
                sources = BuildManager._validate_sources(source_files)
                if any(Path(name).suffix.lower() not in {".c", ".h"} for name in sources):
                    raise ValueError("ESP-IDF C 전용 프로젝트의 추가 소스는 .c/.h만 지원합니다. C++/Arduino 파일은 사용할 수 없습니다.")
                if any(name.casefold() == "main.c" for name in sources):
                    raise ValueError("main.c is the generated native entrypoint, not an additional source")
                if len(code.encode()) + sum(len(text.encode()) for text in sources.values()) > 2_000_000:
                    raise ValueError("Combined sources exceed 2 MB")
                if timeout <= 0:
                    raise ValueError("Build timeout must be positive")
                components = self._components(library_paths)
                component_snapshots = self._component_snapshots(components)
                components = self._stage_components(component_snapshots)
                info = self.toolchain_info()
                result.update(info)
                fingerprint = hashlib.sha256(json.dumps({"code": code, "sources": sources, "idf": info["idf_version"],
                    "target": self.target, "defaults": self.defaults,
                    "components": [{"name": item["name"], "sha256": item["sha256"]} for item in component_snapshots]}, sort_keys=True).encode()).hexdigest()
                artifact = self.artifact_path / (fingerprint[:16] + "-" + str(time.time_ns()))
                artifact.mkdir(parents=True)
                result.update(artifact_dir=str(artifact), fingerprint=fingerprint,
                              source_files_sha256={path: hashlib.sha256(text.encode()).hexdigest() for path, text in sources.items()},
                              component_sha256={item["name"]: item["sha256"] for item in component_snapshots})
                (artifact / "source.c").write_text(code, encoding="utf-8")
                for name, text in sources.items():
                    path = artifact / "sources" / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(text, encoding="utf-8")
                with self._environment(components) as (paths, env):
                    self._stage(code, sources, components)
                    command, build_context, incremental = self._build_command(paths, env)
                    result.update(build_mode="incremental" if incremental else "configure", shared_build_cache=True)
                    with self._progress_lock:
                        self._progress.update(build_mode=result["build_mode"],
                            phase="변경된 코드 확인" if incremental else "기본 컴파일 환경 준비",
                            message="기존 빌드를 재사용하고 변경된 파일만 컴파일합니다." if incremental else
                                    "처음에는 기본 구성요소도 컴파일합니다. 다음 프로젝트에서도 이 결과를 재사용합니다.")
                    completed = self._execute(command, env=env, cwd=self.stage, timeout=timeout)
                result.update(stdout=completed.stdout, stderr=completed.stderr, returncode=completed.returncode)
                flasher = self.build_path / "flasher_args.json"
                if completed.returncode == 0 and flasher.is_file():
                    config = json.loads(flasher.read_text())
                    binaries = {}
                    for relative in config.get("flash_files", {}).values():
                        binary = self.build_path / relative
                        if not binary.resolve().is_relative_to(self.build_path) or _linked(binary) or not binary.is_file():
                            raise ValueError("Unsafe or missing ESP-IDF firmware artifact")
                        archived = artifact / "firmware" / relative
                        archived.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copyfile(binary, archived)
                        binaries[relative] = _hash(binary)
                    if not binaries:
                        raise ValueError("ESP-IDF returned no flashable firmware files")
                    shutil.copyfile(flasher, artifact / "flasher_args.json")
                    result.update(success=True, binary_sha256=binaries, flash_bytes=(self.build_path / "hardware_studio.bin").stat().st_size,
                                  flash_measurement="application_binary_bytes_including_image_headers",
                                  staging_path=str(self.stage), components=[str(path) for path in components])
                    tracked = [self.stage / "CMakeLists.txt", self.stage / "main" / "CMakeLists.txt", self.stage / "sdkconfig.defaults", flasher]
                    if (self.stage / "sdkconfig").is_file():
                        tracked.append(self.stage / "sdkconfig")
                    tracked += [self.stage / "main" / name for name in {"main.c": code, **sources}]
                    tracked += [directory / name for directory, snapshot in zip(components, component_snapshots) for name in snapshot["files"]]
                    result["staging_sha256"] = {str(path.relative_to(self.stage)): _hash(path) for path in tracked}
                    (self.stage / "build-context.json").write_text(json.dumps(build_context, sort_keys=True), encoding="utf-8")
                    self._last_build = dict(result)
                elif completed.returncode == 0:
                    result["stderr"] += "\nESP-IDF returned success without flashable firmware metadata"
            except subprocess.TimeoutExpired as exc:
                result.update(timed_out=True, stdout=str(exc.output or ""), stderr=f"ESP-IDF build timed out after {exc.timeout}s\n{exc.stderr or ''}")
            except (OSError, ValueError, RuntimeError) as exc:
                result["stderr"] = str(exc)
            finally:
                result["elapsed_seconds"] = round(time.perf_counter() - started, 3)
                with self._progress_lock:
                    self._progress.update(active=False, success=result["success"], elapsed_seconds=result["elapsed_seconds"],
                                          phase="컴파일 완료" if result["success"] else "컴파일 실패")
                if result["artifact_dir"]:
                    target = Path(result["artifact_dir"])
                    (target / "build-result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
                    (target / "stdout.log").write_text(result["stdout"], encoding="utf-8")
                    (target / "stderr.log").write_text(result["stderr"], encoding="utf-8")
        return result

    def ports(self):
        try:
            from serial.tools import list_ports
            self.last_ports_error = None
            return [{"address": item.device, "protocol": "serial", "label": item.description,
                     "port": {"address": item.device, "protocol": "serial", "label": item.description},
                     "vid": item.vid, "pid": item.pid, "serial_number": item.serial_number}
                    for item in list_ports.comports()]
        except (ImportError, OSError) as exc:
            self.last_ports_error = "로컬 serial 포트를 확인하지 못했습니다: " + str(exc)
            return []

    def detect_chip(self, port, timeout=30):
        """Explicit serial probe. Resets the board but never writes its flash."""
        with self._ports._serialized():
            return self._detect_chip(port, timeout)

    def _detect_chip(self, port, timeout=30):
        result = {"success": False, "port": port, "target": None, "flash_mb": None}
        try:
            if not isinstance(port, str) or not any(p.get("address") == port for p in self.ports()):
                raise ValueError("연결된 시리얼 포트를 선택하세요.")
            with self._environment() as (paths, env):
                completed = self._execute([str(paths["python"]), "-m", "esptool", "--chip", "auto",
                    "--port", port, "--after", "hard_reset", "flash_id"], env=env, cwd=self.stage, timeout=timeout)
            output = completed.stdout + "\n" + completed.stderr
            chip = re.search(r"Detecting chip type\.*\s*(ESP32(?:-[A-Z]\d)?)\b", output)
            size = re.search(r"Detected flash size:\s*(\d+)MB", output)
            if completed.returncode or not chip or not size:
                raise ValueError("보드 종류를 확인하지 못했습니다. 다른 시리얼 프로그램을 닫고 USB 연결과 BOOT 버튼을 확인하세요.\n" + output[-1200:])
            result.update(success=True, target=chip[1].replace("-", "").lower(),
                          chip=chip[1], flash_mb=int(size[1]))
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            result["message"] = str(exc)
        return result

    def upload(self, port, timeout=180):
        started = time.perf_counter()
        result = {"success": False, "framework": "espidf", "port": port, "stdout": "", "stderr": ""}
        with self._ports._serialized():
            try:
                last = self._last_build
                if not last or not last["success"]:
                    raise ValueError("현재 ESP-IDF 소스의 성공한 빌드가 없습니다. 먼저 컴파일하세요.")
                if not isinstance(port, str) or not any(item.get("address") == port and item.get("protocol") == "serial" for item in self.ports()):
                    raise ValueError("선택한 serial port가 현재 감지되지 않았습니다.")
                detected = self._detect_chip(port)
                result["detected_board"] = detected
                if not detected["success"]:
                    raise ValueError(detected["message"])
                if detected["target"] != self.target:
                    label = "ESP32-S3" if self.target == "esp32s3" else "ESP32"
                    raise ValueError(f"연결된 보드는 {detected['chip']}이지만 현재 선택은 {label}입니다. 상단에서 보드를 선택하고 다시 컴파일하세요. 업로드하지 않았습니다.")
                if detected["flash_mb"] < self.flash_mb:
                    raise ValueError(f"연결 보드의 Flash는 {detected['flash_mb']}MB이며 현재 설정({self.flash_mb}MB)보다 작습니다. 업로드하지 않았습니다.")
                for relative, expected in last["binary_sha256"].items():
                    if _hash(self.build_path / relative) != expected or _hash(Path(last["artifact_dir"]) / "firmware" / relative) != expected:
                        raise ValueError("ESP-IDF firmware changed on disk; rebuild before upload")
                for relative, expected in last["staging_sha256"].items():
                    if _hash(self.stage / relative) != expected:
                        raise ValueError("ESP-IDF staged source changed on disk; rebuild before upload")
                with self._environment([Path(path) for path in last.get("components", [])]) as (paths, env):
                    completed = self._execute([str(paths["python"]), str(paths["idf_path"] / "tools" / "idf.py"),
                                              "-C", self._ports._cli_path(self.stage), "-B", self._ports._cli_path(self.build_path), "-p", port, "flash"],
                                              env=env, cwd=self.stage, timeout=timeout)
                result.update(success=completed.returncode == 0, returncode=completed.returncode, stdout=completed.stdout,
                              stderr=completed.stderr, fingerprint=last["fingerprint"], artifact_dir=last["artifact_dir"])
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
                result["stderr"] = str(exc)
            result["elapsed_seconds"] = round(time.perf_counter() - started, 3)
        return result
