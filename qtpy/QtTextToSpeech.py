# -----------------------------------------------------------------------------
# Copyright © 2009- The Spyder Development Team
#
# Licensed under the terms of the MIT License
# (see LICENSE.txt for details)
# -----------------------------------------------------------------------------

"""Provides QtTextToSpeech classes and functions."""

from . import (
    PYQT5,
    PYQT6,
    PYSIDE2,
    PYSIDE6,
    QtBindingMissingModuleError,
)

if PYQT5:
    from PyQt5.QtTextToSpeech import *
elif PYQT6:
    try:
        from PyQt6.QtTextToSpeech import *  # Only available on PyPI for 6.5+
    except ModuleNotFoundError as error:
        raise QtBindingMissingModuleError(name="QtTextToSpeech") from error
elif PYSIDE2:
    from PySide2.QtTextToSpeech import *
elif PYSIDE6:
    try:
        from PySide6.QtTextToSpeech import *  # Only available on PyPI for 6.5+
    except ModuleNotFoundError as error:
        raise QtBindingMissingModuleError(name="QtTextToSpeech") from error
