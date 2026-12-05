"""Arduino-compatible build recipes executed directly by SingSingAI Studio.

No Arduino executable, service, configuration or user installation is consulted.
The small request adapter at the bottom preserves BuildManager's result contract.
"""
from __future__ import annotations
import concurrent.futures
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
from .embedded_packages import EmbeddedPackages, properties


def expand(text, values):
    for _ in range(40):
        replaced = re.sub(r"\{([^{}]+)\}", lambda m: str(values.get(m[1], m[0])), text)
        if replaced == text: break
        text = replaced
    missing = re.findall(r"\{[^{}]+\}", text)
    if missing: raise ValueError("해석할 수 없는 보드 빌드 설정: " + ", ".join(missing))
    return text


def arguments(text):
    """Recipe quoting: quoted arguments and quoted -D string literals differ."""
    result, token, quote, preserve = [], "", None, False
    for char in text:
        if quote:
            if char == quote:
                if preserve: token += char
                quote = None
            else: token += char
        elif char in "\"'":
            quote = char; preserve = token.startswith("-D") and "=" in token
            if preserve: token += char
        elif char.isspace():
            if token: result.append(token); token = ""
        else: token += char
    if quote: raise ValueError("보드 빌드 명령의 따옴표가 닫히지 않았습니다.")
    if token: result.append(token)
    return result


def ino_source(code):
    from tree_sitter import Language, Parser
    import tree_sitter_cpp
    data = code.encode("utf-8")
    tree = Parser(Language(tree_sitter_cpp.language())).parse(data)
    definitions = [n for n in tree.root_node.named_children if n.type == "function_definition"]
    prototypes = []
    for node in definitions:
        body = node.child_by_field_name("body")
        if not body: continue
        signature = data[node.start_byte:body.start_byte].decode().strip()
        # Default values stay on the definition, not duplicated in the prototype.
        if "=" in signature or "::" in signature: continue
        prototypes.append(signature + ";")
    if definitions:
        position = definitions[0].start_byte
        line = definitions[0].start_point.row + 1
        data = data[:position] + ("\n" + "\n".join(prototypes) + f'\n#line {line} "sketch.ino"\n').encode() + data[position:]
    return '#include <Arduino.h>\n#line 1 "sketch.ino"\n' + data.decode()


