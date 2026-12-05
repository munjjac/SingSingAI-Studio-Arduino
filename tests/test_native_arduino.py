import io
import json
import os
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from hardware_studio.embedded_packages import EmbeddedPackages, atomic_json, extract, https_url
from hardware_studio.native_arduino import NativeArduino, arguments, expand, ino_source
from hardware_studio.library_registry import LibraryRegistry, satisfies
from hardware_studio.build import BuildManager


class NativeArduinoTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.env = patch.dict(os.environ, HARDWARE_STUDIO_TOOLCHAIN_ROOT=str(self.root / "toolchains"))
        self.env.start(); self.addCleanup(self.env.stop)

    def fixture(self):
        store = EmbeddedPackages(); store.bundled = self.root / "no-bundle"
        base = store.root / "packages/test/hardware/avr/1.0.0"; base.mkdir(parents=True)
        (base / "boards.txt").write_text("menu.cpu=Processor\nboard.name=Test Board\nboard.build.core=core\nboard.menu.cpu.fast=Fast\nboard.menu.cpu.fast.build.f_cpu=16000000L\nboard.menu.cpu.slow=Slow\nboard.menu.cpu.slow.build.f_cpu=8000000L\n")
        (base / "platform.txt").write_text("name=Test Platform\n")
        atomic_json(store.root / "installed.json", {"test:avr": {"vendor":"test","architecture":"avr","version":"1.0.0","tools":[]}})
        return store

    def test_private_store_ignores_global_arduino(self):
        store = EmbeddedPackages(); store.bundled = self.root / "absent"
        with patch.dict(os.environ, ARDUINO_DIRECTORIES_DATA="C:/Arduino15"):
            self.assertEqual({}, store.installed())
            with self.assertRaises(ValueError): store.board("arduino:avr:uno")

    def test_board_menu_defaults_explicit_values_and_invalid_values(self):
        store = self.fixture()
        self.assertEqual("16000000L", store.board("test:avr:board")[1]["build.f_cpu"])
        self.assertEqual("8000000L", store.board("test:avr:board:cpu=slow")[1]["build.f_cpu"])
        for fqbn in ("test:avr:board:cpu=evil", "test:avr:board:unknown=1", "test:avr:missing", "../evil:avr:board"):
            with self.subTest(fqbn=fqbn), self.assertRaises(ValueError): store.board(fqbn)

    def test_uninstalled_incomplete_core_never_appears(self):
        store = self.fixture()
        (store.installed()["test:avr"]["path"] / "platform.txt").unlink()
        self.assertEqual({}, store.installed())

    def test_recursive_expansion_and_unknown_properties(self):
        self.assertEqual("/sdk/esp32/bin", expand("{runtime.tools.{chip}.path}/bin", {"chip":"esp32", "runtime.tools.esp32.path":"/sdk/esp32"}))
        with self.assertRaises(ValueError): expand("{missing}", {})
        with self.assertRaises(ValueError): expand("{a}", {"a":"{b}", "b":"{a}"})

    def test_recipe_quotes_preserve_string_macros_and_spaces(self):
        self.assertEqual(["C:/Tool Folder/g++", "-IC:/My Project", '-DNAME="Board Name"', '-DUSB_PRODUCT="USB Board"'], arguments('"C:/Tool Folder/g++" "-IC:/My Project" -DNAME="Board Name" \'-DUSB_PRODUCT="USB Board"\''))

    def test_ino_prototype_before_call_and_after_custom_type(self):
        code = "struct Value{int x;};\nvoid setup(){work(Value{1});}\nvoid loop(){}\nvoid work(Value v){}"
        generated = ino_source(code)
        self.assertLess(generated.index("struct Value"), generated.index("void work(Value v);"))
        self.assertLess(generated.index("void work(Value v);"), generated.index("void setup(){"))
        self.assertIn('#line 2 "sketch.ino"', generated)

    def test_default_arguments_not_duplicated(self):
        self.assertEqual(1, ino_source("void work(int n=5){}\nvoid setup(){work();}\nvoid loop(){}").count("n=5"))

    def test_zip_traversal_absolute_and_case_collision(self):
        for names in (("../escape.txt",), ("C:/escape.txt",), ("con.h",), ("a.h", "A.h")):
            with self.subTest(names=names):
                archive = self.root / "bad.zip"
                with zipfile.ZipFile(archive, "w") as z:
                    for name in names: z.writestr(name, "data")
                with self.assertRaises(ValueError): extract(archive, self.root / "extract")
                self.assertFalse((self.root / "escape.txt").exists())

    def test_tar_link_rejected(self):
        archive = self.root / "bad.tar"
        with tarfile.open(archive, "w") as tar:
            entry = tarfile.TarInfo("link"); entry.type = tarfile.SYMTYPE; entry.linkname = "../outside"; tar.addfile(entry)
        with self.assertRaises(ValueError): extract(archive, self.root / "extract")

    def test_archive_size_limit(self):
        archive = self.root / "large.zip"
        with zipfile.ZipFile(archive, "w") as z: z.writestr("a.h", "abc")
        with self.assertRaises(ValueError): extract(archive, self.root / "extract", limit=2)

    def test_https_only_without_embedded_credentials(self):
        self.assertEqual("https://example.com/a", https_url("http://example.com/a"))
        for url in ("file:///c:/local", "https://user:secret@example.com/a", "https://example.com/a#part", "https://example.com/a\n"):
            with self.assertRaises(ValueError): https_url(url)

    def test_build_runner_cannot_launch_cli(self):
        builder = BuildManager(self.root / "project", cli="C:/Program Files/Arduino CLI/arduino-cli.exe")
        with patch("subprocess.Popen") as spawn:
            self.assertIn("SingSingAI Studio Native", builder._run(["version"]).stdout)
            spawn.assert_not_called()
            with self.assertRaises(ValueError): NativeArduino(builder).run_process(["arduino-cli.exe", "compile"])

    def test_library_version_expressions(self):
        self.assertTrue(satisfies("2.1.0", "(>=1.0.0 && <3.0.0) && !=2.0.0"))
        self.assertFalse(satisfies("2.0.0", ">=1.0.0 && !=2.0.0"))
        self.assertTrue(satisfies("0.9.0", "<1.0.0 || >=3.0.0"))
        with self.assertRaises(ValueError): satisfies("1.0.0", "eval(evil)")

    def test_dependency_diamond_chooses_version_satisfying_all_edges(self):
        r = LibraryRegistry()
        r._records = {
            "A":[{"name":"A","version":"1.0.0","dependencies":[{"name":"B"},{"name":"C"}]}],
            "B":[{"name":"B","version":"1.0.0","dependencies":[{"name":"D","version":">=1.0.0"}]}],
            "C":[{"name":"C","version":"1.0.0","dependencies":[{"name":"D","version":"<2.0.0"}]}],
            "D":[{"name":"D","version":"2.0.0"},{"name":"D","version":"1.5.0"}]}
        self.assertEqual("1.5.0", next(x["version"] for x in r.resolve("A", "1.0.0") if x["name"] == "D"))
        r._records["C"][0]["dependencies"][0]["version"] = "<1.0.0"
        with self.assertRaises(ValueError): r.resolve("A", "1.0.0")

    def test_dependency_cycle_terminates(self):
        r = LibraryRegistry(); r._records = {"A":[{"name":"A","version":"1.0.0","dependencies":[{"name":"B"}]}], "B":[{"name":"B","version":"1.0.0","dependencies":[{"name":"A"}]}]}
        self.assertEqual(2, len(r.resolve("A", "1.0.0")))


if __name__ == "__main__": unittest.main()
