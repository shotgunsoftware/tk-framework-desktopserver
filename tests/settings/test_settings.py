# Copyright (c) 2018 Shotgun Software Inc.
#
# CONFIDENTIAL AND PROPRIETARY
#
# This work is provided "AS IS" and subject to the Shotgun Pipeline Toolkit
# Source Code License included in this distribution package. See LICENSE.
# By accessing, using, copying or modifying this work you indicate your
# agreement to the Shotgun Pipeline Toolkit Source Code License. All rights
# not expressly granted therein are reserved by Shotgun Software Inc.

import os
import sys
from unittest.mock import Mock, patch

from base_test import TestDesktopServerFramework
from tank_test.tank_test_base import setUpModule  # noqa
from tank_test.tank_test_base import ShotgunTestBase, SealedMock

import sgtk

# Mock Qt since we don't have it.
sgtk.platform.qt.QtCore = Mock()
sgtk.platform.qt.QtGui = Mock()

repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, os.path.join(repo_root, "python"))

from tk_framework_desktopserver import Settings


class TestFrameworkWithUserSettings(ShotgunTestBase):
    """
    Tests that the Settings objects works properly.
    """

    def test_default_browser_integration_settings(self):
        """
        Make sure browser integrations settings have good default values.
        """
        settings = Settings(None)
        self.assertEqual(settings.port, 9000)
        self.assertEqual(settings.certificate_folder, None)
        self.assertEqual(settings.integration_enabled, True)
        self.assertEqual(settings.allow_unencrypted, False)
        self.assertDictEqual(settings.host_aliases, {})

    def test_browser_integration_settings(self):
        """
        Makes sure browser integration settings are read properly from disk.
        """
        self.write_toolkit_ini_file(
            BrowserIntegration={
                "port": 9001,
                "certificate_folder": "/a/b/c",
                "enabled": False,
                "allow_unencrypted": True,
            }
        )

        settings = Settings(None)
        self.assertEqual(settings.port, 9001)
        self.assertEqual(settings.certificate_folder, "/a/b/c")
        self.assertEqual(settings.integration_enabled, False)
        self.assertEqual(settings.allow_unencrypted, True)

    def test_host_aliases(self):
        """
        Make sure the settings are filtered correctly.
        """
        self.write_toolkit_ini_file(
            HostAliases={
                "site.with.spaces.AND.CAPS ": " alt.site.with.spaces.AND.CAPS, another.alt.site.with.spaces.AND.CAPS ",
                "site.without.aliases": "",
            }
        )

        settings = Settings(None)

        # Make sure spaces and caps have been removed, as well as empty entries.
        self.assertDictEqual(
            settings.host_aliases,
            {
                "site.with.spaces.and.caps": [
                    "alt.site.with.spaces.and.caps",
                    "another.alt.site.with.spaces.and.caps",
                ],
                "site.without.aliases": [""],
            },
        )


class TestUnencryptedOptIn(TestDesktopServerFramework):
    """
    Tests for SG-48071: on a site without encrypted browser integration, the server
    only starts when allow_unencrypted is set.
    """

    def setUp(self):
        super().setUp()
        self.module = Mock()
        self.module.Settings.return_value = SealedMock(
            allow_unencrypted=False,
            certificate_folder="/a/b/c",
            dump=Mock(),
            host_aliases={},
            integration_enabled=True,
            port=9000,
        )
        self.framework.import_module = Mock(return_value=self.module)
        self.framework._site_supports_shotgunlocalhost = Mock(return_value=False)
        qt_patcher = patch.object(sgtk.platform.qt, "QtGui")
        self.message_box = qt_patcher.start().QMessageBox
        self.addCleanup(qt_patcher.stop)

    def _launch(self):
        self.framework.launch_desktop_server("https://site.shotgunstudio.com", 1)

    def test_unencrypted_site_does_not_start_by_default(self):
        self._launch()
        self.module.Server.assert_not_called()
        self.assertFalse(self.framework._integration_enabled)
        self.message_box.warning.assert_called_once()

    def test_unencrypted_site_starts_when_allowed(self):
        self.module.Settings.return_value.allow_unencrypted = True
        self._launch()
        self.module.Server.assert_called_once()
        self.assertFalse(self.module.Server.call_args.kwargs["encrypt"])
        self.module.Server.return_value.start.assert_called_once()
        self.message_box.warning.assert_not_called()

    def test_encrypted_site_is_unaffected(self):
        self.framework._site_supports_shotgunlocalhost.return_value = True
        self.framework.shotgun._call_rpc = Mock(
            return_value={
                "sg_desktop_ca": "",
                "sg_desktop_cert": "cert",
                "sg_desktop_key": "key",
            }
        )
        self._launch()
        self.module.Server.assert_called_once()
        self.assertTrue(self.module.Server.call_args.kwargs["encrypt"])
        self.message_box.warning.assert_not_called()


class TestAliasesLookup(TestDesktopServerFramework):
    def test_host_aliases_parsing(self):
        """
        Tests that the aliases list generated from the alias dict is generated as intended.
        """
        self.framework._settings = SealedMock(
            host_aliases={"www.site.com": ["alt.site.com"]}
        )

        for site in [
            "https://alt.site.com",
            "https://www.site.com",
            "https://alt.site.com:8888",
            "https://www.site.com:8888",
        ]:

            self.assertEqual(
                self.framework._get_host_aliases(site), ["www.site.com", "alt.site.com"]
            )

        self.assertEqual(
            self.framework._get_host_aliases("https://www.unknown.site.com"),
            ["www.unknown.site.com"],
        )
