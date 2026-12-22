from __future__ import annotations
import os
import re
import time
from functools import partial
from typing import TYPE_CHECKING

from qtpy import QtCore
from qtpy import QtGui
from qtpy import QtSvg
from qtpy import QtWidgets
from qtpy.QtCore import Qt
from qtpy.QtCore import Signal

from .. import actions
from .. import cmd
from .. import cmds
from .. import core
from .. import diffparse
from .. import fields
from .. import gitcmds
from .. import gravatar
from .. import hotkeys
from .. import icons
from .. import intraline_diff
from .. import qtutils
from .. import utils
from ..editpatch import edit_patch
from ..i18n import N_
from ..interaction import Interaction
from ..models import main
from ..models import prefs
from ..qtutils import get
from . import defs
from . import diff_intraline
from . import imageview
from . import standard
from .text import PlainTextLabel
from .text import TextDecorator
from .text import TextSearchWidget
from .text import VimHintedPlainTextEdit
from .text import label_selection_timer

if TYPE_CHECKING:
    from ..app import ApplicationContext

ENABLE_INTRALINE_DIFF = True


class DiffSyntaxHighlighter(QtGui.QSyntaxHighlighter):
    """Implements the diff syntax highlighting"""

    INITIAL_STATE = -1
    DEFAULT_STATE = 0
    DIFFSTAT_STATE = 1
    DIFF_FILE_HEADER_STATE = 2
    DIFF_STATE = 3
    SUBMODULE_STATE = 4
    END_STATE = 5

    DIFF_FILE_HEADER_START_RGX = re.compile(r'diff --git a/.* b/.*')
    DIFF_HUNK_HEADER_RGX = re.compile(
        r'(?:@@ -[0-9,]+ \+[0-9,]+ @@)|(?:@@@ (?:-[0-9,]+ ){2}\+[0-9,]+ @@@)'
    )
    BAD_WHITESPACE_RGX = re.compile(r'\s+$')

    def __init__(self, context, doc, whitespace=True, is_commit=False) -> None:
        QtGui.QSyntaxHighlighter.__init__(self, doc)
        self.whitespace = whitespace
        self.enabled = True
        self.is_commit = is_commit

        # block_number -> per-line intra-line spans
        self._intraline_spans: intraline_diff.SpansByLineIndex = {}

        self._configure_colors(context, qtutils.current_palette())
        self.setCurrentBlockState(self.INITIAL_STATE)

    def _configure_colors(self, context, palette) -> None:
        QPalette = QtGui.QPalette
        cfg = context.cfg
        disabled = palette.color(QPalette.Disabled, QPalette.Text)
        header = qtutils.rgb_hex(disabled)

        dark = palette.color(QPalette.Base).lightnessF() < 0.5

        self.color_text = qtutils.rgb_triple(cfg.color('text', '030303'))
        self.color_add = qtutils.rgb_triple(
            cfg.color('add', '77aa77' if dark else 'd2ffe4')
        )
        self.color_remove = qtutils.rgb_triple(
            cfg.color('remove', 'aa7777' if dark else 'fee0e4')
        )
        self.color_header = qtutils.rgb_triple(cfg.color('header', header))

        self.diff_header_fmt = qtutils.make_format(foreground=self.color_header)
        self.bold_diff_header_fmt = qtutils.make_format(
            foreground=self.color_header, bold=True
        )

        # Optional overrides. Unset keys keep the colors derived from
        # cola.color.text, cola.color.add and cola.color.remove.
        def span_override(key):
            value = cfg.optional_color(key)
            return None if value is None else qtutils.rgb_triple(value)

        def override(key, default):
            color = span_override(key)
            return default if color is None else color

        # The whole-line colors only affect the base added and removed line formats.
        # Intra-line spans keep cola.color.text and the colors derived from
        # cola.color.add and cola.color.remove.
        wholeline_text = override('wholelinetext', self.color_text)
        self.diff_add_fmt = qtutils.make_format(
            foreground=wholeline_text,
            background=override('addline', self.color_add),
        )
        self.diff_remove_fmt = qtutils.make_format(
            foreground=wholeline_text,
            background=override('removeline', self.color_remove),
        )
        self.bad_whitespace_fmt = qtutils.make_format(
            background=override('trailingwhitespace', QtGui.QColor(Qt.red))
        )

        # for intra-line diff style
        self.intraline_styles: diff_intraline.IntralineStyleSet = (
            diff_intraline.IntralineStyleSet.from_base_colors(
                text_foreground=self.color_text,
                added_line_background=self.color_add,
                removed_line_background=self.color_remove,
                inserted_background=span_override('addspan'),
                deleted_background=span_override('removespan'),
                added_unchanged_background=span_override('preservednewspan'),
                removed_unchanged_background=span_override('preservedoldspan'),
                added_replaced_background=span_override('replacednewspan'),
                removed_replaced_background=span_override('replacedoldspan'),
            )
        )

    def refresh_palette(self, context) -> None:
        """Update syntax colors to match the current application palette."""
        self._configure_colors(context, qtutils.current_palette())
        self.rehighlight()

    def set_intraline_spans(self, spans):
        """Set the per-line spans used for intra-line diff highlighting."""
        self._intraline_spans = spans or {}
        self.rehighlight()

    def set_enabled(self, enabled):
        self.enabled = enabled

    def highlightBlock(self, text):
        """Highlight the current text block"""
        if not self.enabled or not text:
            return
        formats = []
        state = self.get_next_state(text)
        if state == self.DIFFSTAT_STATE:
            state, formats = self.get_formats_for_diffstat(state, text)
        elif state == self.DIFF_FILE_HEADER_STATE:
            state, formats = self.get_formats_for_diff_header(state, text)
        elif state == self.DIFF_STATE:
            state, formats = self.get_formats_for_diff_text(state, text)

        for start, end, fmt in formats:
            self.setFormat(start, end, fmt)

        self.setCurrentBlockState(state)

    def get_next_state(self, text):
        """Transition to the next state based on the input text"""
        state = self.previousBlockState()
        if state == DiffSyntaxHighlighter.INITIAL_STATE:
            if text.startswith('Submodule '):
                state = DiffSyntaxHighlighter.SUBMODULE_STATE
            elif text.startswith('diff --git '):
                state = DiffSyntaxHighlighter.DIFFSTAT_STATE
            elif self.is_commit:
                state = DiffSyntaxHighlighter.DEFAULT_STATE
            else:
                state = DiffSyntaxHighlighter.DIFFSTAT_STATE

        return state

    def get_formats_for_diffstat(self, state, text):
        """Returns (state, [(start, end, fmt), ...]) for highlighting diffstat text"""
        formats = []
        if self.DIFF_FILE_HEADER_START_RGX.match(text):
            state = self.DIFF_FILE_HEADER_STATE
            end = len(text)
            fmt = self.diff_header_fmt
            formats.append((0, end, fmt))
        elif self.DIFF_HUNK_HEADER_RGX.match(text):
            state = self.DIFF_STATE
            end = len(text)
            fmt = self.bold_diff_header_fmt
            formats.append((0, end, fmt))
        elif '|' in text:
            offset = text.index('|')
            formats.append((0, offset, self.bold_diff_header_fmt))
            formats.append((offset, len(text) - offset, self.diff_header_fmt))
        else:
            formats.append((0, len(text), self.diff_header_fmt))

        return state, formats

    def get_formats_for_diff_header(self, state, text):
        """Returns (state, [(start, end, fmt), ...]) for highlighting diff headers"""
        formats = []
        if self.DIFF_HUNK_HEADER_RGX.match(text):
            state = self.DIFF_STATE
            formats.append((0, len(text), self.bold_diff_header_fmt))
        else:
            formats.append((0, len(text), self.diff_header_fmt))

        return state, formats

    def get_formats_for_diff_text(
        self, state: int, text: str
    ) -> tuple[int, list[tuple[int, int, QtGui.QTextCharFormat]]]:
        """Return (state, [(start, length, fmt), ...]) for highlighting diff text.

        Format order:
        - base diff background
        - intra-line highlight spans
        - bad whitespace highlight, last so that it stays visible
        """
        formats: list[tuple[int, int, QtGui.QTextCharFormat]] = []

        # Qt text positions need UTF-16 indexes, so conversion is required.
        # cf. qtutils.qt_index_from_codepoint()
        len_qt = qtutils.qt_index_from_codepoint(text, len(text))

        if self.DIFF_FILE_HEADER_START_RGX.match(text):
            state = self.DIFF_FILE_HEADER_STATE
            formats.append((0, len_qt, self.diff_header_fmt))

        elif self.DIFF_HUNK_HEADER_RGX.match(text):
            formats.append((0, len_qt, self.bold_diff_header_fmt))

        elif text.startswith('-'):
            if text == '-- ':
                state = self.END_STATE
            else:
                formats.append((0, len_qt, self.diff_remove_fmt))

        elif text.startswith('+'):
            formats.append((0, len_qt, self.diff_add_fmt))

        # Apply intra-line highlights after the base add/remove backgrounds.
        block_number = self.currentBlock().blockNumber()
        diff_intraline.append_intraline_highlight_formats(
            formats,
            block_number,
            text,
            self.intraline_styles,
            self._intraline_spans.get(block_number),
        )

        # Apply the trailing whitespace warning last so that an intra-line
        # highlight cannot cover it.
        if self.whitespace and text.startswith('+'):
            match = self.BAD_WHITESPACE_RGX.search(text)
            if match is not None:
                start_qt = qtutils.qt_index_from_codepoint(text, match.start())
                formats.append((start_qt, len_qt - start_qt, self.bad_whitespace_fmt))

        return state, formats


