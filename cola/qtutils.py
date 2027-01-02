"""Miscellaneous Qt utility functions."""
from __future__ import annotations
import os
from collections.abc import Callable
from typing import TYPE_CHECKING
from typing import Any
from typing import Union

try:
    from typing import TypeAlias
except ImportError:
    TypeAlias = Union

import qtpy
from qtpy import QtCore
from qtpy import QtGui
from qtpy import QtWidgets
from qtpy import compat
from qtpy.QtCore import Qt
from qtpy.QtCore import Signal

try:
    import AppKit
except ImportError:
    AppKit = None

from . import cmd
from . import core
from . import hotkeys
from . import icons
from . import utils
from .i18n import N_
from .models import prefs
from .widgets import defs

if TYPE_CHECKING:
    from qtpy.QtCore import QCoreApplication
    from qtpy.QtCore import QEvent
    from qtpy.QtCore import QMimeData

    from .app import ApplicationContext

STRETCH = object()
SKIPPED = object()


def active_window() -> QtWidgets.QWidget:
    """Return the active window for the current application"""
    return QtWidgets.QApplication.activeWindow()


def current_palette() -> QtGui.QPalette:
    """Return the QPalette for the current application"""
    return QtWidgets.QApplication.instance().palette()


def connect_action(action: Any, func: Callable) -> None:
    """Connect an action to a function"""
    action.triggered[bool].connect(lambda x: func(), type=Qt.QueuedConnection)


def connect_action_bool(action: QtWidgets.QAction, func: Callable) -> None:
    """Connect a triggered(bool) action to a function"""
    action.triggered[bool].connect(func, type=Qt.QueuedConnection)


def connect_button(button: QtWidgets.QAbstractButton, func: Callable) -> None:
    """Connect a button to a function"""
    # Some versions of Qt send the `bool` argument to the clicked callback,
    # and some do not.  The lambda consumes all callback-provided arguments.
    button.clicked.connect(lambda *args, **kwargs: func(), type=Qt.QueuedConnection)


def connect_checkbox(widget: QtWidgets.QCheckBox, func: Callable) -> None:
    """Connect a checkbox to a function taking bool"""
    widget.clicked.connect(lambda value: func(value), type=Qt.QueuedConnection)


def connect_released(button: QtWidgets.QAbstractButton, func) -> None:
    """Connect a button to a function"""
    button.released.connect(func, type=Qt.QueuedConnection)


def button_action(button: QtWidgets.QAbstractButton, action: QtWidgets.QAction) -> None:
    """Make a button trigger an action"""
    connect_button(button, action.trigger)


def connect_toggle(toggle: QtWidgets.QAbstractButton, func: Callable) -> None:
    """Connect a toggle button to a function"""
    toggle.toggled.connect(func, type=Qt.QueuedConnection)


def disconnect(signal: Signal) -> None:
    """Disconnect signal from all slots"""
    try:
        signal.disconnect()
    except TypeError:  # allow unconnected slots
        pass


def get(widget: QtWidgets.QWidget, default=None):
    """Query a widget for its python value"""
    if hasattr(widget, 'isChecked'):
        value = widget.isChecked()
    elif hasattr(widget, 'value'):
        value = widget.value()
    elif hasattr(widget, 'text'):
        value = widget.text()
    elif hasattr(widget, 'toPlainText'):
        value = widget.toPlainText()
    elif hasattr(widget, 'sizes'):
        value = widget.sizes()
    elif hasattr(widget, 'date'):
        value = widget.date().toString(Qt.ISODate)
    else:
        value = default
    return value


def hbox(margin: int, spacing: int, *items: Any) -> QtWidgets.QBoxLayout:
    """Create an HBoxLayout with the specified sizes and items"""
    return box(QtWidgets.QHBoxLayout, margin, spacing, *items)


def vbox(margin: int, spacing: int, *items: Any) -> QtWidgets.QBoxLayout:
    """Create a VBoxLayout with the specified sizes and items"""
    return box(QtWidgets.QVBoxLayout, margin, spacing, *items)


def buttongroup(*items: Any) -> QtWidgets.QButtonGroup:
    """Create a QButtonGroup for the specified items"""
    group = QtWidgets.QButtonGroup()
    for i in items:
        group.addButton(i)
    return group


def set_margin(layout, margin: int) -> None:
    """Set the content margins for a layout"""
    layout.setContentsMargins(margin, margin, margin, margin)


def box(cls, margin: int, spacing: int, *items: Any) -> QtWidgets.QBoxLayout:
    """Create a QBoxLayout with the specified sizes and items"""
    stretch = STRETCH
    skipped = SKIPPED
    layout = cls()
    layout.setSpacing(spacing)
    set_margin(layout, margin)

    for i in items:
        if isinstance(i, QtWidgets.QWidget):
            layout.addWidget(i)
        elif isinstance(
            i,
            (
                QtWidgets.QHBoxLayout,
                QtWidgets.QVBoxLayout,
                QtWidgets.QFormLayout,
                QtWidgets.QLayout,
            ),
        ):
            layout.addLayout(i)
        elif i is stretch:
            layout.addStretch()
        elif i is skipped:
            continue
        elif isinstance(i, int):
            layout.addSpacing(i)

    return layout


def form(
    margin: int, spacing: int, *widgets: QtWidgets.QWidget
) -> QtWidgets.QFormLayout:
    """Create a QFormLayout with the specified sizes and items"""
    layout = QtWidgets.QFormLayout()
    layout.setSpacing(spacing)
    layout.setFieldGrowthPolicy(QtWidgets.QFormLayout.ExpandingFieldsGrow)
    set_margin(layout, margin)

    for idx, (name, widget) in enumerate(widgets):
        if isinstance(name, str):
            layout.addRow(name, widget)
        else:
            layout.setWidget(idx, QtWidgets.QFormLayout.LabelRole, name)
            layout.setWidget(idx, QtWidgets.QFormLayout.FieldRole, widget)

    return layout


def grid(
    margin: int, spacing: int, *widgets: QtWidgets.QWidget
) -> QtWidgets.QGridLayout:
    """Create a QGridLayout with the specified sizes and items"""
    layout = QtWidgets.QGridLayout()
    layout.setSpacing(spacing)
    set_margin(layout, margin)

    for row in widgets:
        item = row[0]
        if isinstance(item, QtWidgets.QWidget):
            layout.addWidget(*row)
        elif isinstance(item, QtWidgets.QLayoutItem):
            layout.addItem(*row)

    return layout


def splitter(orientation: Qt.Horizontal | Qt.Vertical, *widgets: QtWidgets.QWidget):
    """Create a splitter over the specified widgets

    :param orientation: Qt.Horizontal or Qt.Vertical

    """
    layout = QtWidgets.QSplitter()
    layout.setOrientation(orientation)
    layout.setHandleWidth(defs.handle_width)
    layout.setChildrenCollapsible(True)

    for idx, widget in enumerate(widgets):
        layout.addWidget(widget)
        layout.setStretchFactor(idx, 1)

    # Workaround for Qt not setting the WA_Hover property for QSplitter
    # Cf. https://bugreports.qt.io/browse/QTBUG-13768
    layout.handle(1).setAttribute(Qt.WA_Hover)

    return layout


