import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from catalogue.builder import build_catalogue


FIXTURES = Path(__file__).resolve().parent / "fixtures/catalogue"


class CataloguePublicationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        shutil.copytree(FIXTURES, self.root, dirs_exist_ok=True)
        self.tools = self.root / "tools"
        self.site = self.root / "site"

    def build(self):
        return build_catalogue(self.site, self.tools, offline=True)

    def test_failed_install_rolls_back_and_next_build_replaces_stale_files(self):
        old_assets = self.site / "old-assets"
        old_assets.mkdir(parents=True)
        marker = old_assets / "previous"
        marker.write_text("previous output")
        old_assets.chmod(0o555)
        rename = Path.rename

        def fail_install(path, target):
            if path.parent.name.startswith(".site-build-"):
                raise OSError("could not install")
            return rename(path, target)

        with patch.object(Path, "rename", fail_install), self.assertRaisesRegex(OSError, "could not install"):
            self.build()
        self.assertEqual(marker.read_text(), "previous output")
        self.build()
        self.assertFalse(old_assets.exists())
        self.assertTrue((self.site / "index.html").is_file())
        self.assertFalse(list(self.site.parent.glob(".site*")))

    def test_interruption_after_moving_the_old_site_restores_it(self):
        self.site.mkdir()
        marker = self.site / "previous"
        marker.write_text("last build")
        destination = self.site.resolve()
        rename = Path.rename

        def interrupt_after_backup(path, target):
            result = rename(path, target)
            if path == destination:
                raise KeyboardInterrupt
            return result

        with patch.object(Path, "rename", interrupt_after_backup), self.assertRaises(KeyboardInterrupt):
            self.build()
        self.assertEqual(marker.read_text(), "last build")
        self.assertFalse((self.root / ".site.previous").exists())

    def test_failed_rollback_preserves_the_backup(self):
        self.site.mkdir()
        (self.site / "marker").write_text("last build")
        destination = self.site.resolve()
        rename = Path.rename

        def fail_install_and_restore(path, target):
            if target == destination:
                raise OSError("cannot install or restore")
            return rename(path, target)

        with patch.object(Path, "rename", fail_install_and_restore), self.assertRaisesRegex(OSError, "cannot install"):
            self.build()
        backup = self.root / ".site.previous/site"
        self.assertEqual((backup / "marker").read_text(), "last build")
        with self.assertRaisesRegex(RuntimeError, "recovery"):
            self.build()
        self.assertEqual((backup / "marker").read_text(), "last build")

    def test_overlapping_paths_and_output_symlinks_preserve_inputs(self):
        link = self.root / "linked-site"
        link.symlink_to(self.tools, target_is_directory=True)
        for output in (self.root, self.tools, self.tools / "site", self.root / "data_managers", link):
            with self.subTest(output=output), self.assertRaisesRegex(ValueError, "Catalogue output"):
                build_catalogue(output, self.tools, offline=True)
        self.assertTrue((self.tools / "example_analysis/README.md").is_file())

    def test_relative_paths_and_competing_publication(self):
        previous = Path.cwd()
        os.chdir(self.root)
        try:
            build_catalogue(Path("site"), Path("tools"), offline=True)
        finally:
            os.chdir(previous)
        index = self.site / "index.html"
        saved = index.read_bytes()
        (self.root / ".site.previous").mkdir()
        with self.assertRaisesRegex(RuntimeError, "publication or recovery"):
            self.build()
        self.assertEqual(index.read_bytes(), saved)