class DiffTextEdit(VimHintedPlainTextEdit):
    """A textedit for interacting with diff text"""

    def __init__(
        self,
        context,
        parent,
        is_commit=False,
        whitespace=True,
        numbers=False,
        numbers_visible=False,
    ) -> None:
        super().__init__(context, '', parent=parent)
        # Diff/patch syntax highlighter
        self.max_diff_size = 0
        self.highlighter = DiffSyntaxHighlighter(
            context, self.document(), is_commit=is_commit, whitespace=whitespace
        )
        # Intra-line diff preset.
        self._intraline_diff_preset: str = (
            diff_intraline.INTRALINE_DIFF_PRESET_DEFAULT_ID
        )
        self._intraline_diff_timing = False

        self._current_diff_text: str = ''

        self.diff_lines = diffparse.DiffLines()
        if numbers:
            self.numbers = DiffLineNumbers(context, self, diff_lines=self.diff_lines)
            if not numbers_visible:
                self.numbers.hide()
        else:
            self.numbers = None
        self.scrollvalue = None

        self.copy_diff_action = qtutils.add_action_with_icon(
            self,
            icons.copy(),
            N_('Copy Diff'),
            self.copy_diff,
            hotkeys.COPY_DIFF,
        )
        self.copy_diff_action.setEnabled(False)
        self.menu_actions.append(self.copy_diff_action)
        self.cursorPositionChanged.connect(self._cursor_changed)
        self.selectionChanged.connect(self._selection_changed)
        self.mouse_zoomed.connect(self.update_block_cursor)

    def refresh_appearance(self) -> None:
        """Update palette-derived colors after a system appearance change."""
        self.highlighter.refresh_palette(self.context)

    def changeEvent(self, event):
        if event.type() == QtCore.QEvent.PaletteChange:
            self.refresh_appearance()
        super().changeEvent(event)

    def setFont(self, font):
        """Override setFont() so that we can use a custom "block" cursor"""
        super().setFont(font)
        self.update_block_cursor(font=font)

    def update_block_cursor(self, font=None):
        """Update the block cusor width"""
        self._update_block_cursor(self.context, font=font)

    def _update_block_cursor(self, context, font=None):
        """Update the block cusor width"""
        if not prefs.block_cursor(context):
            return
        if font is None:
            font = self.font()
        width = qtutils.text_width(font, 'M')
        self.setCursorWidth(width)

    def _cursor_changed(self):
        """Update the line number display when the cursor changes"""
        line_number = max(0, self.textCursor().blockNumber())
        if self.numbers is not None:
            self.numbers.set_highlighted(line_number)

    def _selection_changed(self):
        """Respond to selection changes"""
        selected = bool(self.selected_text())
        self.copy_diff_action.setEnabled(selected)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.numbers:
            self.numbers.refresh_size()

    def save_scrollbar(self):
        """Save the scrollbar value, but only on the first call"""
        if self.scrollvalue is None:
            scrollbar = self.verticalScrollBar()
            if scrollbar:
                scrollvalue = get(scrollbar)
            else:
                scrollvalue = None
            self.scrollvalue = scrollvalue

    def restore_scrollbar(self):
        """Restore the scrollbar and clear state"""
        scrollbar = self.verticalScrollBar()
        scrollvalue = self.scrollvalue
        if scrollbar and scrollvalue is not None:
            scrollbar.setValue(scrollvalue)
        self.scrollvalue = None

    def set_diff(self, diff):
        """Set the diff text and restore the scrollbar position post-update"""
        diff = diff.rstrip('\n')  # diffs include two empty newlines
        diff = _truncate_diff(diff, self.max_diff_size)

        self.save_scrollbar()

        lines = self.diff_lines.parse(diff)
        if self.numbers:
            # The diff_lines parser is shared with self.numbers and updated above.
            self.numbers.set_diff(diff, lines=lines)

        self.set_value(diff)
        self._current_diff_text = diff
        self.update_intraline_diff_spans()

        self.restore_scrollbar()

    # vvv inline-diff highlight begin vvv
    def update_intraline_diff_spans(self) -> None:
        """(Re)compute and apply intra-line spans for the current diff text."""
        if not self._should_enable_intraline_diff():
            self.highlighter.set_intraline_spans({})
            return

        diff_text = self._current_diff_text
        intraline_cfg = self._build_intraline_diff_config()
        if intraline_cfg is None:
            self.highlighter.set_intraline_spans({})
            return

        intraline_spans, compute_ms, result = self._try_compute_intraline_spans(
            diff_text,
            intraline_cfg,
        )
        self._log_intraline_diff_compute_result(diff_text, compute_ms, result)
        self.highlighter.set_intraline_spans(intraline_spans)

    def _should_enable_intraline_diff(self) -> bool:
        """Return True when intra-line diff highlighting should be computed."""
        return (
            ENABLE_INTRALINE_DIFF
            and self._intraline_diff_preset != 'line_only'
            and bool(self._current_diff_text)
        )

    def _build_intraline_diff_config(
        self,
    ) -> intraline_diff.IntralineDiffConfig | None:
        """Build the intra-line diff config for the current preset."""
        preset_item = diff_intraline.intraline_diff_preset_item(
            self._intraline_diff_preset
        )
        if preset_item is None:
            return None

        line_pairing_strategy = preset_item.line_pairing_strategy
        granularity = preset_item.granularity
        if line_pairing_strategy is None or granularity is None:
            return None

        return intraline_diff.IntralineDiffConfig(
            line_pairing_strategy=line_pairing_strategy,
            granularity=granularity,
        )

    def _log_intraline_diff_compute_result(self, diff_text, compute_ms, result):
        """Log intra-line diff compute output details."""
        if result is None or not self._intraline_diff_timing:
            return

        diff_lines = diff_text.count('\n') + 1
        Interaction.log(
            '[intraline-diff] perf compute=%.3f (diff_len=%d lines=%d state=%s)'
            % (
                compute_ms,
                len(diff_text),
                diff_lines,
                result.state.value,
            )
        )

    def _try_compute_intraline_spans(
        self,
        diff_text: str,
        intraline_cfg: intraline_diff.IntralineDiffConfig,
    ) -> tuple[
        intraline_diff.SpansByLineIndex,
        float,
        intraline_diff.IntralineDiffResult | None,
    ]:
        """Try to compute intra-line spans and return output details."""
        intraline_spans = {}
        result = None
        start = time.perf_counter()
        try:
            result = intraline_diff.compute_intraline_diff_spans(
                diff_text,
                config=intraline_cfg,
            )
            intraline_spans = result.spans
        # ruff: disable[BLE001]
        except Exception:
            intraline_spans = {}
        compute_ms = (time.perf_counter() - start) * 1000
        return intraline_spans, compute_ms, result

    # ^^^ inline-diff highlight end ^^^

    def set_intraline_diff_preset(self, preset_id: str, update: bool = False) -> None:
        """(DiffTextEdit) Store the editor preset and recompute inline diffs."""
        self._intraline_diff_preset = diff_intraline.sanitize_intraline_diff_preset_id(
            preset_id
        )
        if update and getattr(self, 'options', None) is not None:
            self.options.set_intraline_diff_preset(
                self._intraline_diff_preset, update=True
            )
        self.update_intraline_diff_spans()

    def set_intraline_diff_timing(self, enabled, update=False):
        """Store the intra-line diff timing option."""
        self._intraline_diff_timing = enabled
        if update and hasattr(self, 'options') and self.options is not None:
            with qtutils.BlockSignals(self.options.intraline_diff_timing):
                self.options.intraline_diff_timing.setChecked(enabled)

    def selected_diff_stripped(self):
        """Return the selected diff stripped of any diff characters"""
        sep, selection = self.selected_text_lines()
        return sep.join(_strip_diff(line) for line in selection)

    def copy_diff(self):
        """Copy the selected diff text stripped of any diff prefix characters"""
        text = self.selected_diff_stripped()
        qtutils.set_clipboard(text)

    def selected_lines(self):
        """Return selected lines"""
        cursor = self.textCursor()
        selection_start = cursor.selectionStart()
        selection_end = max(selection_start, cursor.selectionEnd() - 1)

        first_line_idx = -1
        last_line_idx = -1
        line_idx = 0
        line_start = 0

        for line_idx, line in enumerate(get(self, default='').splitlines()):
            line_end = line_start + len(line)
            if line_start <= selection_start <= line_end:
                first_line_idx = line_idx
            if line_start <= selection_end <= line_end:
                last_line_idx = line_idx
                break
            line_start = line_end + 1

        if first_line_idx == -1:
            first_line_idx = line_idx

        if last_line_idx == -1:
            last_line_idx = line_idx

        return first_line_idx, last_line_idx

    def selected_text_lines(self):
        """Return selected lines and the CRLF / LF separator"""
        first_line_idx, last_line_idx = self.selected_lines()
        text = get(self, default='')
        sep = _get_sep(text)
        lines = []
        for line_idx, line in enumerate(text.split(sep)):
            if first_line_idx <= line_idx <= last_line_idx:
                lines.append(line)
        return sep, lines


def _get_sep(text):
    """Return either CRLF or LF based on the content"""
    if '\r\n' in text:
        sep = '\r\n'
    else:
        sep = '\n'
    return sep


def _strip_diff(value):
    """Remove +/-/<space> from a selection"""
    if value.startswith(('+', '-', ' ')):
        return value[1:]
    return value


def _truncate_diff(value, size):
    """Truncate the diff to the specified number of megabytes"""
    if size == 0:  # Unlimited
        return value

    # Technically size represents the number of unicode tokens not bytes, but it's good
    # enough given that usually we're dealing with utf-8 text.
    count = size * 1024 * 1024
    if len(value) <= count:
        return value

    # Find the last newline starting from size so that the last line is a full, complete
    # line rather than an invalid truncated invalid diff value.
    newline = value.rfind('\n', 0, count)
    if newline == -1:
        return value[:count]

    return value[:newline]


class DiffLineNumbers(TextDecorator):
    """The diff viewer's line number display"""

    def __init__(self, context, parent, diff_lines=None):
        TextDecorator.__init__(self, parent)
        self.highlight_line = -1
        self.lines = None
        self.parser = diff_lines or diffparse.DiffLines()
        self.formatter = diffparse.FormatDigits()

        font = qtutils.diff_font(context)
        self.setFont(font)
        self._char_width = qtutils.text_width(font, 'M')

        self.refresh_palette()

    def refresh_palette(self) -> None:
        """Update line number colors to match the current palette."""
        QPalette = QtGui.QPalette
        palette = self.palette()
        self._base = palette.color(QtGui.QPalette.Base)
        self._highlight = palette.color(QPalette.Highlight)
        self._highlight.setAlphaF(0.3)
        self._highlight_text = palette.color(QPalette.HighlightedText)
        self._window = palette.color(QPalette.Window)
        self._disabled = palette.color(QPalette.Disabled, QPalette.Text)
        self.update()

    def changeEvent(self, event):
        if event.type() == QtCore.QEvent.PaletteChange:
            self.refresh_palette()
        super().changeEvent(event)

    def set_diff(self, diff, lines=None):
        """Update to a new diff display"""
        if lines is None:
            lines = self.parser.parse(diff)
        self.lines = lines
        self.formatter.set_digits(self.parser.digits())

    def width_hint(self):
        if not self.isVisible():
            return 0
        parser = self.parser

        if parser.merge:
            columns = 3
            extra = 3  # one space in-between, one space after
        else:
            columns = 2
            extra = 2  # one space in-between, one space after

        digits = parser.digits() * columns

        return defs.margin + (self._char_width * (digits + extra))

    def set_highlighted(self, line_number):
        """Set the line to highlight"""
        self.highlight_line = line_number

    def current_line(self):
        lines = self.lines
        if lines and self.highlight_line >= 0:
            # Find the next valid line
            for i in range(self.highlight_line, len(lines)):
                # take the "new" line number: last value in tuple
                line_number = lines[i][-1]
                if line_number > 0:
                    return line_number

            # Find the previous valid line
            for i in range(self.highlight_line - 1, -1, -1):
                # take the "new" line number: last value in tuple
                if i < len(lines):
                    line_number = lines[i][-1]
                    if line_number > 0:
                        return line_number
        return None

    def paintEvent(self, event):
        """Paint the line number"""
        if not self.lines:
            return

        painter = QtGui.QPainter(self)
        painter.fillRect(event.rect(), self._base)

        editor = self.editor
        content_offset = editor.contentOffset()
        block = editor.firstVisibleBlock()
        width = self.width()
        text_width = width - (defs.margin * 2)
        text_flags = Qt.AlignRight | Qt.AlignVCenter
        event_rect_bottom = event.rect().bottom()

        highlight_line = self.highlight_line
        highlight = self._highlight
        highlight_text = self._highlight_text
        disabled = self._disabled

        fmt = self.formatter
        lines = self.lines
        num_lines = len(lines)

        while block.isValid():
            block_number = block.blockNumber()
            if block_number >= num_lines:
                break
            block_geom = editor.blockBoundingGeometry(block)
            rect = block_geom.translated(content_offset).toRect()
            if not block.isVisible() or rect.top() >= event_rect_bottom:
                break

            if block_number == highlight_line:
                painter.fillRect(rect.x(), rect.y(), width, rect.height(), highlight)
                painter.setPen(highlight_text)
            else:
                painter.setPen(disabled)

            line = lines[block_number]
            if len(line) == 2:
                a, b = line
                text = fmt.value(a, b)
            elif len(line) == 3:
                old, base, new = line
                text = fmt.merge_value(old, base, new)

            painter.drawText(
                rect.x(),
                rect.y(),
                text_width,
                rect.height(),
                text_flags,
                text,
            )

            block = block.next()


