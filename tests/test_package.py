"""The app runs on the pinned releases, and every module loads."""

import importlib
import pkgutil
import re
import unittest
from importlib import metadata
from pathlib import Path

import apexhunter
import raceapp

ROOT = Path(__file__).resolve().parent.parent


class Package(unittest.TestCase):
    def test_the_pins_are_installed(self):
        pins = dict(re.findall(r"^([\w.-]+)==(\S+)$", (ROOT / "requirements.txt").read_text(encoding="utf-8"), re.M))
        self.assertTrue(pins)
        self.assertEqual({name: metadata.version(name) for name in pins}, pins)

    def test_every_module_imports(self):
        for package in (raceapp, apexhunter):
            for module in pkgutil.walk_packages(package.__path__, f"{package.__name__}."):
                with self.subTest(module.name):
                    importlib.import_module(module.name)

    def test_the_reconstruction_does_not_need_the_app(self):
        for path in Path(raceapp.__file__).parent.rglob("*.py"):
            with self.subTest(path.name):
                self.assertNotIn("apexhunter", path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