def label(
    text: str | None = None,
    align: Qt.Alignment | Qt.AlignmentFlag | None = None,
    fmt: Qt.TextFormat | None = None,
    selectable: bool = True,
    tooltip: str | None = None,
    parent: QtWidgets.QWidget | None = None,
) -> QtWidgets.QLabel:
    """Create a QLabel with the specified properties"""
    widget = QtWidgets.QLabel(parent)
    if align is not None:
        widget.setAlignment(align)
    if fmt is not None:
        widget.setTextFormat(fmt)
    if selectable:
        widget.setTextInteractionFlags(Qt.TextBrowserInteraction)
        widget.setOpenExternalLinks(True)
    if text:
        widget.setText(text)
    if tooltip:
        widget.setToolTip(tooltip)
    return widget


def plain_text_label(
    text: str | None = None,
    align: Qt.Alignment | Qt.AlignmentFlag | None = None,
    selectable: bool = True,
    tooltip: str | None = None,
    parent: QtWidgets.QWidget | None = None,
) -> QtWidgets.QLabel:
    """Create a QLabel that display plain text"""
    return label(
        text=text,
        align=align,
        fmt=Qt.PlainText,
        selectable=selectable,
        tooltip=tooltip,
        parent=parent,
    )


def pixmap_label(
    icon: QtGui.QIcon,
    width: int,
    height: int | None = None,
    tooltip: str | None = None,
    parent: QtWidgets.QWidget | None = None,
) -> QtWidgets.QLabel:
    """Create a QLabel that displays a pixmap"""
    if height is None:
        height = width
    widget = QtWidgets.QLabel(parent)
    pixmap = icon.pixmap(width, height)
    widget.setPixmap(pixmap)
    if tooltip:
        widget.setToolTip(tooltip)
    return widget


class ComboBox(QtWidgets.QComboBox):
    """Custom read-only combo box with a convenient API"""

    def __init__(
        self, items=None, editable: bool = False, parent=None, transform=None
    ) -> None:
        super().__init__(parent)
        self.setEditable(editable)
        self.transform = transform
        self.item_data = []
        if items:
            self.addItems(items)
            self.item_data.extend(items)

    def set_index(self, idx: int) -> None:
        idx = utils.clamp(idx, 0, self.count() - 1)
        self.setCurrentIndex(idx)

    def set_index_if_enabled(self, idx: int) -> None:
        """Set the current index while ignoring disabled items"""
        idx = utils.clamp(idx, 0, self.count() - 1)
        model = self.model()
        if model is None:
            return
        item = model.item(idx)
        if item is None:
            return
        if item.isEnabled():
            self.setCurrentIndex(idx)

    def current_index(self) -> int:
        """Return the index of the currently selected item"""
        return self.currentIndex()

    def set_item_enabled(self, idx: int, enabled: bool) -> None:
        """Enable an item on this combobox"""
        model = self.model()
        if model is None:
            return
        item = model.item(idx)
        if item is None:
            return
        item.setEnabled(enabled)
        # If the current item became disabled then select the first non-disabled item.
        if not enabled and idx == self.currentIndex():
            for item_idx in range(len(self.item_data)):
                item = model.item(item_idx)
                if item is not None and item.isEnabled():
                    self.setCurrentIndex(item_idx)
                    break

    def add_item(self, text: str, data: Any = None) -> None:
        if data is None:
            data = text
        self.addItem(text)
        self.item_data.append(data)

    def value(self) -> Any:
        """Return the current data"""
        return self.item_data[self.currentIndex()]

    def values(self) -> Any:
        """Return all of the valid values"""
        return self.item_data

    def set_value(self, value: Any) -> None:
        """Set the value to one of the known values"""
        if self.transform:
            value = self.transform(value)
        try:
            index = self.item_data.index(value)
        except ValueError:
            index = 0
        self.setCurrentIndex(index)

    def set_current_value(self, value: str) -> None:
        """Set the current value irrespective of the preset values"""
        self.setCurrentText(value)

    def current_value(self) -> str:
        """Return the current value irrespective of the preset values"""
        return self.currentText()


def combo(
    items: list[Any],
    editable: bool = False,
    tooltip: str = '',
    parent: QtWidgets.QWidget | None = None,
) -> ComboBox:
    """Create a readonly (by default) combo box from a list of items"""
    combobox = ComboBox(editable=editable, items=items, parent=parent)
    if tooltip:
        combobox.setToolTip(tooltip)
    return combobox


def combo_mapped(
    data: Any,
    editable: bool = False,
    transform: Any = None,
    parent: QtWidgets.QWidget | None = None,
) -> ComboBox:
    """Create a readonly (by default) combo box from a list of items"""
    widget = ComboBox(editable=editable, transform=transform, parent=parent)
    for k, v in data:
        widget.add_item(k, data=v)
    return widget


def textbrowser(text: str | None = None) -> QtWidgets.QTextBrowser:
    """Create a QTextBrowser for the specified text"""
    widget = QtWidgets.QTextBrowser()
    widget.setOpenExternalLinks(True)
    if text:
        widget.setText(text)
    return widget


def link(url: str, text: str, palette: QtGui.QPalette | None = None) -> str:
    if palette is None:
        palette = QtGui.QPalette()

    color = palette.color(QtGui.QPalette.WindowText)
    rgb_color = f'rgb({color.red()}, {color.green()}, {color.blue()})'
    scope = {'rgb': rgb_color, 'text': text, 'url': url}

    return """
        <a style="font-style: italic; text-decoration: none; color: {rgb};"
            href="{url}">
            {text}
        </a>
    """.format(
        **scope
    )


def add_completer(widget: QtWidgets.QWidget, items: list[Any]) -> None:
    """Add simple completion to a widget"""
    completer = QtWidgets.QCompleter(items, widget)
    completer.setCaseSensitivity(Qt.CaseInsensitive)
    completer.setCompletionMode(QtWidgets.QCompleter.InlineCompletion)
    widget.setCompleter(completer)


def prompt(
    msg: str,
    title: str | None = None,
    text: str = '',
    parent: QtWidgets.QWidget | None = None,
) -> tuple[str, bool | None]:
    """Presents the user with an input widget and returns the input."""
    if title is None:
        title = msg
    if parent is None:
        parent = active_window()
    result = QtWidgets.QInputDialog.getText(
        parent, title, msg, QtWidgets.QLineEdit.Normal, text
    )
    return (result[0], result[1])