class Viewer(QtWidgets.QFrame):
    """Text and image diff viewers"""

    INDEX_TEXT = 0
    INDEX_IMAGE = 1

    def __init__(self, context, parent=None):
        super().__init__(parent)

        self.context = context
        self.model = model = context.model
        self.images = []
        self.pixmaps = []
        self.sources = []
        italic_font = self.font()
        italic_font.setItalic(True)

        self.filename = PlainTextLabel(parent=self)
        self.filename.setAlignment(Qt.AlignVCenter | Qt.AlignLeft)
        self.filename.setFont(italic_font)
        self.filename.elide()
        self.options = options = Options(self, filename=self.filename)

        diffstat_font = self.font()
        diffstat_font.setPointSize(diffstat_font.pointSize() - 1)
        self.diffstat = PlainTextLabel(parent=self)
        self.diffstat.setAlignment(Qt.AlignVCenter | Qt.AlignRight)
        self.diffstat.setFont(diffstat_font)

        self.text = DiffEditor(context, options, self)
        self.image = imageview.ImageView(parent=self)
        self.image.setFocusPolicy(Qt.NoFocus)

        self.search_widget = TextSearchWidget(self.text, self)
        self.search_widget.hide()
        self._drag_has_patches = False

        self.setAcceptDrops(True)
        self.setFocusProxy(self.text)

        stack = self.stack = QtWidgets.QStackedWidget(self)
        stack.addWidget(self.text)
        stack.addWidget(self.image)

        self.main_layout = qtutils.vbox(
            defs.no_margin,
            defs.no_spacing,
            self.stack,
            self.search_widget,
        )
        self.setLayout(self.main_layout)

        # Observe images
        model.images_changed.connect(self.set_images, type=Qt.QueuedConnection)

        # Observe the diff type
        model.diff_type_changed.connect(self.set_diff_type, type=Qt.QueuedConnection)

        # Observe the file type
        model.file_type_changed.connect(self.set_file_type, type=Qt.QueuedConnection)

        # Observe the diff text
        model.diff_text_updated.connect(self.set_diff, type=Qt.QueuedConnection)
        # Observe the diff loading state
        self.context.notifier.listen(
            cmds.Messages.DIFF_LOADING, self.set_loading_message
        )

        # Observe the image mode combo box
        options.image_mode.currentIndexChanged.connect(lambda _: self.render())
        options.zoom_mode.currentIndexChanged.connect(lambda _: self.render())

        self.set_intraline_diff_preset(options.intraline_diff_preset())
        self.set_intraline_diff_timing(options.intraline_diff_timing.isChecked())

        self.search_action = qtutils.add_action(
            self,
            N_('Search in Diff'),
            self.show_search_diff,
            hotkeys.SEARCH,
        )

    def set_loading_message(self):
        """Display an indicator that a diff is loading in the background"""
        # The diffstat will be replaced with the real diffstat on load.
        self.diffstat.set_text(N_('Loading...'))

    def dragEnterEvent(self, event):
        """Accepts drops if the mimedata contains patches"""
        super().dragEnterEvent(event)
        patches = get_patches_from_mimedata(self.context, event.mimeData())
        if patches:
            event.acceptProposedAction()
            self._drag_has_patches = True

    def dragLeaveEvent(self, event):
        """End the drag+drop interaction"""
        super().dragLeaveEvent(event)
        if self._drag_has_patches:
            event.accept()
        else:
            event.ignore()
        self._drag_has_patches = False

    def dropEvent(self, event):
        """Apply patches when dropped onto the widget"""
        if not self._drag_has_patches:
            event.ignore()
            return
        event.setDropAction(Qt.CopyAction)
        super().dropEvent(event)
        self._drag_has_patches = False

        patches = get_patches_from_mimedata(self.context, event.mimeData())
        if patches:
            apply_patches(self.context, patches=patches)

        event.accept()  # must be called after dropEvent()

    def show_search_diff(self):
        """Show a dialog for searching diffs"""
        # The diff search is only active in text mode.
        if self.stack.currentIndex() != self.INDEX_TEXT:
            return
        if not self.search_widget.isVisible():
            self.search_widget.show()
        self.search_widget.setFocus()

    def export_state(self, state):
        state[
            fields.SHOW_DIFF_LINE_NUMBERS
        ] = self.options.show_line_numbers.isChecked()
        state['show_diff_filenames'] = self.options.show_filenames.isChecked()
        state['image_diff_mode'] = self.options.image_mode.currentIndex()
        state['image_zoom_mode'] = self.options.zoom_mode.currentIndex()
        state['word_wrap'] = self.options.enable_word_wrapping.isChecked()
        state['max_diff_size'] = self.options.max_diff_spinbox.value()
        state['intraline_diff_preset'] = self.options.intraline_diff_preset()
        state['intraline_diff_timing'] = self.options.intraline_diff_timing.isChecked()
        return state

    def apply_state(self, state):
        diff_numbers = bool(state.get(fields.SHOW_DIFF_LINE_NUMBERS, False))
        self.set_line_numbers(diff_numbers, update=True)

        show_filenames = bool(state.get('show_diff_filenames', True))
        self.set_show_filenames(show_filenames, update=True)

        image_mode = utils.asint(state.get('image_diff_mode', 0))
        self.options.image_mode.set_index(image_mode)

        zoom_mode = utils.asint(state.get('image_zoom_mode', 0))
        self.options.zoom_mode.set_index(zoom_mode)

        word_wrap = bool(state.get('word_wrap', True))
        self.set_word_wrapping(word_wrap, update=True)

        max_diff_size = state.get('max_diff_size', 1)
        self.text.max_diff_size = max_diff_size
        self.options.max_diff_spinbox.set_value(max_diff_size)

        intraline_diff_preset = state.get(
            'intraline_diff_preset', diff_intraline.INTRALINE_DIFF_PRESET_DEFAULT_ID
        )
        self.set_intraline_diff_preset(intraline_diff_preset, update=True)

        intraline_diff_timing = bool(state.get('intraline_diff_timing', False))
        self.set_intraline_diff_timing(intraline_diff_timing, update=True)
        return True

    def set_intraline_diff_preset(self, preset_id, update=False):
        """(Viewer) Forward the selected text diff preset to the editor."""
        # only the text editor
        if hasattr(self, 'text') and self.text is not None:
            self.text.set_intraline_diff_preset(preset_id, update=update)

    def set_intraline_diff_timing(self, enabled, update=False):
        """(Viewer) Forward the intra-line diff timing option to the editor."""
        if hasattr(self, 'text') and self.text is not None:
            self.text.set_intraline_diff_timing(enabled, update=update)

    def set_diff(self, diff):
        """Update the diffstat display in reponse to the new diff"""
        filename = self.context.selection.filename()
        if filename:
            removals = self.text.diff_lines.removals.count
            additions = self.text.diff_lines.additions.count
            diffstat = f'-{removals}  +{additions}'
        else:
            diffstat = ''
        self.diffstat.set_text(diffstat)

    def set_diff_type(self, diff_type):
        """Manage the image and text diff views when selection changes"""
        # The "diff type" is whether the diff viewer is displaying an image.
        self.options.set_diff_type(diff_type)
        if diff_type == main.Types.IMAGE:
            self.stack.setCurrentWidget(self.image)
            self.search_widget.hide()
            self.render()
        else:
            self.stack.setCurrentWidget(self.text)

            # Workaround: when switching between text and images, Qt does not properly
            # render the text when switching back to the text widget. The line numbers
            # display must be enabled in order to trigger the bug.
            #
            # The symptoms are that the text is shifted to the left -- the same width as
            # the line numbers display itself, and the left side of the text is cutoff
            # by the numbers display that renders over it. The left side of the text is
            # cutoff by the numbers display, basically, instead of the text being
            # correctly shifted to the right so that they render side-by-side.
            #
            # The text fixes itself as soon as the widget is given focus, which causes
            # the cursor to be made visible, but we do not want to steal focus away from
            # whichever widget the user is using.
            #
            # A workaround tested on Debian/testing with Qt/6.10.2 QtPy/2.4.2
            # PyQt6/6.11.0 is to update the text cursor.
            text_length = len(self.text.value())
            if text_length > 1:
                cursor = self.text.textCursor()
                position = cursor.position()
                # If we are before the end then reset the position by temporarily
                # incrementing the position. If we are at the end then we'll temporarily
                # decrement the cursor's position.
                if position < text_length - 1:
                    offset = 1
                else:
                    offset = -1
                # Here's the hacky workaround. Ideally, we shouldn't need these two
                # setTextCursor() calls.
                tmp_cursor = self.text.textCursor()
                tmp_cursor.setPosition(position + offset)
                self.text.setTextCursor(tmp_cursor)
                self.text.setTextCursor(cursor)

    def set_file_type(self, file_type):
        """Manage the diff options when the file type changes"""
        # The "file type" is whether the file itself is an image.
        self.options.set_file_type(file_type)

    def enable_filename_tracking(self):
        """Enable displaying the currently selected filename"""
        self.context.selection.selection_changed.connect(
            self.update_filename, type=Qt.QueuedConnection
        )

    def update_filename(self):
        """Update the filename display when the selection changes"""
        filename = self.context.selection.filename()
        self.filename.set_text(filename or '')

    def update_options(self):
        """Emit a signal indicating that options have changed"""
        self.text.update_options()
        show_filenames = get(self.options.show_filenames)
        self.set_show_filenames(show_filenames)

    def set_show_filenames(self, enabled, update=False):
        """Enable/disable displaying the selected filename"""
        self.filename.setVisible(enabled)
        self.diffstat.setVisible(enabled)
        if update:
            with qtutils.BlockSignals(self.options.show_filenames):
                self.options.show_filenames.setChecked(enabled)

    def set_line_numbers(self, enabled, update=False):
        """Enable/disable line numbers in the text widget"""
        self.text.set_line_numbers(enabled, update=update)

    def set_word_wrapping(self, enabled, update=False):
        """Enable/disable word wrapping in the text widget"""
        self.text.set_word_wrapping(enabled, update=update)

    def reset(self):
        self.image.pixmap = QtGui.QPixmap()
        self.cleanup()

    def cleanup(self):
        for image, unlink in self.images:
            if unlink and self.context.ops.exists(image):
                self.context.ops.unlink(image)
        self.images = []

    def set_images(self, images):
        self.images = images
        self.pixmaps = []
        self.sources = []
        if not images:
            self.reset()
            return False

        # In order to comp, we first have to load all the images. SVGs are kept
        # as renderers so they can be re-rasterised crisply at display size.
        sources = [load_image_source(image[0]) for image in images]
        sources = [source for source in sources if source is not None]
        if not sources:
            self.reset()
            return False

        self.sources = sources
        self.pixmaps = [
            source for source in sources if isinstance(source, QtGui.QPixmap)
        ]
        self.render()
        self.cleanup()
        return True

    def render(self):
        # Update images
        mode = self.options.image_mode.currentIndex()
        if self.sources and any(is_svg_source(source) for source in self.sources):
            # Vector sources: hand the view a re-rasterising callback so the
            # image stays sharp at any zoom level or device-pixel-ratio.
            sources = self.sources
            logical = comp_logical_size(sources, mode)
            self.image.set_image_source(
                lambda scale: render_comp_image(sources, mode, scale), logical
            )
        elif self.pixmaps:
            if mode == self.options.SIDE_BY_SIDE:
                image = self.render_side_by_side()
            elif mode == self.options.DIFF:
                image = self.render_diff()
            elif mode == self.options.XOR:
                image = self.render_xor()
            elif mode == self.options.PIXEL_XOR:
                image = self.render_pixel_xor()
            else:
                image = self.render_side_by_side()
            self.image.pixmap = image
        else:
            self.image.pixmap = QtGui.QPixmap()

        # Apply zoom
        zoom_mode = self.options.zoom_mode.currentIndex()
        zoom_factor = self.options.zoom_factors[zoom_mode][1]
        if zoom_factor > 0.0:
            self.image.resetTransform()
            self.image.scale(zoom_factor, zoom_factor)
            poly = self.image.mapToScene(self.image.viewport().rect())
            self.image.last_scene_roi = poly.boundingRect()
        # Re-rasterise any vector source at the resulting fixed-zoom scale.
        self.image.update_render_resolution()

    def render_side_by_side(self):
        # Side-by-side lineup comp
        pixmaps = self.pixmaps
        width = sum(pixmap.width() for pixmap in pixmaps)
        height = max(pixmap.height() for pixmap in pixmaps)
        image = create_image(width, height)

        # Paint each pixmap
        painter = create_painter(image)
        x = 0
        for pixmap in pixmaps:
            painter.drawPixmap(x, 0, pixmap)
            x += pixmap.width()
        painter.end()

        return image

    def render_comp(self, comp_mode):
        # Get the max size to use as the render canvas
        pixmaps = self.pixmaps
        if len(pixmaps) == 1:
            return pixmaps[0]

        width = max(pixmap.width() for pixmap in pixmaps)
        height = max(pixmap.height() for pixmap in pixmaps)
        image = create_image(width, height)

        painter = create_painter(image)
        for pixmap in (pixmaps[0], pixmaps[-1]):
            x = (width - pixmap.width()) // 2
            y = (height - pixmap.height()) // 2
            painter.drawPixmap(x, y, pixmap)
            painter.setCompositionMode(comp_mode)
        painter.end()

        return image

    def render_diff(self):
        comp_mode = QtGui.QPainter.CompositionMode_Difference
        return self.render_comp(comp_mode)

    def render_xor(self):
        comp_mode = QtGui.QPainter.CompositionMode_Xor
        return self.render_comp(comp_mode)

    def render_pixel_xor(self):
        comp_mode = QtGui.QPainter.RasterOp_SourceXorDestination
        return self.render_comp(comp_mode)


