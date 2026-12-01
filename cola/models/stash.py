import re

from .. import cmd
from .. import core
from .. import gitcmds
from ..git import STDOUT
from ..i18n import N_
from ..interaction import Interaction
from ..operations import CmdOutputToFile

STASH_PREFIX_RE = re.compile(r'^(?:WIP on|On) [^:]+: (.*)$')


def strip_stash_prefix(name: str) -> str:
    """Strip the 'On <branch>: ' or 'WIP on <branch>: ' prefix from a stash name."""
    if not name:
        return ''
    match = STASH_PREFIX_RE.match(name)
    if match:
        return match.group(1)
    return name


class StashModel:
    def __init__(self, context) -> None:
        self.context = context
        self.git = context.git
        self.model = model = context.model
        if not model.initialized:
            model.update_status()

    def stash_list(self, *args: str) -> list[str]:
        return self.git.stash('list', *args)[STDOUT].splitlines()

    def is_staged(self) -> bool:
        return bool(self.model.staged)

    def is_changed(self) -> bool:
        model = self.model
        return bool(model.modified or model.staged)

    def stash_info(
        self, revids=False, names=False
    ) -> tuple[list[str], list[str], list[str], list[str]]:
        """Parses "git stash list" and returns a list of stashes."""
        stashes = self.stash_list(r'--format=%gd/%aD/%gs')
        split_stashes = [s.split('/', 2) for s in stashes if s]
        stashes = [f'{s[0]}: {s[2]}' for s in split_stashes]
        revids = [s[0] for s in split_stashes]
        author_dates = [s[1] for s in split_stashes]
        names = [s[2] for s in split_stashes]

        return stashes, revids, author_dates, names

    def stash_diff(self, rev: str) -> str:
        git = self.git
        diffstat = git.stash('show', rev)[STDOUT]
        diff = git.stash('show', '-p', '--no-ext-diff', rev)[STDOUT]
        return diffstat + '\n\n' + diff

    def last_stash_name(self) -> str:
        """Return the last applied stash name for prefilling the Save dialog."""
        name = getattr(self.model, 'last_stash_name', '')
        return name if isinstance(name, str) else ''

    def set_last_stash_name(self, name: str) -> None:
        """Record the last applied stash name with any branch prefix stripped."""
        self.model.last_stash_name = strip_stash_prefix(name)


class ApplyStash(cmd.Command):
    UNDOABLE = False

    def __init__(self, context, stash_index: str, index: int, pop: bool) -> None:
        super().__init__(context)
        self.stash_ref = 'refs/' + stash_index
        self.index = index
        self.pop = pop
        self.result = False

    def do(self) -> bool:
        ref = self.stash_ref
        pop = self.pop
        if pop:
            action = 'pop'
        else:
            action = 'apply'
        if self.index:
            args = [action, '--index', ref]
        else:
            args = [action, ref]
        status, out, err = self.git.stash(*args)
        ok = status == 0
        self.result = ok
        if ok:
            Interaction.log_status(status, out, err)
        else:
            title = N_('Error')
            cmdargs = core.list2cmdline(args)
            Interaction.command_error(title, 'git stash ' + cmdargs, status, out, err)
        self.model.update_status()
        return ok


class DropStash(cmd.Command):
    UNDOABLE = False

    def __init__(self, context, stash_index: str) -> None:
        super().__init__(context)
        self.stash_ref = 'refs/' + stash_index
        self.result = ''

    def do(self) -> bool:
        git = self.git
        status, out, err = git.stash('drop', self.stash_ref)
        if status == 0:
            Interaction.log_status(status, out, err)
            match = re.search(r'\((.*)\)', out)
            if match:
                self.result = match.group(1)
            return True
        title = N_('Error')
        Interaction.command_error(
            title, 'git stash drop ' + self.stash_ref, status, out, err
        )
        return False


class SaveStash(cmd.Command):
    UNDOABLE = False

    def __init__(self, context, stash_name: str, keep_index: bool) -> None:
        super().__init__(context)
        self.stash_name = stash_name
        self.keep_index = keep_index

    def do(self) -> bool:
        if self.keep_index:
            args = ['push', '--keep-index', '-m', self.stash_name]
        else:
            args = ['push', '-m', self.stash_name]
        status, out, err = self.git.stash(*args)
        ok = status == 0
        if ok:
            Interaction.log_status(status, out, err)
        else:
            title = N_('Error')
            cmdargs = core.list2cmdline(args)
            Interaction.command_error(title, 'git stash ' + cmdargs, status, out, err)

        self.model.update_status()
        return ok


