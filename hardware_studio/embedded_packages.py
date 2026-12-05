"""Private, relocatable Arduino-format packages. Never invokes Arduino CLI.

Archives are checked against the publisher's SHA-256 and extracted into a fresh
directory before activation. Package recipes are executable build configuration;
only indexes explicitly registered by the user (or bundled defaults) are used.
"""
from __future__ import annotations
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import platform
import re
import shutil
import tarfile
import tempfile
import urllib.parse
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[1]
INDEXES = (
    "https://downloads.arduino.cc/packages/package_index.json",
    "https://raw.githubusercontent.com/sparkfun/Arduino_Boards/main/IDE_Board_Manager/package_sparkfun_index.json",
    "https://espressif.github.io/arduino-esp32/package_esp32_index.json",
)
LIBRARY_INDEX = "https://downloads.arduino.cc/libraries/library_index.json.gz"


def atomic_json(path, data):
    path = Path(path); path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=path.name, suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump(data, file, ensure_ascii=False, indent=2)
        os.replace(temp, path)
    finally:
        if Path(temp).exists(): Path(temp).unlink()


def read_json(path, default=None):
    try: return json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError: return default


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.+-]{0,120}", value) or value in (".", ".."):
        raise ValueError("잘못된 패키지 이름 또는 버전입니다.")
    return value


def https_url(value):
    value = str(value)
    if value.startswith("http://"): value = "https://" + value[7:]
    url = urllib.parse.urlsplit(value)
    if url.scheme != "https" or not url.hostname or url.username or url.password or url.fragment or any(c.isspace() for c in value):
        raise ValueError("인증 정보가 없는 HTTPS 다운로드 주소를 사용하세요.")
    return value


class HTTPSRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return super().redirect_request(req, fp, code, msg, headers, https_url(newurl))


def fetch(url, target, *, checksum=None, size=None, limit=3 * 1024**3, progress=lambda text: None):
    target = Path(target); target.parent.mkdir(parents=True, exist_ok=True)
    if checksum and not re.fullmatch(r"SHA-256:[0-9a-fA-F]{64}", checksum):
        raise ValueError("SHA-256 검증 정보가 없는 패키지는 설치하지 않습니다.")
    def valid():
        if not target.is_file(): return False
        if size is not None and target.stat().st_size != int(size): return False
        with target.open("rb") as file:
            return checksum and hashlib.file_digest(file, "sha256").hexdigest() == checksum.split(":")[1].lower()
    if valid(): return target
    fd, temp = tempfile.mkstemp(prefix="download-", suffix=".part", dir=target.parent)
    try:
        request = urllib.request.Request(https_url(url), headers={"User-Agent": "HardwareStudio/0.4"})
        digest, count, notified = hashlib.sha256(), 0, 0
        with os.fdopen(fd, "wb") as output, urllib.request.build_opener(HTTPSRedirect()).open(request, timeout=60) as response:
            while chunk := response.read(1024 * 1024):
                count += len(chunk)
                if count > limit: raise ValueError("다운로드 크기 한도를 초과했습니다.")
                digest.update(chunk); output.write(chunk)
                if count - notified > 8 * 1024**2:
                    progress(f"{target.name}: {count // 1024**2} MB 다운로드"); notified = count
        if size is not None and count != int(size): raise ValueError("다운로드 크기가 일치하지 않습니다.")
        if checksum and digest.hexdigest() != checksum.split(":")[1].lower(): raise ValueError("다운로드 SHA-256이 일치하지 않습니다.")
        os.replace(temp, target)
    finally:
        if Path(temp).exists(): Path(temp).unlink()
    return target