def create_image(width, height):
    size = QtCore.QSize(width, height)
    image = QtGui.QImage(size, QtGui.QImage.Format_ARGB32_Premultiplied)
    image.fill(Qt.transparent)
    return image


def create_painter(image):
    painter = QtGui.QPainter(image)
    painter.fillRect(image.rect(), Qt.transparent)
    return painter


def _comp_mode(mode):
    """Map an Options mode index to its QPainter composition mode, or None."""
    return {
        Options.DIFF: QtGui.QPainter.CompositionMode_Difference,
        Options.XOR: QtGui.QPainter.CompositionMode_Xor,
        Options.PIXEL_XOR: QtGui.QPainter.RasterOp_SourceXorDestination,
    }.get(mode)


def load_image_source(path):
    """Load an image path as a re-rasterisable SVG renderer or a QPixmap.

    Returns a ``QtSvg.QSvgRenderer`` for valid SVGs, a non-null ``QPixmap`` for
    raster images, or ``None`` when the file cannot be loaded.
    """
    if imageview.looks_like_svg(path):
        renderer = QtSvg.QSvgRenderer(path)
        if renderer.isValid():
            return renderer
    pixmap = QtGui.QPixmap(path)
    if pixmap.isNull():
        return None
    return pixmap


def is_svg_source(source):
    return isinstance(source, QtSvg.QSvgRenderer)


def source_logical_size(source):
    """Return the logical size of an image source in device-independent pixels."""
    if is_svg_source(source):
        size = source.defaultSize()
        if size.isEmpty():
            size = source.viewBox().size()
        return size
    return source.size()


def comp_logical_size(sources, mode):
    """Logical size of the composited image for the given sources and mode."""
    sizes = [source_logical_size(source) for source in sources]
    if mode == Options.SIDE_BY_SIDE:
        width = sum(size.width() for size in sizes)
        height = max(size.height() for size in sizes)
    else:
        width = max(size.width() for size in sizes)
        height = max(size.height() for size in sizes)
    return QtCore.QSize(width, height)


def paint_source(painter, source, rect):
    """Paint a single image source into ``rect`` (a device-pixel QRectF)."""
    if is_svg_source(source):
        source.render(painter, rect)
    else:
        painter.drawPixmap(rect, source, QtCore.QRectF(source.rect()))


def render_comp_image(sources, mode, scale):
    """Composite ``sources`` at ``scale`` device pixels per logical unit.

    The returned pixmap carries a device-pixel-ratio of ``scale`` so it occupies
    the logical composited size while painting at higher resolution. SVGs are
    rasterised directly at the target size, so they stay crisp.
    """
    sizes = [source_logical_size(source) for source in sources]
    logical = comp_logical_size(sources, mode)
    image = create_image(
        max(1, round(logical.width() * scale)),
        max(1, round(logical.height() * scale)),
    )
    painter = create_painter(image)
    painter.setRenderHint(QtGui.QPainter.Antialiasing, True)
    painter.setRenderHint(QtGui.QPainter.SmoothPixmapTransform, True)

    if mode == Options.SIDE_BY_SIDE:
        x = 0.0
        for source, size in zip(sources, sizes):
            rect = QtCore.QRectF(
                x * scale, 0.0, size.width() * scale, size.height() * scale
            )
            paint_source(painter, source, rect)
            x += size.width()
    else:
        comp_mode = _comp_mode(mode)
        if len(sources) == 1:
            pairs = [(sources[0], sizes[0])]
        else:
            pairs = [(sources[0], sizes[0]), (sources[-1], sizes[-1])]
        for source, size in pairs:
            x = (logical.width() - size.width()) / 2.0
            y = (logical.height() - size.height()) / 2.0
            rect = QtCore.QRectF(
                x * scale, y * scale, size.width() * scale, size.height() * scale
            )
            paint_source(painter, source, rect)
            if comp_mode is not None:
                painter.setCompositionMode(comp_mode)
    painter.end()

    pixmap = QtGui.QPixmap.fromImage(image)
    pixmap.setDevicePixelRatio(scale)
    return pixmap


