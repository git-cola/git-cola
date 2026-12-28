# -----------------------------------------------------------------------------
# Copyright (c) 2023- QtPy contributors
#
# Released under the terms of the MIT License
# (see LICENSE.txt in the project root directory for details)
# -----------------------------------------------------------------------------

"""Provides QtSerialBus classes and functions."""

from . import (
    PYQT5,
    PYQT6,
    PYSIDE2,
    PYSIDE6,
    QtBindingMissingModuleError,
)

if PYQT5 or PYQT6 or PYSIDE2:
    raise QtBindingMissingModuleError(name="QtSerialBus")
elif PYSIDE6:
    try:
        from PySide6.QtSerialBus import *  # Only available on PyPI for 6.5+
    except ModuleNotFoundError as error:
        raise QtBindingMissingModuleError(name="QtSerialBus") from error
