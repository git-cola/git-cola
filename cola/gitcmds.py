"""Git commands and queries for Git"""
from __future__ import annotations
import json
import os
import re
from collections.abc import Iterator
from enum import Enum
from io import StringIO
from typing import TYPE_CHECKING
from typing import Any

from . import core
from . import textwrap
from . import utils
from . import version
from .git import EMPTY_TREE_SHA1
from .git import EMPTY_TREE_SHA256
from .git import HEADS_PREFIX
from .git import MISSING_BLOB_SHA1
from .git import MISSING_BLOB_SHA256
from .git import REMOTES_PREFIX
from .git import STDOUT
from .git import TAGS_PREFIX
from .i18n import N_
from .interaction import Interaction
from .models import dag
from .models import prefs

if TYPE_CHECKING:
    from .app import ApplicationContext
    from .git import Git
    from .types import TextType


class RefType(Enum):
    LOCAL_BRANCH = 0
    REMOTE_BRANCH = 1
    TAG = 2


def add(
    context: ApplicationContext, items: list[str], u: bool = False
) -> tuple[int, str, str]:
    """Run "git add" while preventing argument overflow"""
    git_add = context.git.add
    if prefs.verbose_simple_commands(context):
        log_paths = core.list2cmdline(items)
        context.notifier.git_cmd(f'git add -- {log_paths}')
    return utils.slice_func(
        items, lambda paths: git_add('--', force=True, verbose=True, u=u, *paths)
    )


def apply_diff(context: ApplicationContext, filename: str) -> Any:
    """Use "git apply" to apply the patch in `filename` to the staging area"""
    return context.git.apply(filename, index=True, cached=True, recount=True)


def apply_diff_to_worktree(context: ApplicationContext, filename: str) -> Any:
    """Use "git apply" to apply the patch in `filename` to the worktree"""
    return context.git.apply(filename, recount=True)


def empty_tree_oid(context: ApplicationContext) -> str:
    """Return the object id of git's built-in empty tree object"""
    if context.cfg.get_object_format() == 'sha256':
        return EMPTY_TREE_SHA256
    return EMPTY_TREE_SHA1


def capture_worktree_blobs(
    context: ApplicationContext, paths: list[str]
) -> list[tuple[str, str | None]]:
    """Store the worktree contents of paths as git blobs

    Returns a list of (path, oid) pairs.  The oid is None for paths that do
    not exist in the worktree.

    """
    blobs: list[tuple[str, str | None]] = []
    for path in paths:
        oid: str | None = None
        if context.ops.isfile(path):
            status, out, err = context.git.hash_object(path, w=True, _readonly=True)
            if status == 0:
                oid = out
            else:
                Interaction.command(N_('Error'), 'git hash-object', status, out, err)
        blobs.append((path, oid))
    return blobs


def read_index_entries(
    context: ApplicationContext, paths: list[str]
) -> list[tuple[str, str, str]]:
    """Return the (mode, oid, path) index entries for paths

    Merge conflict stages are not reported because they cannot be restored
    using "git update-index --cacheinfo".

    """
    status, out, err = context.git.ls_files(
        '--', *paths, stage=True, z=True, _readonly=True
    )
    if status != 0:
        Interaction.command(N_('Error'), 'git ls-files', status, out, err)
        return []
    if not out:
        return []
    entries: list[tuple[str, str, str]] = []
    for line in out[:-1].split('\0'):
        meta, _, path = line.partition('\t')
        fields = meta.split()
        if len(fields) != 3:
            continue
        mode, oid, stage = fields
        if stage != '0':
            continue
        if oid in (MISSING_BLOB_SHA1, MISSING_BLOB_SHA256):
            # Intent-to-add entries have no object stored yet.
            continue
        entries.append((mode, oid, path))
    return entries


def diff_worktree_patch(
    context: ApplicationContext, head: str | None, paths: list[str]
) -> str:
    """Return a patch for the worktree changes of paths

    The patch is relative to `head` when given, and relative to the index
    otherwise.

    """
    if head:
        if not is_valid_ref(context, head):
            # An unborn HEAD has no commits, so diff against the empty tree.
            head = empty_tree_oid(context)
        status, out, err = context.git.diff_index(
            head,
            '--',
            *paths,
            patch=True,
            binary=True,
            _raw=True,
            _readonly=True,
        )
        command = 'git diff-index'
    else:
        status, out, err = context.git.diff_files(
            '--',
            *paths,
            patch=True,
            binary=True,
            _raw=True,
            _readonly=True,
        )
        command = 'git diff-files'
    if status != 0:
        Interaction.command(N_('Error'), command, status, out, err)
        return ''
    return out


def diff_index_patch(context: ApplicationContext, paths: list[str]) -> str:
    """Return a patch for the index changes of paths, relative to HEAD"""
    if is_valid_ref(context, 'HEAD'):
        head: str = 'HEAD'
    else:
        # An unborn HEAD has no commits, so diff against the empty tree.
        head = empty_tree_oid(context)
    status, out, err = context.git.diff_index(
        head,
        '--',
        *paths,
        cached=True,
        patch=True,
        binary=True,
        _raw=True,
        _readonly=True,
    )
    if status != 0:
        Interaction.command(N_('Error'), 'git diff-index', status, out, err)
        return ''
    return out