def prompt_n(msg: str, inputs: Any) -> tuple[bool, list[Any]]:
    """Presents the user with N input widgets and returns the results"""
    dialog = QtWidgets.QDialog(active_window())
    dialog.setWindowModality(Qt.WindowModal)
    dialog.setWindowTitle(msg)

    long_value = msg
    for k, v in inputs:
        if len(k + v) > len(long_value):
            long_value = k + v

    min_width = min(720, text_width(dialog.font(), long_value) + 100)
    dialog.setMinimumWidth(min_width)

    ok_b = ok_button(msg, enabled=False)
    close_b = close_button()

    form_widgets = []

    def get_values():
        return [pair[1].text().strip() for pair in form_widgets]

    for name, value in inputs:
        lineedit = QtWidgets.QLineEdit()
        # Enable the OK button only when all fields have been populated
        lineedit.textChanged.connect(
            lambda x: ok_b.setEnabled(all(get_values())), type=Qt.QueuedConnection
        )
        if value:
            lineedit.setText(value)
        form_widgets.append((name, lineedit))

    # layouts
    form_layout = form(defs.no_margin, defs.button_spacing, *form_widgets)
    button_layout = hbox(defs.no_margin, defs.button_spacing, STRETCH, close_b, ok_b)
    main_layout = vbox(defs.margin, defs.button_spacing, form_layout, button_layout)
    dialog.setLayout(main_layout)

    # connections
    connect_button(ok_b, dialog.accept)
    connect_button(close_b, dialog.reject)

    accepted = dialog.exec_() == QtWidgets.QDialog.Accepted
    text = get_values()
    success = accepted and all(text)
    return (success, text)


def standard_item_type_value(value: Any) -> Any:
    """Return a custom UserType for use in QTreeWidgetItem.type() overrides"""
    return custom_item_type_value(QtGui.QStandardItem, value)


def graphics_item_type_value(value: Any) -> Any:
    """Return a custom UserType for use in QGraphicsItem.type() overrides"""
    return custom_item_type_value(QtWidgets.QGraphicsItem, value)


def custom_item_type_value(cls, value: Any) -> Any:
    """Return a custom cls.UserType for use in cls.type() overrides"""
    user_type = enum_value(cls.UserType)
    return user_type + value


def enum_value(value: Any) -> Any:
    """Qt6 has enums with an inner '.value' attribute."""
    if hasattr(value, 'value'):
        value = value.value
    return value


class TreeWidgetItem(QtWidgets.QTreeWidgetItem):
    TYPE = standard_item_type_value(101)

    def __init__(self, path, icon, deleted) -> None:
        QtWidgets.QTreeWidgetItem.__init__(self)
        self.path = path
        self.deleted = deleted
        self.setIcon(0, icons.from_name(icon))
        self.setText(0, path)

    def type(self):
        return self.TYPE


def paths_from_indexes(
    context: ApplicationContext,
    model: Any,
    indexes: list[int],
    item_type=TreeWidgetItem.TYPE,
    item_filter=None,
):
    """Return paths from a list of QStandardItemModel indexes"""
    items = [model.itemFromIndex(i) for i in indexes]
    return paths_from_items(
        context, items, item_type=item_type, item_filter=item_filter
    )


def _true_filter(context: ApplicationContext, _value) -> bool:
    return True


def paths_from_items(
    context: ApplicationContext,
    items: Any,
    item_type=TreeWidgetItem.TYPE,
    item_filter: Any = None,
):
    """Return a list of paths from a list of items"""
    if item_filter is None:
        item_filter = _true_filter
    return [i.path for i in items if i.type() == item_type and item_filter(context, i)]


def tree_selection(tree_item: QtWidgets.QTreeWidgetItem, items: list[Any]) -> list[Any]:
    """Returns an array of model items that correspond to the selected
    QTreeWidgetItem children"""
    selected = []
    count = min(tree_item.childCount(), len(items))
    for idx in range(count):
        if tree_item.child(idx).isSelected():
            selected.append(items[idx])

    return selected


def tree_selection_items(tree_item: QtWidgets.QTreeWidgetItem):
    """Returns selected widget items"""
    selected = []
    for idx in range(tree_item.childCount()):
        child = tree_item.child(idx)
        if child.isSelected():
            selected.append(child)

    return selected


def selected_item(list_widget: QtWidgets.QListWidget, items: Any):
    """Returns the model item that corresponds to the selected QListWidget
    row."""
    widget_items = list_widget.selectedItems()
    if not widget_items:
        return None
    widget_item = widget_items[0]
    row = list_widget.row(widget_item)
    if row < len(items):
        item = items[row]
    else:
        item = None
    return item


def selected_items(list_widget: QtWidgets.QListWidget, items: Any):
    """Returns an array of model items that correspond to the selected
    QListWidget rows."""
    item_count = len(items)
    selected = []
    for widget_item in list_widget.selectedItems():
        row = list_widget.row(widget_item)
        if row < item_count:
            selected.append(items[row])
    return selected


def open_file(title: str, directory: str | None = None) -> tuple[Any, Any]:
    """Creates an Open File dialog and returns a filename."""
    result = compat.getopenfilename(
        parent=active_window(), caption=title, basedir=directory
    )
    return result[0]


def open_files(
    title: str, directory: str | None = None, filters: str = ''
) -> tuple[Any, Any]:
    """Creates an Open File dialog and returns a list of filenames."""
    result = compat.getopenfilenames(
        parent=active_window(), caption=title, basedir=directory, filters=filters
    )
    return result[0]


def _enum_value(value: Any) -> Any:
    """Resolve Qt6 enum values"""
    if hasattr(value, 'value'):
        return value.value
    return value


def opendir_dialog(caption: Any, path: str) -> str:
    """Prompts for a directory path"""
    options = QtWidgets.QFileDialog.Option(
        _enum_value(QtWidgets.QFileDialog.Directory)
        | _enum_value(QtWidgets.QFileDialog.DontResolveSymlinks)
        | _enum_value(QtWidgets.QFileDialog.ReadOnly)
        | _enum_value(QtWidgets.QFileDialog.ShowDirsOnly)
    )
    return compat.getexistingdirectory(
        parent=active_window(), caption=caption, basedir=path, options=options
    )


def save_as(filename: str, title: str = 'Save As...') -> str:
    """Creates a Save File dialog and returns a filename."""
    result = compat.getsavefilename(
        parent=active_window(), caption=title, basedir=filename
    )
    return result[0]


def existing_file(directory: Any, title: str = 'Open File...') -> tuple[Any, Any]:
    """Creates an OpenSave File dialog and returns a filename."""
    result = compat.getopenfilename(
        parent=active_window(), caption=title, basedir=directory
    )
    return result[0]


def copy_path(
    context: ApplicationContext, filename: str, absolute: bool = True
) -> None:
    """Copy a filename to the clipboard"""
    if filename is None:
        return
    if absolute:
        filename = context.ops.abspath(filename)
    set_clipboard(filename)


def set_clipboard(text: str) -> None:
    """Sets the copy/paste buffer to text."""
    if not text:
        return
    clipboard = QtWidgets.QApplication.clipboard()
    clipboard.setText(text, QtGui.QClipboard.Clipboard)
    if not core.IS_DARWIN and not core.IS_WIN32:
        clipboard.setText(text, QtGui.QClipboard.Selection)
    persist_clipboard(text)


