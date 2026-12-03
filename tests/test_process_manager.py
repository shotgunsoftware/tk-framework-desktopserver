# Copyright (c) 2026 Shotgun Software Inc.
#
# CONFIDENTIAL AND PROPRIETARY
#
# This work is provided "AS IS" and subject to the Shotgun Pipeline Toolkit
# Source Code License included in this distribution package. See LICENSE.
# By accessing, using, copying or modifying this work you indicate your
# agreement to the Shotgun Pipeline Toolkit Source Code License. All rights
# not expressly granted therein are reserved by Shotgun Software Inc.

import os
import shutil
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import sgtk

# The framework package imports Qt at import time; mock it since Qt is not available
# under test (same approach as the other suites, e.g. tests/settings/test_settings.py).
sgtk.platform.qt.QtCore = Mock()
sgtk.platform.qt.QtGui = Mock()

repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(repo_root, "python"))

from tk_framework_desktopserver.process_manager import ProcessManager  # noqa: E402
from tk_framework_desktopserver.process_manager_win import (  # noqa: E402
    ProcessManagerWin,
)

posix_only = unittest.skipIf(sys.platform == "win32", "POSIX file permissions")
windows_only = unittest.skipUnless(sys.platform == "win32", "Windows paths")


class OpenTestCase(unittest.TestCase):
    """
    Sets up a local storage in a temporary folder, a mocked FPT connection and a
    process manager whose confirmation dialog is mocked.
    """

    def setUp(self):
        super().setUp()
        self._reset_storage_roots_cache()
        self.addCleanup(self._reset_storage_roots_cache)

        self.storage_root = self._make_folder()
        self.outside_root = self._make_folder()
        self.storage_key = sgtk.util.ShotgunPath.get_shotgun_storage_key()

        self.shotgun = Mock()
        self.set_storage_roots([self.storage_root])
        bundle_patcher = patch(
            "sgtk.platform.current_bundle", return_value=Mock(shotgun=self.shotgun)
        )
        bundle_patcher.start()
        self.addCleanup(bundle_patcher.stop)

        self.process_manager = ProcessManager.create()
        self.confirm = Mock(return_value=True)
        self.process_manager._confirm_open_executable = self.confirm

    def _make_folder(self):
        path = tempfile.mkdtemp(prefix="sg48070_")
        self.addCleanup(shutil.rmtree, path, True)
        return path

    def _make_file(self, folder, name, executable=False):
        path = os.path.join(folder, name)
        with open(path, "w") as f:
            f.write("")
        if executable:
            os.chmod(path, 0o755)
        return path

    @staticmethod
    def _reset_storage_roots_cache():
        ProcessManager._storage_roots = None
        ProcessManager._storage_roots_fetch_time = 0.0

    def set_storage_roots(self, roots):
        self.shotgun.find.return_value = [
            {"id": index, "type": "LocalStorage", self.storage_key: root}
            for index, root in enumerate(roots)
        ] + [{"id": len(roots), "type": "LocalStorage", self.storage_key: None}]