def restore_worktree_blob(
    context: ApplicationContext, path: str, oid: str | None
) -> bool:
    """Restore a worktree file from the blob saved before a revert"""
    if oid is None:
        # The file did not exist, so remove it again.
        if context.ops.isfile(path):
            context.ops.unlink(path)
        return True
    dirname = os.path.dirname(path)
    if dirname and not context.ops.isdir(dirname):
        context.ops.makedirs(dirname)
    try:
        # ruff: disable[SIM115]
        tmp_file = open(path, 'wb')
    except OSError as exc:
        msg, details = utils.format_exception(exc)
        Interaction.critical(N_('Undo Revert'), message=msg, details=details)
        return False
    with tmp_file:
        if version.check_git(context, 'cat-file-filters-path'):
            # Content filters, e.g. git lfs smudge filters, are applied so
            # that the file is restored as it would be after a checkout.
            status, out, err = context.git.cat_file(
                oid,
                filters=True,
                path=path,
                _raw=True,
                _readonly=True,
                _stdout=tmp_file,
            )
        else:
            status, out, err = context.git.cat_file(
                'blob', oid, _raw=True, _readonly=True, _stdout=tmp_file
            )
    Interaction.command(N_('Undo Revert'), 'git cat-file', status, out, err)
    return status == 0


def restore_index_entries(
    context: ApplicationContext, entries: list[tuple[str, str, str]]
) -> bool:
    """Restore (mode, oid, path) index entries saved before a revert"""
    ok = True
    for mode, oid, path in entries:
        status, out, err = context.git.update_index(
            '--add', '--cacheinfo', mode, oid, path
        )
        if status != 0:
            ok = False
            Interaction.command(N_('Undo Revert'), 'git update-index', status, out, err)
    return ok


def get_branch(context: ApplicationContext, branch: str | None) -> str:
    """Get the current branch"""
    if branch is None:
        branch = current_branch(context)
    return branch


def get_default_remote(context: ApplicationContext) -> Any:
    """Get the name of the default remote to use for pushing.

    This will be the remote the branch is set to track, if it is set. If it
    is not, remote.pushDefault will be used (or origin if not set)
    """
    upstream = upstream_remote(context)
    return upstream or context.cfg.get('remote.pushDefault', default='origin')


def upstream_remote(context: ApplicationContext, branch: str | None = None) -> Any:
    """Return the remote associated with the specified branch"""
    config = context.cfg
    branch = get_branch(context, branch)
    return config.get(f'branch.{branch}.remote')


def remote_url(context: ApplicationContext, remote: str, push: bool = False) -> Any:
    """Return the URL for the specified remote"""
    config = context.cfg
    url = config.get(f'remote.{remote}.url', '')
    if push:
        url = config.get(f'remote.{remote}.pushurl', url)
    return url


def diff_index_filenames(context: ApplicationContext, ref: Any) -> Any:
    """
    Return a diff of filenames that have been modified relative to the index
    """
    out = context.git.diff_index(ref, name_only=True, z=True, _readonly=True)[STDOUT]
    return _parse_diff_filenames(out)


def diff_filenames(context: ApplicationContext, *args) -> list[Any | str]:
    """Return a list of filenames that have been modified"""
    out = diff_tree(context, *args)[STDOUT]
    return _parse_diff_filenames(out)  # type: ignore[arg-type]


def changed_files(context: ApplicationContext, oid: str) -> list[str]:
    """Return the list of filenames that changed in a given commit oid"""
    status, out, _ = diff_tree(context, oid + '~', oid)
    if status != 0:
        # git init
        status, out, _ = diff_tree(context, context.model.empty_tree_oid, oid)
    if status == 0:
        result = _parse_diff_filenames(out)
    else:
        result = []
    return result


def diff_tree(
    context: ApplicationContext, *args
) -> tuple[TextType, TextType, TextType]:
    """Return a list of filenames that have been modified"""
    return git_diff_tree(context.git, *args)


def git_diff_tree(git_repo: Git, *args) -> tuple[TextType, TextType, TextType]:
    return git_repo.diff_tree(
        name_only=True, no_commit_id=True, r=True, z=True, _readonly=True, *args
    )


def listdir(context: ApplicationContext, dirname: str, ref: str = 'HEAD'):
    """Get the contents of a directory according to Git

    Query Git for the content of a directory, taking ignored
    files into account.

    """
    dirs = []
    files = []

    # first, parse git ls-tree to get the tracked files
    # in a list of (type, path) tuples
    entries = ls_tree(context, dirname, ref=ref)
    for entry in entries:
        if entry[0][0] == 't':  # tree
            dirs.append(entry[1])
        else:
            files.append(entry[1])

    # gather untracked files
    untracked = untracked_files(context, paths=[dirname], directory=True)
    for path in untracked:
        if path.endswith('/'):
            dirs.append(path[:-1])
        else:
            files.append(path)

    dirs.sort()
    files.sort()

    return (dirs, files)


def diff(context: ApplicationContext, args: list[str]) -> list[str]:
    """Return a list of filenames for the given diff arguments

    :param args: list of arguments to pass to "git diff --name-only"

    """
    out = context.git.diff(name_only=True, z=True, _readonly=True, *args)[STDOUT]
    return _parse_diff_filenames(out)


def _parse_diff_filenames(out: TextType) -> list[Any | str]:
    if out:
        return out[:-1].split('\0')
    return []


def tracked_files(context: ApplicationContext, *args) -> list[str]:
    """Return the names of all files in the repository"""
    out = context.git.ls_files('--', *args, z=True, _readonly=True)[STDOUT]
    if out:
        return sorted(out[:-1].split('\0'))
    return []


def all_files(context: ApplicationContext, *args) -> list[str]:
    """Returns a sorted list of all files, including untracked files."""
    ls_files = context.git.ls_files(
        '--',
        *args,
        z=True,
        cached=True,
        others=True,
        exclude_standard=True,
        _readonly=True,
    )[STDOUT]
    return sorted([f for f in ls_files.split('\0') if f])