def persist_clipboard_macos(text: str) -> None:
    """Write text to the macOS NSPasteboard so it survives app exit.

    Qt's QClipboard on macOS does not always hand a persistent copy of the
    string to the system pasteboard, so the clipboard contents can be lost
    when git-cola exits. Writing through AppKit's NSPasteboard ensures the
    pasteboard server retains its own copy.

    C.f. https://developer.apple.com/documentation/appkit/nspasteboard
    """
    if AppKit is None:
        return
    try:
        pasteboard = AppKit.NSPasteboard.generalPasteboard()
        pasteboard.clearContents()
        pasteboard.setString_forType_(text, AppKit.NSPasteboardTypeString)
    except Exception:  # noqa: BLE001 -- never let clipboard errors crash the UI
        pass


def persist_clipboard(text: str | None = None) -> None:
    """Persist the clipboard

    X11 stores only a reference to the clipboard data.
    Send a clipboard event to force a copy of the clipboard to occur.
    This ensures that the clipboard is present after git-cola exits.
    Otherwise, the reference is destroyed on exit.

    On MacOS, Qt does not always hand a persistent copy of the clipboard
    to the system pasteboard, so we write through AppKit's NSPasteboard
    when `text` is provided.

    C.f. https://stackoverflow.com/questions/2007103/how-can-i-disable-clear-of-clipboard-on-exit-of-pyqt4-application

    """
    if core.IS_DARWIN:
        if text is not None:
            persist_clipboard_macos(text)
        return
    clipboard = QtWidgets.QApplication.clipboard()
    event = QtCore.QEvent(QtCore.QEvent.Clipboard)
    QtWidgets.QApplication.sendEvent(clipboard, event)


def add_action_bool(
    widget: QtWidgets.QWidget, text: str, func: Callable, checked: bool, *shortcuts: Any
) -> QtGui.QAction:
    tip = text
    action = _add_action(widget, text, tip, func, connect_action_bool, *shortcuts)
    action.setCheckable(True)
    action.setChecked(checked)
    return action


def add_action(
    widget: QtWidgets.QWidget, text: str | None, func: Callable, *shortcuts
) -> QtGui.QAction:
    """Create a QAction and bind it to the `func` callback and hotkeys"""
    tip = text
    return _add_action(widget, text, tip, func, connect_action, *shortcuts)


def add_action_with_icon(
    widget: QtWidgets.QWidget,
    icon: QtGui.QIcon,
    text: str | None,
    func: Callable,
    *shortcuts: Any,
) -> QtGui.QAction:
    """Create a QAction using a custom icon bound to the `func` callback and hotkeys"""
    tip = text
    action = _add_action(widget, text, tip, func, connect_action, *shortcuts)
    action.setIcon(icon)
    return action


def add_action_with_tooltip(
    widget: QtWidgets.QWidget,
    text: str | None,
    tip: str | None,
    func: Callable,
    *shortcuts: Any,
) -> QtGui.QAction:
    """Create an action with a tooltip"""
    return _add_action(widget, text, tip, func, connect_action, *shortcuts)


def add_action_with_icon_and_tooltip(
    widget: QtWidgets.QWidget,
    icon: QtGui.QIcon,
    text: str | None,
    tip: str | None,
    func: Callable,
    *shortcuts: Any,
) -> QtGui.QAction:
    """Create an action with an icon and tooltip"""
    action = _add_action(widget, text, tip, func, connect_action, *shortcuts)
    action.setIcon(icon)
    return action


def menu_separator(widget: QtWidgets.QWidget, text: str = ''):
    """Return a QAction whose isSeparator() returns true. Used in context menus"""
    action = QtWidgets.QAction(text, widget)
    action.setSeparator(True)
    return action


def _add_action(
    widget: QtWidgets.QWidget,
    text: str | None,
    tip: str | None,
    func: Callable,
    connect: Any,
    *shortcuts: Any,
) -> QtGui.QAction:
    action = QtWidgets.QAction(text, widget)
    if hasattr(action, 'setIconVisibleInMenu'):
        action.setIconVisibleInMenu(True)
    if tip:
        action.setStatusTip(tip)
    connect(action, func)
    if shortcuts:
        action.setShortcuts(shortcuts)
        if hasattr(Qt, 'WidgetWithChildrenShortcut'):
            action.setShortcutContext(Qt.WidgetWithChildrenShortcut)
        widget.addAction(action)
    return action


def set_selected_item(widget: QtWidgets.QWidget, idx: int) -> None:
    """Sets the currently selected item to the item at index idx."""
    if isinstance(widget, QtWidgets.QTreeWidget):
        item = widget.topLevelItem(idx)
        if item:
            item.setSelected(True)
            widget.setCurrentItem(item)


def add_items(widget: QtWidgets.QWidget, items: list[Any]) -> None:
    """Adds items to a widget."""
    for item in items:
        if item is None:
            continue
        widget.addItem(item)


def set_items(widget: QtWidgets.QWidget, items: list[Any]) -> None:
    """Clear the existing widget contents and set the new items."""
    widget.clear()
    add_items(widget, items)


def create_treeitem(
    filename: str, staged: bool = False, deleted: bool = False, untracked: bool = False
) -> TreeWidgetItem:
    """Given a filename, return a TreeWidgetItem for a status widget

    "staged", "deleted, and "untracked" control which icon is used.

    """
    icon_name = icons.status(filename, deleted, staged, untracked)
    icon = icons.name_from_basename(icon_name)
    return TreeWidgetItem(filename, icon, deleted=deleted)


def add_close_action(widget: QtWidgets.QWidget) -> QtGui.QAction:
    """Adds close action and shortcuts to a widget."""
    return add_action(widget, N_('Close...'), widget.close, hotkeys.CLOSE, hotkeys.QUIT)


def add_undo_action(
    context: ApplicationContext, widget: QtWidgets.QWidget, add_hotkey: bool = False
) -> QtGui.QAction:
    """Create an Undo action"""
    action = add_action_with_icon(
        widget,
        icons.undo(),
        N_('Undo'),
        lambda: cmd.undo(context),
    )
    action.setEnabled(False)
    if add_hotkey:
        action.setShortcut(hotkeys.UNDO)
        if hasattr(Qt, 'WidgetWithChildrenShortcut'):
            action.setShortcutContext(Qt.WidgetWithChildrenShortcut)
        widget.addAction(action)
    return action


def add_redo_action(
    context: ApplicationContext, widget: QtWidgets.QWidget, add_hotkey: bool = False
) -> QtGui.QAction:
    """Create a Redo action"""
    action = add_action_with_icon(
        widget,
        icons.redo(),
        N_('Redo'),
        lambda: cmd.redo(context),
    )
    action.setEnabled(False)
    if add_hotkey:
        action.setShortcut(hotkeys.REDO)
        if hasattr(Qt, 'WidgetWithChildrenShortcut'):
            action.setShortcutContext(Qt.WidgetWithChildrenShortcut)
        widget.addAction(action)
    return action


