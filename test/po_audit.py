#!/usr/bin/env python3
"""Audit po files to ensure that they do not have missing %(string)s %(number)d or {}"""
import argparse
import glob
import os
import re
import sys

sys.path.insert(1, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from cola import polib

# %(placeholder)s
PLACEHOLDER_RGX = re.compile(r'%\([^)]+\)[sd]')


def main():
    args = parse_args()
    for filename in args.files:
        audit_po(filename, args.empty, args.verbose)


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        '-v', '--verbose', action='store_true', help='increase verbosity'
    )
    parser.add_argument(
        '-z', '--empty', action='store_true', help='display empty/missing entries'
    )
    parser.add_argument(
        'files',
        nargs='*',
        default=glob.glob('cola/i18n/*.po'),
        help='po file(s) to audit',
    )
    return parser.parse_args()


def audit_po(filename, display_empty, verbose):
    if verbose:
        print(f'# {filename}')
    po = polib.pofile(filename)
    for entry in po:
        ok = True
        if entry.obsolete:
            continue
        if not entry.msgstr:
            if display_empty:
                print(f'{filename}:{entry.linenum}: empty translation')
            continue
        if (
            entry.msgid_plural
            and entry.msgid != entry.msgid_plural
            and not entry.msgstr_plural
        ):
            print(f'{filename}:{entry.linenum}: empty plural translation')
            ok = False
        placeholders = find_missing_placeholders(entry.msgid, entry.msgstr)
        for placeholder in placeholders:
            ok = False
            print(
                f'{filename}:{entry.linenum}: ' f'missing {placeholder}: {entry.msgstr}'
            )

    if ok:
        print(f'# {filename}\tok')
    else:
        print(f'# {filename}\terror')


def find_missing_placeholders(msgid, msgstr):
    """Check if msgstr has the same placeholders as msgid"""
    # Check for %(xyz)s and %(abc)d placeholders. Parse each out and ensure
    # that they are identical in both.
    missing = []
    placeholders = PLACEHOLDER_RGX.findall(msgid)
    placeholders.extend(('{}', '%s', '%d'))
    for placeholder in placeholders:
        if msgid.count(placeholder) != msgstr.count(placeholder):
            missing.append(placeholder)
    return missing


if __name__ == '__main__':
    main()
