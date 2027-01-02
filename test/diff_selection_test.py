"""Tests for mapping the selection in the diff editor to lines of the diff."""
import sys

import pytest

from cola import core
from cola import gitcmds
from cola.widgets.diff import DiffEditor
from cola.widgets.diff import Options
from cola.widgets.text import PlainTextLabel
from qtpy import QtGui
from qtpy import QtWidgets

from . import helper
from .helper import app_context

# Prevent unused imports lint errors.
assert app_context is not None

# Python and Qt disagree about the length of these or about whether they end a line.
CONTEXT_LINES = {
    'ascii': 'context',
    'emoji': '\U0001f600 \U0001f680',
    'form-feed': '\x0c',
    'next-line': 'a\x85b',
    'line-separator': 'a\u2028b',
}


@pytest.fixture(scope='module')
def qapp():
    """Provide a QApplication for the widget tests."""
    instance = QtWidgets.QApplication.instance()
    if instance is None:
        instance = QtWidgets.QApplication(
            sys.argv[:1] if sys.argv else ['git-cola-test']
        )
    yield instance


@pytest.fixture
def diff_editor(qapp, app_context):
    parent = QtWidgets.QWidget()
    options = Options(parent, filename=PlainTextLabel(parent=parent))
    editor = DiffEditor(app_context, options, parent)
    try:
        yield editor
    finally:
        editor.close()


def _load_diff(app_context, diff_editor, context_line, eol='\n'):
    """Add three lines below a context line and display the diff"""
    with core.open_write('A') as f:
        f.write(eol.join([context_line, 'end', '']))
    helper.run_git('add', 'A')
    with core.open_write('A') as f:
        f.write(eol.join([context_line, 'one', 'two', 'three', 'end', '']))
    app_context.model.filename = 'A'
    app_context.model.diff_text = gitcmds.diff_helper(
        app_context, filename='A', cached=False
    )
    diff_editor.set_diff(app_context.model.diff_text)


def _select_line(diff_editor, text):
    """Select a whole line including its line ending"""
    block = diff_editor.document().begin()
    while block.text() != text:
        block = block.next()
        assert block.isValid()
    cursor = diff_editor.textCursor()
    cursor.setPosition(block.position())
    cursor.setPosition(
        block.position() + block.length(), QtGui.QTextCursor.MoveMode.KeepAnchor
    )
    diff_editor.setTextCursor(cursor)


def _changes(patch):
    return [
        line
        for hunk in patch.hunks
        for line in hunk.content_lines
        if line.startswith(('+', '-'))
    ]


@pytest.mark.parametrize('context_line', CONTEXT_LINES.values(), ids=CONTEXT_LINES)
def test_selected_line_is_the_only_change(app_context, diff_editor, context_line):
    """Only the selected line ends up in the patch"""
    _load_diff(app_context, diff_editor, context_line)
    for line in ('+one', '+two', '+three'):
        _select_line(diff_editor, line)
        assert _changes(diff_editor.extract_patch()) == [line + '\n']
        # Nothing else is removed when the line is reverted.
        patch = diff_editor.extract_patch(reverse=True)
        assert _changes(patch) == ['-' + line[1:] + '\n']
        assert diff_editor.selected_text_lines() == ('\n', [line])


@pytest.mark.parametrize('context_line', CONTEXT_LINES.values(), ids=CONTEXT_LINES)
def test_hunk_without_selection(app_context, diff_editor, context_line):
    """The hunk below the cursor is used when nothing is selected"""
    _load_diff(app_context, diff_editor, context_line)
    _select_line(diff_editor, '+two')
    cursor = diff_editor.textCursor()
    cursor.setPosition(cursor.selectionStart())
    diff_editor.setTextCursor(cursor)
    assert diff_editor.selected_lines() == (3, 3)
    assert _changes(diff_editor.extract_patch()) == ['+one\n', '+two\n', '+three\n']


@pytest.mark.parametrize('eol', ['\n', '\r\n'], ids=['lf', 'crlf'])
@pytest.mark.parametrize('context_line', CONTEXT_LINES.values(), ids=CONTEXT_LINES)
def test_selection_survives_a_refresh(app_context, diff_editor, context_line, eol):
    """The same line stays selected when the diff is loaded again"""
    _load_diff(app_context, diff_editor, context_line, eol=eol)
    _select_line(diff_editor, '+two')
    diff_editor.set_diff(app_context.model.diff_text)
    assert diff_editor.selected_text() == '+two\n'
    assert diff_editor.selected_lines() == (3, 3)