def app() -> QCoreApplication | None:
    """Return the current application"""
    return QtWidgets.QApplication.instance()


def desktop_size() -> tuple[int, int]:
    rect = app().primaryScreen().geometry()
    return (rect.width(), rect.height())


def center_on_screen(widget: QtWidgets.QWidget) -> None:
    """Move widget to the center of the default screen"""
    width, height = desktop_size()
    center_x = width // 2
    center_y = height // 2
    widget.move(center_x - widget.width() // 2, center_y - widget.height() // 2)


def default_size(
    parent: QtWidgets.QWidget, width: int, height: int, use_parent_height: bool = True
) -> tuple[int, int]:
    """Return the parent's size, or the provided defaults"""
    if parent is not None:
        width = parent.width()
        if use_parent_height:
            height = parent.height()
    return (width, height)


def default_monospace_font() -> QtGui.QFont:
    if core.IS_DARWIN:
        family = 'Monaco'
    elif core.IS_WIN32:
        family = 'Courier'
    else:
        family = 'Monospace'
    mfont = QtGui.QFont()
    mfont.setFamily(family)
    return mfont


def diff_font_str(context) -> str:
    cfg = context.cfg
    font_str = cfg.get(prefs.FONTDIFF)
    if not font_str:
        font_str = default_monospace_font().toString()
    return font_str


def diff_font(context) -> QtGui.QFont:
    return font_from_string(diff_font_str(context))


def font_from_string(string) -> QtGui.QFont:
    qfont = QtGui.QFont()
    qfont.fromString(string)
    return qfont


def create_button(
    text: str = '',
    layout: Any = None,
    tooltip: str | None = None,
    icon: QtGui.QIcon | None = None,
    enabled: bool = True,
    default: bool = False,
) -> QtWidgets.QPushButton:
    """Create a button, set its title, and add it to the parent."""
    button = QtWidgets.QPushButton()
    button.setCursor(Qt.PointingHandCursor)
    button.setFocusPolicy(Qt.NoFocus)
    if text:
        button.setText(' ' + text)
    if icon is not None:
        button.setIcon(icon)
        button.setIconSize(QtCore.QSize(defs.small_icon, defs.small_icon))
    if tooltip is not None:
        button.setToolTip(tooltip)
    if layout is not None:
        layout.addWidget(button)
    if not enabled:
        button.setEnabled(False)
    if default:
        button.setDefault(True)
    return button


def tool_button() -> QtWidgets.QToolButton:
    """Create a flat border-less button"""
    button = QtWidgets.QToolButton()
    button.setPopupMode(QtWidgets.QToolButton.InstantPopup)
    button.setCursor(Qt.PointingHandCursor)
    button.setFocusPolicy(Qt.NoFocus)
    # Highlight colors
    palette = QtGui.QPalette()
    highlight = palette.color(QtGui.QPalette.Highlight)
    highlight_rgb = rgb_css(highlight)

    button.setStyleSheet(
        f"""
        /* No borders */
        QToolButton {{
            border: none;
            background-color: none;
        }}
        /* Hide the menu indicator */
        QToolButton::menu-indicator {{
            image: none;
        }}
        QToolButton:hover {{
            border: {defs.border}px solid {highlight_rgb};
        }}
    """
    )
    return button


def create_action_button(
    tooltip: str | None = None,
    icon: QtGui.QIcon | None = None,
    visible: bool | None = None,
) -> QtWidgets.QToolButton:
    """Create a small tool button for use in dock title widgets"""
    button = tool_button()
    if tooltip is not None:
        button.setToolTip(tooltip)
    if icon is not None:
        button.setIcon(icon)
        button.setIconSize(QtCore.QSize(defs.small_icon, defs.small_icon))
    if visible is not None:
        button.setVisible(visible)
    return button


def ok_button(
    text: str,
    default: bool = True,
    enabled: bool = True,
    icon: QtGui.QIcon | None = None,
) -> QtWidgets.QPushButton:
    if icon is None:
        icon = icons.ok()
    return create_button(text=text, icon=icon, default=default, enabled=enabled)


def close_button(
    text: str | None = None, icon: QtGui.QIcon | None = None
) -> QtWidgets.QPushButton:
    text = text or N_('Close')
    icon = icons.mkicon(icon, icons.close)
    return create_button(text=text, icon=icon)


def edit_button(enabled: bool = True, default: bool = False) -> QtWidgets.QPushButton:
    return create_button(
        text=N_('Edit'), icon=icons.edit(), enabled=enabled, default=default
    )


def refresh_button(
    enabled: bool = True, default: bool = False
) -> QtWidgets.QPushButton:
    return create_button(
        text=N_('Refresh'), icon=icons.sync(), enabled=enabled, default=default
    )


def checkbox(text: str = '', tooltip: str = '', checked=None) -> QtWidgets.QCheckBox:
    """Create a checkbox"""
    return _checkbox(QtWidgets.QCheckBox, text, tooltip, checked)


def radio(text: str = '', tooltip: str = '', checked=None) -> QtWidgets.QRadioButton:
    """Create a radio button"""
    return _checkbox(QtWidgets.QRadioButton, text, tooltip, checked)


def _checkbox(cls, text: str, tooltip: str, checked: bool) -> QtWidgets.QWidget:
    """Create a widget and apply properties"""
    widget = cls()
    if text:
        widget.setText(text)
    if tooltip:
        widget.setToolTip(tooltip)
    if checked is not None:
        widget.setChecked(checked)
    return widget


class DockTitleBarWidget(QtWidgets.QFrame):
    """Provides a dockwidget titlebar that can be extended with custom widgets"""

    def __init__(
        self, parent, title: str, stretch: bool = True, hide_title: bool = False
    ) -> None:
        QtWidgets.QFrame.__init__(self, parent)
        self._natural_height = 0
        self.setAutoFillBackground(True)
        self.label = QtWidgets.QLabel(title, self)
        self.label.setCursor(Qt.OpenHandCursor)
        font = self.label.font()
        font.setPointSize(defs.action_text)
        self.label.setFont(font)
        if hide_title:
            self.label.hide()

        self.close_button = create_action_button(
            tooltip=N_('Close'), icon=icons.close()
        )

        self.toggle_button = create_action_button(
            tooltip=N_('Detach'), icon=icons.external()
        )
        self.toggle_button.hide()

        self.corner_layout = hbox(defs.no_margin, defs.spacing)
        self.title_layout = hbox(defs.no_margin, defs.button_spacing, self.label)

        if stretch:
            separator = STRETCH
        else:
            separator = SKIPPED

        self.main_layout = hbox(
            defs.small_margin,
            defs.titlebar_spacing,
            self.title_layout,
            separator,
            self.corner_layout,
            self.toggle_button,
            self.close_button,
        )
        self.setLayout(self.main_layout)

        connect_button(self.toggle_button, self.toggle_floating)
        connect_button(self.close_button, self.toggle_visibility)

    def sizeHint(self) -> QtCore.QSize:
        """Use a common height so that neighboring title bars line up"""
        hint = super().sizeHint()
        heights = [
            QtWidgets.QFrame.sizeHint(titlebar).height()
            for titlebar in self._sibling_titlebars()
        ]
        hint.setHeight(max([hint.height()] + heights))
        return hint

    def event(self, event: QtCore.QEvent) -> bool:
        """Let the other title bars know when our natural height changes"""
        result = super().event(event)
        if event.type() in (
            QtCore.QEvent.FontChange,
            QtCore.QEvent.LayoutRequest,
            QtCore.QEvent.StyleChange,
        ):
            height = QtWidgets.QFrame.sizeHint(self).height()
            if height != self._natural_height:
                self._natural_height = height
                for titlebar in self._sibling_titlebars():
                    titlebar.updateGeometry()
        return result

    def _sibling_titlebars(self) -> list[QtWidgets.QWidget]:
        """Return the title bars of all of the window's dock widgets"""
        dock = self.parent()
        window = dock.parent() if dock is not None else None
        docks = getattr(window, 'dockwidgets', [])
        titlebars = [dock.titleBarWidget() for dock in docks]
        return [titlebar for titlebar in titlebars if titlebar is not None]

    def toggle_floating(self) -> None:
        """Toggle between floating and embedded modes"""
        self.parent().setFloating(not self.parent().isFloating())

    def toggle_visibility(self) -> None:
        """Toggle visibility of the dock widget"""
        self.parent().toggleViewAction().trigger()

    def set_title(self, title) -> None:
        """Set the title text"""
        self.label.setText(title)

    def add_title_widget(self, widget) -> None:
        """Add widgets to the title area"""
        self.title_layout.addWidget(widget)

    def add_corner_widget(self, widget) -> None:
        """Add widgets to the corner area"""
        self.corner_layout.addWidget(widget)

    def update_floating(self) -> None:
        """Refresh the floating state"""
        self.set_floating(self.parent().isFloating())

    def set_floating(self, floating: bool) -> None:
        """Update state in response to floating state changes"""
        if floating:
            tooltip = N_('Attach')
        else:
            tooltip = N_('Detach')
        self.toggle_button.setToolTip(tooltip)
        self.toggle_button.setVisible(floating)


def create_dock(
    name: str,
    title: str,
    parent: Any,
    stretch: bool = True,
    widget: QtWidgets.QWidget | None = None,
    func: Callable | None = None,
    hide_title: bool = False,
) -> QtWidgets.QDockWidget:
    """Create a dock widget and set it up accordingly."""
    dock = QtWidgets.QDockWidget(parent)
    dock.setWindowTitle(title)
    dock.setObjectName(name)
    titlebar = DockTitleBarWidget(dock, title, stretch=stretch, hide_title=hide_title)
    dock.setTitleBarWidget(titlebar)
    dock.setAutoFillBackground(True)
    dock.topLevelChanged.connect(titlebar.set_floating)
    if hasattr(parent, 'dockwidgets'):
        parent.dockwidgets.append(dock)
    if func:
        widget = func(dock)
    if widget:
        dock.setWidget(widget)
    return dock


def hide_dock(widget: QtWidgets.QWidget) -> None:
    widget.toggleViewAction().setChecked(False)
    widget.hide()


def create_menu(title: str, parent: Any) -> DebouncingMenu:
    """Create a menu and set its title."""
    qmenu = DebouncingMenu(title, parent)
    return qmenu


class DebouncingMenu(QtWidgets.QMenu):
    """Menu that debounces mouse release action i.e. stops it if occurred
    right after menu creation.

    Disables annoying behaviour when RMB is pressed to show menu, cursor is
    moved accidentally 1 px onto newly created menu and released causing to
    execute menu action
    """

    threshold_ms = 400

    def __init__(self, title: str, parent: Any) -> None:
        QtWidgets.QMenu.__init__(self, title, parent)
        self.created_at = utils.epoch_millis()
        if hasattr(self, 'setToolTipsVisible'):
            self.setToolTipsVisible(True)

    def mouseReleaseEvent(self, event: QEvent) -> None:
        threshold = DebouncingMenu.threshold_ms
        if (utils.epoch_millis() - self.created_at) > threshold:
            QtWidgets.QMenu.mouseReleaseEvent(self, event)


def add_menu(title: str, parent: Any) -> DebouncingMenu:
    """Create a menu and set its title."""
    menu = create_menu(title, parent)
    if hasattr(parent, 'addMenu'):
        parent.addMenu(menu)
    else:
        parent.addAction(menu.menuAction())
    return menu


def create_toolbutton(
    text: str | None = None,
    layout: Any = None,
    tooltip: str | None = None,
    icon: QtGui.QIcon | None = None,
    icon_size=defs.default_icon,
    repeat: bool = False,
) -> QtWidgets.QToolButton:
    button = tool_button()
    if icon is not None:
        button.setIcon(icon)
        button.setIconSize(QtCore.QSize(icon_size, icon_size))
    if text is not None:
        button.setText(' ' + text)
        button.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
    if tooltip is not None:
        button.setToolTip(tooltip)
    if repeat:
        button.setAutoRepeat(True)
    if layout is not None:
        layout.addWidget(button)
    return button


def create_toolbutton_with_callback(
    callback: Callable,
    text: str,
    icon: QtGui.QIcon,
    tooltip: str,
    layout: Any = None,
    repeat: bool = False,
) -> QtWidgets.QToolButton:
    """Create a tool button that runs the specified callback"""
    toolbutton = create_toolbutton(
        text=text, layout=layout, tooltip=tooltip, icon=icon, repeat=repeat
    )
    connect_button(toolbutton, callback)
    return toolbutton


def mimedata_from_paths(
    context, paths: list[str], include_urls: bool = True
) -> QMimeData:
    """Return mime data with a list of absolute path URLs

    Set `include_urls` to False to prevent URLs from being included
    in the mime data. This is useful in some terminals that do not gracefully handle
    multiple URLs being included in the payload.

    This allows the mime data to contain just plain a plain text value that we
    are able to format ourselves.

    Older versions of gnome-terminal expected a UTF-16 encoding, but that
    behavior is no longer needed.
    """
    abspaths = [context.ops.abspath(path) for path in paths]
    paths_text = core.list2cmdline(abspaths)

    # The text/x-moz-list format is always included by Qt, and doing
    # mimedata.removeFormat('text/x-moz-url') has no effect.
    # http://www.qtcentre.org/threads/44643-Dragging-text-uri-list-Qt-inserts-garbage
    #
    # Older versions of gnome-terminal expect UTF-16 encoded text, but other terminals,
    # e.g. terminator, expect UTF-8, so use cola.dragencoding to override the default.
    # NOTE: text/x-moz-url does not seem to be used/needed by modern versions of
    # gnome-terminal, kitty, and terminator.
    mimedata = QtCore.QMimeData()
    mimedata.setText(paths_text)
    if include_urls:
        urls = [QtCore.QUrl.fromLocalFile(path) for path in abspaths]
        encoding = context.cfg.get('cola.dragencoding', 'utf-16')
        encoded_text = core.encode(paths_text, encoding=encoding)
        mimedata.setUrls(urls)
        mimedata.setData('text/x-moz-url', encoded_text)

    return mimedata


def path_mimetypes(include_urls: bool = True) -> list[str]:
    """Return a list of mime types that we generate"""
    mime_types = [
        'text/plain',
        'text/plain;charset=utf-8',
    ]
    if include_urls:
        mime_types.append('text/uri-list')
        mime_types.append('text/x-moz-url')
    return mime_types


class BlockSignals:
    """Context manager for blocking a signals on a widget"""

    def __init__(self, *widgets: QtWidgets.QWidget) -> None:
        self.widgets = widgets
        self.values = []

    def __enter__(self):
        """Block Qt signals for all of the captured widgets"""
        self.values = [widget.blockSignals(True) for widget in self.widgets]
        return self

    def __exit__(
        self,
        exc_type,
        exc_val,
        exc_tb,
    ) -> None:
        """Restore Qt signals when we exit the scope"""
        for widget, value in zip(self.widgets, self.values):
            widget.blockSignals(value)


class Channel(QtCore.QObject):
    finished = Signal(object)
    result = Signal(object)


class Task(QtCore.QRunnable):
    """Run a task in the background and return the result using a Channel"""

    def __init__(self) -> None:
        QtCore.QRunnable.__init__(self)

        self.channel = Channel()
        self.result: tuple[Any, ...] | None = None
        # Python's garbage collector will try to double-free the task
        # once it's finished so disable the Qt auto-deletion.
        self.setAutoDelete(False)

    def run(self) -> None:
        self.result = self.task()
        self.channel.result.emit(self.result)
        self.channel.finished.emit(self)

    def task(self) -> tuple:
        """Perform a long-running task"""
        return ()

    def connect(self, handler: Any) -> None:
        self.channel.result.connect(handler, type=Qt.QueuedConnection)


class SimpleTask(Task):
    """Run a simple callable as a task"""

    def __init__(self, func: Callable, *args, **kwargs) -> None:
        Task.__init__(self)

        self.func = func
        self.args = args
        self.kwargs = kwargs

    def task(self):
        return self.func(*self.args, **self.kwargs)


class RunTask(QtCore.QObject):
    """Runs QRunnable instances and transfers control when they finish"""

    def __init__(self, parent=None) -> None:
        QtCore.QObject.__init__(self, parent)
        self.tasks = []
        self.task_details = {}
        self.threadpool = QtCore.QThreadPool.globalInstance()
        self.result_func = None

    def start(
        self, task: Task, progress: Any = None, finish: Any = None, result: Any = None
    ) -> None:
        """Start the task and register a callback"""
        self.result_func = result
        if progress is not None and hasattr(progress, 'start'):
            progress.start()

        # prevents garbage collection bugs in certain PyQt4 versions
        self.tasks.append(task)
        task_id = id(task)
        self.task_details[task_id] = (progress, finish, result)
        task.channel.finished.connect(self.finish, type=Qt.QueuedConnection)
        self.threadpool.start(task)

    def finish(self, task: Task) -> None:
        """The task has finished. Run the finish and result callbacks"""
        task_id = id(task)
        try:
            self.tasks.remove(task)
        except ValueError:
            pass
        try:
            progress, finish, result = self.task_details[task_id]
            del self.task_details[task_id]
        except KeyError:
            finish = progress = result = None

        if progress is not None:
            if hasattr(progress, 'stop'):
                progress.stop()
            progress.hide()

        if result is not None:
            result(task.result)

        if finish is not None:
            finish(task)

    def wait(self) -> None:
        """Wait until all tasks have finished processing"""
        self.threadpool.waitForDone()

    def run(self, fn: Callable, *args, **kwargs) -> None:
        """Run a task in the background"""
        task = SimpleTask(fn, *args, **kwargs)
        self.start(task)


# Syntax highlighting


def rgb(red: int, green: int, blue: int) -> QtGui.QColor:
    """Create a QColor from r, g, b arguments"""
    color = QtGui.QColor()
    color.setRgb(red, green, blue)
    return color


def rgba(red: int, green: int, blue: int, alpha: int = 255) -> QtGui.QColor:
    """Create a QColor with alpha from r, g, b, a arguments"""
    color = rgb(red, green, blue)
    color.setAlpha(alpha)
    return color


def rgb_triple(args: list[int]) -> QtGui.QColor:
    """Create a QColor from an argument with an [r, g, b] triple"""
    return rgb(*args)


ColorLike: TypeAlias = (
    QtGui.QColor | str | tuple[int, int, int] | tuple[int, int, int, int]
)


def rgba_qcolor(value: ColorLike) -> QtGui.QColor:
    """Normalize ColorLike input to QColor."""
    if isinstance(value, QtGui.QColor):
        return QtGui.QColor(value)
    if isinstance(value, str):
        return QtGui.QColor(value)
    if isinstance(value, (list, tuple)):
        if len(value) == 3:
            red, green, blue = value[0], value[1], value[2]
            return QtGui.QColor(int(red), int(green), int(blue))
        if len(value) == 4:
            red, green, blue, alpha = value[0], value[1], value[2], value[3]
            return QtGui.QColor(int(red), int(green), int(blue), int(alpha))
    return rgb(255, 0, 0)


def rgb_css(color: QtGui.QColor) -> str:
    """Convert a QColor into an rgb #abcdef CSS string"""
    return f'#{rgb_hex(color)}'


def rgb_hex(color: QtGui.QColor) -> str:
    """Convert a QColor into a hex aabbcc string"""
    return f'{color.red():02x}{color.green():02x}{color.blue():02x}'


def clamp_color(value: int) -> int:
    """Clamp an integer value between 0 and 255"""
    return min(255, max(value, 0))


def css_color(value: str) -> QtGui.QColor:
    """Convert a #abcdef hex string into a QColor"""
    value = value.removeprefix('#')
    try:
        red = clamp_color(int(value[:2], base=16))  # ab
    except ValueError:
        red = 255
    try:
        green = clamp_color(int(value[2:4], base=16))  # cd
    except ValueError:
        green = 255
    try:
        blue = clamp_color(int(value[4:6], base=16))  # ef
    except ValueError:
        blue = 255
    return rgb(red, green, blue)


def hsl(hue: float, saturation: float, lightness: float) -> QtGui.QColor:
    """Return a QColor from hue, saturation and lightness"""
    return QtGui.QColor.fromHslF(
        utils.clamp(hue, 0.0, 1.0),  # type: ignore[arg-type]
        utils.clamp(saturation, 0.0, 1.0),  # type: ignore[arg-type]
        utils.clamp(lightness, 0.0, 1.0),  # type: ignore[arg-type]
    )


def hsl_css(hue: float, saturation: float, lightness: float) -> str:
    """Convert HSL values to a CSS #abcdef color string"""
    return rgb_css(hsl(hue, saturation, lightness))


def make_format(
    foreground: QtGui.QColor | None = None,
    background: QtGui.QColor | None = None,
    bold: bool = False,
) -> QtGui.QTextCharFormat:
    """Create a QTextFormat from the provided foreground, background and bold values"""
    fmt = QtGui.QTextCharFormat()
    if foreground:
        fmt.setForeground(foreground)
    if background:
        fmt.setBackground(background)
    if bold:
        fmt.setFontWeight(QtGui.QFont.Bold)
    return fmt


class ImageFormats:
    def __init__(self) -> None:
        # returns a list of QByteArray objects
        formats_qba = QtGui.QImageReader.supportedImageFormats()
        # portability: python3 data() returns bytes, python2 returns str
        decode = core.decode
        formats = [decode(x.data()) for x in formats_qba]
        self.extensions = {'.' + fmt for fmt in formats}

    def ok(self, filename: str) -> bool:
        _, ext = os.path.splitext(filename)
        return ext.lower() in self.extensions


def set_scrollbar_values(
    widget: QtWidgets.QWidget, hscroll_value: Any, vscroll_value: Any
) -> None:
    """Set scrollbars to the specified values"""
    hscroll = widget.horizontalScrollBar()
    if hscroll and hscroll_value is not None:
        hscroll.setValue(hscroll_value)

    vscroll = widget.verticalScrollBar()
    if vscroll and vscroll_value is not None:
        vscroll.setValue(vscroll_value)


def get_scrollbar_values(widget: QtWidgets.QWidget) -> tuple[Any, Any]:
    """Return the current (hscroll, vscroll) scrollbar values for a widget"""
    hscroll = widget.horizontalScrollBar()
    if hscroll:
        hscroll_value = get(hscroll)
    else:
        hscroll_value = None
    vscroll = widget.verticalScrollBar()
    if vscroll:
        vscroll_value = get(vscroll)
    else:
        vscroll_value = None
    return (hscroll_value, vscroll_value)


def scroll_area(widget: QtWidgets.QWidget) -> QtWidgets.QScrollArea:
    """Create a scroll area widget"""
    scroll_widget = QtWidgets.QScrollArea()
    scroll_widget.setWidget(widget)
    scroll_widget.setWidgetResizable(True)
    scroll_widget.setContentsMargins(0, 0, 0, 0)
    return scroll_widget


def scroll_to_item(widget: QtWidgets.QWidget, item: Any) -> None:
    """Scroll to an item while retaining the horizontal scroll position"""
    hscroll = None
    hscrollbar = widget.horizontalScrollBar()
    if hscrollbar:
        hscroll = get(hscrollbar)
    widget.scrollToItem(item)
    if hscroll is not None:
        hscrollbar.setValue(hscroll)


def select_item(widget: QtWidgets.QWidget, item: Any) -> None:
    """Scroll to and make a QTreeWidget item selected and current"""
    scroll_to_item(widget, item)
    widget.setCurrentItem(item)
    item.setSelected(True)


def get_selected_values(
    widget: QtWidgets.QWidget, top_level_idx: int, values: Any
) -> list[Any]:
    """Map the selected items under the top-level item to the values list"""
    # Get the top-level item
    item = widget.topLevelItem(top_level_idx)
    return tree_selection(item, values)


def get_selected_items(widget: QtWidgets.QWidget, idx: int) -> list[Any]:
    """Return the selected items under the top-level item"""
    item = widget.topLevelItem(idx)
    return tree_selection_items(item)


def add_menu_actions(menu: Any, menu_actions: Any) -> None:
    """Add actions to a menu, treating None as a separator"""
    current_actions = menu.actions()
    if current_actions:
        first_action = current_actions[0]
    else:
        first_action = None
        menu.addSeparator()

    for action in menu_actions:
        if action is None:
            action = menu_separator(menu)
        menu.insertAction(first_action, action)


def fontmetrics_width(metrics: Any, text: str) -> int:
    """Get the width in pixels of specified text

    Calls QFontMetrics.horizontalAdvance() when available.
    QFontMetricswidth() is deprecated. Qt 5.11 added horizontalAdvance().
    """
    if hasattr(metrics, 'horizontalAdvance'):
        return metrics.horizontalAdvance(text)
    return metrics.width(text)


def text_width(font: QtGui.QFont, text: str) -> int:
    """Get the width in pixels for the QFont and text"""
    metrics = QtGui.QFontMetrics(font)
    return fontmetrics_width(metrics, text)


def text_size(font: QtGui.QFont, text: str) -> tuple[int, int]:
    """Return the width in pixels for the specified text

    :param font_or_widget: The QFont or widget providing the font to use.
    :param text: The text to measure.
    """
    metrics = QtGui.QFontMetrics(font)
    return (fontmetrics_width(metrics, text), metrics.height())


#### Qt Text Offset Helpers ####
#
# Convert Python string indexes to Qt UTF-16 offsets.
# Qt text APIs use UTF-16 offsets, so Python indexes cannot be used as-is.
# This avoids wrong highlight positions when the text contains characters
# such as emoji.
# See:
#   https://doc.qt.io/qt-6/qanystringview.html#sizes-and-sub-strings
#   https://doc.qt.io/qt-6/qsyntaxhighlighter.html#setFormat
def qt_index_from_codepoint(s: str, codepoint_index: int) -> int:
    """Convert a Python codepoint index into a Qt UTF-16 index."""
    if codepoint_index <= 0:
        return 0
    codepoint_index = min(len(s), codepoint_index)
    u = 0
    for ch in s[:codepoint_index]:
        u += 2 if ord(ch) > 0xFFFF else 1
    return u


def qt_span_from_codepoint(
    s: str, start_codepoint: int, length_codepoint: int
) -> tuple[int, int]:
    """Convert a Python codepoint span into a Qt UTF-16 span."""
    if length_codepoint <= 0:
        return (0, 0)
    start_codepoint = max(start_codepoint, 0)
    end_codepoint = min(len(s), start_codepoint + length_codepoint)
    start_qt = qt_index_from_codepoint(s, start_codepoint)
    end_qt = qt_index_from_codepoint(s, end_codepoint)
    return (start_qt, max(0, end_qt - start_qt))


def network_reply_header(reply, header):
    """Paper over differences in semantics across Qt versions for QNetworkReply.rawHeader()"""
    # PySide2, PyQt5, PyQt6/6.5 and PySide6/6.5 only accept bytes.
    # PyQt6/6.9 accepts bytes and str.
    # PySide6/6.9 only accepts str.
    if qtpy.PYSIDE6:
        try:
            location_header = reply.rawHeader(header)
        except TypeError:
            location_header = reply.rawHeader(core.encode(header))
    else:
        location_header = reply.rawHeader(core.encode(header))

    return core.decode(bytes(location_header)).strip()
