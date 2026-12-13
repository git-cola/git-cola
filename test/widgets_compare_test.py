"""Tests for the inline branch diff viewer."""

from unittest.mock import Mock

import pytest

from cola import gitcmds
from cola import qtutils
from cola.widgets.compare import CompareBranchesDialog
from qtpy import QtCore
from qtpy import QtWidgets

from . import helper
from .helper import app_context

assert app_context is not None


@pytest.fixture(scope='module')
def qapp():
    instance = QtWidgets.QApplication.instance()
    if instance is None:
        instance = QtWidgets.QApplication(['git-cola-test'])
    yield instance


def _select_item(widget, name):
    (item,) = widget.findItems(name, QtCore.Qt.MatchExactly)
    widget.setCurrentItem(item)


def _preview(view, qapp):
    view.context.runtask.wait()
    qapp.processEvents()
    return view.diff.toPlainText()


def test_compare_branch_tips_and_filter_changed_files(app_context, qapp):
    helper.write_file('A', 'base\n')
    helper.write_file('B', 'rename me\n')
    helper.run_git('add', 'A', 'B')
    helper.commit_files()
    helper.run_git('branch', 'topic')
    helper.write_file('A', 'main only\n')
    helper.run_git('commit', '-am', 'Change main')

    helper.run_git('checkout', 'topic')
    helper.run_git('mv', 'B', 'renamed')
    helper.write_file('file[1]', 'literal name\n')
    helper.write_file('file1', 'another file\n')
    helper.run_git('add', 'file[1]', 'file1')
    helper.run_git('commit', '-m', 'Change topic')
    helper.write_file('A', 'uncommitted\n')

    app_context.runtask = qtutils.RunTask()
    view = CompareBranchesDialog(app_context, None)
    view.right_combo.setCurrentIndex(0)
    _select_item(view.left_list, 'main')
    _select_item(view.right_list, 'topic')

    files = view.diff_files
    assert files.topLevelItem(0).text(0) == 'All'
    assert files.currentItem() is files.topLevelItem(0)
    assert files.topLevelItemCount() == 5
    text = _preview(view, qapp)
    assert '-main only\n+base' in text
    assert 'rename from B\nrename to renamed' in text
    assert '+literal name' in text
    assert '+another file' in text
    assert 'uncommitted' not in text

    _select_item(files, 'file[1]')
    text = _preview(view, qapp)
    assert '+literal name' in text
    assert '+another file' not in text
    assert 'rename from' not in text

    _select_item(files, 'B → renamed')
    text = _preview(view, qapp)
    assert 'rename from B\nrename to renamed' in text
    assert '+literal name' not in text

    _select_item(files, 'All')
    assert '-main only\n+base' in _preview(view, qapp)

    _select_item(view.right_list, 'main')
    assert files.topLevelItemCount() == 1
    assert _preview(view, qapp) == ''

    _select_item(view.left_list, view.SANDBOX)
    assert '+uncommitted' in _preview(view, qapp)
    view.close()


def test_compare_local_and_remote_branches_with_the_same_name(app_context, qapp):
    helper.commit_files()
    helper.run_git('update-ref', 'refs/remotes/origin/topic', 'HEAD')
    helper.run_git('checkout', '-b', 'origin/topic')
    helper.write_file('A', ' \n')
    helper.run_git('commit', '-am', 'Add whitespace')

    gitcmds.update_diff_overrides(False, True, True, False)
    try:
        app_context.runtask = qtutils.RunTask()
        view = CompareBranchesDialog(app_context, None)
        _select_item(view.left_list, 'origin/topic')
        _select_item(view.right_list, 'origin/topic')
        assert '- ' in _preview(view, qapp)
        view.close()
    finally:
        gitcmds.update_diff_overrides(False, False, False, False)


def test_slow_patch_cannot_replace_a_newer_selection(app_context, qapp):
    helper.commit_files()
    helper.write_file('A', 'first file\n')
    helper.write_file('B', 'second file\n')
    app_context.runtask = Mock()
    view = CompareBranchesDialog(app_context, None)
    files = view.diff_files

    _select_item(files, 'A')
    first = app_context.runtask.start.call_args.kwargs['result']
    _select_item(files, 'B')
    second = app_context.runtask.start.call_args.kwargs['result']
    second((0, '+second file', ''))
    first((0, '+first file', ''))

    assert view.diff.toPlainText() == '+second file'
    view.close()
