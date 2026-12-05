"""Bounded declarative host-C++ regression checks for local reviewed projects.

The manifest contains data, never shell commands or C++ expressions. The fixed
host adapter checks logical behavior using virtual time; it is not an MCU,
electrical, real-time, or safety certification. Source screening is deliberately
restrictive and is NOT an operating-system sandbox for hostile source code.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import threading
import time

MANIFEST_PATH = "main/regression.json"
SCOPE = "Deterministic host C++ logic with a fixed Arduino adapter and virtual time; not MCU execution, physical timing, electrical verification, or an OS sandbox for hostile source."
IDENTIFIER = re.compile(r"[A-Za-z_]\w*(?:::[A-Za-z_]\w*)*\Z", re.ASCII)
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_LOCK = threading.Lock()


class ManifestError(ValueError):
    pass


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and abs(value) <= 1e12


def _scalar(value):
    return isinstance(value, bool) or _number(value)


def _path(value):
    if not isinstance(value, str) or "\\" in value or ":" in value:
        return False
    parts = PurePosixPath(value).parts
    return len(parts) >= 2 and parts[0] == "main" and all(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", p) and p not in (".", "..") for p in parts)


def validate_manifest(manifest):
    if not isinstance(manifest, dict) or manifest.get("version") != 1 or isinstance(manifest.get("version"), bool):
        raise ManifestError("regression.json requires version: 1")
    if set(manifest) - {"version", "headers", "tests"}:
        raise ManifestError("Unknown manifest fields; commands and expressions are not supported")
    headers = manifest.get("headers", [])
    if not isinstance(headers, list) or len(headers) > 32 or any(not _path(p) or not p.endswith((".h", ".hpp")) for p in headers):
        raise ManifestError("headers must be up to 32 local main/*.h or .hpp paths")
    tests = manifest.get("tests")
    if not isinstance(tests, list) or not 1 <= len(tests) <= 128:
        raise ManifestError("tests must contain 1 to 128 checks")
    ids, count = set(), 0
    for test in tests:
        if not isinstance(test, dict) or not isinstance(test.get("id"), str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", test["id"]):
            raise ManifestError("Every test needs an ASCII id (1 to 80 letters, digits, '_' or '-')")
        if test["id"] in ids:
            raise ManifestError("Test ids must be unique")
        ids.add(test["id"])
        kind = test.get("kind", "calls")
        if kind == "calls":
            if set(test) - {"id", "kind", "steps"}:
                raise ManifestError("Unknown function-test fields")
            steps = test.get("steps")
            if not isinstance(steps, list) or not 1 <= len(steps) <= 512:
                raise ManifestError("Function tests require 1 to 512 ordered steps")
            asserted = False
            for step in steps:
                count += 1
                if not isinstance(step, dict) or set(step) - {"call", "args", "expect"} or not isinstance(step.get("call"), str) or not IDENTIFIER.fullmatch(step["call"]):
                    raise ManifestError("Only a qualified function identifier, numeric/bool args and expect are allowed")
                if step["call"].split("::")[0] in {"host", "std", "regression_internal"} or step["call"] == "main":
                    raise ManifestError("Only project functions may be called")
                args = step.get("args", [])
                if not isinstance(args, list) or len(args) > 8 or not all(_scalar(value) for value in args):
                    raise ManifestError("Function args must be up to eight finite numeric/bool literals")
                if "expect" in step:
                    expect = step["expect"]
                    if not isinstance(expect, dict) or set(expect) - {"equals", "tolerance"} or not _scalar(expect.get("equals")):
                        raise ManifestError("expect requires a numeric/bool equals value")
                    tolerance = expect.get("tolerance", 0)
                    if not _number(tolerance) or not 0 <= tolerance <= 1e6 or isinstance(expect["equals"], bool) and tolerance:
                        raise ManifestError("Numeric tolerance must be finite, nonnegative, and <= 1000000")
                    asserted = True
            if not asserted:
                raise ManifestError("Each function test needs at least one expected result")
        elif kind == "arduino_timeline":
            if set(test) - {"id", "kind", "samples", "max_delay_calls", "serial_contains"}:
                raise ManifestError("Unknown Arduino timeline fields")
            samples = test.get("samples")
            if not isinstance(samples, list) or not 1 <= len(samples) <= 2048:
                raise ManifestError("Arduino timeline requires 1 to 2048 virtual-time samples")
            asserted = False
            for sample in samples:
                count += 1
                if not isinstance(sample, dict) or set(sample) - {"at_ms", "inputs", "adc", "expect_pins", "expect_pwm"}:
                    raise ManifestError("Unknown timeline sample fields")
                if type(sample.get("at_ms")) is not int or not 0 <= sample["at_ms"] <= 0xFFFFFFFF:
                    raise ManifestError("at_ms must be an unsigned 32-bit virtual clock value")
                for field, maximum in (("inputs", 1), ("adc", 4095), ("expect_pins", 1), ("expect_pwm", 65535)):
                    values = sample.get(field, {})
                    if not isinstance(values, dict) or any(not re.fullmatch(r"[0-9]{1,2}", str(pin)) or not 0 <= int(pin) <= 63 or type(value) is not int or not 0 <= value <= maximum for pin, value in values.items()):
                        raise ManifestError("GPIO maps require pins 0..63 and bounded integer values")
                    asserted |= bool(values) and field.startswith("expect_")
            if type(test.get("max_delay_calls", 0)) is not int or not 0 <= test.get("max_delay_calls", 0) <= 100000:
                raise ManifestError("max_delay_calls must be a bounded nonnegative integer")
            serial = test.get("serial_contains", [])
            if not isinstance(serial, list) or len(serial) > 32 or any(not isinstance(value, str) or len(value.encode()) > 1024 for value in serial):
                raise ManifestError("serial_contains must be at most 32 bounded text values")
            if not asserted and not serial:
                raise ManifestError("Timeline needs expected GPIO/PWM output or serial text")
        else:
            raise ManifestError("Supported test kinds: calls and arduino_timeline")
    if count > 4096:
        raise ManifestError("Manifest is limited to 4096 total steps")
    return manifest


def screen_sources(files):
    errors = []
    if not isinstance(files, dict) or len(files) > 64 or any(not _path(p) or not isinstance(s, str) for p, s in files.items()):
        return ["Source files must be a bounded mapping of main/ paths to text"]
    if sum(len(source.encode()) for source in files.values()) > 2_000_000:
        return ["Host source limit is 2 MB"]
    standard = {"Arduino.h", "Wire.h", "stdint.h", "stdbool.h", "stddef.h", "math.h", "cmath", "string.h", "cstring", "stdio.h", "cstdio"}
    forbidden = r"system|_wsystem|popen|_popen|exec\w*|spawn\w*|fork|CreateProcess\w*|WinExec|ShellExecute\w*|LoadLibrary\w*|GetProcAddress|CreateFile\w*|fopen|freopen|fwrite|fread|open|unlink|remove|rename|socket|connect|getenv|putenv|exit|abort|terminate|thread|filesystem|ofstream|ifstream|malloc|calloc|realloc|free|atexit|signal|raise|longjmp|setjmp"
    for name, source in files.items():
        if not name.endswith((".ino", ".cpp", ".c", ".h", ".hpp")):
            continue
        clean = re.sub(r"/\*.*?\*/|//[^\n]*", "", re.sub(r"\\\r?\n", "", source), flags=re.S)
        for line in re.findall(r"^\s*#\s*include\s+(.*)$", clean, re.M):
            match = re.fullmatch(r'[<"]([^>"\r\n]+)[>"]\s*', line)
            if not match:
                errors.append(f"{name}: computed includes are unsupported")
                continue
            target = match[1]
            local = (PurePosixPath(name).parent / target).as_posix()
            if target not in standard and local not in files and "main/" + target not in files:
                errors.append(f"{name}: unsupported host include {target}")
        if re.search(r"##|\b(?:asm|__asm|_asm|_Pragma|__declspec|new|delete|reinterpret_cast)\b|\b(?:host|regression_internal)\s*::", clean):
            errors.append(f"{name}: unsupported native or host-adapter access")
        if re.search(r'^\s*#\s*pragma\s+(?!once\b)', clean, re.M):
            errors.append(f"{name}: compiler pragmas are unsupported")
        for macro in re.findall(r'^\s*#\s*define\s+(.+)$', clean, re.M):
            if not re.fullmatch(r'[A-Za-z_]\w*(?:\s+(?:true|false|[+-]?(?:0x[0-9a-fA-F]+|\d+(?:\.\d+)?)[uUlLfF]*))?\s*', macro):
                errors.append(f"{name}: only include guards and literal numeric macros are supported")
        if re.search(r"\b(?:" + forbidden + r")\s*(?:\(|;|\))", clean):
            errors.append(f"{name}: process/filesystem/network/allocation APIs are unsupported")
        if re.search(r"\b(?:cout|cerr|clog|puts|putchar|fprintf|fputs|fputc|wprintf)\b|(?<!\.)\bprintf\s*\(", clean):
            errors.append(f"{name}: direct host standard-output APIs are unsupported; use Arduino Serial")
        if re.search(r"\bmain\s*\(", clean):
            errors.append(f"{name}: project must not define the host entry point")
    return errors


def _literal(value):
    return "true" if value is True else "false" if value is False else repr(value)


def _text(value):
    return '"' + "".join("\\%03o" % byte for byte in value.encode("utf-8")) + '"'


def _harness(manifest):
    lines = ["#include <Arduino.h>", "#include <cmath>"]
    lines += ['#include "' + path + '"' for path in manifest.get("headers", [])]
    lines += ["void setup(); void loop();", "namespace regression_internal {", "int failures=0; int assertions=0;",
              "void check(bool pass){++assertions;if(!pass)++failures;}", "}",
              "int main(int argc,char** argv){if(argc!=2)return 3; int index=std::atoi(argv[1]);", "try{switch(index){"]
    for index, test in enumerate(manifest["tests"]):
        lines.append(f"case {index}: {{")
        if test.get("kind", "calls") == "calls":
            for step_index, step in enumerate(test["steps"]):
                call = step["call"] + "(" + ",".join(_literal(value) for value in step.get("args", [])) + ")"
                if "expect" not in step:
                    lines.append(call + ";")
                    continue
                expected = step["expect"]
                lines.append(f"auto actual_{step_index}={call};")
                if isinstance(expected["equals"], bool):
                    comparison = f"actual_{step_index}=={_literal(expected['equals'])}"
                else:
                    comparison = f"std::fabs(static_cast<long double>(actual_{step_index})-({_literal(expected['equals'])}))<={_literal(expected.get('tolerance', 0))}"
                lines.append("regression_internal::check(" + comparison + ");")
        else:
            lines.append("setup();")
            for sample in test["samples"]:
                lines.append(f"host::now=static_cast<uint32_t>({sample['at_ms']}ULL);")
                for field in ("inputs", "adc"):
                    lines += [f"host::{field}[{int(pin)}]={value};" for pin, value in sample.get(field, {}).items()]
                lines.append("loop();")
                for pin, value in sample.get("expect_pins", {}).items():
                    lines.append(f"regression_internal::check(host::outputs[{int(pin)}]=={value});")
                for pin, value in sample.get("expect_pwm", {}).items():
                    lines.append(f"regression_internal::check(host::pwm[{int(pin)}].duty=={value});")
            lines.append(f"regression_internal::check(host::delayCalls<={test.get('max_delay_calls',0)});")
            for text in test.get("serial_contains", []):
                lines.append("regression_internal::check(Serial.text.find(" + _text(text) + ")!=std::string::npos);")
        lines.append("break;}")
    lines += ["default:return 3;}}catch(...){++regression_internal::failures;}",
              r'std::cout<<"{\"assertions\":"<<regression_internal::assertions<<",\"failures\":"<<regression_internal::failures<<"}\n";',
              "return regression_internal::failures?1:0;}"]
    return "\n".join(lines) + "\n"


@contextmanager
def _ascii_work(directory):
    if str(directory).isascii():
        yield directory
        return
    import ctypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.QueryDosDeviceW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint32]
    kernel.QueryDosDeviceW.restype = ctypes.c_uint32
    def target(drive):
        buffer = ctypes.create_unicode_buffer(32768)
        return buffer.value if kernel.QueryDosDeviceW(drive, buffer, len(buffer)) else None
    drive = None
    expected = "\\??\\" + str(directory)
    try:
        for letter in reversed("DEFGHIJKLMNOPQRSTUVWXYZ"):
            candidate = letter + ":"
            if target(candidate) is not None:
                continue
            result = subprocess.run(["subst", candidate, str(directory)], capture_output=True, creationflags=NO_WINDOW, timeout=5)
            if result.returncode == 0:
                if target(candidate) != expected:
                    raise RuntimeError("Could not verify host compiler path alias ownership")
                drive = candidate
                break
        if not drive:
            raise RuntimeError("No free ASCII path alias for the host compiler")
        yield Path(drive + "\\")
    finally:
        if drive and target(drive) == expected:
            subprocess.run(["subst", drive, "/D"], capture_output=True, creationflags=NO_WINDOW, timeout=5)


class RegressionRunner:
    def __init__(self, root: Path, work_root: Path | None = None):
        self.root = Path(root).resolve()
        self.work_root = Path(work_root or self.root / ".runtime" / "regression").resolve()

    def run(self, files: dict[str, str], manifest: dict | None = None) -> dict:
        started = time.monotonic()
        report = {"status": "not_configured", "passed": None, "tests": [], "errors": [], "scope": SCOPE,
                  "physical_hardware_tested": False, "virtual_time": True, "elapsed_seconds": 0.0}
        try:
            if manifest is None:
                if MANIFEST_PATH not in files:
                    return report
                manifest = json.loads(files[MANIFEST_PATH])
            validate_manifest(manifest)
            if ("main/main.c" in files or "main/main.cpp" in files) and "main/sketch.ino" not in files:
                report.update(status="unavailable", errors=["ESP-IDF 프로젝트의 호스트 동작 검사는 아직 지원하지 않습니다. 컴파일과 실제 보드 검사를 구분해 확인하세요."])
                return report
            report["manifest_sha256"] = hashlib.sha256(json.dumps(manifest, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
            report["source_sha256"] = {p: hashlib.sha256(s.encode()).hexdigest() for p, s in files.items() if isinstance(s, str)}
            unsupported = screen_sources(files)
            if unsupported:
                report.update(status="unavailable", errors=unsupported)
                return report
            for header in manifest.get("headers", []):
                if header not in files:
                    raise ManifestError("Test header is missing: " + header)
            definitions = set()
            for name, source in files.items():
                if name.endswith((".ino", ".cpp", ".c", ".h", ".hpp")):
                    clean = re.sub(r"/\*.*?\*/|//[^\n]*", "", source, flags=re.S)
                    definitions.update(re.findall(r"\b([A-Za-z_]\w*)\s*\([^;{}]*\)\s*\{", clean))
            for test in manifest["tests"]:
                for step in test.get("steps", []):
                    if step["call"].split("::")[-1] not in definitions:
                        raise ManifestError("Test target is not a function defined in project source: " + step["call"])
            if "main/sketch.ino" not in files:
                raise ManifestError("main/sketch.ino is required")
            if os.name != "nt":
                report.update(status="unavailable", errors=["Host runner currently supports the Windows MSVC toolchain"])
                return report
            vcvars = Path(r"C:\Program Files\Microsoft Visual Studio\18\Community\VC\Auxiliary\Build\vcvars64.bat")
            adapter = self.root / "tests" / "host_arduino"
            if not vcvars.is_file() or not (adapter / "Arduino.h").is_file():
                report.update(status="unavailable", errors=["Verified MSVC toolchain or fixed Arduino host adapter is missing"])
                return report
            report["adapter_sha256"] = hashlib.sha256((adapter / "Arduino.h").read_bytes()).hexdigest()
            with _LOCK:
                return self._run_native(files, manifest, vcvars, adapter, report)
        except (ManifestError, json.JSONDecodeError) as error:
            report.update(status="failed", passed=False, errors=[str(error)])
        except (OSError, RuntimeError, subprocess.SubprocessError) as error:
            report.update(status="unavailable", passed=None, errors=[str(error)])
        finally:
            report["elapsed_seconds"] = round(time.monotonic() - started, 3)
        return report

    def _run_native(self, files, manifest, vcvars, adapter, report):
        digest = hashlib.sha256(json.dumps({"files": files, "manifest": manifest}, sort_keys=True).encode()).hexdigest()
        work = self.work_root / digest[:24]
        work.mkdir(parents=True, exist_ok=True)
        sources = []
        for name, text in files.items():
            if not name.endswith((".ino", ".cpp", ".c", ".h", ".hpp")):
                continue
            destination = work / name
            if name == "main/sketch.ino":
                destination = destination.with_suffix(".cpp")
                text = "#include <Arduino.h>\n" + text
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_text(text, encoding="utf-8")
            if destination.suffix in (".cpp", ".c"):
                sources.append(destination.relative_to(work))
        if len(sources) > 16 or len({source.name.casefold() for source in sources}) != len(sources):
            raise ManifestError("Host runner supports up to 16 source units with distinct filenames")
        adapters = work / "adapter"
        adapters.mkdir(exist_ok=True)
        for name in ("Arduino.h", "Wire.h"):
            shutil.copyfile(adapter / name, adapters / name)
        (work / "harness.cpp").write_text(_harness(manifest), encoding="utf-8")
        (work / "initialize-msvc.cmd").write_text(f'@echo off\ncall "{vcvars}" >nul\nif errorlevel 1 exit /b %errorlevel%\nset\n', encoding="ascii")
        (work / "obj").mkdir(exist_ok=True)
        with _ascii_work(work) as alias:
            initialized = subprocess.run(["cmd.exe", "/d", "/c", str(alias / "initialize-msvc.cmd")], capture_output=True,
                                         text=True, encoding="utf-8", errors="replace", creationflags=NO_WINDOW, timeout=30)
            environment = dict(line.split("=", 1) for line in initialized.stdout.splitlines() if "=" in line and not line.startswith("="))
            compiler = shutil.which("cl.exe", path=environment.get("Path", environment.get("PATH", "")))
            if initialized.returncode or not compiler:
                raise RuntimeError("MSVC environment initialization failed")
            executable = alias / "regression.exe"
            arguments = [compiler, "/nologo", "/std:c++17", "/EHsc", "/utf-8", "/W3", "/Od", "/MT",
                         "/I" + str(alias / "adapter"), "/I" + str(alias), "/I" + str(alias / "main"),
                         "/Fo" + str(alias / "obj") + "\\", "/Fe" + str(executable),
                         *[str(alias / source) for source in sources], str(alias / "harness.cpp")]
            compilation = subprocess.run(arguments, cwd=alias, env=environment, capture_output=True, text=True,
                                         encoding="utf-8", errors="replace", creationflags=NO_WINDOW, timeout=60, shell=False)
            diagnostics = compilation.stdout + "\n" + compilation.stderr
            (work / "compiler.log").write_text(diagnostics, encoding="utf-8")
            report["host_compiler"] = compiler
            report["host_compile_success"] = compilation.returncode == 0 and executable.is_file()
            report["artifact_dir"] = str(work)
            if not report["host_compile_success"]:
                report.update(status="failed", passed=False, errors=["Host compilation failed; this is separate from ESP32 compilation", diagnostics[-12000:]])
                return report
            execution_start = time.monotonic()
            from desktop import WindowsJob
            for index, test in enumerate(manifest["tests"]):
                record = {"id": test["id"], "kind": test.get("kind", "calls"), "passed": False}
                report["tests"].append(record)
                if time.monotonic() - execution_start > 20:
                    record["error"] = "Aggregate host execution time limit exceeded"
                    break
                job = WindowsJob()
                process = None
                try:
                    process = subprocess.Popen([str(executable), str(index)], cwd=alias, env=environment, stdin=subprocess.DEVNULL,
                                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=NO_WINDOW, shell=False)
                    job.assign(process)
                    stdout, stderr = process.communicate(timeout=2)
                    if len(stdout) > 64000 or len(stderr) > 64000:
                        raise ValueError("Host output limit exceeded")
                    observation = json.loads(stdout)
                    record.update(observation)
                    record["passed"] = process.returncode == 0 and observation.get("failures") == 0 and observation.get("assertions", 0) > 0
                    record["returncode"] = process.returncode
                except (ValueError, OSError, subprocess.SubprocessError) as error:
                    record["error"] = str(error)
                finally:
                    job.close()
                    if process is not None and process.poll() is None:
                        process.kill()
                        process.wait(timeout=5)
            passed = len(report["tests"]) == len(manifest["tests"]) and all(test["passed"] for test in report["tests"])
            report.update(status="passed" if passed else "failed", passed=passed)
            return report