class NativeArduino:
    def __init__(self, builder):
        self.builder = builder
        self.store = EmbeddedPackages()
        self.log, self.errors, self.commands = [], [], []
        self.deadline = time.monotonic() + 180

    def path(self, value): return self.builder._cli_path(value).replace("\\", "/")

    def run_process(self, argv):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0: raise subprocess.TimeoutExpired(argv, 0)
        if any(re.search(r"(?i)\barduino-cli(?:\.exe)?\b", a) for a in argv): raise ValueError("Arduino CLI 실행은 허용하지 않습니다.")
        self.commands.append(argv)
        proc = subprocess.Popen(argv, cwd=self.path(self.builder.root), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace", shell=False,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0, start_new_session=os.name != "nt")
        try: out, err = proc.communicate(timeout=remaining)
        except subprocess.TimeoutExpired:
            if os.name == "nt": subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
            else:
                import signal
                os.killpg(proc.pid, signal.SIGKILL)
            proc.communicate(); raise
        self.log.append(out); self.errors.append(err)
        if proc.returncode: raise RuntimeError((out + "\n" + err)[-18000:])
        return out

    def recipe(self, key, extra=None):
        if key not in self.values: raise ValueError(f"보드 패키지에 {key} 설정이 없습니다.")
        command = expand(self.values[key], {**self.values, **(extra or {})})
        argv = arguments(command)
        if not argv: return ""
        # Vendor hooks may intentionally use cmd/bash. Never string-build file
        # deletion commands here; our built-in ESP32 hooks use Python file APIs.
        if argv[:2] == ["cmd", "/c"]:
            return self.run_process(["cmd.exe", "/d", "/s", "/c", command[len("cmd /c "):]])
        return self.run_process(argv)

    def configure(self, fqbn, build, sketch):
        info, board, menus = self.store.board(fqbn)
        path = info["path"]
        values = properties(path / "platform.txt"); values.update(properties(path / "platform.local.txt")); values.update(board)
        # Core/variant references such as SparkFun -> arduino:arduino.
        def reference(name, folder):
            owner, item = name.split(":", 1) if ":" in name else (info["vendor"], name)
            package = self.store.installed().get(owner + ":" + info["architecture"])
            if not package: raise ValueError(f"필요한 코어 {owner}:{info['architecture']}를 설치하세요.")
            return package["path"] / folder / item
        self.core = reference(values["build.core"], "cores")
        self.variant = reference(values.get("build.variant", ""), "variants")
        for installed in self.store.installed().values():
            for dep in installed.get("tools", []):
                # Selected platform's declared versions take precedence below.
                try: tool = self.store.tool(dep["packager"], dep["name"], dep["version"])
                except ValueError: continue
                values.setdefault(f"runtime.tools.{dep['name']}.path", self.path(tool))
                values[f"runtime.tools.{dep['name']}-{dep['version']}.path"] = self.path(tool)
        for dep in info.get("tools", []):
            values[f"runtime.tools.{dep['name']}.path"] = self.path(self.store.tool(dep["packager"], dep["name"], dep["version"]))
        values.update({"runtime.platform.path": self.path(path), "runtime.hardware.path": self.path(path.parent),
            "runtime.ide.version": "10819", "runtime.os": "windows" if os.name == "nt" else "linux",
            "build.arch": info["architecture"].upper(), "build.fqbn": fqbn, "build.path": self.path(build),
            "build.source.path": self.path(sketch), "sketch_path": self.path(sketch), "build.project_name": "sketch.ino",
            "build.core.path": self.path(self.core), "build.variant.path": self.path(self.variant),
            "archive_file": "core.a", "archive_file_path": self.path(build / "core.a"),
            "compiler.libraries.ldflags": "", "build.library_discovery_phase": "0"})
        suffix = ".windows" if os.name == "nt" else ".macosx" if os.uname().sysname == "Darwin" else ".linux"
        values.update({k[:-len(suffix)]: v for k, v in list(values.items()) if k.endswith(suffix)})
        values["compiler.warning_flags"] = values.get("compiler.warning_flags.all", "-Wall")
        values.setdefault("build.board", fqbn.split(":")[2].upper())
        self.values, self.info, self.build = values, info, build
        return values

    def hooks(self, group):
        prefix = "recipe.hooks." + group + "."
        for key in sorted(k for k in self.values if k.startswith(prefix) and k.endswith(".pattern")):
            self.recipe(key)

    def prepare_esp32(self, sketch):
        v, build = self.values, self.build
        platform_path = Path(expand("{runtime.platform.path}", v)); sdk = Path(expand("{compiler.sdk.path}", v))
        for source in (platform_path / "tools/partitions" / (v["build.partitions"] + ".csv"), self.variant / (v.get("build.custom_partitions", "partitions") + ".csv"), sketch / "partitions.csv"):
            if source.is_file(): shutil.copy2(source, build / "partitions.csv")
        if not (build / "partitions.csv").is_file(): raise ValueError("ESP32 파티션 설정이 없습니다.")
        custom = next((p for p in (sketch / "bootloader.bin", self.variant / (v.get("build.custom_bootloader", "bootloader") + ".bin")) if p.is_file()), None)
        if custom: shutil.copy2(custom, build / "sketch.ino.bootloader.bin")
        else:
            executable = expand("{tools.esptool_py.path}/{tools.esptool_py.cmd}", v)
            args = arguments(expand(v["recipe.hooks.prebuild.4.pattern_args"], v))
            source = sdk / "bin" / expand("bootloader_{build.boot}_{build.boot_freq}.elf", v)
            self.run_process([executable, *args, self.path(build / "sketch.ino.bootloader.bin"), self.path(source)])
        (build / "build_opt.h").write_bytes((sketch / "build_opt.h").read_bytes() if (sketch / "build_opt.h").exists() else b"")
        (build / "file_opts").write_text("")
        shutil.copy2(sdk / "sdkconfig", build / "sdkconfig")

    def libraries(self, explicit):
        candidates, seen = [], set()
        roots = [*explicit, self.info["path"] / "libraries"]
        for info in self.store.installed().values():
            if info["architecture"] == self.info["architecture"]: roots.append(info["path"] / "libraries")
        for root in roots:
            if not root.is_dir(): continue
            is_library = (root / "library.properties").exists() or any(root.glob("*.h")) or (root / "src").is_dir()
            for path in ([root] if is_library else sorted(p for p in root.iterdir() if p.is_dir())):
                if str(path) in seen: continue
                seen.add(str(path)); props = properties(path / "library.properties")
                source = path / "src" if (path / "src").is_dir() else path
                candidates.append({"path": path, "source": source, "properties": props, "explicit": root in explicit})
        return candidates

    @staticmethod
    def sources(path, recursive=True):
        return sorted(p for p in (path.rglob("*") if recursive else path.iterdir()) if p.is_file() and p.suffix in (".c", ".cpp", ".cc", ".S", ".s"))

    def compile(self, fqbn, sketch, build, output, explicit):
        # A fresh build directory prevents stale core/variant/option objects.
        build = build / ("native-" + str(time.time_ns())); build.mkdir(parents=True)
        self.configure(fqbn, build, sketch)
        esp32 = self.info["vendor"] == "esp32" and self.info["architecture"] == "esp32"
        if esp32: self.prepare_esp32(sketch)
        else: self.hooks("prebuild")
        sketch_code = (sketch / "sketch.ino").read_text(encoding="utf-8")
        for tab in sorted(sketch.glob("*.ino"), key=lambda p: p.name):
            if tab.name != "sketch.ino":
                sketch_code += f'\n#line 1 "{tab.name}"\n' + tab.read_text(encoding="utf-8") + "\n"
        cpp = build / "sketch.ino.cpp"; cpp.write_text(ino_source(sketch_code), encoding="utf-8")
        sketch_sources = [cpp, *self.sources(sketch, False)]
        if (sketch / "src").is_dir(): sketch_sources += self.sources(sketch / "src")
        includes = [self.core, self.variant, sketch]
        selected, candidates = [], self.libraries(explicit)
        # The compiler itself reports active includes, honoring #if architecture
        # branches instead of blindly compiling every imported library.
        for _ in range(64):
            self.values["includes"] = " ".join('"-I' + self.path(p) + '"' for p in includes)
            discovery_sources = [*sketch_sources, *(p for lib in selected for p in self.sources(lib["source"], lib["source"].name == "src"))]
            found = False
            for source in discovery_sources:
                kind = "cpp" if source.suffix in (".cpp", ".cc") else "c" if source.suffix == ".c" else "S"
                cmd = arguments(expand(self.values[f"recipe.{kind}.o.pattern"], {**self.values, "source_file": self.path(source), "object_file": self.path(build / "discovery.o")}))
                cmd = [a for a in cmd if a not in ("-MMD", "-c")]
                oi = cmd.index("-o"); del cmd[oi:oi+2]
                dep_text = self.run_process([*cmd, "-M", "-MG", "-MT", "dependency", "-w"])
                tokens = re.split(r"(?<!\\)\s+", dep_text.replace("\\\n", " "))
                missing = {token.replace("\\ ", " ") for token in tokens if token.endswith((".h", ".hpp", ".hh", ".hxx")) and ":" not in token and not token.startswith("/")}
                for header in sorted(missing):
                    matches = [lib for lib in candidates if lib not in selected and (lib["source"] / header).is_file()]
                    if not matches: continue
                    def priority(lib):
                        arch = lib["properties"].get("architectures", "*").split(",")
                        return (not lib["explicit"], not ("*" in arch or self.info["architecture"] in arch),
                                lib["properties"].get("name", "").replace(" ", "_").casefold() != Path(header).stem.casefold(),
                                candidates.index(lib))
                    lib = min(matches, key=priority)
                    arch = lib["properties"].get("architectures", "*").split(",")
                    if "*" not in arch and self.info["architecture"] not in arch:
                        self.errors.append(f"주의: {lib['path'].name}은 {self.info['architecture']} 지원을 선언하지 않았습니다.\n")
                    selected.append(lib); includes.append(lib["source"])
                    if (lib["path"] / "utility").is_dir(): includes.append(lib["path"] / "utility")
                    found = True
            if not found: break
        else: raise ValueError("라이브러리 의존성 깊이 한도를 초과했습니다.")
        # Drop dependency listing noise but keep commands as reproducible evidence.
        self.log = []
        self.values["includes"] = " ".join('"-I' + self.path(p) + '"' for p in includes)
        library_sources, precompiled = [], []
        flags = []
        for lib in selected:
            props, src = lib["properties"], lib["source"]
            if props.get("ldflags"): flags.append(props["ldflags"])
            archives = sorted((src / self.values["build.mcu"]).glob("*.a")) if props.get("precompiled") in ("true", "full") else []
            precompiled.extend(archives)
            if props.get("precompiled") != "full" or not archives:
                library_sources += self.sources(src, src.name == "src")
                if src.name != "src" and (src / "utility").is_dir(): library_sources += self.sources(src / "utility")
        self.values["compiler.libraries.ldflags"] = " ".join(flags)
        def compile_file(source):
            name = hashlib.sha256(str(source).encode()).hexdigest()[:16] + ".o"
            obj = build / name; kind = "cpp" if source.suffix in (".cpp", ".cc") else "c" if source.suffix == ".c" else "S"
            self.recipe(f"recipe.{kind}.o.pattern", {"source_file": self.path(source), "object_file": self.path(obj)})
            return obj
        self.hooks("sketch.prebuild")
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(6, os.cpu_count() or 2)) as pool:
            objects = list(pool.map(compile_file, [*sketch_sources, *library_sources]))
        self.hooks("sketch.postbuild")
        if esp32: (build / "file_opts").write_text("-DARDUINO_CORE_BUILD\n")
        else: self.hooks("core.prebuild")
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(6, os.cpu_count() or 2)) as pool:
            core_objects = list(pool.map(compile_file, [*self.sources(self.core), *self.sources(self.variant)]))
        for obj in core_objects: self.recipe("recipe.ar.pattern", {"object_file": self.path(obj)})
        if esp32: (build / "file_opts").write_text("")
        else: self.hooks("core.postbuild")
        self.values["object_files"] = " ".join('"' + self.path(p) + '"' for p in [*objects, *precompiled])
        self.hooks("linking.prelink"); self.recipe("recipe.c.combine.pattern"); self.hooks("linking.postlink")
        for key in sorted(k for k in self.values if k.startswith("recipe.objcopy.") and k.endswith(".pattern")):
            self.recipe(key)
        if esp32:
            self.recipe("recipe.hooks.objcopy.postobjcopy.3.pattern")
            shutil.copy2(Path(expand("{runtime.platform.path}/tools/partitions/boot_app0.bin", self.values)), build / "boot_app0.bin")
        else: self.hooks("objcopy.postobjcopy")
        size_text = self.recipe("recipe.size.pattern") if "recipe.size.pattern" in self.values else ""
        sections = []
        for name, regex_key, max_key in (("text", "recipe.size.regex", "upload.maximum_size"), ("data", "recipe.size.regex.data", "upload.maximum_data_size")):
            value = sum(int(n) for n in re.findall(self.values.get(regex_key, r"(?!)"), size_text, re.MULTILINE))
            maximum = int(self.values.get(max_key, 0)) or None
            if maximum and value > maximum: raise ValueError(f"{name} 크기 {value} bytes가 보드 한도 {maximum} bytes를 초과했습니다.")
            sections.append({"name": name, "size": value, "max_size": maximum})
        for path in build.iterdir():
            if path.suffix in (".hex", ".bin", ".elf", ".map", ".csv") or path.name == "sdkconfig": shutil.copy2(path, output / path.name)
        (output / "native-commands.json").write_text(json.dumps(self.commands, indent=2), encoding="utf-8")
        return {"compiler_out": "\n".join(self.log), "compiler_err": "\n".join(self.errors), "executable_sections": sections,
                "used_libraries": [{"name": lib["properties"].get("name", lib["path"].name), "version": lib["properties"].get("version", ""), "install_dir": str(lib["path"])} for lib in selected]}

    def upload(self, fqbn, sketch, output, port):
        self.configure(fqbn, output, sketch)
        v = self.values
        tool = v.get("upload.tool.serial", v.get("upload.tool", ""))
        if ":" in tool: tool = tool.split(":")[-1]
        prefix = "tools." + tool + "."
        v.update({k[len(prefix):]: value for k, value in list(v.items()) if k.startswith(prefix)})
        v.update({"serial.port": port, "serial.port.file": port, "upload.port.address": port,
                  "upload.verbose": v.get("upload.params.quiet", ""), "upload.verify": ""})
        # Caterina bootloaders (Micro/Leonardo/Pro Micro) re-enumerate on 1200 baud.
        if v.get("upload.use_1200bps_touch") == "true":
            import serial
            from serial.tools import list_ports
            before_ports = list(list_ports.comports())
            before = {p.device for p in before_ports}
            original = next((p for p in before_ports if p.device == port), None)
            if original is None: raise ValueError("업로드 포트가 사라졌습니다.")
            with serial.Serial(port, 1200) as connection: connection.dtr = False
            until = min(self.deadline, time.monotonic() + 12)
            disappeared, found = False, None
            while time.monotonic() < until:
                current = list(list_ports.comports())
                disappeared = disappeared or port not in {p.device for p in current}
                candidates = [p for p in current if (p.device not in before or disappeared and p.device == port)
                              and p.vid == original.vid and (not original.serial_number or p.serial_number == original.serial_number)]
                if len(candidates) > 1: raise ValueError("부트로더 포트가 여러 개입니다. 대상 보드만 연결하고 다시 시도하세요.")
                if candidates: found = candidates[0].device; break
                time.sleep(0.2)
            if found is None: raise ValueError("같은 보드의 부트로더 포트를 찾지 못했습니다. 리셋 후 포트를 확인하세요.")
            port = found
            v.update({"serial.port": port, "serial.port.file": port, "upload.port.address": port})
        self.recipe("upload.pattern")

    def dispatch(self, args, timeout):
        self.deadline = time.monotonic() + timeout
        def option(key): return args[args.index(key) + 1]
        try:
            if args[0] == "version": data = {"VersionString": "SingSingAI Studio Native 0.4"}
            elif args[:2] == ["core", "list"]:
                data = {"platforms": [{"id": key, "installed_version": info["version"]} for key, info in self.store.installed().items()]}
            elif args[:2] == ["board", "list"]:
                from serial.tools import list_ports
                data = {"detected_ports": [{"port": {"address": p.device, "protocol": "serial", "label": p.description}, "matching_boards": [], "vid": p.vid, "pid": p.pid, "serial_number": p.serial_number} for p in list_ports.comports()]}
            elif args[0] == "compile":
                libraries = [Path(args[i+1]) for i, arg in enumerate(args) if arg in ("--library", "--libraries")]
                data = {"builder_result": self.compile(option("--fqbn"), Path(args[-1]), Path(option("--build-path")), Path(option("--output-dir")), libraries)}
            elif args[0] == "upload":
                self.upload(option("--fqbn"), Path(args[-1]), Path(option("--input-dir")), option("--port"))
                data = {"success": True, "output": "\n".join(self.log)}
            else: raise ValueError("지원하지 않는 내부 빌드 요청입니다.")
            return subprocess.CompletedProcess(args, 0, json.dumps(data), "")
        except (ValueError, OSError, RuntimeError) as exc:
            return subprocess.CompletedProcess(args, 1, json.dumps({"error": str(exc), "builder_result": {"compiler_out": "\n".join(self.log)[-20000:], "compiler_err": "\n".join(self.errors)[-20000:]}}), str(exc))
