# Copyright (c) 2013 Shotgun Software Inc.
#
# CONFIDENTIAL AND PROPRIETARY
#
# This work is provided "AS IS" and subject to the Shotgun Pipeline Toolkit
# Source Code License included in this distribution package. See LICENSE.
# By accessing, using, copying or modifying this work you indicate your
# agreement to the Shotgun Pipeline Toolkit Source Code License. All rights
# not expressly granted therein are reserved by Shotgun Software Inc.

import sys
import os
import glob
import re
import threading
import time
from .command import Command

from sgtk.platform.qt import QtGui, QtCore
import sgtk.util
from .sgtk_file_dialog import SgtkFileDialog


def _create_invoker():
    # If we are already in the main thread, no need for an invoker, invoke directly in this thread.
    if QtCore.QThread.currentThread() == QtGui.QApplication.instance().thread():
        return lambda fn, *args, **kwargs: fn(*args, **kwargs)

    class MainThreadInvoker(QtCore.QObject):
        """
        Class that allows sending message to the main thread. This can be useful
        when a background thread needs to prompt the user via a dialog. The
        method passed into the invoker will be invoked on the main thread and
        the result, either a return value or exception, will be brought back
        to the invoking thread as if it was the thread that actually executed
        the code.
        """

        def __init__(self):
            """
            Constructor.
            """
            QtCore.QObject.__init__(self)
            self._res = None
            self._exception = None
            # Make sure that the invoker is bound to the main thread
            self.moveToThread(QtGui.QApplication.instance().thread())

        def __call__(self, fn, *args, **kwargs):
            """
            Asks the MainTheadInvoker to call a function with the provided parameters in the main
            thread.
            :param fn: Function to call in the main thread.
            :param args: Array of arguments for the method.
            :param kwargs: Dictionary of named arguments for the method.
            :returns: The result from the function.
            """
            self._fn = lambda: fn(*args, **kwargs)
            self._res = None

            QtCore.QMetaObject.invokeMethod(
                self, "_do_invoke", QtCore.Qt.BlockingQueuedConnection
            )

            # If an exception has been thrown, rethrow it.
            if self._exception:
                raise self._exception
            return self._res

        @QtCore.Slot()
        def _do_invoke(self):
            """
            Execute function and return result
            """
            try:
                self._res = self._fn()
            except Exception as e:
                self._exception = e

    return MainThreadInvoker()


class ExecuteTankCommandError(Exception):
    pass


