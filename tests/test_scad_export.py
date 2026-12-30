"""A model can suggest OpenSCAD source. Only the user chooses where to save it."""
import os
from pathlib import Path
import tempfile
import unittest

from panel import assistant_model as model
from wi.result import WiError


class ScadExport(unittest.TestCase):
    def test_single_complete_block_only(self):
        for tag in ("scad", "OpenSCAD"):
            source = f"Replies\n~~~{tag}\nmodule example() {{\n\tcube(4);\n}}\n~~~\n\n```sh\nignore\n```"
            self.assertEqual(model.scad_source(source), "module example() {\n\tcube(4);\n}\n")
        for text in ("inline `scad`", "```scad\ncube(1);", "```openscad\n   \n```", "```\ncube(3);\n```",
                     "```scad path=yes\ntext\n```", "```scad\na\n```\n~~~openscad\nb\n~~~",
                     "````markdown\n```scad\na\n```\n````"):
            self.assertIsNone(model.scad_source(text), text)

    def test_private_new_source_never_overwrites_an_existing_path(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            target = root / "part.scad"
            model.save_scad(target, "cube(2);\n")
            self.assertEqual(target.stat().st_mode & 0o777, 0o600)
            (root / "link.scad").symlink_to(target)
            (root / "dangling.scad").symlink_to(root / "absent")
            os.mkfifo(root / "pipe.scad")
            for path in (target, root / "link.scad", root / "dangling.scad", root / "pipe.scad",
                         root / "part.py", "relative.scad", None):
                with self.assertRaises(WiError, msg=path):
                    model.save_scad(path, "changed")
            self.assertEqual(target.read_text(), "cube(2);\n")
            self.assertFalse((root / "absent").exists())