class CurrentBranchCache:
    """Cache for current_branch()"""

    key: float | None = None
    value = None


def reset() -> None:
    """Reset cached value in this module (e.g. the cached current branch)"""
    CurrentBranchCache.key = None


def current_branch(context: ApplicationContext) -> core.UStr:
    """Return the current branch"""
    # The "files" backend updates .git/HEAD when changing branches.
    # The "reftables" backend updates .git/reftable/tables.list when changing branches.
    reftable = context.cfg.is_reftable_extension_enabled()
    if reftable:
        stat_file = context.git.git_path('reftable', 'tables.list')
    else:
        stat_file = context.git.git_path('HEAD')
    try:
        key = context.ops.stat(stat_file).get('st_mtime')
        if CurrentBranchCache.key == key:
            return CurrentBranchCache.value
    except OSError:
        # OSError means we can't use the stat cache
        key = 0

    status, data, _ = context.git.rev_parse(
        'HEAD', symbolic_full_name=True, _readonly=True
    )
    if status != 0:
        if reftable:
            data = context.git.symbolic_ref('HEAD', _readonly=True)[STDOUT]
        else:
            # git init -- read .git/HEAD.
            head = context.git.git_path('HEAD')
            data = _read_git_head(context, head)

    for refs_prefix in (HEADS_PREFIX, REMOTES_PREFIX, TAGS_PREFIX):
        if data.startswith(refs_prefix):
            value = data[len(refs_prefix) :]
            CurrentBranchCache.key = key
            CurrentBranchCache.value = value
            return value

    # Detached head
    return data


def _read_git_head(context: ApplicationContext, head, default: str = 'main') -> str:
    """Pure-python .git/HEAD reader"""
    # Common .git/HEAD "ref: refs/heads/main" files
    islink = context.ops.islink(head)
    if context.ops.isfile(head) and not islink:
        data = context.ops.file_read(head).rstrip()
        ref_prefix = 'ref: '
        if data.startswith(ref_prefix):
            return data[len(ref_prefix) :]
        # Detached head
        return data
    # Legacy .git/HEAD symlinks
    if islink:
        refs_heads = context.ops.realpath(context.git.git_path('refs', 'heads'))
        path = context.ops.abspath(head).replace('\\', '/')
        if path.startswith(refs_heads + '/'):
            return path[len(refs_heads) + 1 :]

    return default


def branch_list(context: ApplicationContext, remote: bool = False) -> list[Any]:
    """
    Return a list of local or remote branches

    This explicitly removes HEAD from the list of remote branches.

    """
    if remote:
        return for_each_ref_basename(context, REMOTES_PREFIX)
    return for_each_ref_basename(context, HEADS_PREFIX)


def _version_sort(
    context: ApplicationContext, key: str = 'version:refname'
) -> bool | str:
    if version.check_git(context, 'version-sort'):
        sort: bool | str = key
    else:
        sort: bool | str = False
    return sort


def for_each_ref_basename(context: ApplicationContext, refs) -> list[Any]:
    """Return refs starting with 'refs'."""
    sort = _version_sort(context)
    _, out, _ = context.git.for_each_ref(
        refs, format='%(refname)', sort=sort, _readonly=True
    )
    output = out.splitlines()
    non_heads = [x for x in output if not x.endswith('/HEAD')]
    offset = len(refs)
    return [x[offset:] for x in non_heads]


def _prefix_and_size(prefix: str, values: list[Any]) -> tuple[str, int, list[Any]]:
    """Return a tuple of (prefix, len(prefix), y) for <prefix> stripping"""
    return (prefix, len(prefix), values)


def all_refs(
    context: ApplicationContext, split: bool = False, sort_key: str = 'version:refname'
) -> (
    tuple[list[str], list[str], list[str]]
    | tuple[list[str], list[str], list[Any]]
    | list[Any]
):
    """Return a tuple of (local branches, remote branches, tags)."""
    local_branches = []
    remote_branches = []
    tags = []
    query = (
        _prefix_and_size(TAGS_PREFIX, tags),
        _prefix_and_size(HEADS_PREFIX, local_branches),
        _prefix_and_size(REMOTES_PREFIX, remote_branches),
    )
    sort = _version_sort(context, key=sort_key)
    _, out, _ = context.git.for_each_ref(format='%(refname)', sort=sort, _readonly=True)
    for ref in out.splitlines():
        for prefix, prefix_len, dst in query:
            if ref.startswith(prefix) and not ref.endswith('/HEAD'):
                dst.append(ref[prefix_len:])
                continue
    tags.reverse()
    if split:
        return local_branches, remote_branches, tags
    return local_branches + remote_branches + tags


def tracked_branch(
    context: ApplicationContext, branch: str | None = None
) -> str | None:
    """Return the remote branch associated with 'branch'."""
    if branch is None:
        branch = current_branch(context)
    if branch is None:
        return None
    config = context.cfg
    remote = config.get(f'branch.{branch}.remote')
    if not remote:
        return None
    merge_ref = config.get(f'branch.{branch}.merge')
    if not merge_ref:
        return None
    if merge_ref.startswith(HEADS_PREFIX):
        return remote + '/' + merge_ref[len(HEADS_PREFIX) :]
    return None


def parse_remote_branch(branch: str) -> tuple[str, str]:
    """Split a remote branch apart into (remote, name) components"""
    rgx = re.compile(r'^(?P<remote>[^/]+)/(?P<branch>.+)$')
    match = rgx.match(branch)
    remote = ''
    branch = ''
    if match:
        remote = match.group('remote')
        branch = match.group('branch')
    return (remote, branch)


