"""Test the cola.gitcfg module."""
import pathlib

from . import helper
from .helper import app_context

# Prevent unused imports lint errors.
assert app_context is not None


def assert_color(context, expect, git_value, key='test', default=None):
    """Helper function for testing color values"""
    helper.run_git('config', f'cola.color.{key}', git_value)
    context.cfg.reset()
    actual = context.cfg.color(key, default)
    assert expect == actual


def test_string(app_context):
    """Test string values in get()."""
    helper.run_git('config', 'test.value', 'test')
    assert app_context.cfg.get('test.value') == 'test'


def test_int(app_context):
    """Test int values in get()."""
    helper.run_git('config', 'test.int', '42')
    expect = 42
    actual = app_context.cfg.get('test.int')
    assert expect == actual


def test_true(app_context):
    """Test bool values in get()."""
    helper.run_git('config', 'test.bool', 'true')
    assert app_context.cfg.get('test.bool') is True


def test_false(app_context):
    helper.run_git('config', 'test.bool', 'false')
    assert app_context.cfg.get('test.bool') is False


def test_yes(app_context):
    helper.run_git('config', 'test.bool', 'yes')
    assert app_context.cfg.get('test.bool') is True


def test_no(app_context):
    helper.run_git('config', 'test.bool', 'no')
    assert app_context.cfg.get('test.bool') is False


def test_bool_no_value(app_context):
    helper.append_file('.git/config', '[test]\n')
    helper.append_file('.git/config', '\tbool\n')
    assert app_context.cfg.get('test.bool') is True


def test_empty_value(app_context):
    helper.append_file('.git/config', '[test]\n')
    helper.append_file('.git/config', '\tvalue = \n')
    assert app_context.cfg.get('test.value') == ''


def test_default(app_context):
    """Test default values in get()."""
    assert app_context.cfg.get('does.not.exist') is None
    assert app_context.cfg.get('does.not.exist', default=42) == 42


def test_get_all(app_context):
    """Test getting multiple values in get_all()"""
    helper.run_git('config', '--add', 'test.value', 'abc')
    helper.run_git('config', '--add', 'test.value', 'def')
    expect = ['abc', 'def']
    assert expect == app_context.cfg.get_all('test.value')


def test_set_repo_updates_cached_values(app_context):
    """Values written by set_repo() are visible through get()"""
    cfg = app_context.cfg
    helper.run_git('config', 'test.value', 'old')
    assert cfg.get('test.value') == 'old'

    cfg.set_repo('test.value', 'new')
    assert cfg.get('test.value') == 'new'
    assert cfg.get_repo('test.value') == 'new'
    assert cfg.get_all('test.value') == ['new']


def test_set_repo_unsets_cached_values(app_context):
    """Values removed by set_repo() are no longer visible through get()"""
    cfg = app_context.cfg
    helper.run_git('config', 'test.value', 'old')
    assert cfg.get('test.value') == 'old'

    cfg.set_repo('test.value', None)
    assert cfg.get('test.value') is None
    assert cfg.get_repo('test.value') is None


def test_color_rrggbb(app_context):
    assert_color(app_context, (0xAA, 0xBB, 0xCC), 'aabbcc')
    assert_color(app_context, (0xAA, 0xBB, 0xCC), '#aabbcc')


def test_color_int(app_context):
    assert_color(app_context, (0x10, 0x20, 0x30), '102030')
    assert_color(app_context, (0x10, 0x20, 0x30), '#102030')


def test_color_invalid_uses_default(app_context):
    """Invalid colors fall back to the default value"""
    for value in ('red', 'blue', '#abc', '#aabbccdd'):
        assert_color(app_context, (0x10, 0x20, 0x30), value, default='102030')


def test_guitool_opts(app_context):
    helper.run_git('config', 'guitool.hello world.cmd', 'hello world')
    opts = app_context.cfg.get_guitool_opts('hello world')
    expect = 'hello world'
    actual = opts['cmd']
    assert expect == actual


def test_guitool_names(app_context):
    helper.run_git('config', 'guitool.hello meow.cmd', 'hello meow')
    names = app_context.cfg.get_guitool_names()
    assert 'hello meow' in names


def test_guitool_names_mixed_case(app_context):
    helper.run_git('config', 'guitool.Meow Cat.cmd', 'cat hello')
    names = app_context.cfg.get_guitool_names()
    assert 'Meow Cat' in names


def test_find_mixed_case(app_context):
    helper.run_git('config', 'guitool.Meow Cat.cmd', 'cat hello')
    opts = app_context.cfg.find('guitool.Meow Cat.*')
    assert opts['guitool.Meow Cat.cmd'] == 'cat hello'


def test_guitool_opts_mixed_case(app_context):
    helper.run_git('config', 'guitool.Meow Cat.cmd', 'cat hello')
    opts = app_context.cfg.get_guitool_opts('Meow Cat')
    assert opts['cmd'] == 'cat hello'


def test_hooks(app_context):
    helper.run_git('config', 'core.hooksPath', '/test/hooks')
    expect = '/test/hooks'
    actual = app_context.cfg.hooks()
    assert expect == actual


def test_hooks_lowercase(app_context):
    helper.run_git('config', 'core.hookspath', '/test/hooks-lowercase')
    expect = '/test/hooks-lowercase'
    actual = app_context.cfg.hooks()
    assert expect == actual


def test_hooks_path(app_context):
    helper.run_git('config', 'core.hooksPath', str(pathlib.Path('/test/hooks')))
    expect = str(pathlib.Path('/test/hooks/example'))
    actual = app_context.cfg.hooks_path('example')
    assert expect == actual


def test_hooks_path_lowercase(app_context):
    helper.run_git(
        'config', 'core.hookspath', str(pathlib.Path('/test/hooks-lowercase'))
    )
    expect = str(pathlib.Path('/test/hooks-lowercase/example'))
    actual = app_context.cfg.hooks_path('example')
    assert expect == actual
