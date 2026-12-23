"""Tests the cola.winruntime module"""
from cola import winruntime


def test_should_preload_when_system_runtime_is_newer():
    """A newer system runtime replaces the copy bundled with Qt"""
    assert winruntime.should_preload((14, 50, 35719, 0), [(14, 26, 28720, 3)])


def test_should_preload_when_system_runtime_is_the_same():
    """The system runtime is used when it matches the bundled copy"""
    assert winruntime.should_preload((14, 26, 28720, 3), [(14, 26, 28720, 3)])


def test_should_not_preload_when_system_runtime_is_older():
    """An older system runtime leaves the bundled copy in charge"""
    assert not winruntime.should_preload((14, 0, 24215, 1), [(14, 26, 28720, 3)])


def test_should_not_preload_without_system_runtime():
    """Nothing is preloaded when Windows has no runtime installed"""
    assert not winruntime.should_preload(None, [(14, 26, 28720, 3)])


def test_should_preload_without_bundled_runtime():
    """Without a bundled copy the system runtime is used as usual"""
    assert winruntime.should_preload((14, 50, 35719, 0), [None])


def test_preload_msvc_runtime_does_not_raise():
    """Preloading is safe on every platform"""
    winruntime.preload_msvc_runtime()