class ProcessManager(object):
    """
    OS Interface for Shotgun Commands.
    """

    platform_name = "unknown"

    # File types that the OS runs as programs instead of opening as documents.
    # Opening one of these requires the user's confirmation. See SG-48070.
    _executable_extensions = frozenset()

    # Minimum number of seconds between two fetches of the local storages.
    _STORAGE_ROOTS_REFRESH_INTERVAL = 60.0

    # Roots of the site's local storages for the current OS, shared by every
    # process manager so they are only fetched from FPT once per interval.
    _storage_roots = None
    _storage_roots_fetch_time = 0.0
    _storage_roots_lock = threading.Lock()

    def _get_toolkit_script_name(self):
        return "shotgun"

    def _get_toolkit_fallback_script_name(self):
        return "tank"

    def _get_launcher(self):
        """
        Get Launcher file name from environement.
        This provides an alternative way to launch applications and open files, instead of os-standard open.

        :returns: String Default Launcher filename. None if none was found,
        """
        return os.environ.get("SHOTGUN_PLUGIN_LAUNCHER")

    def _verify_file_open(self, filepath):
        """
        Verify that a file can be opened.

        The path must be inside one of the site's local storages, and the user must
        confirm before a file type that runs as a program is opened. The path comes
        from the client, so it is checked against the local storages fetched from
        FPT, never against the ``local_storages`` sent with the request.

        :param filepath: String file path that should be opened.
        :raises: Exception If filepath cannot be opened.
        """
        # Checked before anything touches the file system, so that a path on a
        # remote share is rejected without connecting to it.
        if (
            not filepath
            or self._has_parent_traversal(filepath)
            or not self._is_in_local_storage(filepath)
        ):
            raise Exception(
                "Error opening path [%s]. Only files in one of the site's local "
                "storages can be opened." % filepath
            )

        if not os.path.exists(filepath):
            raise Exception("Error opening path [%s]. Path not found." % filepath)

        if self._is_executable(filepath) and not self._confirm_open_executable(
            filepath
        ):
            raise Exception(
                "Error opening path [%s]. The user declined to open it." % filepath
            )

    @staticmethod
    def _has_parent_traversal(filepath):
        """
        Check whether a path has a ``..`` component.

        Normalizing ``a/link/../b`` gives ``a/b``, but the OS follows ``link`` first,
        so the file it opens can be outside the storage that was checked. Links to
        local files never need ``..``, so such paths are rejected instead.

        Separators are split on both ``/`` and ``\\``, and components made only of
        dots and spaces count, since Windows ignores trailing spaces.

        :param str filepath: Path to check.
        :returns: ``True`` if the path has a ``..`` component, ``False`` otherwise.
        """
        for component in re.split(r"[\\/]", filepath):
            component = component.strip(" ")
            if len(component) >= 2 and set(component) == {"."}:
                return True
        return False

    def _get_storage_roots(self, refresh=False):
        """
        Get the roots of the site's local storages for the current OS.

        :param bool refresh: If ``True``, fetch the roots again from FPT, unless they
            were fetched less than ``_STORAGE_ROOTS_REFRESH_INTERVAL`` seconds ago.
        :returns: List of root paths.
        """
        cls = ProcessManager
        with cls._storage_roots_lock:
            elapsed = time.monotonic() - cls._storage_roots_fetch_time
            if cls._storage_roots is None or (
                refresh and elapsed >= cls._STORAGE_ROOTS_REFRESH_INTERVAL
            ):
                storage_key = sgtk.util.ShotgunPath.get_shotgun_storage_key()
                storages = sgtk.platform.current_bundle().shotgun.find(
                    "LocalStorage", [], [storage_key]
                )
                cls._storage_roots = [
                    storage[storage_key]
                    for storage in storages
                    if storage.get(storage_key)
                ]
                cls._storage_roots_fetch_time = time.monotonic()
            return cls._storage_roots

    def _is_in_local_storage(self, filepath):
        """
        Check whether a path is inside one of the site's local storages.

        :param str filepath: Path to check.
        :returns: ``True`` if the path is inside a local storage, ``False`` otherwise.
        """
        roots = self._get_storage_roots()
        if self._is_under_any_root(filepath, roots):
            return True

        # A local storage may have been added or changed since the last fetch.
        refreshed_roots = self._get_storage_roots(refresh=True)
        return refreshed_roots != roots and self._is_under_any_root(
            filepath, refreshed_roots
        )

    def _is_under_any_root(self, filepath, roots):
        """
        Check whether a path is inside any of the given roots.

        Both the path and the roots are compared as given and with symbolic links and
        mapped drives resolved, so that a file reached through either spelling of a
        storage is accepted.

        :param str filepath: Path to check.
        :param list roots: Root paths.
        :returns: ``True`` if the path is inside one of the roots, ``False`` otherwise.
        """
        paths = [self._normalize_path(filepath)]
        # Resolving a UNC path connects to its server, which may be the attacker's.
        if not self._is_unc_path(filepath):
            paths.append(self._normalize_path(os.path.realpath(filepath)))

        for resolve_roots in (False, True):
            for root in roots:
                if resolve_roots:
                    root = os.path.realpath(root)
                root = self._normalize_path(root)
                if any(self._is_path_under(path, root) for path in paths):
                    return True
        return False

    @staticmethod
    def _is_path_under(path, root):
        """
        Check whether a normalized path is a normalized root or inside it.

        :param str path: Normalized path.
        :param str root: Normalized root path.
        :returns: ``True`` if the path is the root or inside it, ``False`` otherwise.
        """
        try:
            return os.path.commonpath([path, root]) == root
        except ValueError:
            # Paths on different drives, or a mix of absolute and relative paths.
            return False

    @staticmethod
    def _is_unc_path(path):
        """
        Check whether a path is a Windows UNC path, such as ``\\\\server\\share``.

        Windows accepts either separator in any combination, so ``//server/share``
        and ``/\\server\\share`` are UNC paths too.

        :param str path: Path to check.
        :returns: ``True`` if the path is a UNC path, ``False`` otherwise.
        """
        return path.replace("/", "\\").startswith("\\\\")

    @staticmethod
    def _normalize_path(path):
        """
        Normalize a path for comparison: absolute, with ``..`` resolved and, on
        Windows, lowercase with backslashes.

        :param str path: Path to normalize.
        :returns: The normalized path.
        """
        drive, tail = os.path.splitdrive(path)
        # "Z:" is relative to the current directory of drive Z, "Z:\" is its root.
        if drive and not tail:
            path = drive + os.sep
        return os.path.normcase(os.path.abspath(path))

    def _get_executable_extensions(self):
        """
        :returns: Set of lowercase file extensions, with the leading dot, that the OS
            runs as programs.
        """
        return self._executable_extensions

    def _is_extensionless_executable(self, path):
        """
        Check whether a file without an extension would run as a program.

        :param str path: Path to an existing file.
        :returns: ``True`` if the file would run as a program, ``False`` otherwise.
        """
        return os.path.isfile(path) and os.access(path, os.X_OK)

    def _is_executable(self, filepath):
        """
        Check whether opening a path would run it as a program.

        :param str filepath: Path to an existing file or folder.
        :returns: ``True`` if opening the path would run a program, ``False`` otherwise.
        """
        for path in (filepath, os.path.realpath(filepath)):
            # Bundles such as ".app" are folders, so drop any trailing separator.
            extension = os.path.splitext(path.rstrip("/\\"))[1].lower()
            if extension in self._get_executable_extensions():
                return True
            if not extension and self._is_extensionless_executable(path):
                return True
        return False

    def _confirm_open_executable_in_main_thread(self, filepath):
        """
        Ask the user whether a file that runs as a program should be opened.

        :param str filepath: Path of the file.
        :returns: ``True`` if the user accepted, ``False`` otherwise.
        """
        dialog = QtGui.QMessageBox(
            QtGui.QMessageBox.Warning,
            "Flow Production Tracking browser integration",
            "Flow Production Tracking is asking to open this file:\n\n"
            "%s\n\n"
            "This type of file can run programs on your computer. Only open it if "
            "you were expecting it." % filepath,
            QtGui.QMessageBox.Open | QtGui.QMessageBox.Cancel,
        )
        dialog.setDefaultButton(QtGui.QMessageBox.Cancel)
        # The path comes from the client. Show it literally instead of as rich text,
        # which could change how the file name and the warning are displayed.
        dialog.setTextFormat(QtCore.Qt.PlainText)
        # The browser has the focus, so make sure the dialog is not hidden behind it.
        dialog.setWindowFlags(QtCore.Qt.WindowStaysOnTopHint | dialog.windowFlags())
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()
        return dialog.exec_() == QtGui.QMessageBox.Open

    def _confirm_open_executable(self, filepath):
        """
        Ask the user, from the main thread, whether a file that runs as a program
        should be opened.

        :param str filepath: Path of the file.
        :returns: ``True`` if the user accepted, ``False`` otherwise.
        """
        return _create_invoker()(self._confirm_open_executable_in_main_thread, filepath)

    def _get_full_toolkit_path(self, pipeline_config_path):
        """
        Get the full path of the toolkit script.

        :param pipeline_config_path: String Pipeline folder
        :return: String File path of toolkit script (eg: c:/temp/tank)
        """
        exec_script = os.path.join(
            pipeline_config_path, self._get_toolkit_script_name()
        )

        if not os.path.isfile(exec_script):
            exec_script = os.path.join(
                pipeline_config_path, self._get_toolkit_fallback_script_name()
            )

        return exec_script

    def _verify_pipeline_configuration(self, pipeline_config_path):
        """
        Verify that the pipeline configuration provided to is valid.

        :param pipeline_config_path: String Pipeline configuration path
        :raises: Exception On invalid toolkit pipeline configuration.
        """
        if not os.path.isdir(pipeline_config_path):
            raise ExecuteTankCommandError(
                "Could not find the Pipeline Configuration on disk: "
                + pipeline_config_path
            )

        exec_script = self._get_full_toolkit_path(pipeline_config_path)
        if not os.path.isfile(exec_script):
            raise ExecuteTankCommandError(
                "Could not find the Toolkit command on disk: " + exec_script
            )

    def _launch_process(
        self, launcher, filepath, message_error="Error executing command."
    ):
        """
        Standard way of starting a process and handling errors.

        :params launcher: Path of executable
        :params filepath: File to pass as executable argument.
        :params message_error: String to prefix error message in case of an error.
        :returns: Bool If the operation was successful
        """
        args = [launcher, filepath]
        return_code, out, err = Command.call_cmd(args)
        has_error = return_code != 0

        if has_error:
            # Do not log the command line, it might contain sensitive information.
            raise Exception(
                "{message_error}\nReturn code: {return_code}\nOutput: {std_out}\nError: {std_err}".format(
                    message_error=message_error,
                    return_code=return_code,
                    std_out=out,
                    std_err=err,
                )
            )

        return True

    def open(self, filepath):
        """
        Opens a file with default os association or launcher found in environments. Not blocking.

        :param filepath: String file path (ex: "c:/file.mov")
        :return: Bool If the operation was successful
        """
        raise NotImplementedError("Open not implemented in base class!")

    def execute_toolkit_command(self, pipeline_config_path, command, args):
        """
        Execute Toolkit Command

        :param pipeline_config_path: String Pipeline configuration path
        :param command: Commands
        :param args: List Script arguments
        :returns: (stdout, stderr, returncode) Returns standard process output
        """
        self._verify_pipeline_configuration(pipeline_config_path)

        if not command.startswith("shotgun"):
            raise ExecuteTankCommandError(
                "ExecuteTankCommand error. Command needs to be a shotgun command [{command}]".format(
                    command=command
                )
            )

        try:
            #
            # Get toolkit Script Path
            exec_script = self._get_full_toolkit_path(pipeline_config_path)

            # Get toolkit script argument list
            script_args = [command] + args

            #
            # Launch script
            exec_command = [exec_script] + script_args
            return_code, out, err = Command.call_cmd(exec_command)

            return (out, err, return_code)
        except Exception as e:
            # call_cmd is not including sentitive information in the error message, so this won't
            # either.
            raise Exception(f"Error executing toolkit command: {e}")

    def _add_action_output(self, actions, out, err, code):
        """
        Simple shortcut to quickly add process output to a dictionary
        """
        actions["out"] = out
        actions["err"] = err
        actions["retcode"] = code

    def get_project_actions(self, pipeline_config_paths):
        """
        Get all actions for all environments from project path

        Overly complicated way of keeping track of toolkit's get/cache action command.
        Currently creates a dictionary to keep track of all output (error code, stderr/stdout) from toolkit command.

        This code was previously part of the shotgun client and is therefore made to match the exact same behavior
        as a starting point, in order to always output the same error messages.

        It can (and should) be simplified to only output a single error (if any), at the end of all commands,
        without any return code or convoluted stderr/stdout embedded dictionaries.

        :param pipeline_config_paths: [String] Pipeline configuration paths
        """

        project_actions = {}
        for pipeline_config_path in pipeline_config_paths:

            try:
                self._verify_pipeline_configuration(pipeline_config_path)
                env_path = os.path.join(pipeline_config_path, "config", "env")
                env_glob = os.path.join(env_path, "shotgun_*.yml")
                env_files = glob.glob(env_glob)

                project_actions[pipeline_config_path] = {}
                shotgun_get_actions_dict = project_actions[pipeline_config_path][
                    "shotgun_get_actions"
                ] = {}
                shotgun_cache_actions_dict = project_actions[pipeline_config_path][
                    "shotgun_cache_actions"
                ] = {}

                for env_filepath in env_files:
                    env_filename = os.path.basename(env_filepath)
                    entity = os.path.splitext(env_filename.replace("shotgun_", ""))[0]
                    cache_filename = (
                        "shotgun_" + self.platform_name + "_" + entity + ".txt"
                    )

                    # Need to store where actions have occurred in order to give proper error message to client
                    # This could be made much better in the future by creating the actual final actions from here instead.
                    shotgun_get_actions_dict[env_filename] = {}
                    shotgun_cache_actions_dict[cache_filename] = {}

                    out, err, code = self.execute_toolkit_command(
                        pipeline_config_path,
                        "shotgun_get_actions",
                        [cache_filename, env_filename],
                    )
                    self._add_action_output(
                        shotgun_get_actions_dict[env_filename], out, err, code
                    )

                    if code == 1:
                        out, err, code = self.execute_toolkit_command(
                            pipeline_config_path,
                            "shotgun_cache_actions",
                            [entity, cache_filename],
                        )
                        self._add_action_output(
                            shotgun_cache_actions_dict[cache_filename], out, err, code
                        )

                        if code == 0:
                            out, err, code = self.execute_toolkit_command(
                                pipeline_config_path,
                                "shotgun_get_actions",
                                [cache_filename, env_filename],
                            )
                            self._add_action_output(
                                shotgun_get_actions_dict[env_filename], out, err, code
                            )
            except ExecuteTankCommandError as e:
                # Something is wrong with the pipeline configuration,
                # Clear any temporary result we might have accumulated for that pipeline
                # contiguration.
                project_actions[pipeline_config_path] = {}
                # Report the error that just happened.
                project_actions[pipeline_config_path]["error"] = True
                project_actions[pipeline_config_path]["error_message"] = str(e)
                # Move on to the next pipeline configuration.
                continue
                # We'll keep track of errors in pipeline configurations locally so that
                # errors can be tracked on a per pipeline basis, just like before.

        return project_actions

    def _pick_file_or_directory_in_main_thread(self, multi=False):
        dialog = SgtkFileDialog(multi, None)
        options = dialog.options()
        options |= QtGui.QFileDialog.DontResolveSymlinks
        dialog.setOptions(options)

        # Get result.
        result = dialog.exec_()

        files = []
        if result:
            selected_files = dialog.selectedFiles()

            for f in selected_files:
                if os.path.isdir(f):
                    f += os.path.sep
                files.append(f)

        return files

    def pick_file_or_directory(self, multi=False):
        """
        Pop-up a file selection window.

        Note: Currently haven't been able to get the proper native dialog to multi select
              both file and directories. Using this work-around for now.

        :param multi: Boolean Allow selecting multiple elements.
        :returns: List of files that were selected with file browser.
        """
        return _create_invoker()(
            self._pick_file_or_directory_in_main_thread, multi=multi
        )

    @staticmethod
    def create():
        """
        Create Process Manager according to current context (such as os, etc..)

        :returns: ProcessManager
        """

        if sgtk.util.is_macos():
            from .process_manager_mac import ProcessManagerMac

            return ProcessManagerMac()
        elif sgtk.util.is_windows():
            from .process_manager_win import ProcessManagerWin

            return ProcessManagerWin()
        elif sgtk.util.is_linux():
            from .process_manager_linux import ProcessManagerLinux

            return ProcessManagerLinux()
        else:
            raise RuntimeError("Unsupported platform: %s" % sys.platform)
