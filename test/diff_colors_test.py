"""Tests for the configurable diff colors (cola.color.*)"""
import sys

import pytest

from cola import intraline_diff
from cola.widgets import diff
from qtpy import QtGui
from qtpy import QtWidgets

from . import helper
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


def set_colors(context, **colors):
    """Set cola.color.<key> values and reset the config cache"""
    for key, value in colors.items():
        helper.run_git('config', f'cola.color.{key}', value)
    context.cfg.reset()


def make_highlighter(context):
    """Create a diff highlighter for an empty document"""
    document = QtGui.QTextDocument()
    highlighter = diff.DiffSyntaxHighlighter(context, document)
    # Keep the document alive for as long as the highlighter.
    highlighter.test_document = document
    return highlighter


def background(fmt):
    """Return the background color of a format as an RRGGBB string"""
    return fmt.background().color().name()


def foreground(fmt):
    """Return the foreground color of a format as an RRGGBB string"""
    return fmt.foreground().color().name()


def test_optional_color_unset(app_context):
    """An unset key returns None"""
    assert app_context.cfg.optional_color('addline') is None


def test_optional_color_set(app_context):
    """A set key is parsed with or without a leading #"""
    set_colors(app_context, addline='#102030', removeline='aabbcc')
    assert app_context.cfg.optional_color('addline') == (0x10, 0x20, 0x30)
    assert app_context.cfg.optional_color('removeline') == (0xAA, 0xBB, 0xCC)


@pytest.mark.parametrize('value', ['not-a-color', '#12345', 'zzzzzz', 'true', 'no'])
def test_optional_color_invalid(app_context, value):
    """An invalid value is treated as unset"""
    set_colors(app_context, addline=value)
    assert app_context.cfg.optional_color('addline') is None


def test_optional_color_numeric_value(app_context):
    """Git reads all-digit values as numbers; they still parse as #RRGGBB"""
    set_colors(app_context, addline='102030', removeline='001122')
    assert app_context.cfg.optional_color('addline') == (0x10, 0x20, 0x30)
    assert app_context.cfg.optional_color('removeline') == (0x00, 0x11, 0x22)


# Span colors derived from text=#111111, add=#22aa22 and remove=#aa2222
# by the existing color derivation, before any override.
DERIVED_SPAN_COLORS = {
    'added_inserted_format': '#02b602',
    'removed_deleted_format': '#b60202',
    'added_unchanged_format': '#418b41',
    'removed_unchanged_format': '#8b4141',
    'added_replaced_format': '#fcff59',
    'removed_replaced_format': '#fff159',
}


def test_defaults_are_unchanged(app_context, qapp):
    """Without the new keys, the formats match the existing colors"""
    set_colors(app_context, text='#111111', add='#22aa22', remove='#aa2222')
    highlighter = make_highlighter(app_context)
    styles = highlighter.intraline_styles

    assert background(highlighter.diff_add_fmt) == '#22aa22'
    assert background(highlighter.diff_remove_fmt) == '#aa2222'
    assert foreground(highlighter.diff_add_fmt) == '#111111'
    assert background(highlighter.bad_whitespace_fmt) == '#ff0000'
    for name, color in DERIVED_SPAN_COLORS.items():
        assert background(getattr(styles, name)) == color, name


def test_whole_line_overrides(app_context, qapp):
    """addline, removeline and wholelinetext change only the base line formats"""
    set_colors(
        app_context,
        text='#111111',
        add='#22aa22',
        remove='#aa2222',
        addline='#003300',
        removeline='#330000',
        wholelinetext='#eeeeee',
    )
    highlighter = make_highlighter(app_context)
    styles = highlighter.intraline_styles

    assert background(highlighter.diff_add_fmt) == '#003300'
    assert background(highlighter.diff_remove_fmt) == '#330000'
    assert foreground(highlighter.diff_add_fmt) == '#eeeeee'
    assert foreground(highlighter.diff_remove_fmt) == '#eeeeee'

    # Spans keep cola.color.text and the colors derived from add and remove.
    assert foreground(styles.added_inserted_format) == '#111111'
    for name, color in DERIVED_SPAN_COLORS.items():
        assert background(getattr(styles, name)) == color, name


def test_span_overrides(app_context, qapp):
    """Each span key overrides its own span color"""
    set_colors(
        app_context,
        addspan='#010101',
        removespan='#020202',
        preservednewspan='#030303',
        preservedoldspan='#040404',
        replacednewspan='#050505',
        replacedoldspan='#060606',
    )
    styles = make_highlighter(app_context).intraline_styles

    assert background(styles.added_inserted_format) == '#010101'
    assert background(styles.removed_deleted_format) == '#020202'
    assert background(styles.added_unchanged_format) == '#030303'
    assert background(styles.removed_unchanged_format) == '#040404'
    assert background(styles.added_replaced_format) == '#050505'
    assert background(styles.removed_replaced_format) == '#060606'


def test_one_span_override_leaves_the_others_derived(app_context, qapp):
    """Setting addspan does not change the derived replaced color"""
    set_colors(app_context, add='#22aa22', remove='#aa2222')
    default_styles = make_highlighter(app_context).intraline_styles

    set_colors(app_context, addspan='#010101')
    styles = make_highlighter(app_context).intraline_styles

    assert background(styles.added_inserted_format) == '#010101'
    assert background(styles.added_replaced_format) == background(
        default_styles.added_replaced_format
    )
    assert background(styles.added_unchanged_format) == background(
        default_styles.added_unchanged_format
    )


def test_boolean_value_keeps_the_default_color(app_context, qapp):
    """addline=true is not a color, so the add color is kept"""
    set_colors(app_context, add='#22aa22', addline='true')
    highlighter = make_highlighter(app_context)
    assert background(highlighter.diff_add_fmt) == '#22aa22'


def test_refresh_palette_rereads_the_overrides(app_context, qapp):
    """Changed keys take effect when the palette is refreshed"""
    highlighter = make_highlighter(app_context)
    set_colors(app_context, addline='#003300', addspan='#010101')

    highlighter.refresh_palette(app_context)

    assert background(highlighter.diff_add_fmt) == '#003300'
    assert background(highlighter.intraline_styles.added_inserted_format) == '#010101'


def test_trailing_whitespace_color(app_context, qapp):
    """trailingwhitespace sets the warning background"""
    set_colors(app_context, trailingwhitespace='#ff8800')
    highlighter = make_highlighter(app_context)
    assert background(highlighter.bad_whitespace_fmt) == '#ff8800'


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
    set_colors(app_context, trailingwhitespace='#ff8800')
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
