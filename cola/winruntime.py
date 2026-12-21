"""Load the newest Microsoft C++ runtime before Qt on Windows

The PyQt wheels bundle their own copy of the Microsoft C++ runtime
(msvcp140.dll), which can be years older than the copy Windows has installed.
Whichever copy loads first is used by the whole process, including the shell
extensions that the native file dialogs load. Extensions built with a newer
compiler crash in an older msvcp140.dll, which takes git-cola down while
browsing for a folder.
"""
from __future__ import annotations
import ctypes
import importlib.util
import os
import sys

RUNTIME_DLLS = ('msvcp140.dll', 'msvcp140_1.dll', 'msvcp140_2.dll')

# Folders where Qt bindings keep their bundled runtime, relative to the package.
BUNDLED_RUNTIME_DIRS = (
    ('PyQt6', ('Qt6', 'bin')),
    ('PyQt5', ('Qt5', 'bin')),
    ('PyQt5', ('Qt', 'bin')),
    ('PySide6', ()),
    ('shiboken6', ()),
)


class FixedFileInfo(ctypes.Structure):
    """The leading fields of VS_FIXEDFILEINFO"""

    _fields_ = [
        ('signature', ctypes.c_uint32),
        ('struct_version', ctypes.c_uint32),
        ('file_version_ms', ctypes.c_uint32),
        ('file_version_ls', ctypes.c_uint32),
    ]


def preload_msvc_runtime() -> None:
    """Load the system's C++ runtime when it is at least as new as Qt's copy"""
    if sys.platform != 'win32':
        return
    system_runtime = os.path.join(system_directory(), RUNTIME_DLLS[0])
    if not should_preload(
        file_version(system_runtime),
        [file_version(path) for path in bundled_runtimes()],
    ):
        return
    for name in RUNTIME_DLLS:
        path = os.path.join(system_directory(), name)
        if os.path.exists(path):
            try:
                ctypes.WinDLL(path)
            except OSError:
                return


def should_preload(
    system_version: tuple[int, ...] | None,
    bundled_versions: list[tuple[int, ...] | None],
) -> bool:
    """Is the system runtime present and no older than any bundled copy?"""
    if system_version is None:
        return False
    known_versions = [version for version in bundled_versions if version]
    return all(system_version >= version for version in known_versions)


def system_directory() -> str:
    """Return the Windows system directory"""
    return os.path.join(os.environ.get('SystemRoot', r'C:\Windows'), 'System32')


def bundled_runtimes() -> list[str]:
    """Return the msvcp140.dll files bundled with installed Qt bindings"""
    runtimes = []
    for package, subdirs in BUNDLED_RUNTIME_DIRS:
        try:
            spec = importlib.util.find_spec(package)
        except (ImportError, ValueError):
            continue
        if spec is None or not spec.submodule_search_locations:
            continue
        for location in spec.submodule_search_locations:
            path = os.path.join(location, *subdirs, RUNTIME_DLLS[0])
            if os.path.exists(path):
                runtimes.append(path)
    return runtimes


def file_version(path: str) -> tuple[int, int, int, int] | None:
    """Return the file version of a Windows binary, or None"""
    if sys.platform != 'win32' or not os.path.exists(path):
        return None
    try:
        version_dll = ctypes.WinDLL('version')
    except OSError:
        return None
    size = version_dll.GetFileVersionInfoSizeW(path, None)
    if not size:
        return None
    buffer = ctypes.create_string_buffer(size)
    if not version_dll.GetFileVersionInfoW(path, 0, size, buffer):
        return None
    info_pointer = ctypes.c_void_p()
    info_size = ctypes.c_uint()
    if not version_dll.VerQueryValueW(
        buffer, '\\', ctypes.byref(info_pointer), ctypes.byref(info_size)
    ):
        return None
    if not info_pointer.value or info_size.value < ctypes.sizeof(FixedFileInfo):
        return None
    info = ctypes.cast(info_pointer, ctypes.POINTER(FixedFileInfo)).contents
    return (
        info.file_version_ms >> 16,
        info.file_version_ms & 0xFFFF,
        info.file_version_ls >> 16,
        info.file_version_ls & 0xFFFF,
    )