class TestOpenRestrictions(OpenTestCase):
    """
    Tests for SG-48070: the open command only opens files inside the site's local
    storages, and asks before opening a file type that runs as a program.
    """

    def test_file_in_storage_is_accepted(self):
        filepath = self._make_file(self.storage_root, "shot.ma")
        self.process_manager._verify_file_open(filepath)
        self.confirm.assert_not_called()

    def test_storage_root_itself_is_accepted(self):
        self.process_manager._verify_file_open(self.storage_root)

    def test_file_outside_storages_is_rejected(self):
        filepath = self._make_file(self.outside_root, "shot.ma")
        with self.assertRaisesRegex(Exception, "local storages"):
            self.process_manager._verify_file_open(filepath)

    def test_sibling_folder_with_same_prefix_is_rejected(self):
        sibling = self.storage_root + "_other"
        os.makedirs(sibling)
        self.addCleanup(shutil.rmtree, sibling, True)
        filepath = self._make_file(sibling, "shot.ma")
        with self.assertRaisesRegex(Exception, "local storages"):
            self.process_manager._verify_file_open(filepath)

    def test_parent_traversal_is_rejected(self):
        filepath = self._make_file(self.outside_root, "shot.ma")
        traversal = os.path.join(
            self.storage_root, os.pardir, os.path.basename(self.outside_root), "shot.ma"
        )
        self.assertTrue(os.path.exists(traversal))
        with self.assertRaisesRegex(Exception, "local storages"):
            self.process_manager._verify_file_open(traversal)
        self.assertTrue(os.path.exists(filepath))

    @posix_only
    def test_symlink_followed_by_parent_traversal_is_rejected(self):
        # /base/alias points to /other/nested, so /base/alias/../storage/document.txt
        # normalizes to /base/storage/document.txt, but the OS opens
        # /other/storage/document.txt.
        base = self._make_folder()
        other = self._make_folder()
        storage = os.path.join(base, "storage")
        os.makedirs(storage)
        os.makedirs(os.path.join(other, "nested"))
        os.makedirs(os.path.join(other, "storage"))
        os.symlink(os.path.join(other, "nested"), os.path.join(base, "alias"))
        self._make_file(os.path.join(other, "storage"), "document.txt")
        self.set_storage_roots([storage])

        filepath = os.path.join(base, "alias", "..", "storage", "document.txt")
        self.assertTrue(os.path.exists(filepath))
        with self.assertRaisesRegex(Exception, "local storages"):
            self.process_manager._verify_file_open(filepath)

    def test_parent_traversal_is_rejected_even_when_it_stays_in_storage(self):
        os.makedirs(os.path.join(self.storage_root, "a"))
        os.makedirs(os.path.join(self.storage_root, "b"))
        self._make_file(os.path.join(self.storage_root, "b"), "shot.ma")
        filepath = os.path.join(self.storage_root, "a", "..", "b", "shot.ma")
        with self.assertRaisesRegex(Exception, "local storages"):
            self.process_manager._verify_file_open(filepath)

    def test_parent_traversal_detection(self):
        for filepath in (
            "..",
            "../a",
            "a/..",
            "a/../b",
            "a\\..\\b",
            "a/..\\b",
            "a/.. /b",
            "a/.../b",
            "C:\\a\\..\\b",
        ):
            with self.subTest(filepath=filepath):
                self.assertTrue(ProcessManager._has_parent_traversal(filepath))
        for filepath in (
            "/a/b",
            "a/./b",
            "a/b..c/d",
            "a/..b/c",
            "a/b../c",
            "C:\\a\\b",
            "/a/b/file..txt",
            "//host/share/a",
        ):
            with self.subTest(filepath=filepath):
                self.assertFalse(ProcessManager._has_parent_traversal(filepath))

    def test_empty_path_is_rejected(self):
        for filepath in (None, ""):
            with self.assertRaisesRegex(Exception, "local storages"):
                self.process_manager._verify_file_open(filepath)

    def test_no_storages_rejects_everything(self):
        self.set_storage_roots([])
        filepath = self._make_file(self.storage_root, "shot.ma")
        with self.assertRaisesRegex(Exception, "local storages"):
            self.process_manager._verify_file_open(filepath)

    def test_missing_file_in_storage_is_reported(self):
        filepath = os.path.join(self.storage_root, "missing.ma")
        with self.assertRaisesRegex(Exception, "Path not found"):
            self.process_manager._verify_file_open(filepath)

    def test_unc_path_is_rejected_without_touching_it(self):
        filepath = "//attacker/share/payload.exe"
        with patch("os.path.realpath", side_effect=os.path.realpath) as realpath:
            with patch("os.path.exists") as exists:
                with self.assertRaisesRegex(Exception, "local storages"):
                    self.process_manager._verify_file_open(filepath)
        exists.assert_not_called()
        self.assertNotIn(filepath, [call.args[0] for call in realpath.call_args_list])

    def test_mixed_separator_unc_paths_are_rejected_without_touching_them(self):
        # Windows treats every combination of separators as a UNC path.
        for filepath in (
            "//attacker/share/payload.exe",
            "\\\\attacker\\share\\payload.exe",
            "/\\attacker/share/payload.exe",
            "\\/attacker\\share/payload.exe",
            "\\\\?\\UNC\\attacker\\share\\payload.exe",
        ):
            with self.subTest(filepath=filepath):
                self.assertTrue(ProcessManager._is_unc_path(filepath))
                with patch("os.path.realpath", side_effect=os.path.realpath) as real:
                    with patch("os.path.exists") as exists:
                        with self.assertRaisesRegex(Exception, "local storages"):
                            self.process_manager._verify_file_open(filepath)
                exists.assert_not_called()
                self.assertNotIn(filepath, [c.args[0] for c in real.call_args_list])

    def test_regular_paths_are_not_unc_paths(self):
        for filepath in ("/a/b", "C:\\a\\b", "C:/a/b", "a/b", "\\a\\b"):
            with self.subTest(filepath=filepath):
                self.assertFalse(ProcessManager._is_unc_path(filepath))

    def test_python_scripts_ask_for_confirmation_on_every_platform(self):
        # Python Launcher runs these when they are opened, whatever the execute bit.
        from tk_framework_desktopserver.process_manager_linux import (
            ProcessManagerLinux,
        )
        from tk_framework_desktopserver.process_manager_mac import ProcessManagerMac

        for manager in (ProcessManagerLinux, ProcessManagerMac, ProcessManagerWin):
            for extension in (".py", ".pyc", ".pyw", ".pyz", ".pyzw"):
                with self.subTest(manager=manager.__name__, extension=extension):
                    self.assertIn(extension, manager()._get_executable_extensions())

    def test_confirmation_dialog_shows_the_path_as_plain_text(self):
        filepath = "<b>tool.command"
        with patch("tk_framework_desktopserver.process_manager.QtGui") as qt_gui:
            with patch("tk_framework_desktopserver.process_manager.QtCore") as qt_core:
                dialog = qt_gui.QMessageBox.return_value
                dialog.exec_.return_value = qt_gui.QMessageBox.Open
                accepted = ProcessManager()._confirm_open_executable_in_main_thread(
                    filepath
                )

        self.assertTrue(accepted)
        self.assertIn(filepath, qt_gui.QMessageBox.call_args.args[2])
        dialog.setTextFormat.assert_called_once_with(qt_core.Qt.PlainText)

    def test_storages_are_fetched_once(self):
        filepath = self._make_file(self.storage_root, "shot.ma")
        self.process_manager._verify_file_open(filepath)
        ProcessManager.create()._verify_file_open(filepath)
        self.assertEqual(self.shotgun.find.call_count, 1)
        self.shotgun.find.assert_called_with("LocalStorage", [], [self.storage_key])

    def test_new_storage_is_picked_up_after_refresh_interval(self):
        filepath = self._make_file(self.outside_root, "shot.ma")
        with self.assertRaisesRegex(Exception, "local storages"):
            self.process_manager._verify_file_open(filepath)

        self.set_storage_roots([self.storage_root, self.outside_root])
        # Within the refresh interval, the cached storages are used.
        with self.assertRaisesRegex(Exception, "local storages"):
            self.process_manager._verify_file_open(filepath)
        self.assertEqual(self.shotgun.find.call_count, 1)

        ProcessManager._storage_roots_fetch_time -= (
            ProcessManager._STORAGE_ROOTS_REFRESH_INTERVAL
        )
        self.process_manager._verify_file_open(filepath)
        self.assertEqual(self.shotgun.find.call_count, 2)

    @posix_only
    def test_file_through_symlinked_storage_is_accepted(self):
        link_parent = self._make_folder()
        link = os.path.join(link_parent, "storage_link")
        os.symlink(self.storage_root, link)
        self.set_storage_roots([link])
        filepath = self._make_file(self.storage_root, "shot.ma")
        self.process_manager._verify_file_open(filepath)
        self.process_manager._verify_file_open(os.path.join(link, "shot.ma"))

    def test_executable_type_asks_for_confirmation(self):
        extension = sorted(self.process_manager._get_executable_extensions())[0]
        filepath = self._make_file(self.storage_root, "tool" + extension)
        self.process_manager._verify_file_open(filepath)
        self.confirm.assert_called_once_with(filepath)

    def test_declined_confirmation_is_reported(self):
        self.confirm.return_value = False
        extension = sorted(self.process_manager._get_executable_extensions())[0]
        filepath = self._make_file(self.storage_root, "tool" + extension)
        with self.assertRaisesRegex(Exception, "declined"):
            self.process_manager._verify_file_open(filepath)

    def test_executable_check_ignores_case(self):
        extension = sorted(self.process_manager._get_executable_extensions())[0]
        filepath = self._make_file(self.storage_root, "TOOL" + extension.upper())
        self.assertTrue(self.process_manager._is_executable(filepath))

    @posix_only
    def test_extensionless_executable_asks_for_confirmation(self):
        filepath = self._make_file(self.storage_root, "payload", executable=True)
        self.process_manager._verify_file_open(filepath)
        self.confirm.assert_called_once_with(filepath)

    @posix_only
    def test_document_with_execute_bit_does_not_ask(self):
        # Network shares often mark every file as executable.
        filepath = self._make_file(self.storage_root, "shot.ma", executable=True)
        self.process_manager._verify_file_open(filepath)
        self.confirm.assert_not_called()

    def test_folder_does_not_ask(self):
        folder = os.path.join(self.storage_root, "shots")
        os.makedirs(folder)
        self.process_manager._verify_file_open(folder)
        self.confirm.assert_not_called()

    @patch.dict(os.environ, {"PATHEXT": ".COM;.EXE;.CUSTOM;"})
    def test_windows_extensions_include_pathext(self):
        extensions = ProcessManagerWin()._get_executable_extensions()
        self.assertIn(".custom", extensions)
        self.assertIn(".lnk", extensions)
        self.assertNotIn("", extensions)

    def test_windows_does_not_use_execute_bit(self):
        self.assertFalse(ProcessManagerWin()._is_extensionless_executable(__file__))

    @windows_only
    def test_windows_paths_ignore_case_and_separators(self):
        filepath = self._make_file(self.storage_root, "shot.ma")
        self.set_storage_roots([self.storage_root.upper().replace("\\", "/")])
        self.process_manager._verify_file_open(filepath.lower())

    @windows_only
    def test_windows_backslash_unc_path_is_rejected(self):
        with patch("os.path.exists") as exists:
            with self.assertRaisesRegex(Exception, "local storages"):
                self.process_manager._verify_file_open(r"\\attacker\share\payload.exe")
        exists.assert_not_called()

    @windows_only
    def test_windows_drive_root_storage(self):
        drive = os.path.splitdrive(self.storage_root)[0]
        self.set_storage_roots([drive])
        filepath = self._make_file(self.outside_root, "shot.ma")
        self.process_manager._verify_file_open(filepath)


