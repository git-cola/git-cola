"""Tests for the Appearance preferences and their effect on open widgets."""
import sys
import time
from unittest.mock import MagicMock

import pytest

from cola import cmd
from cola.models import prefs
from cola.models import selection
from cola.widgets import main
from cola.widgets import prefs as prefs_widget
from cola.widgets import status
from qtpy import QtWidgets

from .helper import app_context

# Prevent unused imports lint errors.
assert app_context is not None


@pytest.fixture(scope='module')
def qapp():
    instance = QtWidgets.QApplication.instance()
    if instance is None:
        instance = QtWidgets.QApplication(sys.argv[:1] if sys.argv else ['test'])
    yield instance


@pytest.fixture
def context(app_context, qapp):
    """A real repository context that can run preference commands."""
    assert qapp is not None
    app_context.command_bus = cmd.CommandBus()
    app_context.selection = selection.create()
    app_context.timestamp = time.time()
    return app_context


@pytest.fixture
def user_config(context, monkeypatch):
    """Keep saved preferences in memory, away from the real git config."""
    values = {}

    def get(key, default=None):
        return values.get(key, default)

    monkeypatch.setattr(context.cfg, 'get', get)
    monkeypatch.setattr(context.cfg, 'get_user_or_system', get)
    monkeypatch.setattr(
        context.cfg, 'set_user', lambda key, value: values.__setitem__(key, value)
    )
    return values


def _appearance_form(context):
    model = prefs.PreferencesModel(context)
    form = prefs_widget.AppearanceFormWidget(context, model, None)
    return form, model


def _hidden_headers(tree):
    return [tree.topLevelItem(idx).isHidden() for idx in range(status.END_IDX)]


class _OpenStatus:
    """The MainView parts that its config handler needs, with a real widget."""

    _config_updated = main.MainView._config_updated

    def __init__(self, context):
        self.context = context
        self.statuswidget = status.StatusWidget(context, MagicMock(), None)


def test_appearance_checkbox_saves_and_loads_statusshowempty(context, user_config):
    form, _model = _appearance_form(context)
    assert form.status_show_empty.isChecked() is False

    form.status_show_empty.setChecked(True)

    assert user_config[prefs.STATUS_SHOW_EMPTY] is True
    assert prefs.status_show_empty(context) is True

    reloaded, _model = _appearance_form(context)
    reloaded.update_from_config()
    assert reloaded.status_show_empty.isChecked() is True

    reloaded.status_show_empty.setChecked(False)
    assert user_config[prefs.STATUS_SHOW_EMPTY] is False


def test_toggling_the_checkbox_updates_an_open_status_widget(context, user_config):
    """No restart: the open Status widget follows the preference."""
    form, model = _appearance_form(context)
    view = _OpenStatus(context)
    model.config_updated.connect(view._config_updated)

    tree = view.statuswidget.tree
    tree.refresh()
    assert _hidden_headers(tree) == [True, True, True, True]

    form.status_show_empty.setChecked(True)
    assert _hidden_headers(tree) == [False, False, False, False]

    form.status_show_empty.setChecked(False)
    assert _hidden_headers(tree) == [True, True, True, True]
