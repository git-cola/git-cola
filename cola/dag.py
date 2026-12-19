from __future__ import annotations
import argparse
import sys
from typing import Any

from . import app
from . import core
from .widgets.dag import git_dag


def main(argv: list[str] | None = None) -> Any:
    """Run git-dag"""
    app.initialize()
    args = parse_args(argv=argv)
    return args.func(args)


def shortcut_launch() -> Any:
    """Run git-dag from a Windows shortcut"""
    return main(argv=['--prompt'])


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse command-line arguments"""
    if argv is None:
        argv = sys.argv[1:]
    parser = argparse.ArgumentParser()
    parser.set_defaults(func=cmd_dag)

    app.add_common_arguments(parser)
    parser.add_argument(
        '-c',
        '--count',
        '--max-count',
        metavar='<count>',
        type=int,
        default=1000,
        help='number of commits to display',
    )
    parser.add_argument(
        'args', nargs=argparse.REMAINDER, metavar='<args>', help='git log arguments'
    )
    args, rest = parser.parse_known_args(args=argv)
    if rest:
        if core.IS_WIN32:
            rest = [
                value.replace('\\', '/') for value in rest if not value.startswith('-')
            ]
        # splice unknown arguments to the beginning ~
        # these are forwarded to git-log(1).
        args.args[:0] = rest
    return args


def cmd_dag(args: argparse.Namespace | None) -> int:
    """Run git-dag via the `git cola dag` sub-command"""
    context = app.application_init(args, app_name='Git DAG', setup_repo=True)
    view = git_dag(context, args=args, show=False)
    return app.application_start(context, view)