@unittest.skipUnless(sys.platform == "win32", "os.startfile is Windows-only")
class TestOpenWin32(OpenTestCase):
    """
    The checks run before os.startfile on Windows.
    """

    def test_open_rejected_path_does_not_start_file(self):
        filepath = self._make_file(self.outside_root, "payload.bat")
        with patch("os.startfile") as startfile:
            with self.assertRaises(Exception):
                self.process_manager.open(filepath)
        startfile.assert_not_called()


@unittest.skipIf(sys.platform == "win32", "open launches a process on macOS and Linux")
class TestOpenPosix(OpenTestCase):
    """
    The checks run before the launcher on macOS and Linux, including a custom
    SHOTGUN_PLUGIN_LAUNCHER.
    """

    def test_open_rejected_path_does_not_launch(self):
        filepath = self._make_file(self.outside_root, "shot.ma")
        with patch.object(self.process_manager, "_launch_process") as launch:
            with patch.dict(os.environ, {"SHOTGUN_PLUGIN_LAUNCHER": "/bin/echo"}):
                with self.assertRaises(Exception):
                    self.process_manager.open(filepath)
        launch.assert_not_called()

    def test_open_accepted_path_launches(self):
        filepath = self._make_file(self.storage_root, "shot.ma")
        with patch.object(self.process_manager, "_launch_process") as launch:
            self.process_manager.open(filepath)
        launch.assert_called_once()
        self.assertEqual(launch.call_args.args[1], filepath)