def untracked_files(
    context: ApplicationContext, paths: list[str] | None = None, **kwargs
) -> list[Any | str]:
    """Returns a sorted list of untracked files."""
    if paths is None:
        paths = []
    args = ['--'] + paths
    out = context.git.ls_files(
        z=True, others=True, exclude_standard=True, _readonly=True, *args, **kwargs
    )[STDOUT]
    if out:
        return out[:-1].split('\0')
    return []


def tag_list(context: ApplicationContext) -> list[Any]:
    """Return a list of tags."""
    result = for_each_ref_basename(context, TAGS_PREFIX)
    result.reverse()
    return result


def log(context: ApplicationContext, *args, **kwargs) -> str:
    return context.git.log(
        no_color=True,
        no_abbrev_commit=True,
        no_ext_diff=True,
        _readonly=True,
        *args,
        **kwargs,
    )[STDOUT]


def commit_diff(context: ApplicationContext, oid: str) -> str:
    return log(context, '-1', oid, '--') + '\n\n' + oid_diff(context, oid)


_diff_overrides = {}


def update_diff_overrides(
    space_at_eol, space_change, all_space, function_context
) -> None:
    _diff_overrides['ignore_space_at_eol'] = space_at_eol
    _diff_overrides['ignore_space_change'] = space_change
    _diff_overrides['ignore_all_space'] = all_space
    _diff_overrides['function_context'] = function_context


def common_diff_opts(context: ApplicationContext):
    config = context.cfg
    # Default to --patience when diff.algorithm is unset
    patience = not config.get('diff.algorithm', default='')
    submodule = version.check_git(context, 'diff-submodule')
    opts = {
        'patience': patience,
        'submodule': submodule,
        'no_color': True,
        'no_ext_diff': True,
        'unified': config.get('gui.diffcontext', default=3),
        '_raw': True,
        '_readonly': True,
    }
    opts.update(_diff_overrides)
    return opts


def _add_filename(args, filename: str) -> None:
    if filename:
        args.extend(['--', filename])


def oid_diff(context: ApplicationContext, oid: str, filename: str | None = None) -> Any:
    """Return the diff for an oid"""
    return oid_diff_range(context, oid + '~', oid, filename=filename)


def oid_diff_range(
    context: ApplicationContext, start: str, end: str, filename: str | None = None
) -> str:
    """Return the diff for a commit range"""
    if end == dag.STAGE:
        if start == dag.STAGE + '~':
            args = ['--cached']
        else:
            args = ['--cached', start]
    elif end == dag.WORKTREE:
        if start == dag.WORKTREE + '~' or start == dag.STAGE + '~':
            args = []
        else:
            args = [start]
    else:
        args = [start, end]
    if filename:
        encoding = context.cfg.file_encoding(filename)
    else:
        encoding = context.cfg.gui_encoding()
    opts = common_diff_opts(context)
    if encoding:
        opts['_encoding'] = encoding
    _add_filename(args, filename)
    status, out, _ = context.git.diff(*args, **opts)
    if status != 0:
        # We probably don't have "$oid~" because this is the root commit.
        # Diff against the empty tree.
        args = [f'{context.model.empty_tree_oid}..{end}']
        _add_filename(args, filename)
        _, out, _ = context.git.diff(*args, **opts)
        out = out.lstrip()
    return out


def diff_info(
    context: ApplicationContext, oid: str, filename: str | None = None
) -> str:
    """Return the diff for the specified oid"""
    return diff_range(context, oid + '~', oid, filename=filename)


def diff_range(
    context: ApplicationContext, start: str, end: str, filename: str | None = None
) -> str:
    """Return the diff for the specified commit range"""
    if end == dag.WORKTREE or end == dag.STAGE:
        commitmsg = context.model.commitmsg
        if commitmsg:
            raw_description = '\n'.join(commitmsg.split('\n')[2:])
            tabwidth = prefs.tabwidth(context)
            textwidth = prefs.textwidth(context)
            description = textwrap.word_wrap(raw_description, tabwidth, textwidth)
        else:
            description = ''
    else:
        description = log(context, '-1', end, '--', pretty='format:%b').strip()
    if description:
        description += '\n\n'

    return description + oid_diff_range(context, start, end, filename=filename)


def diff_helper(
    context: ApplicationContext,
    commit=None,
    ref=None,
    endref=None,
    filename=None,
    cached: bool = True,
    deleted: bool = False,
    head=None,
    amending: bool = False,
    with_diff_header: bool = False,
    suppress_header: bool = True,
    reverse: bool = False,
    untracked: bool = False,
) -> tuple[str, str] | TextType:
    """Invoke git diff on a path"""
    cfg = context.cfg
    if commit:
        ref, endref = commit + '^', commit
    argv = []
    if ref and endref:
        argv.append(f'{ref}..{endref}')
    elif ref:
        argv.extend(utils.shell_split(ref.strip()))
    elif head and amending and cached:
        argv.append(head)

    encoding = cfg.gui_encoding()
    if untracked:
        argv.append('--no-index')
        argv.append(os.devnull)
        argv.append(filename)
    elif filename:
        argv.append('--')
        if isinstance(filename, (list, tuple)):
            argv.extend(filename)
            for fname in filename:
                encoding = cfg.file_encoding(fname)
                if encoding:
                    break
        else:
            argv.append(filename)
            encoding = cfg.file_encoding(filename)

    status, out, _ = context.git.diff(
        R=reverse,
        M=True,
        cached=cached,
        _encoding=encoding,
        *argv,
        **common_diff_opts(context),
    )

    success = status == 0

    # Diff will return 1 when comparing untracked file and it has change,
    # therefore we will check for diff header from output to differentiate
    # from actual error such as file not found.
    if untracked and status == 1:
        try:
            _, second, _ = out.split('\n', 2)
        except ValueError:
            second = ''
        success = second.startswith('new file mode ')

    if not success:
        # git init
        if with_diff_header:
            return ('', '')
        return ''

    result = extract_diff_header(deleted, with_diff_header, suppress_header, out)
    return core.UStr(result, out.encoding)  # type: ignore[arg-type]