def extract(archive, destination, *, limit=8 * 1024**3):
    """No links, traversal, special devices, or ambiguous Windows names."""
    destination = Path(destination).resolve()
    if os.name == "nt" and not str(destination).startswith("\\\\?\\"):
        destination = Path("\\\\?\\" + str(destination))
    destination.mkdir(parents=True, exist_ok=True)
    seen, total = set(), 0
    def output(name, size, directory=False):
        nonlocal total
        parts = PurePosixPath(name.replace("\\", "/")).parts
        if not parts or any(p in ("..", "/") or ":" in p or p.endswith((".", " ")) or re.fullmatch(r"(?i)(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?", p) for p in parts):
            raise ValueError("패키지에 안전하지 않은 파일 경로가 있습니다.")
        key = "/".join(parts).casefold()
        if key in seen and not directory: raise ValueError("패키지 파일 이름이 충돌합니다.")
        seen.add(key); total += size
        if len(seen) > 200000 or total > limit: raise ValueError("압축 해제 한도를 초과했습니다.")
        path = destination.joinpath(*parts)
        if not path.resolve().is_relative_to(destination): raise ValueError("패키지 경로가 폴더를 벗어났습니다.")
        path.parent.mkdir(parents=True, exist_ok=True)
        return path
    if zipfile.is_zipfile(archive):
        with zipfile.ZipFile(archive) as package:
            for entry in package.infolist():
                if (entry.external_attr >> 16) & 0o170000 == 0o120000: raise ValueError("패키지 링크는 지원하지 않습니다.")
                path = output(entry.filename, entry.file_size, entry.is_dir())
                if entry.is_dir(): path.mkdir(exist_ok=True)
                else:
                    with package.open(entry) as source, path.open("wb") as dest: shutil.copyfileobj(source, dest)
    else:
        with tarfile.open(archive) as package:
            for entry in package:
                if not (entry.isdir() or entry.isfile()): raise ValueError("패키지 링크·특수 파일은 지원하지 않습니다.")
                path = output(entry.name, entry.size, entry.isdir())
                if entry.isdir(): path.mkdir(exist_ok=True)
                else:
                    with package.extractfile(entry) as source, path.open("wb") as dest: shutil.copyfileobj(source, dest)
                    if os.name != "nt": path.chmod(entry.mode & 0o777)


def properties(path):
    values = {}
    if Path(path).is_file():
        for line in Path(path).read_text(encoding="utf-8-sig", errors="replace").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                key, value = line.split("=", 1); values[key.strip()] = value.strip()
    return values