class Options(QtWidgets.QWidget):
    """Provide the options widget used by the editor

    Actions are registered on the parent widget.

    """

    # mode combobox indexes
    SIDE_BY_SIDE = 0
    DIFF = 1
    XOR = 2
    PIXEL_XOR = 3

    def __init__(self, parent, filename=None):
        super().__init__(parent)
        # Create widgets
        self.widget = parent
        self.filename = filename  # The filename plain text display.
        # Width of the leading gutter for the embedded menu rows below, sized so
        # their labels line up with the native checkable items' text. Read from
        # the active style rather than hardcoded so it tracks the platform --
        # macOS uses different padding/inset values than Fusion. Falls back to
        # the icon-size constant if the style reports 0.
        menu_icon_gutter = (
            self.style().pixelMetric(QtWidgets.QStyle.PM_SmallIconSize)
            or defs.default_icon
        )
        self.ignore_space_at_eol = self.add_option(
            N_('Ignore changes in whitespace at EOL')
        )
        self.ignore_space_change = self.add_option(
            N_('Ignore changes in amount of whitespace')
        )
        self.ignore_all_space = self.add_option(N_('Ignore all whitespace'))
        self.function_context = self.add_option(
            N_('Show whole surrounding functions of changes')
        )
        self.show_line_numbers = qtutils.add_action_bool(
            self, N_('Show line numbers'), self.set_line_numbers, True
        )
        self.show_filenames = self.add_option(N_('Show filenames'))
        self.enable_word_wrapping = qtutils.add_action_bool(
            self, N_('Enable word wrapping'), self.set_word_wrapping, True
        )
        self.max_diff_label = QtWidgets.QLabel(
            N_('Maximum diff size in megabytes (MB)'), self
        )
        self.max_diff_spinbox = standard.SpinBox(
            value=1,
            mini=0,
            maxi=9999,
            suffix='\tMB',
            tooltip=N_('The maximum diff size in megabytes (MB)'),
            parent=self,
        )
        self.max_diff_spinbox.setSpecialValueText(N_('Unlimited'))
        self.max_diff_widget = QtWidgets.QWidget(self)
        # The leading gutter lines the label up with the checkable items below
        # (which are indented past the check/icon column), and the margins keep
        # the spin box off the menu's right edge.
        self.max_diff_layout = qtutils.hbox(
            defs.no_margin,
            defs.titlebar_spacing,
            menu_icon_gutter,
            self.max_diff_label,
            qtutils.STRETCH,
            self.max_diff_spinbox,
        )
        self.max_diff_layout.setContentsMargins(
            defs.small_margin, defs.small_margin, defs.margin, defs.small_margin
        )
        self.max_diff_widget.setLayout(self.max_diff_layout)
        self.max_diff_action = QtWidgets.QWidgetAction(self)
        self.max_diff_action.setDefaultWidget(self.max_diff_widget)

        self.options = qtutils.create_toolbutton(
            tooltip=N_('Diff Options'), icon=icons.configure()
        )

        self.toggle_image_diff = qtutils.create_action_button(
            tooltip=N_('Toggle image diff'), icon=icons.visualize()
        )
        self.toggle_image_diff.hide()

        self.image_mode = qtutils.combo(
            [N_('Side by side'), N_('Diff'), N_('XOR'), N_('Pixel XOR')]
        )

        self.zoom_factors = (
            (N_('Zoom to Fit'), 0.0),
            (N_('25%'), 0.25),
            (N_('50%'), 0.5),
            (N_('100%'), 1.0),
            (N_('200%'), 2.0),
            (N_('400%'), 4.0),
            (N_('800%'), 8.0),
        )
        zoom_modes = [factor[0] for factor in self.zoom_factors]
        self.zoom_mode = qtutils.combo(zoom_modes, parent=self)

        # vvv intra-line diff widget begin vvv
        # Intra-line diff preset widgets.
        self.intraline_diff_widget = QtWidgets.QWidget(self)

        self.intraline_diff_preset_label = QtWidgets.QLabel(
            N_('Intra-line diff mode'), self.intraline_diff_widget
        )
        intraline_diff_preset_data = [
            (item.label, item.preset_id)
            for item in diff_intraline.INTRALINE_DIFF_PRESET_ITEMS
        ]
        self.intraline_diff_preset_combo = qtutils.combo_mapped(
            intraline_diff_preset_data, parent=self.intraline_diff_widget
        )
        self.intraline_diff_preset_combo.set_value(
            diff_intraline.INTRALINE_DIFF_PRESET_DEFAULT_ID
        )
        for idx, item in enumerate(diff_intraline.INTRALINE_DIFF_PRESET_ITEMS):
            if not item.enabled:
                self.intraline_diff_preset_combo.set_item_enabled(idx, False)

        self.intraline_diff_preset_combo.setMinimumContentsLength(13)
        try:
            self.intraline_diff_preset_combo.setSizeAdjustPolicy(
                QtWidgets.QComboBox.AdjustToMinimumContentsLength
            )
        except Exception:
            pass

        # Match the max-diff row: the same gutter aligns the label with the
        # checkable items, a stretch right-aligns the combo, and the margins
        # keep it off the menu's right edge.
        intraline_layout = qtutils.hbox(
            defs.no_margin,
            defs.titlebar_spacing,
            menu_icon_gutter,
            self.intraline_diff_preset_label,
            qtutils.STRETCH,
            self.intraline_diff_preset_combo,
        )
        intraline_layout.setContentsMargins(
            defs.small_margin, defs.small_margin, defs.margin, defs.small_margin
        )
        self.intraline_diff_widget.setLayout(intraline_layout)

        self._update_intraline_diff_preset_tooltip()
        self.intraline_diff_preset_combo.currentIndexChanged.connect(
            lambda _: self.intraline_diff_preset_changed()
        )
        self.intraline_diff_timing = qtutils.add_action_bool(
            self,
            N_('Enable intra-line diff timing log'),
            self.set_intraline_diff_timing,
            False,
        )
        self.intraline_mode_action = QtWidgets.QWidgetAction(self)
        self.intraline_mode_action.setDefaultWidget(self.intraline_diff_widget)
        # ^^^ intra-line diff widget end

        self.menu = menu = qtutils.create_menu(N_('Diff Options'), self.options)
        self.options.setMenu(menu)
        menu.addAction(self.intraline_mode_action)
        menu.addAction(self.max_diff_action)
        menu.addSeparator()
        menu.addAction(self.ignore_space_at_eol)
        menu.addAction(self.ignore_space_change)
        menu.addAction(self.ignore_all_space)
        menu.addSeparator()
        menu.addAction(self.function_context)
        menu.addAction(self.show_line_numbers)
        menu.addAction(self.show_filenames)
        menu.addSeparator()
        menu.addAction(self.enable_word_wrapping)
        menu.addSeparator()
        menu.addAction(self.intraline_diff_timing)

        # Layouts
        layout = qtutils.hbox(
            defs.no_margin,
            defs.button_spacing,
            self.options,
            self.toggle_image_diff,
            self.filename,
            self.image_mode,
            self.zoom_mode,
            qtutils.STRETCH,
        )
        self.setLayout(layout)

        # Policies
        self.image_mode.setFocusPolicy(Qt.NoFocus)
        self.zoom_mode.setFocusPolicy(Qt.NoFocus)
        self.options.setFocusPolicy(Qt.NoFocus)
        self.toggle_image_diff.setFocusPolicy(Qt.NoFocus)
        self.setFocusPolicy(Qt.NoFocus)

    def set_file_type(self, file_type):
        """Set whether we are viewing an image file type"""
        is_image = file_type == main.Types.IMAGE
        self.toggle_image_diff.setVisible(is_image)

    def set_diff_type(self, diff_type):
        """Toggle between image and text diffs"""
        is_image = diff_type == main.Types.IMAGE
        self.image_mode.setVisible(is_image)
        self.zoom_mode.setVisible(is_image)
        if is_image:
            self.toggle_image_diff.setIcon(icons.diff())
        else:
            self.toggle_image_diff.setIcon(icons.visualize())

    # vvv intra-line diff preset begin vvv
    def intraline_diff_preset_changed(self):
        self._update_intraline_diff_preset_tooltip()
        if hasattr(self.widget, 'set_intraline_diff_preset'):
            self.widget.set_intraline_diff_preset(
                self.intraline_diff_preset(), update=False
            )

    def set_intraline_diff_preset(self, preset_id: str, update: bool = False) -> None:
        """(Options) Update the preset combobox from a stored identifier."""
        if preset_id not in diff_intraline.INTRALINE_DIFF_UI_PRESET_IDS:
            preset_id = diff_intraline.INTRALINE_DIFF_PRESET_DEFAULT_ID
        if update:
            with qtutils.BlockSignals(self.intraline_diff_preset_combo):
                self.intraline_diff_preset_combo.set_value(preset_id)
        else:
            self.intraline_diff_preset_combo.set_value(preset_id)
        self._update_intraline_diff_preset_tooltip()

    def _update_intraline_diff_preset_tooltip(self):
        idx = self.intraline_diff_preset_combo.current_index()
        try:
            tooltip = diff_intraline.INTRALINE_DIFF_PRESET_ITEMS[idx].tooltip
        except Exception:
            tooltip = ''
        self.intraline_diff_preset_combo.setToolTip(tooltip)
        self.intraline_diff_preset_label.setToolTip(tooltip)

    def intraline_diff_preset(self) -> str:
        """Return the currently selected intra-line diff preset identifier."""
        preset_id = self.intraline_diff_preset_combo.value()
        return diff_intraline.sanitize_intraline_diff_preset_id(preset_id)

    def set_intraline_diff_timing(self, enabled, update=False):
        """Enable / disable intra-line diff timing logs."""
        self.widget.set_intraline_diff_timing(enabled, update=update)

    # ^^^ intra-line diff preset end ^^^

    def add_option(self, title):
        """Add a diff option which calls update_options() on change"""
        action = qtutils.add_action(self, title, self.update_options)
        action.setCheckable(True)
        return action

    def update_options(self):
        """Update diff options in response to UI events"""
        space_at_eol = get(self.ignore_space_at_eol)
        space_change = get(self.ignore_space_change)
        all_space = get(self.ignore_all_space)
        function_context = get(self.function_context)
        gitcmds.update_diff_overrides(
            space_at_eol, space_change, all_space, function_context
        )
        self.widget.update_options()

    def set_line_numbers(self, value):
        """Enable / disable line numbers"""
        self.widget.set_line_numbers(value, update=False)

    def set_word_wrapping(self, value):
        """Respond to Qt action callbacks"""
        self.widget.set_word_wrapping(value, update=False)

    def hide_advanced_options(self):
        """Hide advanced options that are not applicable to the CommitDiffWidget"""
        self.show_filenames.setVisible(False)
        self.show_line_numbers.setVisible(False)
        self.ignore_space_at_eol.setVisible(False)
        self.ignore_space_change.setVisible(False)
        self.ignore_all_space.setVisible(False)
        self.function_context.setVisible(False)


