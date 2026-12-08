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


def _visible_rows(view):
    return [
        i
        for i in range(view.stash_list.count())
        if not view.stash_list.item(i).isHidden()
    ]


def test_filter_by_title_updates_visibility_and_selection(app_context, qapp):
    helper.commit_files()
    helper.write_file('A', 'first change\n')
    helper.run_git('stash', 'push', '-m', 'Auth bugfix')
    helper.write_file('A', 'second change\n')
    helper.run_git('stash', 'push', '-m', 'UI polish')

    view = _make_stash_view(app_context, qapp)
    assert _visible_rows(view) == [0, 1]
    assert view.selected_stash() == 'stash@{0}'

    # Case-insensitive title match moves selection to the matching stash.
    view.filter_text.setText('auth')
    assert _visible_rows(view) == [1]
    assert view.selected_stash() == 'stash@{1}'
    assert 'first change' in view.stash_text.toPlainText()
    assert view.apply_button.isEnabled()
    assert view.drop_button.isEnabled()

    # Non-matching filter clears selection, diff text, and item actions.
    view.filter_text.setText('does-not-exist')
    assert _visible_rows(view) == []
    assert view.selected_stash() is None
    assert view.stash_text.toPlainText() == ''
    assert not view.apply_button.isEnabled()
    assert not view.pop_button.isEnabled()
    assert not view.drop_button.isEnabled()
    assert not view.rename_button.isEnabled()
    assert not view.recreate_index.isEnabled()

    # Clearing filter restores visibility and selects the first stash again.
    view.filter_text.setText('')
    assert _visible_rows(view) == [0, 1]
    assert view.selected_stash() == 'stash@{0}'
    assert 'second change' in view.stash_text.toPlainText()
    assert view.apply_button.isEnabled()


def test_filter_preserves_visible_current_selection(app_context, qapp):
    helper.commit_files()
    helper.write_file('A', 'alpha\n')
    helper.run_git('stash', 'push', '-m', 'Feature alpha')
    helper.write_file('A', 'beta\n')
    helper.run_git('stash', 'push', '-m', 'Feature beta')

    view = _make_stash_view(app_context, qapp)
    view.stash_list.setCurrentRow(1)
    assert view.selected_stash() == 'stash@{1}'

    # Filtering to "feature" matches both items; current selection must remain row 1.
    view.filter_text.setText('feature')
    assert _visible_rows(view) == [0, 1]
    assert view.selected_stash() == 'stash@{1}'


def test_filter_content_searches_diffs_lazily_and_caches(app_context, qapp):
    helper.commit_files()
    helper.write_file('A', 'unique_token_inside_diff\n')
    helper.run_git('stash', 'push', '-m', 'First item')
    helper.write_file('A', 'ordinary_change\n')
    helper.run_git('stash', 'push', '-m', 'Second item')

    view = _make_stash_view(app_context, qapp)

    # Without content search enabled, diff-only tokens do not match.
    view.filter_text.setText('unique_token_inside_diff')
    assert _visible_rows(view) == []

    # Enabling content search reveals the stash whose diff contains the token.
    with patch.object(
        view.model, 'stash_diff', wraps=view.model.stash_diff
    ) as stash_diff:
        view.filter_content_checkbox.setChecked(True)
        assert _visible_rows(view) == [1]
        assert view.selected_stash() == 'stash@{1}'
        first_call_count = stash_diff.call_count
        assert first_call_count >= 1

        # Narrowing the query further reuses the cached diffs without extra git calls
        # for already-cached stashes.
        view._diff_cache[view.oids[0]] = 'cached_zero'
        view._diff_cache[view.oids[1]] = 'unique_token_inside_diff'
        before = stash_diff.call_count
        view.filter_text.setText('unique_token')
        assert _visible_rows(view) == [1]
        assert stash_diff.call_count == before


def test_update_from_model_preserves_filter_and_retains_diff_cache(app_context, qapp):
    helper.commit_files()
    helper.write_file('A', 'alpha_diff_token\n')
    helper.run_git('stash', 'push', '-m', 'Alpha fix')
    helper.write_file('A', 'beta_diff_token\n')
    helper.run_git('stash', 'push', '-m', 'Beta fix')

    view = _make_stash_view(app_context, qapp)
    alpha_oid = view.oids[1]
    view.filter_content_checkbox.setChecked(True)
    view.filter_text.setText('alpha_diff_token')
    assert _visible_rows(view) == [1]
    assert alpha_oid in view._diff_cache

    helper.write_file('A', 'followup_token\n')
    helper.run_git('stash', 'push', '-m', 'Alpha follow-up')
    with patch.object(
        view.model, 'stash_diff', wraps=view.model.stash_diff
    ) as stash_diff:
        view.update_from_model()

    # The OID-keyed cache entry for "Alpha fix" is retained after shifting from
    # stash@{1} to stash@{2}, so refreshing only fetches the new stash diff.
    assert alpha_oid in view._diff_cache
    called_refs = [call.args[0] for call in stash_diff.call_args_list]
    assert alpha_oid not in called_refs
    assert view.oids[0] in called_refs

    assert _visible_rows(view) == [2]
    assert view.selected_stash() == 'stash@{2}'

    view.filter_content_checkbox.setChecked(False)
    view.filter_text.setText('alpha')
    assert _visible_rows(view) == [0, 2]
    assert view.selected_stash() == 'stash@{0}'


def test_focus_filter_focuses_and_selects_text(app_context, qapp):
    helper.commit_files()
    view = _make_stash_view(app_context, qapp)
    view.filter_text.setText('bugfix')
    view.focus_filter()
    assert view.filter_text.selectedText() == 'bugfix'