class EmbeddedPackages:
    def __init__(self, root=None):
        self.root = Path(root or os.environ.get("HARDWARE_STUDIO_TOOLCHAIN_ROOT") or Path(os.environ.get("LOCALAPPDATA", Path.home())) / "HardwareStudio/toolchains").resolve()
        self.bundled = ROOT / ".runtime/embedded"
        self.root.mkdir(parents=True, exist_ok=True)

    @property
    def roots(self): return [self.root, self.bundled] if self.bundled != self.root else [self.root]

    def indexes(self): return list(dict.fromkeys([*INDEXES, *read_json(self.root / "indexes.json", [])]))

    def register(self, url):
        url = https_url(url)
        self.index(url, refresh=True)
        atomic_json(self.root / "indexes.json", list(dict.fromkeys([*self.indexes(), url])))

    def index(self, url, refresh=False):
        path = self.root / "indexes" / (hashlib.sha256(url.encode()).hexdigest() + ".json")
        if refresh or not path.exists():
            fetch(url, path, limit=32 * 1024**2)
        result = read_json(path)
        if not isinstance(result, dict) or not isinstance(result.get("packages"), list): raise ValueError("올바른 보드 패키지 목록이 아닙니다.")
        return result["packages"]

    def available(self, refresh=False):
        packages = {}
        for url in self.indexes():
            for package in self.index(url, refresh):
                name = identifier(package["name"])
                if name in packages:
                    # Never silently replace a vendor/tool definition from another index.
                    packages[name]["platforms"].extend(package.get("platforms", []))
                    packages[name]["tools"].extend(package.get("tools", []))
                else: packages[name] = {**package, "platforms": list(package.get("platforms", [])), "tools": list(package.get("tools", []))}
        return packages

    def installed(self):
        result = {}
        for root in reversed(self.roots):
            manifest = read_json(root / "installed.json", {})
            for key, info in manifest.items():
                path = root / "packages" / info["vendor"] / "hardware" / info["architecture"] / info["version"]
                if (path / "boards.txt").is_file() and (path / "platform.txt").is_file():
                    result[key] = {**info, "path": path, "root": root}
        return result

    def tool(self, vendor, name, version):
        for root in self.roots:
            path = root / "packages" / identifier(vendor) / "tools" / identifier(name) / identifier(version)
            if (path / ".installed.json").is_file(): return path
        raise ValueError(f"도구 {vendor}:{name}@{version}이 없습니다. 보드 패키지를 설치하세요.")

    def _install_archive(self, spec, target, progress):
        if (target / ".installed.json").is_file(): return
        cache = self.root / "downloads" / (hashlib.sha256(spec["url"].encode()).hexdigest()[:12] + "-" + identifier(spec["archiveFileName"]))
        fetch(spec["url"], cache, checksum=spec["checksum"], size=spec.get("size"), progress=progress)
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="install-", dir=target.parent) as temp:
            stage = Path(temp) / "unpacked"; extract(cache, stage)
            children = list(stage.iterdir())
            source = children[0] if len(children) == 1 and children[0].is_dir() else stage
            atomic_json(source / ".installed.json", {"url": spec["url"], "checksum": spec["checksum"], "size": spec.get("size")})
            if target.exists(): raise ValueError("불완전한 설치 폴더가 있습니다. 해당 패키지를 복구한 후 다시 시도하세요.")
            source.rename(target)

    def install(self, package_id, version, progress=lambda text: None):
        vendor, architecture = map(identifier, package_id.split(":")); identifier(version)
        catalog = self.available()
        package = catalog.get(vendor, {})
        spec = next((p for p in package.get("platforms", []) if p["architecture"] == architecture and p["version"] == version), None)
        if not spec: raise ValueError("등록된 목록에 없는 보드 버전입니다.")
        host = ["x86_64-mingw32", "i686-mingw32", "i686-pc-mingw32"] if os.name == "nt" else (["arm64-apple-darwin", "x86_64-apple-darwin"] if platform.system() == "Darwin" else ["x86_64-pc-linux-gnu", "x86_64-linux-gnu"])
        for dep in spec.get("toolsDependencies", []):
            name, release, owner = identifier(dep["name"]), identifier(dep["version"]), identifier(dep["packager"])
            tool = next((t for t in catalog.get(owner, {}).get("tools", []) if t["name"] == name and t["version"] == release), None)
            system = next((s for h in host for s in (tool or {}).get("systems", []) if s["host"] == h), None)
            if system is None: raise ValueError(f"이 PC에 맞는 {owner}:{name}@{release} 배포 파일이 없습니다.")
            progress(f"{name} {release} 확인·설치 중")
            try: self.tool(owner, name, release)
            except ValueError: self._install_archive(system, self.root / "packages" / owner / "tools" / name / release, progress)
        progress(f"{spec['name']} {version} 코어 설치 중")
        target = self.root / "packages" / vendor / "hardware" / architecture / version
        self._install_archive(spec, target, progress)
        if not (target / "platform.txt").is_file() or not (target / "boards.txt").is_file(): raise ValueError("보드 설정 파일이 없는 패키지입니다.")
        installed = read_json(self.root / "installed.json", {})
        installed[package_id] = {"vendor": vendor, "architecture": architecture, "version": version, "name": spec["name"], "tools": spec.get("toolsDependencies", []), "checksum": spec["checksum"]}
        atomic_json(self.root / "installed.json", installed)
        return installed[package_id]

    def boards(self):
        result = []
        for package_id, info in self.installed().items():
            values = properties(info["path"] / "boards.txt")
            values.update(properties(info["path"] / "boards.local.txt"))
            for key, label in values.items():
                if re.fullmatch(r"[\w-]+\.name", key):
                    result.append({"name": label, "fqbn": package_id + ":" + key[:-5], "package": package_id})
        return result

    def board(self, fqbn):
        if not re.fullmatch(r"[A-Za-z0-9_.-]+:[A-Za-z0-9_.-]+:[A-Za-z0-9_.-]+(?::[A-Za-z0-9_=,.-]+)?", fqbn): raise ValueError("Invalid Arduino FQBN")
        vendor, architecture, board, *options = fqbn.split(":")
        info = self.installed().get(vendor + ":" + architecture)
        if not info: raise ValueError(f"{vendor}:{architecture} 보드 패키지를 보드 관리에서 설치하세요.")
        values = properties(info["path"] / "boards.txt"); values.update(properties(info["path"] / "boards.local.txt"))
        if board + ".name" not in values: raise ValueError("패키지에 없는 보드입니다.")
        prefix = board + "."
        board_values = {k[len(prefix):]: v for k, v in values.items() if k.startswith(prefix) and not k.startswith(prefix + "menu.")}
        requested = dict(pair.split("=", 1) for pair in options[0].split(",")) if options and options[0] else {}
        menus = {}
        for key, label in values.items():
            if key.startswith(prefix + "menu."):
                parts = key[len(prefix + "menu."):].split(".")
                if len(parts) == 2: menus.setdefault(parts[0], {})[parts[1]] = label
        if set(requested) - menus.keys(): raise ValueError("지원하지 않는 보드 옵션입니다.")
        chosen = {}
        for menu, choices in menus.items():
            choice = requested.get(menu, next(iter(choices)))
            if choice not in choices: raise ValueError("지원하지 않는 보드 옵션 값입니다.")
            chosen[menu] = choice; option_prefix = prefix + f"menu.{menu}.{choice}."
            board_values.update({k[len(option_prefix):]: v for k, v in values.items() if k.startswith(option_prefix)})
        return info, board_values, [{"id": menu, "label": values.get("menu." + menu, menu), "value": chosen[menu], "options": [{"id": key, "label": label} for key, label in choices.items()]} for menu, choices in menus.items()]
