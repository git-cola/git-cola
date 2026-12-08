import sys
from unittest.mock import patch

import pytest

from cola import cmd
from cola.models import selection
from cola.models import stash as stash_model
from cola.widgets import stash as stash_widget
from qtpy import QtWidgets

from . import helper
from .helper import app_context

# Prevent unused imports lint errors.
assert app_context is not None


@pytest.fixture(scope='module')
def qapp():
    instance = QtWidgets.QApplication.instance()
    if instance is None:
        instance = QtWidgets.QApplication(sys.argv[:1] if sys.argv else ['test'])
    yield instance


def _make_stash_view(app_context, qapp):
    assert qapp is not None
    app_context.command_bus = cmd.CommandBus()
    app_context.selection = selection.create()
    model = stash_model.StashModel(app_context)
    return stash_widget.StashView(app_context, model)


def test_stash_copy_copies_stripped_name(app_context, qapp):
    helper.commit_files()
    helper.write_file('A', 'change')
    helper.run_git('stash', 'push', '-m', 'Add x feature about y')

    view = _make_stash_view(app_context, qapp)
    assert view.copy_action.isEnabled()

    with patch.object(stash_widget.qtutils, 'set_clipboard') as set_clipboard:
        view.stash_copy()

    set_clipboard.assert_called_once_with('Add x feature about y')


def test_stash_copy_no_selection_is_noop(app_context, qapp):
    helper.commit_files()
    view = _make_stash_view(app_context, qapp)
    assert not view.copy_action.isEnabled()

    with patch.object(stash_widget.qtutils, 'set_clipboard') as set_clipboard:
        view.stash_copy()

    set_clipboard.assert_not_called()


def test_stash_save_prefills_previously_applied_name_across_views(app_context, qapp):
    helper.commit_files()
    helper.write_file('A', 'change')
    helper.run_git('stash', 'push', '-m', 'Add x feature about y')

    view = _make_stash_view(app_context, qapp)
    with patch.object(
        stash_widget.qtutils, 'prompt', return_value=('', False)
    ) as prompt:
        view.stash_save()
    assert prompt.call_args.kwargs['text'] == ''

    view.stash_pop()
    assert view.model.prev_stash_name == 'Add x feature about y'

    helper.write_file('A', 'change 2')
    reopened_view = _make_stash_view(app_context, qapp)
    # Emulate the effect of export_state() + apply_state().
    reopened_view.model.prev_stash_name = view.model.prev_stash_name

    with patch.object(
        stash_widget.qtutils,
        'prompt',
        return_value=('Add x feature about y - 2', True),
    ) as prompt:
        reopened_view.stash_save()

    assert prompt.call_args.kwargs['text'] == 'Add x feature about y'
    names = reopened_view.model.stash_info()[3]
    assert names == ['On main: Add x feature about y - 2']


def test_failed_apply_updates_prev_stash_name(app_context, qapp):
    helper.commit_files()
    helper.write_file('A', 'change 1')
    helper.run_git('stash', 'push', '-m', 'First stash')
    helper.write_file('A', 'change 2')
    helper.run_git('stash', 'push', '-m', 'Second stash')

    view = _make_stash_view(app_context, qapp)
    view.stash_apply()
    assert view.model.prev_stash_name == 'Second stash'

    # Apply the other stash when worktree already has conflicting local edits.
    view.stash_list.setCurrentRow(1)
    view.stash_apply()
    assert view.model.prev_stash_name == 'First stash'