def extract_diff_header(
    deleted: bool, with_diff_header: bool, suppress_header: bool, diffoutput: str
) -> tuple[str, str] | str:
    """Split a diff into a header section and payload section"""

    if diffoutput.startswith('Submodule'):
        if with_diff_header:
            return ('', diffoutput)
        return diffoutput

    start = False
    del_tag = 'deleted file mode '

    output = StringIO()
    headers = StringIO()

    for line in diffoutput.split('\n'):
        if not start and line[:2] == '@@' and '@@' in line[2:]:
            start = True
        if start or (deleted and del_tag in line):
            output.write(line + '\n')
        else:
            if with_diff_header:
                headers.write(line + '\n')
            elif not suppress_header:
                output.write(line + '\n')

    output_text = output.getvalue()
    output.close()

    headers_text = headers.getvalue()
    headers.close()

    if with_diff_header:
        return (headers_text, output_text)
    return output_text


def format_patchsets(
    context: ApplicationContext, to_export: Any, revs: Any, output: str = 'patches'
) -> tuple[int, str, str]:
    """
    Group contiguous revision selection into patch sets

    Exists to handle multi-selection.
    Multiple disparate ranges in the revision selection
    are grouped into continuous lists.

    """

    outs = []
    errs = []

    cur_rev = to_export[0]
    cur_rev_idx = revs.index(cur_rev)

    patches_to_export = [[cur_rev]]
    patchset_idx = 0

    # Group the patches into continuous sets
    for rev in to_export[1:]:
        # Limit the search to the current neighborhood for efficiency
        try:
            rev_idx = revs[cur_rev_idx:].index(rev)
            rev_idx += cur_rev_idx
        except ValueError:
            rev_idx = revs.index(rev)

        if rev_idx == cur_rev_idx + 1:
            patches_to_export[patchset_idx].append(rev)
            cur_rev_idx += 1
        else:
            patches_to_export.append([rev])
            cur_rev_idx = rev_idx
            patchset_idx += 1

    # Export each patch set
    status = 0
    for patchset in patches_to_export:
        stat, out, err = export_patchset(
            context,
            patchset[0],
            patchset[-1],
            output=output,
            n=len(patchset) > 1,
            thread=True,
            patch_with_stat=True,
        )
        outs.append(out)
        if err:
            errs.append(err)
        status = max(stat, status)
    return (status, '\n'.join(outs), '\n'.join(errs))


def export_patchset(
    context: ApplicationContext, start: str, end: str, output: str = 'patches', **kwargs
) -> Any:
    """Export patches from start^ to end."""
    return context.git.format_patch('-o', output, start + '^..' + end, **kwargs)


def reset_paths(
    context: ApplicationContext, head: str, items: list[str]
) -> tuple[int, str, str]:
    """Run "git reset" while preventing argument overflow"""
    items = list(set(items))
    func = context.git.reset
    if prefs.verbose_simple_commands(context):
        log_paths = core.list2cmdline(items)
        context.notifier.git_cmd(f'git reset -- {log_paths}')
    status, out, err = utils.slice_func(items, lambda paths: func(head, '--', *paths))
    return (status, out, err)


def unstage_paths(
    context: ApplicationContext, args: list[str], head: str = 'HEAD'
) -> tuple[int, str, str]:
    """Unstage paths while accounting for git init"""
    status, out, err = reset_paths(context, head, args)
    if status == 128:
        # handle git init: we have to use 'git rm --cached'
        # detect this condition by checking if the file is still staged
        return untrack_paths(context, args)
    return (status, out, err)


def untrack_paths(context: ApplicationContext, args: list[str]) -> tuple[int, str, str]:
    if not args:
        return (-1, N_('Nothing to do'), '')
    if prefs.verbose_simple_commands(context):
        log_paths = core.list2cmdline(args)
        context.notifier.git_cmd(f'git update-index --force-remove -- {log_paths}')
    return context.git.update_index('--', force_remove=True, *set(args))


def worktree_state(
    context: ApplicationContext,
    head: str = 'HEAD',
    update_index: bool = False,
    display_untracked: bool = True,
    paths: list[str] | None = None,
) -> dict[str, list[str] | list[Any] | set[str] | set[Any]]:
    """Return a dict of files in various states of being

    :rtype: dict, keys are staged, unstaged, untracked, unmerged,
            changed_upstream, and submodule.
    """
    if update_index:
        context.git.update_index(refresh=True)

    staged, unmerged, staged_deleted, staged_submods = diff_index(
        context, head, paths=paths
    )
    modified, unstaged_deleted, modified_submods = diff_worktree(context, paths)
    if display_untracked:
        untracked = untracked_files(context, paths=paths)
    else:
        untracked = []

    # Remove unmerged paths from the modified list
    if unmerged:
        unmerged_set = set(unmerged)
        modified = [path for path in modified if path not in unmerged_set]

    # Look for upstream modified files if this is a tracking branch
    upstream_changed = diff_upstream(context, head)

    # Keep stuff sorted
    staged.sort()
    modified.sort()
    unmerged.sort()
    untracked.sort()
    upstream_changed.sort()

    return {
        'staged': staged,
        'modified': modified,
        'unmerged': unmerged,
        'untracked': untracked,
        'upstream_changed': upstream_changed,
        'staged_deleted': staged_deleted,
        'unstaged_deleted': unstaged_deleted,
        'submodules': staged_submods | modified_submods,
    }