class DiffEditor(DiffTextEdit):
    up = Signal()
    down = Signal()
    options_changed = Signal()

    def __init__(self, context, options, parent):
        DiffTextEdit.__init__(self, context, parent, numbers=True)
        # Guide the user when nothing is selected instead of showing a blank pane.
        self.hint.set_value(N_('Select a file to view its diff'))
        self.context = context
        self.model = model = context.model
        self.selection_model = selection_model = context.selection

        # "Diff Options" tool menu
        self.options = options

        self.action_apply_selection = qtutils.add_action(
            self,
            N_('Apply'),
            self.apply_selection,
            hotkeys.STAGE_DIFF,
            hotkeys.STAGE_DIFF_ALT,
        )

        self.action_revert_selection = qtutils.add_action_with_icon(
            self,
            icons.undo(),
            N_('Revert Selected Lines'),
            self.revert_selection,
            hotkeys.REVERT,
            hotkeys.REVERT_ALT,
        )

        self.action_revert_unstaged_edits = qtutils.add_action_with_icon(
            self,
            icons.undo(),
            cmds.RevertUnstagedEdits.name(),
            cmds.run(
                cmds.RevertUnstagedEdits,
                self.context,
                details_display_fn=self.details_display_fn,
            ),
            hotkeys.REVERT_UNSTAGED_EDITS,
        )

        self.action_edit_and_apply_selection = qtutils.add_action(
            self,
            N_('Edit and Apply'),
            partial(self.apply_selection, edit=True),
            hotkeys.EDIT_AND_STAGE_DIFF,
        )

        self.action_edit_and_revert_selection = qtutils.add_action(
            self,
            N_('Edit and Revert'),
            partial(self.revert_selection, edit=True),
            hotkeys.EDIT_AND_REVERT,
        )
        self.action_edit_and_revert_selection.setIcon(icons.undo())
        self.launch_editor = actions.launch_editor_at_line(
            context, self, hotkeys.EDIT_SHORT, *hotkeys.ACCEPT
        )
        self.launch_difftool = actions.launch_difftool(context, self)
        self.stage_or_unstage = actions.stage_or_unstage(context, self)

        self.undo_action = qtutils.add_undo_action(self.context, self, add_hotkey=True)
        self.redo_action = qtutils.add_redo_action(self.context, self, add_hotkey=True)

        # Emit up/down signals so that they can be routed by the main widget
        self.move_up = actions.move_up(self)
        self.move_down = actions.move_down(self)

        model.diff_text_updated.connect(self.set_diff, type=Qt.QueuedConnection)
        model.mode_changed.connect(self.update_actions, type=Qt.QueuedConnection)

        selection_model.selection_changed.connect(
            self.update_actions, type=Qt.QueuedConnection
        )
        # Update the selection model when the cursor changes
        self.cursorPositionChanged.connect(self._update_line_number)

        qtutils.connect_button(options.toggle_image_diff, self.toggle_diff_type)
        self.options.max_diff_spinbox.valueChanged.connect(self.set_max_diff_size)

        # Update actions when the diff text selection changes.
        self.selectionChanged.connect(self._update_actions_for_selected_text)

        self.context.command_bus.command_dispatched.connect(
            self._update_undo_redo_actions, type=Qt.QueuedConnection
        )

    def details_display_fn(self, parent):
        """Show details in a DiffTextEdit when confirming reverts"""
        numbers = self.numbers.isVisible()
        return DiffTextEdit(
            self.context, parent, numbers=numbers, numbers_visible=numbers
        )

    def set_max_diff_size(self, value):
        """Set the max diff state on the diff widget"""
        self.max_diff_size = value

    def toggle_diff_type(self):
        cmds.do(cmds.ToggleDiffType, self.context)

    def update_actions(self):
        enabled = False
        model = self.model
        selection = self.selection_model.selection()
        if model.is_partially_stageable():
            item = selection.modified[0] if selection.modified else None
            if item in model.submodules:
                pass
            elif item not in model.unstaged_deleted:
                enabled = True
        self.action_revert_selection.setEnabled(enabled)

    def _update_undo_redo_actions(self):
        """Update the enabled state of the undo + redo actions"""
        cmd.update_undo_action(self.context, self.undo_action)
        cmd.update_redo_action(self.context, self.redo_action)

    def _update_actions_for_selected_text(self):
        """Update actions that are dependent on the selected diff text."""
        enabled = not bool(self.selected_text())
        self.action_revert_unstaged_edits.setEnabled(enabled)
        self.stage_or_unstage.setEnabled(enabled)

    def set_line_numbers(self, enabled, update=False):
        """Enable/disable the diff line number display"""
        self.numbers.setVisible(enabled)
        if update:
            with qtutils.BlockSignals(self.options.show_line_numbers):
                self.options.show_line_numbers.setChecked(enabled)
        # Refresh the display. Not doing this results in the display not
        # correctly displaying the line numbers widget until the text scrolls.
        self.set_value(self.value())

    def update_options(self):
        self.options_changed.emit()

    def create_context_menu(self, event_pos):
        """Override create_context_menu() to display a completely custom menu"""
        menu = super().create_context_menu(event_pos)
        context = self.context
        model = self.model
        s = self.selection_model.selection()
        filename = self.selection_model.filename()

        # These menu actions will be inserted at the start of the widget.
        current_actions = menu.actions()
        menu_actions = []
        add_action = menu_actions.append
        edit_actions_added = False
        stage_action_added = False

        if s.staged and model.is_unstageable():
            item = s.staged[0]
            if item not in model.submodules and item not in model.staged_deleted:
                if self.has_selection():
                    apply_text = N_('Unstage Selected Lines')
                else:
                    apply_text = N_('Unstage Diff Hunk')
                self.action_apply_selection.setText(apply_text)
                self.action_apply_selection.setIcon(icons.remove())
                add_action(self.action_apply_selection)
                stage_action_added = self._add_stage_or_unstage_action(
                    menu, add_action, stage_action_added
                )

        if model.is_partially_stageable():
            item = s.modified[0] if s.modified else None
            if item in model.submodules:
                path = self.context.ops.abspath(item)
                action = qtutils.add_action_with_icon(
                    menu,
                    icons.add(),
                    cmds.Stage.name(),
                    cmds.run(cmds.Stage, context, s.modified),
                    hotkeys.STAGE_SELECTION,
                )
                enabled = not bool(self.selected_text())
                action.setEnabled(enabled)
                add_action(action)
                stage_action_added = self._add_stage_or_unstage_action(
                    menu, add_action, stage_action_added
                )

                action = qtutils.add_action_with_icon(
                    menu,
                    icons.cola(),
                    N_('Launch git-cola'),
                    cmds.run(cmds.OpenRepo, context, path),
                )
                add_action(action)
            elif item and item not in model.unstaged_deleted:
                if self.has_selection():
                    apply_text = N_('Stage Selected Lines')
                    edit_and_apply_text = N_('Edit Selected Lines to Stage...')
                    revert_text = N_('Revert Selected Lines...')
                    edit_and_revert_text = N_('Edit Selected Lines to Revert...')
                else:
                    apply_text = N_('Stage Diff Hunk')
                    edit_and_apply_text = N_('Edit Diff Hunk to Stage...')
                    revert_text = N_('Revert Diff Hunk...')
                    edit_and_revert_text = N_('Edit Diff Hunk to Revert...')

                self.action_apply_selection.setText(apply_text)
                self.action_apply_selection.setIcon(icons.add())
                add_action(self.action_apply_selection)

                self.action_revert_selection.setText(revert_text)
                add_action(self.action_revert_selection)
                stage_action_added = self._add_stage_or_unstage_action(
                    menu, add_action, stage_action_added
                )
                add_action(self.action_revert_unstaged_edits)
                # Do not show the "edit" action when the file does not exist.
                add_action(qtutils.menu_separator(menu))
                if filename and self.context.ops.exists(filename):
                    add_action(self.launch_editor)
                # Removed files can still be diffed.
                add_action(self.launch_difftool)
                edit_actions_added = True

                add_action(qtutils.menu_separator(menu))
                self.action_edit_and_apply_selection.setText(edit_and_apply_text)
                self.action_edit_and_apply_selection.setIcon(icons.add())
                add_action(self.action_edit_and_apply_selection)

                self.action_edit_and_revert_selection.setText(edit_and_revert_text)
                add_action(self.action_edit_and_revert_selection)

        if s.staged and model.is_unstageable():
            item = s.staged[0]
            if item in model.submodules:
                path = self.context.ops.abspath(item)
                action = qtutils.add_action_with_icon(
                    menu,
                    icons.remove(),
                    cmds.Unstage.name(),
                    cmds.run(cmds.Unstage, context, s.staged),
                    hotkeys.STAGE_SELECTION,
                )
                add_action(action)

                stage_action_added = self._add_stage_or_unstage_action(
                    menu, add_action, stage_action_added
                )

                qtutils.add_action_with_icon(
                    menu,
                    icons.cola(),
                    N_('Launch git-cola'),
                    cmds.run(cmds.OpenRepo, context, path),
                )
                add_action(action)

            elif item not in model.staged_deleted:
                # Do not show the "edit" action when the file does not exist.
                add_action(qtutils.menu_separator(menu))
                if filename and self.context.ops.exists(filename):
                    add_action(self.launch_editor)
                # Removed files can still be diffed.
                add_action(self.launch_difftool)
                add_action(qtutils.menu_separator(menu))
                edit_actions_added = True

                if self.has_selection():
                    edit_and_apply_text = N_('Edit Selected Lines to Unstage...')
                else:
                    edit_and_apply_text = N_('Edit Diff Hunk to Unstage...')
                self.action_edit_and_apply_selection.setText(edit_and_apply_text)
                self.action_edit_and_apply_selection.setIcon(icons.remove())
                add_action(self.action_edit_and_apply_selection)

        if not edit_actions_added and (model.is_stageable() or model.is_unstageable()):
            add_action(qtutils.menu_separator(menu))
            # Do not show the "edit" action when the file does not exist.
            # Untracked files exist by definition.
            if filename and self.context.ops.exists(filename):
                add_action(self.launch_editor)

            # Removed files can still be diffed.
            add_action(self.launch_difftool)

        add_action(qtutils.menu_separator(menu))
        _add_patch_actions(self, self.context, menu)

        # Add the Previous/Next File actions, which improves discoverability
        # of their associated shortcuts
        add_action(qtutils.menu_separator(menu))
        add_action(self.move_up)
        add_action(self.move_down)
        add_action(qtutils.menu_separator(menu))

        add_action(self.undo_action)
        add_action(self.redo_action)
        add_action(qtutils.menu_separator(menu))

        if current_actions:
            first_action = current_actions[0]
        else:
            first_action = None
        menu.insertActions(first_action, menu_actions)

        return menu

    def _add_stage_or_unstage_action(self, menu, add_action, already_added):
        """Add the Stage / Unstage menu action"""
        if already_added:
            return True
        model = self.context.model
        s = self.selection_model.selection()
        if model.is_stageable() or model.is_unstageable():
            if (model.is_amend_mode() and s.staged) or not self.model.is_stageable():
                self.stage_or_unstage.setText(N_('Unstage'))
                self.stage_or_unstage.setIcon(icons.remove())
            else:
                self.stage_or_unstage.setText(N_('Stage'))
                self.stage_or_unstage.setIcon(icons.add())
            add_action(qtutils.menu_separator(menu))
            add_action(self.stage_or_unstage)
        return True

    def mousePressEvent(self, event):
        # Intercept right-click to move the cursor to the current position.
        # setTextCursor() clears the selection so this is only done when
        # nothing is selected.
        if event.button() == Qt.RightButton and not self.has_selection():
            cursor = self.cursorForPosition(event.pos())
            self.setTextCursor(cursor)

        return super().mousePressEvent(event)

    def setPlainText(self, text):
        """setPlainText(str) while retaining scrollbar positions"""
        model = self.model
        mode = model.mode
        highlight = mode not in (
            model.mode_none,
            model.mode_display,
            model.mode_untracked,
        )
        self.highlighter.set_enabled(highlight)

        scrollbar = self.verticalScrollBar()
        if scrollbar:
            scrollvalue = get(scrollbar)
        else:
            scrollvalue = None

        if text is None:
            return

        DiffTextEdit.setPlainText(self, text)

        if scrollbar and scrollvalue is not None:
            scrollbar.setValue(scrollvalue)

    def apply_selection(self, *, edit=False):
        model = self.model
        s = self.selection_model.single_selection()
        if model.is_partially_stageable() and (s.modified or s.untracked):
            self.process_diff_selection(edit=edit)
        elif model.is_unstageable():
            self.process_diff_selection(reverse=True, edit=edit)

    def revert_selection(self, *, edit=False):
        """Destructively revert selected lines or hunk from a worktree file."""

        if not edit:
            if self.has_selection():
                title = N_('Revert Selected Lines?')
                ok_text = N_('Revert Selected Lines')
            else:
                title = N_('Revert Diff Hunk?')
                ok_text = N_('Revert Diff Hunk')

            if not Interaction.confirm(
                title,
                N_(
                    'This operation drops uncommitted changes.\n'
                    'These changes are undoable.'
                ),
                N_('Revert the uncommitted changes?'),
                ok_text,
                default=True,
                icon=icons.undo(),
            ):
                return
        self.process_diff_selection(reverse=True, apply_to_worktree=True, edit=edit)

    def extract_patch(self, reverse=False):
        first_line_idx, last_line_idx = self.selected_lines()
        patch = diffparse.Patch.parse(self.model.filename, self.model.diff_text)
        if self.has_selection():
            return patch.extract_subset(first_line_idx, last_line_idx, reverse=reverse)
        return patch.extract_hunk(first_line_idx, reverse=reverse)

    def patch_encoding(self):
        if isinstance(self.model.diff_text, core.UStr):
            # original encoding must prevail
            return self.model.diff_text.encoding
        return self.context.cfg.file_encoding(self.model.filename)

    def process_diff_selection(
        self, reverse=False, apply_to_worktree=False, edit=False
    ):
        """Implement un/staging of the selected line(s) or hunk."""
        if self.selection_model.is_empty():
            return
        patch = self.extract_patch(reverse)
        if not patch.has_changes():
            return
        patch_encoding = self.patch_encoding()

        if edit:
            patch = edit_patch(
                patch,
                patch_encoding,
                self.context,
                reverse=reverse,
                apply_to_worktree=apply_to_worktree,
            )
            if not patch.has_changes():
                return

        cmds.do(
            cmds.ApplyPatch,
            self.context,
            patch,
            patch_encoding,
            apply_to_worktree,
        )

    def _update_line_number(self):
        """Update the selection model when the cursor changes"""
        self.selection_model.line_number = self.numbers.current_line()


def _add_patch_actions(widget, context, menu):
    """Add actions for manipulating patch files"""
    patches_menu = menu.addMenu(N_('Patches'))
    patches_menu.setIcon(icons.diff())
    export_action = qtutils.add_action(
        patches_menu,
        N_('Export Patch'),
        lambda: _export_patch(widget, context),
    )
    export_action.setIcon(icons.save())
    patches_menu.addAction(export_action)

    # Build the "Append Patch" menu dynamically.
    append_menu = patches_menu.addMenu(N_('Append Patch'))
    append_menu.setIcon(icons.add())
    append_menu.aboutToShow.connect(
        lambda: _build_patch_append_menu(widget, context, append_menu)
    )


