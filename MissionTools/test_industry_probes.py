import subprocess
from pathlib import Path
import tempfile
import unittest
from xml.etree import ElementTree as ET

import industry_probes as probes
from local_eden import ROOT


class IndustryProbes(unittest.TestCase):
    @unittest.skipUnless((ROOT / "Server/.git").exists(), "Requires a local Eden Server checkout")
    def test_isolated_overlay_on_both_branches(self):
        for ref in ("main", "tasadar/development"):
            with self.subTest(ref=ref), tempfile.TemporaryDirectory() as temp:
                root = Path(temp).resolve()
                (root / ".git").touch()
                files = root / "src/Eden.World/Capsuleers"
                files.mkdir(parents=True)
                originals = {}
                for name in probes.METHODS:
                    raw = subprocess.check_output([
                        "powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                        ROOT / "MissionTools/Local.ps1", "git", "Server", "show",
                        f"{ref}:src/Eden.World/Capsuleers/{name}",
                    ], cwd=ROOT)
                    originals[name] = raw
                    (files / name).write_bytes(raw)
                targets = probes.generate(root)
                self.assertEqual(targets, root / "artifacts/telemetry/Industry.targets")
                tree = ET.parse(targets)
                self.assertIn("Eden.World", tree.find("ItemGroup").attrib["Condition"])
                emitted = {}
                for item in tree.findall("ItemGroup/_IndustrySource[@Update]"):
                    path = Path(item.findtext("ProbePath"))
                    self.assertEqual(path.parent, targets.parent)
                    self.assertEqual("Capsuleers/" + path.name, item.attrib["Update"])
                    self.assertEqual((files / path.name).read_bytes(), originals[path.name])
                    emitted[path.name] = path.read_text(encoding="utf-8")
                    self.assertIn("trace.", emitted[path.name])
                self.assertEqual(set(emitted), set(probes.METHODS))
                station = emitted["CapsuleerIndustry.cs"]
                demand = emitted["CapsuleerIndustry.Manufacturing.cs"]
                self.assertIn('StationService.Manufacturing), "NoFactory"', station)
                self.assertIn('trace.Write("decision", "IronInstalled"', station)
                self.assertIn('trace.Write("candidate", "NoBlueprintOffer"', demand)
                self.assertIn('trace.Write("batch", "MissingInput"', demand)
                self.assertIn('trace.Write("batch", "Installed"', demand)
                self.assertIn('trace.Skilled(Level(skill.TypeId)', demand)
                self.assertIn('trace.Write("candidate", "ReserveAction"', emitted["CapsuleerIndustry.Prerequisites.cs"])
                self.assertEqual((targets.parent / "IndustryProbe.cs").read_text(encoding="utf-8"), probes.TRACE)
                # Refactors must fail generation instead of quietly dropping one reason.
                name = "CapsuleerIndustry.cs"
                old = (files / name).read_text(encoding="utf-8-sig")
                with self.assertRaisesRegex(ValueError, "expected one"):
                    probes.instrument(name, old.replace("StationService.Manufacturing", "AnotherService"))
                with self.assertRaisesRegex(ValueError, "expected one"):
                    probes.instrument(name, old + old)

    def test_refuse_main_checkout(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / ".git").mkdir()
            with self.assertRaisesRegex(ValueError, "isolated"):
                probes.generate(root)
            self.assertFalse((root / "artifacts").exists())


if __name__ == "__main__":
    unittest.main()