def _parse_raw_diff(out: TextType) -> Iterator[tuple[str, str, bool]]:
    while out:
        info, path, out = out.split('\0', 2)
        status = info[-1]
        is_submodule = '160000' in info[1:14]
        yield (path, status, is_submodule)


def diff_index(
    context: ApplicationContext,
    head: str,
    cached: bool = True,
    paths: list[Any] | None = None,
) -> (
    tuple[list[str], list[Any], set[Any], set[Any]]
    | tuple[list[str], list[Any], set[str], set[Any]]
    | tuple[list[Any], list[Any], set[Any], set[Any]]
):
    staged = []
    unmerged = []
    deleted = set()
    submodules = set()

    if paths is None:
        paths = []
    args = [head, '--'] + paths
    status, out, _ = context.git.diff_index(
        cached=cached, z=True, _readonly=True, *args
    )
    if status != 0:
        # handle git init
        args[0] = context.model.empty_tree_oid
        status, out, _ = context.git.diff_index(
            cached=cached, z=True, _readonly=True, *args
        )
    for path, status, is_submodule in _parse_raw_diff(out):
        if is_submodule:
            submodules.add(path)
        if status in 'DAMT':
            staged.append(path)
            if status == 'D':
                deleted.add(path)
        elif status == 'U':
            unmerged.append(path)

    return staged, unmerged, deleted, submodules


def diff_worktree(
    context: ApplicationContext, paths: list[Any] | None = None
) -> (
    tuple[list[str], set[str], set[Any]]
    | tuple[list[str], set[Any], set[Any]]
    | tuple[list[Any], set[Any], set[Any]]
):
    ignore_submodules_value = context.cfg.get('diff.ignoresubmodules', 'none')
    ignore_submodules = ignore_submodules_value in {'all', 'dirty', 'untracked'}
    modified = []
    deleted = set()
    submodules = set()

    if paths is None:
        paths = []
    args = ['--'] + paths
    status, out, _ = context.git.diff_files(z=True, _readonly=True, *args)
    for path, status, is_submodule in _parse_raw_diff(out):
        if is_submodule:
            submodules.add(path)
            if ignore_submodules:
                continue
        if status in 'DAMT':
            modified.append(path)
            if status == 'D':
                deleted.add(path)

    return modified, deleted, submodules


def diff_upstream(context: ApplicationContext, head: str) -> list[Any | str]:
    """Given `ref`, return $(git merge-base ref HEAD)..ref."""
    tracked = tracked_branch(context)
    if not tracked:
        return []
    base = merge_base(context, head, tracked)
    return diff_filenames(context, base, tracked)


def diff_patch_with_stat(
    context: ApplicationContext, paths: list[str], head: bool
) -> str:
    """Return a patch with a diffstat for paths, against HEAD when head is True"""
    if not paths:
        return ''
    args = []
    if head:
        args.append('HEAD')
    args.append('--')
    args.extend(paths)
    result = context.git.diff(*args, patch_with_stat=True)
    return result[STDOUT]


def list_submodule(context: ApplicationContext) -> list[Any]:
    """Return submodules in the format(state, sha_1, path, describe)"""
    status, data, _ = context.git.submodule('status')
    ret = []
    if status == 0 and data:
        oid_len = context.model.oid_len
        data = data.splitlines()
        # see git submodule status
        for line in data:
            state = line[0].strip()
            oid = line[1 : oid_len + 1]
            left_bracket = line.find('(', oid_len + 3)
            if left_bracket == -1:
                left_bracket = len(line) + 1
            path = line[oid_len + 2 : left_bracket - 1]
            describe = line[left_bracket + 1 : -1]
            ret.append((state, oid, path, describe))
    return ret


def merge_base(context: ApplicationContext, head: str, ref: str) -> core.UStr:
    """Return the merge-base of head and ref"""
    return context.git.merge_base(head, ref, _readonly=True)[STDOUT]


def merge_base_parent(context, branch) -> str:
    tracked = tracked_branch(context, branch=branch)
    if tracked:
        return tracked
    return 'HEAD'


def ls_tree(
    context: ApplicationContext, path, ref: str = 'HEAD'
) -> list[tuple[str, str]]:
    """Return a parsed git ls-tree result for a single directory"""
    result = []
    status, out, _ = context.git.ls_tree(
        ref, '--', path, z=True, full_tree=True, _readonly=True
    )
    if status == 0 and out:
        path_offset = 6 + 1 + 4 + 1 + context.model.oid_len + 1
        for line in out[:-1].split('\0'):
            #       1    1                                        1
            # .....6 ...4 ......................................40
            # 040000 tree c127cde9a0c644a3a8fef449a244f47d5272dfa6      relative
            # 100644 blob 139e42bf4acaa4927ec9be1ec55a252b97d3f1e2      relative/path
            # 0..... 7... 12......................................      53
            # path_offset = 6 + 1 + 4 + 1 + 40 (OID_LENGTH) + 1
            objtype = line[7:11]
            relpath = line[path_offset:]
            result.append((objtype, relpath))

    return result


def ls_tree_paths(context: ApplicationContext, ref: str, *args) -> list[str]:
    """Gather a list of file paths as they existed at the specified ref"""
    status, out, _ = context.git.ls_tree(
        ref, '--', *args, r=True, name_only=True, z=True, _readonly=True
    )
    out = out.rstrip('\0')
    if status == 0 and out:
        paths = out.split('\0')
    else:
        paths = []
    return paths