def _build_patch_append_menu(widget, context, menu):
    """Build the "Append Patch" sub-menu"""
    # Build the menu when first displayed only. This initial check avoids
    # re-populating the menu with duplicate actions.
    menu_actions = menu.actions()
    if menu_actions:
        return

    choose_patch_action = qtutils.add_action(
        menu,
        N_('Choose Patch...'),
        lambda: _export_patch(widget, context, append=True),
    )
    choose_patch_action.setIcon(icons.diff())
    menu.addAction(choose_patch_action)

    subdir_menus = {}
    path = prefs.patches_directory(context)
    patches = get_patches_from_dir(path)
    for patch in patches:
        relpath = context.ops.relpath(patch, start=path)
        sub_menu = _add_patch_subdirs(menu, subdir_menus, relpath)
        patch_basename = os.path.basename(relpath)
        append_action = qtutils.add_action(
            sub_menu,
            patch_basename,
            lambda patch_file=patch: _append_patch(context, widget, patch_file),
        )
        append_action.setIcon(icons.save())
        sub_menu.addAction(append_action)


def _add_patch_subdirs(menu, subdir_menus, relpath):
    """Build menu leading up to the patch"""
    # If the path contains no directory separators then add it to the
    # root of the menu.
    if os.sep not in relpath:
        return menu

    # Loop over each directory component and build a menu if it doesn't already exist.
    components = []
    for dirname in os.path.dirname(relpath).split(os.sep):
        components.append(dirname)
        current_dir = os.sep.join(components)
        try:
            menu = subdir_menus[current_dir]
        except KeyError:
            menu = subdir_menus[current_dir] = menu.addMenu(dirname)
            menu.setIcon(icons.folder())

    return menu


def _export_patch(diff_editor, context, append=False):
    """Export the selected diff to a patch file"""
    if diff_editor.selection_model.is_empty():
        return
    patch = diff_editor.extract_patch(reverse=False)
    if not patch.has_changes():
        return
    directory = prefs.patches_directory(context)
    if append:
        filename = qtutils.existing_file(directory, title=N_('Append Patch...'))
    else:
        default_filename = os.path.join(directory, 'diff.patch')
        filename = qtutils.save_as(default_filename)
    if not filename:
        return
    _write_patch_to_file(context, diff_editor, patch, filename, append=append)


def _append_patch(context: ApplicationContext, diff_editor, filename):
    """Append diffs to the specified patch file"""
    if diff_editor.selection_model.is_empty():
        return
    patch = diff_editor.extract_patch(reverse=False)
    if not patch.has_changes():
        return
    _write_patch_to_file(context, diff_editor, patch, filename, append=True)


def _write_patch_to_file(
    context: ApplicationContext, diff_editor, patch, filename, append=False
):
    """Write diffs from the Diff Editor to the specified patch file"""
    encoding = diff_editor.patch_encoding()
    content = patch.as_text()
    try:
        context.ops.write_file(filename, content, encoding=encoding, append=append)
    except OSError as exc:
        _, details = utils.format_exception(exc)
        title = N_('Error writing patch')
        msg = N_(f'Unable to write patch to "{filename}". Check permissions?')
        Interaction.critical(title, message=msg, details=details)
        return
    Interaction.log(f'Patch written to "{filename}"')


class ObjectIdLabel(PlainTextLabel):
    """Interactive object IDs"""

    def __init__(self, context, oid='', parent=None):
        super().__init__(copy_on_click=True, parent=parent)
        self.context = context
        self.oid = oid
        self.setToolTip(N_('Click to Copy'))
        self._copy_short_action = qtutils.add_action_with_icon(
            self,
            icons.copy(),
            N_('Copy Commit (Short)'),
            self._copy_short,
            hotkeys.COPY,
        )
        self._copy_long_action = qtutils.add_action_with_icon(
            self,
            icons.copy(),
            N_('Copy Commit'),
            self._copy_long,
            hotkeys.COPY_COMMIT_ID,
        )
        self.timer = label_selection_timer(self)

    def set_oid(self, oid):
        """Record the object ID and update the display"""
        self.oid = oid
        self.set_text(oid)

    def _copy_short(self, clicked=False):
        """Copy the abbreviated commit ID"""
        abbrev = prefs.abbrev(self.context)
        qtutils.set_clipboard(self.oid[:abbrev])
        self.start_selection_timer()

    def _copy_long(self):
        """Copy the full commit ID"""
        qtutils.set_clipboard(self.oid)
        self.start_selection_timer()

    def copy_all_callback(self):
        self._copy_short(clicked=True)

    def context_menu_actions(self, menu):
        """Display a custom context menu"""
        self.copy_selection_action.setEnabled(bool(self.selectedText()))
        menu.addAction(self._copy_long_action)
        menu.addAction(self._copy_short_action)
        menu.addAction(self.copy_selection_action)
        menu.addSeparator()
        menu.addAction(self.select_all_action)


class AuthorLabel(PlainTextLabel):
    """Custom actions for the author label"""

    def __init__(self, parent=None):
        super().__init__(parent=parent)
        self._author = ''
        self._email = ''
        self._copy_name_action = qtutils.add_action_with_icon(
            self,
            icons.copy(),
            N_('Copy Name'),
            self._copy_name,
        )
        self._copy_email_action = qtutils.add_action_with_icon(
            self,
            icons.copy(),
            N_('Copy Email'),
            self._copy_email,
        )
        self._send_email_action = qtutils.add_action(
            self,
            N_('Send Email'),
            self._send_email,
        )

    def set_author(self, author, email):
        """Set the author and email for the label"""
        self._author = author
        self._email = email

    def _copy_email(self):
        """Copy the author's email address"""
        qtutils.set_clipboard(self._email)
        self.start_selection_timer()

    def _copy_name(self):
        """Copy the author's name"""
        qtutils.set_clipboard(self._author)
        self.start_selection_timer()

    def _send_email(self):
        url = QtCore.QUrl(f'mailto:{self._author} <{self._email}>')
        QtGui.QDesktopServices.openUrl(url)
        self.start_selection_timer()

    def context_menu_actions(self, menu):
        menu.addAction(self._send_email_action)
        menu.addSeparator()
        menu.addAction(self._copy_name_action)
        menu.addAction(self._copy_email_action)
        menu.addSeparator()
        super().context_menu_actions(menu)


class CommitDiffWidget(QtWidgets.QWidget):
    """Display commit metadata and text diffs"""

    # Delay before a selected commit's diff is loaded. Holding an arrow key
    # in the DAG steps through commits faster than this, so intermediate
    # commits never trigger a "git diff"; only the commit we land on does.
    DIFF_DEBOUNCE_MSEC = 100

    def __init__(self, context, parent, is_commit=False, options=None):
        QtWidgets.QWidget.__init__(self, parent)

        self.context = context
        self.oid = 'HEAD'
        self.oid_start = None
        self.oid_end = None
        self.options = options

        # Debounce diff loading so that rapidly moving the selection (e.g.
        # holding an arrow key in the DAG) only loads the diff for the commit
        # we settle on rather than spawning a "git diff" for every commit we
        # pass over.
        self._pending_diff = None
        self._diff_timer = QtCore.QTimer(self)
        self._diff_timer.setSingleShot(True)
        self._diff_timer.setInterval(self.DIFF_DEBOUNCE_MSEC)
        self._diff_timer.timeout.connect(self._load_pending_diff)
        # Monotonic token used to discard results from superseded diff tasks.
        # Each started task captures the current value; set_diff only applies a
        # result when its token still matches, so a slow diff that finishes
        # after the selection has moved on is dropped instead of stomping the
        # view.
        self._diff_token = 0

        author_font = QtGui.QFont(self.font())
        author_font.setPointSize(int(author_font.pointSize() * 1.1))

        summary_font = QtGui.QFont(author_font)
        summary_font.setWeight(QtGui.QFont.Bold)

        self.gravatar_label = gravatar.GravatarLabel(self.context, parent=self)

        self.oid_label = ObjectIdLabel(context, parent=self).align_bottom().elide()
        self.author_label = (
            AuthorLabel(parent=self).set_font(author_font).align_top().elide()
        )
        self.date_label = PlainTextLabel(parent=self).align_top().elide()
        self.summary_label = (
            PlainTextLabel(parent=self).set_font(summary_font).align_top().elide()
        )

        self.diff = DiffTextEdit(context, self, is_commit=is_commit, whitespace=False)
        self.setFocusProxy(self.diff)

        self.info_layout = qtutils.vbox(
            defs.no_margin,
            defs.no_spacing,
            self.oid_label,
            self.author_label,
            self.date_label,
            self.summary_label,
        )

        self.logo_layout = qtutils.hbox(
            defs.no_margin, defs.button_spacing, self.gravatar_label, self.info_layout
        )
        self.logo_layout.setContentsMargins(defs.margin, 0, defs.margin, 0)

        self.main_layout = qtutils.vbox(
            defs.no_margin, defs.spacing, self.logo_layout, self.diff
        )
        self.setLayout(self.main_layout)

        self.set_tabwidth(prefs.tabwidth(context))

    def set_tabwidth(self, width):
        self.diff.set_tabwidth(width)

    def set_word_wrapping(self, enabled, update=False):
        """Enable and disable word wrapping"""
        self.diff.set_word_wrapping(enabled, update=update)

    def set_intraline_diff_preset(self, preset, update=False):
        """Enable and disable intra-line diff timing logs."""
        self.diff.set_intraline_diff_preset(preset, update=update)

    def set_intraline_diff_timing(self, enabled, update=False):
        """Enable and disable intra-line diff timing logs."""
        self.diff.set_intraline_diff_timing(enabled, update=update)

    def set_options(self, options):
        """Register an options widget"""
        self.options = options
        self.diff.set_options(options)

    def start_diff_task(self, task):
        """Clear the display and start a diff-gathering task"""
        self.diff.save_scrollbar()
        cmds.do(cmds.DiffLoading, self.context)
        # Stamp the task so that a result arriving after the selection has
        # already moved on can be discarded in set_diff().
        self._diff_token += 1
        token = self._diff_token
        self.context.runtask.start(task, result=lambda diff: self.set_diff(diff, token))

    def set_diff_oid(self, oid, filename=None):
        """Set the diff from a single commit object ID"""
        task = DiffInfoTask(self.context, oid, filename)
        self.start_diff_task(task)

    def set_diff_range(self, start, end, filename=None):
        task = DiffRangeTask(self.context, start + '~', end, filename)
        self.start_diff_task(task)

    def commits_selected(self, commits):
        """Display an appropriate diff when commits are selected"""
        if not commits:
            self._diff_timer.stop()
            self._pending_diff = None
            self.clear()
            return
        commit = commits[-1]
        oid = commit.oid
        author = commit.author or ''
        email = commit.email or ''
        date = commit.authdate or ''
        summary = commit.summary or ''
        # Metadata is already in hand, so update it immediately to keep the
        # selection feeling responsive. Only the expensive diff is debounced.
        self.set_details(oid, author, email, date, summary)
        self.oid = oid

        if len(commits) > 1:
            start, end = commits[0], commits[-1]
            self._pending_diff = ('range', start.oid, end.oid)
            self.oid_start = start
            self.oid_end = end
        else:
            self._pending_diff = ('oid', oid)
            self.oid_start = None
            self.oid_end = None
        # (Re)start the debounce; the diff loads once the selection settles.
        self._diff_timer.start()

    def _load_pending_diff(self):
        """Load the diff for the most recently selected commit(s)"""
        pending = self._pending_diff
        if pending is None:
            return
        self._pending_diff = None
        if pending[0] == 'range':
            _, start, end = pending
            self.set_diff_range(start, end)
        else:
            _, oid = pending
            self.set_diff_oid(oid)

    def set_diff(self, diff, token=None):
        """Set the diff text"""
        # Drop results from superseded tasks; only the latest token applies.
        if token is not None and token != self._diff_token:
            return
        self.diff.set_diff(diff)

    def set_details(self, oid, author, email, date, summary):
        template_args = {'author': author, 'email': email}
        author_text = '{author} <{email}>'.format(**template_args)
        self.date_label.set_text(date)
        self.date_label.setVisible(bool(date))
        self.oid_label.set_oid(oid)
        self.author_label.set_author(author, email)
        self.author_label.set_text(author_text)
        self.summary_label.set_text(summary)
        self.gravatar_label.set_email(email)

    def clear(self):
        self.date_label.set_text('')
        self.oid_label.set_oid('')
        self.author_label.set_text('')
        self.summary_label.set_text('')
        self.gravatar_label.clear()
        self.diff.clear()

    def files_selected(self, filenames):
        """Update the view when a filename is selected"""
        oid_start = self.oid_start
        oid_end = self.oid_end
        extra_args = {}
        if filenames:
            extra_args['filename'] = filenames[0]
        if oid_start and oid_end:
            self.set_diff_range(oid_start.oid, oid_end.oid, **extra_args)
        else:
            self.set_diff_oid(self.oid, **extra_args)


