"""Tests for the alignment of dock widget headers and footers"""

import pytest

from cola import qtutils
from cola.widgets import dockfooter
from qtpy import QtWidgets
from qtpy.QtCore import Qt


@pytest.fixture(scope='module')
def qapp():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


class Window(QtWidgets.QMainWindow):
    def __init__(self):
        super().__init__()
        self.dockwidgets = []
        self.left, self.middle, self.right = (
            qtutils.create_dock(name, name, self, widget=QtWidgets.QFrame())
            for name in ('left', 'middle', 'right')
        )
        for dock in self.dockwidgets:
            self.addDockWidget(Qt.TopDockWidgetArea, dock, Qt.Horizontal)
        self.tabbed = qtutils.create_dock(
            'tabbed', 'tabbed', self, widget=QtWidgets.QFrame()
        )
        self.addDockWidget(Qt.TopDockWidgetArea, self.tabbed)
        self.tabifyDockWidget(self.right, self.tabbed)
        self.aligner = dockfooter.DockFooterAligner(self)


def process_events(app):
    for _ in range(5):
        app.processEvents()


def footer(dock):
    return dock.widget().contentsMargins().bottom()


def test_title_bars_share_the_tallest_height(qapp):
    window = Window()
    tall = QtWidgets.QWidget()
    tall.setFixedHeight(50)
    window.middle.titleBarWidget().add_title_widget(tall)
    window.show()
    process_events(qapp)

    heights = {dock.titleBarWidget().height() for dock in window.dockwidgets[:3]}
    assert len(heights) == 1
    assert heights.pop() >= 50


def test_docks_next_to_a_tab_bar_reserve_footer_space(qapp):
    window = Window()
    window.resize(900, 400)
    window.show()
    process_events(qapp)

    assert footer(window.left) > 0
    assert footer(window.left) == footer(window.middle)
    assert footer(window.right) == 0
    assert footer(window.tabbed) == 0

    window.tabbed.hide()
    process_events(qapp)

    assert footer(window.left) == 0
    assert footer(window.middle) == 0


def test_excluded_docks_keep_their_full_height(qapp):
    window = Window()
    window.aligner.exclude = (window.left,)
    window.resize(900, 400)
    window.show()
    process_events(qapp)

    assert footer(window.left) == 0
    assert footer(window.middle) > 0