# A regex for matching the output of git(log|rev-list) --pretty=oneline
REV_LIST_REGEX = re.compile(r'^([0-9a-f]{40}) (.*)$')


def parse_rev_list(raw_revs) -> list[tuple[str, str]]:
    """Parse `git log --pretty=online` output into (oid, summary) pairs."""
    revs = []
    for line in raw_revs.splitlines():
        match = REV_LIST_REGEX.match(line)
        if match:
            rev_id = match.group(1)
            summary = match.group(2)
            revs.append((
                rev_id,
                summary,
            ))
    return revs


def log_helper(
    context: ApplicationContext, all: bool = False, extra_args=None
) -> tuple[list[str], list[str]]:
    """Return parallel arrays containing oids and summaries."""
    revs = []
    summaries = []
    args = []
    if extra_args:
        args = extra_args
    output = log(context, pretty='oneline', all=all, *args)
    for line in output.splitlines():
        match = REV_LIST_REGEX.match(line)
        if match:
            revs.append(match.group(1))
            summaries.append(match.group(2))
    return (revs, summaries)


def rev_list_range(context: ApplicationContext, start, end) -> list[tuple[str, str]]:
    """Return (oid, summary) pairs between start and end."""
    revrange = f'{start}..{end}'
    out = context.git.rev_list(revrange, pretty='oneline', _readonly=True)[STDOUT]
    return parse_rev_list(out)


def commit_message_path(context: ApplicationContext) -> str:
    """Return the path to .git/GIT_COLA_MSG

    The message belongs to a single worktree, so linked worktrees use
    .git/worktrees/<name>/GIT_COLA_MSG.

    """
    path = context.git.git_path('GIT_COLA_MSG', common=False)
    if context.ops.exists(path):
        return path
    return None


def merge_message_path(context: ApplicationContext) -> str | None:
    """Return the path to .git/MERGE_MSG or .git/SQUASH_MSG."""
    for basename in ('MERGE_MSG', 'SQUASH_MSG'):
        path = context.git.git_path(basename)
        if context.ops.exists(path):
            return path
    return None


def read_merge_commit_message(context: ApplicationContext, path) -> TextType:
    """Read a merge commit message from disk while stripping commentary"""
    content = core.read(path)
    cleanup_mode = prefs.commit_cleanup(context)
    if cleanup_mode in ('verbatim', 'scissors', 'whitespace'):
        return content
    comment_char = prefs.comment_char(context)
    return '\n'.join(
        line for line in content.splitlines() if not line.startswith(comment_char)
    )


def prepare_commit_message_hook(context: ApplicationContext) -> str:
    """Run the cola.preparecommitmessagehook to prepare the commit message"""
    config = context.cfg
    default_hook = config.hooks_path('cola-prepare-commit-msg')
    return config.get('cola.preparecommitmessagehook', default=default_hook)


def cherry_pick(context: ApplicationContext, revs) -> tuple[int, str, str] | list:
    """Cherry-picks each revision into the current branch.

    Returns (0, out, err) where stdout and stderr across all "git cherry-pick"
    invocations are combined into single values when all cherry-picks succeed.

    Returns a combined (status, out, err) of the first failing "git cherry-pick"
    in the event of a non-zero exit status.
    """
    if not revs:
        return []
    outs = []
    errs = []
    status = 0
    verbose_simple_commands = prefs.verbose_simple_commands(context)
    for rev in revs:
        if verbose_simple_commands:
            context.notifier.git_cmd(f'git cherry-pick {rev}')
        status, out, err = context.git.cherry_pick(rev)
        if status != 0:
            details = N_(
                'Hint: The "Actions > Abort Cherry-Pick" menu action can be used to '
                'cancel the current cherry-pick.'
            )
            output = f'# git cherry-pick {rev}\n# {details}\n\n{out}'
            return (status, output, err)
        outs.append(out)
        errs.append(err)
    return (0, '\n'.join(outs), '\n'.join(errs))


def abort_apply_patch(context: ApplicationContext) -> tuple[int, str, str]:
    """Abort a "git am" session."""
    # Reset the worktree
    if prefs.verbose_simple_commands(context):
        context.notifier.git_cmd('git am --abort')
    status, out, err = context.git.am(abort=True)
    return status, out, err


def abort_cherry_pick(context: ApplicationContext) -> tuple[int, str, str]:
    """Abort a cherry-pick."""
    # Reset the worktree
    status, out, err = context.git.cherry_pick(abort=True)
    return status, out, err


def abort_merge(context: ApplicationContext) -> tuple[int, str, str]:
    """Abort a merge"""
    # Reset the worktree
    if prefs.verbose_simple_commands(context):
        context.notifier.git_cmd('git merge --abort')
    status, out, err = context.git.merge(abort=True)
    return status, out, err


def show_commit(context, ref_name, ref_type):
    """Show the commit metadata for the specified ref name and type"""
    if version.check_git(context, 'end-of-options'):
        return context.git.show(
            ref_name, '--', decorate=True, no_patch=True, end_of_options=True
        )
    # Older git versions do not support `git $cmd [options] --end-of-options [args]`.
    return context.git.show(
        qualified_refname(ref_name, ref_type), '--', decorate=True, no_patch=True
    )


def qualified_refname(ref_name, ref_type):
    """Fully qualify a ref name based on its type"""
    if ref_type == RefType.LOCAL_BRANCH:
        prefix = HEADS_PREFIX
    elif ref_type == RefType.REMOTE_BRANCH:
        prefix = REMOTES_PREFIX
    elif ref_type == RefType.TAG:
        prefix = TAGS_PREFIX
    else:
        prefix = ''
    return prefix + ref_name


