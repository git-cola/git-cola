"""Tests for the trailing whitespace highlight in diffs"""
import sys

import pytest

from cola import intraline_diff
from cola.widgets import diff
from qtpy import QtGui
from qtpy import QtWidgets

from .helper import app_context

# Prevent unused imports lint errors.
assert app_context is not None

ADDED_LINE = '+changed text  '
TRAILING_START = len('+changed text')


@pytest.fixture(scope='module')
def qapp():
    """Provide a QApplication for creating palettes and text documents"""
    instance = QtWidgets.QApplication.instance()
    if instance is None:
        instance = QtWidgets.QApplication(
            sys.argv[:1] if sys.argv else ['git-cola-test']
        )
    yield instance


def make_highlighter(context):
    """Create a diff highlighter for an empty document"""
    document = QtGui.QTextDocument()
    highlighter = diff.DiffSyntaxHighlighter(context, document)
    # Keep the document alive for as long as the highlighter.
    highlighter.test_document = document
    return highlighter


def test_trailing_whitespace_is_applied_after_intraline_spans(app_context, qapp):
    """The warning comes after the spans so that it is drawn on top"""
    highlighter = make_highlighter(app_context)
    block_number = highlighter.currentBlock().blockNumber()
    # An inserted span that covers the trailing whitespace.
    span = intraline_diff.IntralineSpan(
        intraline_diff.TextSpan(0, len(ADDED_LINE) - 1),
        intraline_diff.IntralineKind.ADD,
    )
    highlighter._intraline_spans = {block_number: [span]}

    _, formats = highlighter.get_formats_for_diff_text(
        highlighter.DIFF_STATE, ADDED_LINE
    )
    fmts = [fmt for _, _, fmt in formats]

    assert fmts[0] is highlighter.diff_add_fmt
    assert fmts[1] is highlighter.intraline_styles.added_inserted_format
    assert fmts[-1] is highlighter.bad_whitespace_fmt
    start, length, _ = formats[-1]
    assert (start, length) == (TRAILING_START, len(ADDED_LINE) - TRAILING_START)


def test_trailing_whitespace_in_line_only_mode(app_context, qapp):
    """The warning is also applied when there are no intra-line spans"""
    highlighter = make_highlighter(app_context)

    _, formats = highlighter.get_formats_for_diff_text(
        highlighter.DIFF_STATE, ADDED_LINE
    )

    assert [fmt for _, _, fmt in formats] == [
        highlighter.diff_add_fmt,
        highlighter.bad_whitespace_fmt,
    ]


def test_trailing_whitespace_not_shown_when_disabled(app_context, qapp):
    """No warning when whitespace highlighting is off, or on removed lines"""
    highlighter = make_highlighter(app_context)
    highlighter.whitespace = False
    _, formats = highlighter.get_formats_for_diff_text(
        highlighter.DIFF_STATE, ADDED_LINE
    )
    assert highlighter.bad_whitespace_fmt not in [fmt for _, _, fmt in formats]

    highlighter.whitespace = True
    _, formats = highlighter.get_formats_for_diff_text(
        highlighter.DIFF_STATE, '-removed text  '
    )
    assert highlighter.bad_whitespace_fmt not in [fmt for _, _, fmt in formats]