class DiffPanel(QtWidgets.QWidget):
    """A combined diff + search panel"""

    def __init__(self, diff_widget, text_widget, parent):
        super().__init__(parent)
        self.diff_widget = diff_widget
        self.search_widget = TextSearchWidget(text_widget, self)
        self.search_widget.hide()
        layout = qtutils.vbox(
            defs.no_margin, defs.spacing, self.diff_widget, self.search_widget
        )
        self.setLayout(layout)
        self.setFocusProxy(self.diff_widget)

        self.search_action = qtutils.add_action(
            self,
            N_('Search in Diff'),
            self.show_search,
            hotkeys.SEARCH,
        )

    def show_search(self):
        """Show a dialog for searching diffs"""
        # The diff search is only active in text mode.
        if not self.search_widget.isVisible():
            self.search_widget.show()
        self.search_widget.setFocus()


class DiffInfoTask(qtutils.Task):
    """Gather diffs for a single commit"""

    def __init__(self, context, oid, filename):
        qtutils.Task.__init__(self)
        self.context = context
        self.oid = oid
        self.filename = filename

    def task(self):
        context = self.context
        oid = self.oid
        return gitcmds.diff_info(context, oid, filename=self.filename)


class DiffRangeTask(qtutils.Task):
    """Gather diffs for a range of commits"""

    def __init__(self, context, start, end, filename):
        qtutils.Task.__init__(self)
        self.context = context
        self.start = start
        self.end = end
        self.filename = filename

    def task(self):
        context = self.context
        return gitcmds.diff_range(context, self.start, self.end, filename=self.filename)


def apply_patches(context, patches=None):
    """Open the ApplyPatches dialog"""
    parent = qtutils.active_window()
    dlg = new_apply_patches(context, patches=patches, parent=parent)
    dlg.show()
    dlg.raise_()
    return dlg


def new_apply_patches(context, patches=None, parent=None):
    """Create a new instances of the ApplyPatches dialog"""
    dlg = ApplyPatches(context, parent=parent)
    if patches:
        dlg.add_paths(patches)
    return dlg


def get_patches_from_paths(context: ApplicationContext, paths):
    """Returns all patches beneath a given path"""
    paths = [core.decode(p) for p in paths]
    patches = [
        p for p in paths if context.ops.isfile(p) and p.endswith(('.patch', '.mbox'))
    ]
    dirs = [p for p in paths if context.ops.isdir(p)]  # TODO Batch this to improve efficiency in RemoteOperations mode.
    dirs.sort()
    for d in dirs:
        patches.extend(get_patches_from_dir(d))
    return patches


def get_patches_from_mimedata(context: ApplicationContext, mimedata):
    """Extract path files from a QMimeData payload"""
    urls = mimedata.urls()
    if not urls:
        return []
    paths = [x.path() for x in urls]
    return get_patches_from_paths(context, paths)


def get_patches_from_dir(path):
    """Find patches in a subdirectory"""
    patches = []
    for root, _, files in core.walk(path):
        for name in [f for f in files if f.endswith(('.patch', '.mbox'))]:
            patches.append(core.decode(os.path.join(root, name)))
    return patches


class ApplyPatches(standard.Dialog):
    def __init__(self, context, parent=None):
        super().__init__(parent=parent)
        self.context = context
        self.setWindowTitle(N_('Apply Patches'))
        self.setAcceptDrops(True)
        if parent is not None:
            self.setWindowModality(Qt.WindowModal)

        self.curdir = self.context.ops.getcwd()
        self.inner_drag = False

        self.usage = QtWidgets.QLabel()
        self.usage.setText(
            N_(
                """
            <p>
                Drag and drop or use the <strong>Add</strong> button to add
                patches to the list
            </p>
            """
            )
        )

        self.tree = PatchTreeWidget(parent=self)
        self.tree.setHeaderHidden(True)
        self.tree.itemSelectionChanged.connect(self._tree_selection_changed)

        self.diffwidget = CommitDiffWidget(context, self, is_commit=True)

        self.add_button = qtutils.create_toolbutton(
            text=N_('Add'), icon=icons.add(), tooltip=N_('Add patches (+)')
        )

        self.remove_button = qtutils.create_toolbutton(
            text=N_('Remove'),
            icon=icons.remove(),
            tooltip=N_('Remove selected (Delete)'),
        )

        self.apply_button = qtutils.create_button(text=N_('Apply'), icon=icons.ok())

        self.close_button = qtutils.close_button()

        self.add_action = qtutils.add_action(
            self, N_('Add'), self.add_files, hotkeys.ADD_ITEM
        )

        self.remove_action = qtutils.add_action(
            self,
            N_('Remove'),
            self.tree.remove_selected,
            hotkeys.DELETE,
            hotkeys.BACKSPACE,
            hotkeys.REMOVE_ITEM,
        )

        self.top_layout = qtutils.hbox(
            defs.no_margin,
            defs.button_spacing,
            self.add_button,
            self.remove_button,
            qtutils.STRETCH,
            self.usage,
        )

        self.bottom_layout = qtutils.hbox(
            defs.no_margin,
            defs.button_spacing,
            qtutils.STRETCH,
            self.close_button,
            self.apply_button,
        )

        self.splitter = qtutils.splitter(Qt.Vertical, self.tree, self.diffwidget)

        self.main_layout = qtutils.vbox(
            defs.margin,
            defs.spacing,
            self.top_layout,
            self.splitter,
            self.bottom_layout,
        )
        self.setLayout(self.main_layout)

        qtutils.connect_button(self.add_button, self.add_files)
        qtutils.connect_button(self.remove_button, self.tree.remove_selected)
        qtutils.connect_button(self.apply_button, self.apply_patches)
        qtutils.connect_button(self.close_button, self.close)

        self.init_state(None, self.resize, 720, 480)

    def apply_patches(self):
        items = self.tree.items()
        if not items:
            return
        context = self.context
        patches = [i.data(0, Qt.UserRole) for i in items]
        cmds.do(cmds.ApplyPatches, context, patches)
        self.accept()

    def add_files(self):
        files = qtutils.open_files(
            N_('Select patch file(s)...'),
            directory=self.curdir,
            filters='Patches (*.patch *.mbox)',
        )
        if not files:
            return
        self.curdir = os.path.dirname(files[0])
        self.add_paths([self.context.ops.relpath(f) for f in files])  # TODO Batch this to improve efficiency in RemoteOperations mode.

    def dragEnterEvent(self, event):
        """Accepts drops if the mimedata contains patches"""
        super().dragEnterEvent(event)
        patches = get_patches_from_mimedata(self.context, event.mimeData())
        if patches:
            event.acceptProposedAction()

    def dropEvent(self, event):
        """Add dropped patches"""
        event.accept()
        patches = get_patches_from_mimedata(self.context, event.mimeData())
        if not patches:
            return
        self.add_paths(patches)

    def add_paths(self, paths):
        self.tree.add_paths(self.context, paths)

    def _tree_selection_changed(self):
        items = self.tree.selected_items()
        if not items:
            return
        item = items[-1]  # take the last item
        path = item.data(0, Qt.UserRole)
        if not self.context.ops.exists(path):
            return
        commit = parse_patch(path)
        self.diffwidget.set_details(
            commit.oid, commit.author, commit.email, commit.date, commit.summary
        )
        self.diffwidget.set_diff(commit.diff)

    def export_state(self):
        """Export persistent settings"""
        state = super().export_state()
        state['sizes'] = get(self.splitter)
        return state

    def apply_state(self, state):
        """Apply persistent settings"""
        result = super().apply_state(state)
        try:
            self.splitter.setSizes(state['sizes'])
        except (AttributeError, KeyError, ValueError, TypeError):
            pass
        return result


class PatchTreeWidget(standard.DraggableTreeWidget):
    def add_paths(self, context: ApplicationContext, paths):
        patches = get_patches_from_paths(context, paths)
        if not patches:
            return
        items = []
        icon = icons.file_text()
        for patch in patches:
            item = QtWidgets.QTreeWidgetItem()
            flags = item.flags() & ~Qt.ItemIsDropEnabled
            item.setFlags(flags)
            item.setIcon(0, icon)
            item.setText(0, os.path.basename(patch))
            item.setData(0, Qt.UserRole, patch)
            item.setToolTip(0, patch)
            items.append(item)
        self.addTopLevelItems(items)

    def remove_selected(self):
        idxs = self.selectedIndexes()
        rows = [idx.row() for idx in idxs]
        for row in sorted(rows, reverse=True):
            self.invisibleRootItem().takeChild(row)


class Commit:
    """Container for commit details"""

    def __init__(self):
        self.content = ''
        self.author = ''
        self.email = ''
        self.oid = ''
        self.summary = ''
        self.diff = ''
        self.date = ''


def parse_patch(path):
    content = core.read(path)
    commit = Commit()
    parse(content, commit)
    return commit


def parse(content, commit):
    """Parse commit details from a patch"""
    from_rgx = re.compile(r'^From (?P<oid>[a-f0-9]{40}) .*$')
    author_rgx = re.compile(r'^From: (?P<author>[^<]+) <(?P<email>[^>]+)>$')
    date_rgx = re.compile(r'^Date: (?P<date>.*)$')
    subject_rgx = re.compile(r'^Subject: (?P<summary>.*)$')

    commit.content = content

    lines = content.splitlines()
    for idx, line in enumerate(lines):
        match = from_rgx.match(line)
        if match:
            commit.oid = match.group('oid')
            continue

        match = author_rgx.match(line)
        if match:
            commit.author = match.group('author')
            commit.email = match.group('email')
            continue

        match = date_rgx.match(line)
        if match:
            commit.date = match.group('date')
            continue

        match = subject_rgx.match(line)
        if match:
            commit.summary = match.group('summary')
            commit.diff = '\n'.join(lines[idx + 1 :])
            break