class RenameStash(cmd.Command):
    """Rename the stash"""

    UNDOABLE = False

    def __init__(self, context, stash_index: str, stash_name: str) -> None:
        super().__init__(context)
        self.context = context
        self.stash_index = stash_index
        self.stash_name = stash_name

    def do(self) -> bool:
        # Drop the stash first and get the returned ref
        cmd = DropStash(self.context, self.stash_index)
        cmd.do()
        ref = cmd.result
        # Store the stash with a new name
        if ref:
            args = ['store', '-m', self.stash_name, ref]
            status, out, err = self.git.stash(*args)
            if status == 0:
                Interaction.log_status(status, out, err)
            else:
                title = N_('Error')
                cmdargs = core.list2cmdline(args)
                Interaction.command_error(
                    title, 'git stash ' + cmdargs, status, out, err
                )
        else:
            title = N_('Error Renaming Stash')
            msg = N_('"git stash drop" did not return a ref to rename.')
            Interaction.critical(title, message=msg)

        self.model.update_status()
        return True


class StashIndex(cmd.Command):
    """Stash the index away"""

    UNDOABLE = False

    def __init__(self, context, stash_name: str) -> None:
        super().__init__(context)
        self.stash_name = stash_name

    def do(self) -> bool:
        # Manually create a stash representing the index state
        context = self.context
        git = self.git
        name = self.stash_name
        branch = gitcmds.current_branch(context)
        head = gitcmds.rev_parse(context, 'HEAD')
        message = f'On {branch}: {name}'

        # Get the message used for the "index" commit
        status, out, err = git.rev_list('HEAD', '--', oneline=True, n=1)
        if status != 0:
            stash_error('rev-list', status, out, err)
            return False
        head_msg = out.strip()

        # Create a commit representing the index
        status, out, err = git.write_tree()
        if status != 0:
            stash_error('write-tree', status, out, err)
            return False
        index_tree = out.strip()

        status, out, err = git.commit_tree(
            '-m', f'index on {branch}: {head_msg}', '-p', head, index_tree
        )
        if status != 0:
            stash_error('commit-tree', status, out, err)
            return False
        index_commit = out.strip()

        # Create a commit representing the worktree
        status, out, err = git.commit_tree(
            '-p', head, '-p', index_commit, '-m', message, index_tree
        )
        if status != 0:
            stash_error('commit-tree', status, out, err)
            return False
        worktree_commit = out.strip()

        # Record the stash entry
        status, out, err = git.update_ref(
            '-m', message, 'refs/stash', worktree_commit, create_reflog=True
        )
        if status != 0:
            stash_error('update-ref', status, out, err)
            return False

        # Sync the worktree with the post-stash state.  We've created the
        # stash ref, so now we have to remove the staged changes from the
        # worktree.  We do this by applying a reverse diff of the staged
        # changes.  The diff from stash->HEAD is a reverse diff of the stash.
        patch = self.context.ops.tmp_filename('stash')
        status, out, err = git.diff_tree(
            'refs/stash',
            'HEAD',
            '--',
            binary=True,
            _stdout=CmdOutputToFile(patch, 'wb'),
        )
        if status != 0:
            stash_error('diff-tree', status, out, err)
            return False

        # Apply the patch
        status, out, err = git.apply(patch)
        self.context.ops.unlink(patch)
        ok = status == 0
        if ok:
            # Finally, clear the index we just stashed
            git.reset()
        else:
            stash_error('apply', status, out, err)

        self.model.update_status()
        return ok


def stash_error(cmd, status: int, out: str, err: str) -> None:
    title = N_('Error creating stash')
    Interaction.command_error(title, cmd, status, out, err)


class SaveModes:
    ALL = 0
    STAGED = 1
    UNSTAGED = 2

    @staticmethod
    def get() -> tuple[tuple[str, str], tuple[str, str], tuple[str, str]]:
        """Returns a tuple of (display-name, tooltip) stash modes for saving stashes"""
        return (
            (N_('All changes'), N_('Stash all changes')),
            (N_('Staged only'), N_('Stash staged changes only')),
            (
                N_('Unstaged only'),
                N_('Stash unstaged changes only, keeping staged changes'),
            ),
        )


def should_keep_index(idx: int) -> bool:
    """Does the specified index imply "git stash save --keep-index"?"""
    return idx == SaveModes.UNSTAGED


def should_stash_staged(idx: int) -> bool:
    """Does the specified index imply "git stash save --staged"?"""
    return idx == SaveModes.STAGED