def strip_remote(remotes, remote_branch) -> str:
    """Get branch names with the "<remote>/" prefix removed"""
    for remote in remotes:
        prefix = remote + '/'
        if remote_branch.startswith(prefix):
            return remote_branch[len(prefix) :]
    return remote_branch.split('/', 1)[-1]


def parse_refs(context: ApplicationContext, argv) -> list[str]:
    """Parse command-line arguments into object IDs"""
    status, out, _ = context.git.rev_parse(_readonly=True, *argv)
    if status == 0:
        oids = [oid for oid in out.splitlines() if oid]
    else:
        oids = argv
    return oids


def prev_commitmsg(context: ApplicationContext, *args) -> str:
    """Queries git for the latest commit message."""
    return context.git.log(
        '-1', no_color=True, pretty='format:%s%n%n%b', _readonly=True, *args
    )[STDOUT]


def prev_author_and_commitmsg(context: ApplicationContext, *args) -> tuple[str, str]:
    """Queries git for the latest commit message."""
    output = context.git.log(
        '-1',
        no_color=True,
        pretty='format:%an <%ae>####%s%n%n%b',
        _readonly=True,
        *args,
    )[STDOUT]
    try:
        author, commitmsg = output.split('####', 1)
    except ValueError:
        author = ''
        commitmsg = ''

    return author, commitmsg


def rev_parse(context: ApplicationContext, name: str) -> str:
    """Call git rev-parse and return the output"""
    status, out, _ = context.git.rev_parse(name, _readonly=True)
    if status == 0:
        result = out.strip()
    else:
        result = name
    return result


def write_blob(context: ApplicationContext, oid: str, filename: str) -> str:
    """Write a blob to a temporary file and return the path

    Modern versions of Git allow invoking filters.  Older versions
    get the object content as-is.

    """
    if version.check_git(context, 'cat-file-filters-path'):
        return cat_file_to_path(context, filename, oid)
    return cat_file_blob(context, filename, oid)


def cat_file_blob(context: ApplicationContext, filename: str, oid: str) -> str:
    """Write a blob from git to the specified filename"""
    return cat_file(context, filename, 'blob', oid)


def cat_file_to_path(context, filename: str, oid: str) -> str:
    """Extract a file from a commit ref and a write it to the specified filename"""
    return cat_file(context, filename, oid, path=filename, filters=True)


def cat_file(context: ApplicationContext, filename: str, *args, **kwargs) -> str:
    """Redirect git cat-file output to a path"""
    result = None
    # Use the original filename in the suffix so that the generated filename
    # has the correct extension, and so that it resembles the original name.
    basename = os.path.basename(filename)
    suffix = '-' + basename  # ensures the correct filename extension
    path = context.ops.tmp_filename('blob', suffix=suffix)
    with open(path, 'wb') as tmp_file:
        status, out, err = context.git.cat_file(
            _raw=True, _readonly=True, _stdout=tmp_file, *args, **kwargs
        )
        Interaction.command(N_('Error'), 'git cat-file', status, out, err)
        if status == 0:
            result = path
    if not result:
        context.ops.unlink(path)
    return result


def cat_file_from_ref(context: ApplicationContext, ref: str, filename: str) -> str:
    """Read file contents using git cat-file"""
    _status, out, _ = context.git.cat_file(
        'blob', f'{ref}:{filename}', _raw=True, _readonly=True
    )
    return out


def write_blob_path(
    context: ApplicationContext, head: str, oid: str, filename: str
) -> str:
    """Use write_blob() when modern git is available"""
    if version.check_git(context, 'cat-file-filters-path'):
        return write_blob(context, oid, filename)
    return cat_file_blob(context, filename, head + ':' + filename)


def annex_path(context: ApplicationContext, head: str, filename: str):
    """Return the git-annex path for a filename at the specified commit"""
    path = None
    annex_info = {}
    # There's no way to filter this down to a single path so we have to scan all paths.
    status, out, _ = context.git.annex('findref', '--json', head, _readonly=True)
    if status == 0:
        for line in out.splitlines():
            info = json.loads(line)
            try:
                annex_file = info['file']
            except (ValueError, KeyError):
                continue
            # we only care about this file so we can skip the rest
            if annex_file == filename:
                annex_info = info
                break
    key = annex_info.get('key', '')
    if key:
        status, out, _ = context.git.annex('contentlocation', key, _readonly=True)
        if status == 0 and context.ops.exists(out):
            path = out

    return path


def is_binary(context: ApplicationContext, filename: str) -> bool:
    """A heuristic to determine whether `filename` contains (non-text) binary content"""
    cfg_is_binary = context.cfg.is_binary(filename)
    if cfg_is_binary is not None:
        return cfg_is_binary
    # This is the same heuristic as xdiff-interface.c:buffer_is_binary().
    size = 8000
    try:
        result = core.read(filename, size=size, encoding='bytes')
    except OSError:
        result: bytes | core.UStr = b''

    return b'\0' in result  # type: ignore [operator]


def is_valid_ref(context: ApplicationContext, ref: str) -> bool:
    """Is the provided Git ref a valid refname?"""
    status, _, _ = context.git.rev_parse(ref, quiet=True, verify=True, _readonly=True)
    return status == 0


def shorten_ref(refname):
    """Shorten a refname for display"""
    heads_len = len(HEADS_PREFIX)
    remotes_len = len(REMOTES_PREFIX)
    tags_len = len(TAGS_PREFIX)

    if refname.startswith(REMOTES_PREFIX):
        refname = refname[remotes_len:]
    elif refname.startswith(TAGS_PREFIX):
        refname = refname[tags_len:]
    elif refname.startswith(HEADS_PREFIX):
        refname = refname[heads_len:]
    return refname
