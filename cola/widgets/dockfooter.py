"""Line up the bottom edges of dock widgets that sit next to dock tab bars"""
from __future__ import annotations

from qtpy import QtCore
from qtpy import QtWidgets
from qtpy.QtCore import Qt


class DockFooterAligner(QtCore.QObject):
    """Reserve footer space in docks whose neighbors have a tab bar below them

    Tabified docks lose some height to the tab bar at their bottom edge.
    Docks which end at the same position as such a tab bar reserve the same
    amount of space so that the contents line up.

    A dock widget's contents can implement set_footer_height() to make use of
    the reserved space.  Other widgets get a bottom margin.

    Excluded docks never reserve space and use their full height instead.
    """

    # Events which can change the layout of the dock widgets.
    EVENTS = (
        QtCore.QEvent.Hide,
        QtCore.QEvent.Move,
        QtCore.QEvent.Resize,
        QtCore.QEvent.Show,
    )

    def __init__(self, window, exclude=()) -> None:
        super().__init__(window)
        self.window = window
        self.exclude = exclude
        # Coalesce events and wait for Qt to finish updating the layout.
        self.timer = QtCore.QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(0)
        self.timer.timeout.connect(self.align)

        for dock in window.dockwidgets:
            dock.installEventFilter(self)
            dock.dockLocationChanged.connect(self.schedule)
            dock.topLevelChanged.connect(self.schedule)
            dock.visibilityChanged.connect(self.schedule)

    def schedule(self, *_args) -> None:
        """Request an update of the footers"""
        self.timer.start()

    def eventFilter(self, obj: QtCore.QObject, event: QtCore.QEvent) -> bool:
        if event.type() in self.EVENTS:
            self.schedule()
        return False

    def align(self) -> None:
        """Apply footer heights to all of the dock widgets"""
        tabbars = [
            tabbar
            for tabbar in self.window.findChildren(
                QtWidgets.QTabBar, options=Qt.FindDirectChildrenOnly
            )
            # Qt moves unused tab bars offscreen instead of hiding them.
            if tabbar.isVisible() and tabbar.geometry().bottom() > 0
        ]
        for dock in self.window.dockwidgets:
            widget = dock.widget()
            if widget is None or dock in self.exclude:
                continue
            height = self._footer_height(dock, tabbars)
            if hasattr(widget, 'set_footer_height'):
                widget.set_footer_height(height)
            elif widget.contentsMargins().bottom() != height:
                widget.setContentsMargins(0, 0, 0, height)

    def _footer_height(self, dock, tabbars) -> int:
        """Return the height to reserve at the bottom of a dock widget"""
        if dock.isHidden() or dock.isFloating():
            return 0
        tabified = self.window.tabifiedDockWidgets(dock)
        if any(not other.isHidden() for other in tabified):
            return 0
        geometry = dock.geometry()
        for tabbar in tabbars:
            tabs = tabbar.geometry()
            if abs(tabs.bottom() - geometry.bottom()) <= 2:
                return geometry.bottom() - tabs.top() + 1
        return 0
