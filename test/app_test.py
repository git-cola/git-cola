import argparse
import os
import sys
import types
from unittest.mock import MagicMock

import pytest

from cola import app
from cola import core
from cola import git
from qtpy import QtCore

from .helper import app_context

# Prevent unused imports lint errors.
assert app_context is not None


def test_setup_environment():
    # If the function doesn't throw an exception we are happy.
    assert hasattr(app, 'setup_environment')
    app.setup_environment('Git Cola')


def test_setup_environment_sets_no_default_current_directory_on_windows(
    monkeypatch,
):
    monkeypatch.setattr(core, 'IS_WIN32', True)
    monkeypatch.delenv('NoDefaultCurrentDirectoryInExePath', raising=False)

    app.setup_environment('Git Cola')

    assert os.environ['NoDefaultCurrentDirectoryInExePath'] == '1'


def test_add_common_arguments():
    # If the function doesn't throw an exception we are happy.
    parser = argparse.ArgumentParser()
    assert hasattr(app, 'add_common_arguments')
    app.add_common_arguments(parser)


def test_set_application_name_sets_qt_application_name():
    """The Qt application name is set unconditionally on every platform."""
    app.set_application_name('Test App')
    assert QtCore.QCoreApplication.applicationName() == 'Test App'


class _ExplodingAppKit(types.ModuleType):
    """Stand-in module whose attribute access always fails.

    Used to assert that the code under test does NOT reach the AppKit
    branch -- if it does, the test fails with a clear AssertionError.
    """

    def __init__(self):
        super().__init__('AppKit')

    def __getattr__(self, name):
        raise AssertionError(f'AppKit.{name} accessed unexpectedly')


def test_set_application_name_is_a_noop_on_non_darwin(monkeypatch):
    """On non-darwin platforms the Cocoa surfaces are never touched."""
    monkeypatch.setattr(core, 'IS_DARWIN', False)
    monkeypatch.setitem(sys.modules, 'AppKit', _ExplodingAppKit())

    # Must not raise, must not touch AppKit.
    app.set_application_name('Test App')
    assert QtCore.QCoreApplication.applicationName() == 'Test App'


def test_set_application_name_survives_missing_appkit(monkeypatch):
    """If PyObjC isn't installed, the function returns without crashing."""
    monkeypatch.setattr(core, 'IS_DARWIN', True)
    # Force `from AppKit import ...` inside the function to raise ImportError
    # by stashing a non-module object under that key.
    monkeypatch.setitem(sys.modules, 'AppKit', None)

    # Must not raise.
    app.set_application_name('Test App')
    assert QtCore.QCoreApplication.applicationName() == 'Test App'


def _make_fake_appkit():
    """Build a fake AppKit module that captures every Cocoa write we make."""
    fake_info = {}
    info_dict = MagicMock()
    info_dict.setObject_forKey_.side_effect = lambda value, key: fake_info.__setitem__(
        key, value
    )

    bundle = MagicMock()
    bundle.localizedInfoDictionary.return_value = None
    bundle.infoDictionary.return_value = info_dict

    ns_bundle = MagicMock()
    ns_bundle.mainBundle.return_value = bundle

    process_info_instance = MagicMock()
    ns_process_info = MagicMock()
    ns_process_info.processInfo.return_value = process_info_instance

    module = types.ModuleType('AppKit')
    module.NSBundle = ns_bundle
    module.NSProcessInfo = ns_process_info
    return module, fake_info, process_info_instance


def test_set_application_name_patches_cocoa_surfaces_on_darwin(monkeypatch):
    """On darwin we set CFBundleName, CFBundleDisplayName, and processName."""
    monkeypatch.setattr(core, 'IS_DARWIN', True)
    fake_appkit, captured_info, process_info_instance = _make_fake_appkit()
    monkeypatch.setitem(sys.modules, 'AppKit', fake_appkit)

    app.set_application_name('Test App')

    assert captured_info == {
        'CFBundleName': 'Test App',
        'CFBundleDisplayName': 'Test App',
    }
    process_info_instance.setProcessName_.assert_called_once_with('Test App')


def test_set_application_name_swallows_cocoa_exceptions(monkeypatch):
    """A failure inside the Cocoa block must not crash app startup.

    The function is best-effort -- it intentionally swallows any AppKit
    exception because a cosmetic naming failure must not prevent git-cola
    from launching.
    """
    monkeypatch.setattr(core, 'IS_DARWIN', True)
    fake_appkit, _captured_info, _process_info = _make_fake_appkit()
    # Make every NSBundle call blow up.
    fake_appkit.NSBundle.mainBundle.side_effect = RuntimeError('boom')
    monkeypatch.setitem(sys.modules, 'AppKit', fake_appkit)

    # Must not raise.
    app.set_application_name('Test App')
    # Qt-side name still got set despite the AppKit explosion.
    assert QtCore.QCoreApplication.applicationName() == 'Test App'


def test_process_args_accepts_a_file_for_repo(app_context):
    """A file path is a valid --repo value for shell integration.

    Windows Explorer supplies the selected file when opening git-cola from a
    file's context menu.  The repository is discovered by walking up from the
    file's directory.
    """
    ops = app_context.ops
    repo = os.path.join(ops.getcwd(), 'A')
    args = argparse.Namespace(
        version=False,
        session=None,
        repo=repo,
        args=[],
        status_filter='',
        count=1000,
    )

    app.process_args(ops, args, setup_repo=True)

    paths = git.find_git_directory(ops, args.repo)
    assert paths.worktree == ops.realpath(ops.getcwd())
    assert args.status_filter == ops.realpath(repo)
    assert args.args == [ops.realpath(repo)]


def test_process_args_rejects_a_missing_repo(app_context, capsys):
    """Missing --repo paths are still rejected."""
    ops = app_context.ops
    repo = os.path.join(ops.getcwd(), 'does-not-exist')
    args = argparse.Namespace(version=False, session=None, repo=repo, args=[])

    with pytest.raises(SystemExit) as excinfo:
        app.process_args(ops, args, setup_repo=True)

    assert excinfo.value.code == core.EXIT_USAGE
    assert 'is not a directory' in capsys.readouterr().err


def test_set_path_filter_uses_forward_slashes_on_windows(monkeypatch):
    monkeypatch.setattr(core, 'IS_WIN32', True)
    args = argparse.Namespace(status_filter='', args=[], count=1000)

    app.set_path_filter(args, r'C:\repo\file.txt')

    assert args.status_filter == 'C:/repo/file.txt'
    assert args.args == ['C:/repo/file.txt']


def test_set_path_filter_preserves_an_existing_status_filter():
    args = argparse.Namespace(status_filter='existing', args=[], count=1000)

    app.set_path_filter(args, 'file.txt')

    assert args.status_filter == 'existing'
    assert args.args == ['file.txt']
