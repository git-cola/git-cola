from __future__ import annotations
import collections
import itertools
import math
import shlex
import sys
from functools import partial

from qtpy import QtCore
from qtpy import QtGui
from qtpy import QtWidgets
from qtpy.QtCore import Qt
from qtpy.QtCore import Signal

from .. import cmds
from .. import difftool
from .. import gitcmds
from .. import guicmds
from .. import hotkeys
from .. import icons
from .. import qtcompat
from .. import qtutils
from .. import utils
from .. import version
from ..git import CHERRY_PICK_HEAD
from ..git import HEAD
from ..git import HEADS_PREFIX
from ..git import MERGE_HEAD
from ..git import REMOTES_PREFIX
from ..git import TAGS_PREFIX
from ..git import RefType
from ..i18n import N_
from ..models import dag
from ..models import main
from ..models import prefs
from ..models.graph import GraphRowColor
from ..models.graph import build_graph
from ..qtutils import get
from . import archive
from . import browse
from . import completion
from . import createbranch
from . import createtag
from . import defs
from . import diff
from . import diff_intraline
from . import filelist
from . import finder
from . import standard


def git_dag(context, args=None, existing_view=None, show=True):
    """Return a pre-populated git DAG widget."""
    model = context.model
    branch = model.currentbranch
    branch_doubledash = _refspec_cmdline(context, branch, suffix=' --')
    params = dag.DAG(branch_doubledash, 1000)
    params.set_arguments(args)

    if existing_view is None:
        view = GitDAG(context, params)
    else:
        view = existing_view
        view.set_params(params)
    if show:
        view.show()
    if params.ref:
        view.display()
    return view


def _refspec_cmdline(context, refspec, suffix=''):
    """Prepare a refspec for use with shlex or in command lines.

    This function disambiguates between refspec and pathspec using the '--' marker
    when ' --' is specified as the suffix. It also guards against refspec that look like
    git command-line options by using the '--end-of-options' marker to tell git that
    only refspec arguments follow.
    """
    if not refspec:
        return ''
    # If the refspec doesn't look like an option then we can use it as-is safely.
    quoted_refspec = shlex.quote(refspec)
    if not refspec.startswith('-'):
        return quoted_refspec + suffix

    # If we have a new enough Git then we can handle refspec that look like options
    # using the `--end-of-options` flag to signal that what follows is not an option.
    # This prevents specially-crafted refs such as `--output=x` from injecting
    # command-line arguments that write to arbitrary files or trigger other unexpected
    # behavior from the underlying git command.
    if version.check_git(context, 'end-of-options'):
        return '--end-of-options ' + quoted_refspec + suffix

    # Older Git versions don't support `--end-of-options` so we assume that the refspec
    # refers to a local branch.
    return HEADS_PREFIX + quoted_refspec + suffix


class FocusRedirectProxy:
    """Redirect actions from the main widget to child widgets"""

    def __init__(self, *widgets):
        """Provide proxied widgets; the default widget must be first"""
        self.widgets = widgets
        self.default = widgets[0]

    def __getattr__(self, name):
        return lambda *args, **kwargs: self._forward_action(name, *args, **kwargs)

    def _forward_action(self, name, *args, **kwargs):
        """Forward the captured action to the focused or default widget"""
        widget = QtWidgets.QApplication.focusWidget()
        if widget in self.widgets and hasattr(widget, name):
            func = getattr(widget, name)
        else:
            func = getattr(self.default, name)

        return func(*args, **kwargs)


class ViewerMixin:
    """Implementations must provide selected_items()"""

    def __init__(self):
        self.context = None  # provided by implementation
        self.selected = None
        self.clicked = None
        self.menu_actions = None  # provided by implementation

    def selected_item(self):
        """Return the currently selected item"""
        selected_items = self.selected_items()
        if not selected_items:
            return None
        return selected_items[0]

    def selected_oid(self):
        """Return the currently selected commit object ID"""
        item = self.selected_item()
        if item is None:
            result = None
        else:
            result = item.commit.oid
        return result

    def selected_oids(self):
        """Return the currently selected commit object IDs"""
        return [i.commit for i in self.selected_items()]

    def clicked_oid(self, filtered=True):
        """Return the clicked or selected commit object ID"""
        if self.clicked:
            oid = self.clicked.oid
        else:
            oid = self.selected_oid()
        if filtered and oid and oid in (dag.STAGE, dag.WORKTREE):
            oid = None
        return oid

    def clicked_commit(self, filtered=True):
        """Return the clicked or selected commit object"""
        if self.clicked:
            item = self.clicked
        else:
            item = self.selected_item()
        if item and hasattr(item, 'commit'):
            commit = item.commit
        else:
            commit = item
        if filtered and commit and commit.oid in (dag.STAGE, dag.WORKTREE):
            commit = None
        return commit

    def with_oid(self, func, filtered=True):
        """Run an operation with a commit object ID"""
        oid = self.clicked_oid(filtered=filtered)
        if oid:
            result = func(oid)
        else:
            result = None
        return result

    def with_oid_short(self, func):
        """Run an operation with a short commit object ID"""
        oid = self.clicked_oid()
        if oid:
            abbrev = prefs.abbrev(self.context)
            result = func(oid[:abbrev])
        else:
            result = None
        return result

    def with_selected_oid(self, func):
        """Run an operation with a commit object ID"""
        oid = self.selected_oid()
        if oid:
            result = func(oid)
        else:
            result = None
        return result

    def diff_selected_this(self):
        """Diff the selected commit against the clicked commit"""
        clicked_oid = self.clicked.oid
        selected_oid = self.selected.oid
        self.diff_commits.emit(selected_oid, clicked_oid)

    def diff_this_selected(self):
        """Diff the clicked commit against the selected commit"""
        clicked_oid = self.clicked.oid
        selected_oid = self.selected.oid
        self.diff_commits.emit(clicked_oid, selected_oid)

    def cherry_pick(self):
        """Cherry-pick a commit using git cherry-pick"""
        context = self.context
        self.with_oid(lambda oid: cmds.do(cmds.CherryPick, context, [oid]))

    def revert(self):
        """Revert a commit using git revert"""
        context = self.context
        self.with_oid(lambda oid: cmds.do(cmds.Revert, context, oid))

    def copy_to_clipboard(self):
        """Copy the current commit object ID to the clipboard"""
        self.with_oid(qtutils.set_clipboard)

    def copy_to_clipboard_short(self):
        """Copy the current commit object ID to the clipboard"""
        self.with_oid_short(qtutils.set_clipboard)

    def checkout_branch(self):
        """Checkout the clicked/selected branch"""
        branches = []
        clicked = self.clicked
        selected = self.selected_item()
        if clicked:
            branches.extend(clicked.branches)
        if selected:
            branches.extend(selected.commit.branches)
        if not branches:
            return
        guicmds.checkout_branch(self.context, default=branches[0])

    def create_branch(self):
        """Create a branch at the selected commit"""
        context = self.context
        create_new_branch = partial(createbranch.create_new_branch, context)
        self.with_oid(lambda oid: create_new_branch(revision=oid))

    def create_tag(self):
        """Create a tag at the selected commit"""
        context = self.context
        self.with_oid(lambda oid: createtag.create_tag(context, ref=oid))

    def create_tarball(self):
        """Create a tarball from the selected commit"""
        context = self.context
        self.with_oid(lambda oid: archive.show_save_dialog(context, oid, parent=self))

    def show_diff(self):
        """Show the diff for the selected commit"""
        commit = self.clicked_commit()
        if not commit:
            return
        is_root_commit = not commit.parents
        self.with_oid(
            lambda oid: _diff_expression(self.context, self, oid, is_root_commit),
            filtered=False,
        )

    def show_dir_diff(self):
        """Show a full directory diff for the selected commit"""
        context = self.context
        commit = self.clicked_commit()
        if not commit:
            return
        is_root_commit = not commit.parents
        self.with_oid(
            lambda oid: difftool.difftool_launch(
                context,
                oid=oid,
                is_root_commit=is_root_commit,
                dir_diff=True,
                staged=oid == dag.STAGE,
            ),
            filtered=False,
        )

    def rebase_to_commit(self):
        """Rebase the current branch to the selected commit"""
        context = self.context
        self.with_oid(lambda oid: cmds.do(cmds.Rebase, context, upstream=oid))

    def reset_mixed(self):
        """Reset the repository using git reset --mixed"""
        context = self.context
        self.with_oid(lambda oid: cmds.do(cmds.ResetMixed, context, ref=oid))

    def reset_keep(self):
        """Reset the repository using git reset --keep"""
        context = self.context
        self.with_oid(lambda oid: cmds.do(cmds.ResetKeep, context, ref=oid))

    def reset_merge(self):
        """Reset the repository using git reset --merge"""
        context = self.context
        self.with_oid(lambda oid: cmds.do(cmds.ResetMerge, context, ref=oid))

    def reset_soft(self):
        """Reset the repository using git reset --soft"""
        context = self.context
        self.with_oid(lambda oid: cmds.do(cmds.ResetSoft, context, ref=oid))

    def reset_hard(self):
        """Reset the repository using git reset --hard"""
        context = self.context
        self.with_oid(lambda oid: cmds.do(cmds.ResetHard, context, ref=oid))

    def restore_worktree(self):
        """Reset the worktree contents from the selected commit"""
        context = self.context
        self.with_oid(lambda oid: cmds.do(cmds.RestoreWorktree, context, ref=oid))

    def checkout_detached(self):
        """Checkout a commit using an anonymous detached HEAD"""
        context = self.context
        self.with_oid(lambda oid: cmds.do(cmds.Checkout, context, [oid]))

    def save_blob_dialog(self):
        """Save a file blob from the selected commit"""
        context = self.context
        self.with_oid(
            lambda oid: browse.BrowseBranch.browse(context, oid), filtered=False
        )

    def save_blob_from_parent_dialog(self):
        """Save a file blob from the parent of the selected commit"""
        self.with_oid(
            lambda oid: _save_blob_from_parent(self.context, oid), filtered=False
        )

    def search_line_range(self):
        """Open a dialog to select a range of lines from a file"""
        self.with_oid(lambda oid: self.search_line_range_in_oid.emit(oid))

    def update_menu_actions(self, event):
        """Update menu actions to reflect the selection state"""
        selected_items = self.selected_items()
        selected_item = self.selected_item()
        item = self.itemAt(event.pos())
        if item is None:
            self.clicked = commit = None
        else:
            self.clicked = commit = item.commit

        has_oid = bool(commit and commit.oid not in (dag.WORKTREE, dag.STAGE))
        has_single_selection = len(selected_items) == 1
        has_single_selection_or_clicked = bool(has_single_selection or commit)
        has_selection = bool(selected_items)
        can_diff = bool(
            commit
            and has_single_selection
            and selected_items
            and commit is not selected_items[0].commit
        )
        has_branches = (
            has_single_selection
            and selected_item
            and bool(selected_item.commit.branches)
        ) or (self.clicked and bool(self.clicked.branches))

        if can_diff:
            self.selected = selected_items[0].commit
        else:
            self.selected = None

        self.menu_actions['diff_this_selected'].setEnabled(can_diff)
        self.menu_actions['diff_selected_this'].setEnabled(can_diff)
        self.menu_actions['diff_commit'].setEnabled(has_single_selection_or_clicked)
        self.menu_actions['diff_commit_all'].setEnabled(has_single_selection_or_clicked)
        self.menu_actions['checkout_branch'].setEnabled(bool(has_branches) and has_oid)
        self.menu_actions['checkout_detached'].setEnabled(
            has_single_selection_or_clicked and has_oid
        )
        self.menu_actions['cherry_pick'].setEnabled(
            has_single_selection_or_clicked and has_oid
        )
        self.menu_actions['copy'].setEnabled(
            has_single_selection_or_clicked and has_oid
        )
        self.menu_actions['copy_short'].setEnabled(
            has_single_selection_or_clicked and has_oid
        )
        self.menu_actions['create_branch'].setEnabled(
            has_single_selection_or_clicked and has_oid
        )
        self.menu_actions['create_patch'].setEnabled(has_selection and has_oid)
        self.menu_actions['create_tag'].setEnabled(
            has_single_selection_or_clicked and has_oid
        )
        self.menu_actions['create_tarball'].setEnabled(
            has_single_selection_or_clicked and has_oid
        )
        self.menu_actions['rebase_to_commit'].setEnabled(
            has_single_selection_or_clicked and has_oid
        )
        self.menu_actions['reset_mixed'].setEnabled(
            has_single_selection_or_clicked and has_oid
        )
        self.menu_actions['reset_keep'].setEnabled(
            has_single_selection_or_clicked and has_oid
        )
        self.menu_actions['reset_merge'].setEnabled(
            has_single_selection_or_clicked and has_oid
        )
        self.menu_actions['reset_soft'].setEnabled(
            has_single_selection_or_clicked and has_oid
        )
        self.menu_actions['reset_hard'].setEnabled(
            has_single_selection_or_clicked and has_oid
        )
        self.menu_actions['restore_worktree'].setEnabled(
            has_single_selection_or_clicked and has_oid
        )
        self.menu_actions['revert'].setEnabled(
            has_single_selection_or_clicked and has_oid
        )
        self.menu_actions['save_blob'].setEnabled(
            has_single_selection_or_clicked and has_oid
        )
        self.menu_actions['save_blob_from_parent'].setEnabled(
            has_single_selection_or_clicked
        )
        self.menu_actions['search_line_range'].setEnabled(
            has_single_selection_or_clicked and has_oid
        )

    def context_menu_event(self, event):
        """Build a context menu and execute it"""
        self.update_menu_actions(event)
        menu = qtutils.create_menu(N_('Actions'), self)
        menu.addAction(self.menu_actions['diff_this_selected'])
        menu.addAction(self.menu_actions['diff_selected_this'])
        menu.addAction(self.menu_actions['diff_commit'])
        menu.addAction(self.menu_actions['diff_commit_all'])
        menu.addSeparator()
        menu.addAction(self.menu_actions['search_line_range'])
        menu.addSeparator()
        menu.addAction(self.menu_actions['checkout_branch'])
        menu.addAction(self.menu_actions['create_branch'])
        menu.addAction(self.menu_actions['create_tag'])
        menu.addAction(self.menu_actions['rebase_to_commit'])
        menu.addSeparator()
        menu.addAction(self.menu_actions['cherry_pick'])
        menu.addAction(self.menu_actions['revert'])
        menu.addAction(self.menu_actions['create_patch'])
        menu.addAction(self.menu_actions['create_tarball'])
        menu.addSeparator()
        reset_menu = menu.addMenu(N_('Reset'))
        reset_menu.addAction(self.menu_actions['reset_soft'])
        reset_menu.addAction(self.menu_actions['reset_mixed'])
        reset_menu.addAction(self.menu_actions['restore_worktree'])
        reset_menu.addSeparator()
        reset_menu.addAction(self.menu_actions['reset_keep'])
        reset_menu.addAction(self.menu_actions['reset_merge'])
        reset_menu.addAction(self.menu_actions['reset_hard'])
        menu.addAction(self.menu_actions['checkout_detached'])
        menu.addSeparator()
        menu.addAction(self.menu_actions['save_blob'])
        menu.addAction(self.menu_actions['save_blob_from_parent'])
        menu.addAction(self.menu_actions['copy_short'])
        menu.addAction(self.menu_actions['copy'])
        menu.exec_(self.mapToGlobal(event.pos()))


def _diff_expression(context, widget, oid, is_root_commit):
    """Launch difftool using the specified object ID"""
    if oid == dag.WORKTREE:
        ref = ''
    elif oid == dag.STAGE:
        ref = '--cached'
    elif is_root_commit:
        ref = f'{context.model.empty_tree_oid}..{oid}'
    else:
        ref = f'{oid}~..{oid}'
    return difftool.diff_expression(
        context, widget, ref, hide_expr=False, focus_tree=True
    )


class ColumnInitState:
    """State machine states for initialization of column widths"""

    NONE = 0
    SHOW_EVENT = 1
    GRAPH = 2
    COMPLETE = 3


def _save_blob_from_parent(context, oid):
    """Save a browse dialog to grab a file from the parent commit"""
    if oid in (dag.STAGE, dag.WORKTREE):
        ref = HEAD
    else:
        ref = f'{oid}^'
    return browse.BrowseBranch.browse(context, ref)


def set_icon(icon, action):
    """ "Set the icon for an action and return the action"""
    action.setIcon(icon)
    return action


def viewer_actions(widget, proxy):
    """Return common actions across the tree and graph widgets"""
    return {
        'diff_this_selected': set_icon(
            icons.compare(),
            qtutils.add_action(
                widget, N_('Diff this -> selected'), proxy.diff_this_selected
            ),
        ),
        'diff_selected_this': set_icon(
            icons.compare(),
            qtutils.add_action(
                widget, N_('Diff selected -> this'), proxy.diff_selected_this
            ),
        ),
        'create_branch': set_icon(
            icons.branch(),
            qtutils.add_action(widget, N_('Create Branch'), proxy.create_branch),
        ),
        'create_patch': set_icon(
            icons.save(),
            qtutils.add_action(widget, N_('Create Patch'), proxy.create_patch),
        ),
        'create_tag': set_icon(
            icons.tag(),
            qtutils.add_action(widget, N_('Create Tag'), proxy.create_tag),
        ),
        'create_tarball': set_icon(
            icons.file_zip(),
            qtutils.add_action(
                widget, N_('Save As Tarball/Zip...'), proxy.create_tarball
            ),
        ),
        'cherry_pick': set_icon(
            icons.cherry_pick(),
            qtutils.add_action(widget, N_('Cherry Pick'), proxy.cherry_pick),
        ),
        'revert': set_icon(
            icons.undo(), qtutils.add_action(widget, N_('Revert'), proxy.revert)
        ),
        'diff_commit': set_icon(
            icons.diff(),
            qtutils.add_action(
                widget, N_('Launch Diff Tool'), proxy.show_diff, hotkeys.DIFF
            ),
        ),
        'diff_commit_all': set_icon(
            icons.diff(),
            qtutils.add_action(
                widget,
                N_('Launch Directory Diff Tool'),
                proxy.show_dir_diff,
                hotkeys.DIFF_SECONDARY,
            ),
        ),
        'checkout_branch': set_icon(
            icons.branch(),
            qtutils.add_action(widget, N_('Checkout Branch'), proxy.checkout_branch),
        ),
        'checkout_detached': qtutils.add_action(
            widget, N_('Checkout Detached HEAD'), proxy.checkout_detached
        ),
        'rebase_to_commit': set_icon(
            icons.play(),
            qtutils.add_action(
                widget, N_('Rebase to this commit'), proxy.rebase_to_commit
            ),
        ),
        'reset_soft': set_icon(
            icons.style_dialog_reset(),
            qtutils.add_action(widget, N_('Reset Branch (Soft)'), proxy.reset_soft),
        ),
        'reset_mixed': set_icon(
            icons.style_dialog_reset(),
            qtutils.add_action(
                widget, N_('Reset Branch and Stage (Mixed)'), proxy.reset_mixed
            ),
        ),
        'reset_keep': set_icon(
            icons.style_dialog_reset(),
            qtutils.add_action(
                widget,
                N_('Restore Worktree and Reset All (Keep Unstaged Edits)'),
                proxy.reset_keep,
            ),
        ),
        'reset_merge': set_icon(
            icons.style_dialog_reset(),
            qtutils.add_action(
                widget,
                N_('Restore Worktree and Reset All (Merge)'),
                proxy.reset_merge,
            ),
        ),
        'reset_hard': set_icon(
            icons.style_dialog_reset(),
            qtutils.add_action(
                widget,
                N_('Restore Worktree and Reset All (Hard)'),
                proxy.reset_hard,
            ),
        ),
        'restore_worktree': set_icon(
            icons.edit(),
            qtutils.add_action(widget, N_('Restore Worktree'), proxy.restore_worktree),
        ),
        'save_blob': set_icon(
            icons.save(),
            qtutils.add_action(widget, N_('Grab File...'), proxy.save_blob_dialog),
        ),
        'save_blob_from_parent': set_icon(
            icons.save(),
            qtutils.add_action(
                widget,
                N_('Grab File from Parent Commit...'),
                proxy.save_blob_from_parent_dialog,
            ),
        ),
        'search_line_range': set_icon(
            icons.search(),
            qtutils.add_action(
                widget,
                N_('Trace Evolution of Line Range...'),
                proxy.search_line_range,
            ),
        ),
        'copy': set_icon(
            icons.copy(),
            qtutils.add_action(
                widget,
                N_('Copy Commit'),
                proxy.copy_to_clipboard,
                hotkeys.COPY_COMMIT_ID,
            ),
        ),
        'copy_short': set_icon(
            icons.copy(),
            qtutils.add_action(
                widget,
                N_('Copy Commit (Short)'),
                proxy.copy_to_clipboard_short,
                hotkeys.COPY,
            ),
        ),
    }


class GitDagLineEdit(completion.GitLogLineEdit):  # type: ignore[misc, valid-type]
    """The text input field for specifying "git log" options"""

    def __init__(self, context):
        super().__init__(context)
        self._action_filter_to_current_author = qtutils.add_action(
            self, N_('Commits authored by me'), self._filter_to_current_author
        )
        self._action_pickaxe_search = qtutils.add_action(
            self, N_('Pickaxe search for changes containing text'), self._pickaxe_search
        )
        self._action_grep_search = qtutils.add_action(
            self,
            N_('Search commit messages'),
            self._grep_search,
        )
        self._action_no_merges = qtutils.add_action(
            self, N_('Ignore merge commits'), self._no_merges
        )
        self._action_filter_lines = qtutils.add_action(
            self, N_('Filter commits by line range'), self._filter_to_line_range
        )

    def contextMenuEvent(self, event):
        """Adds custom actions to the default context menu"""
        event_pos = event.pos()
        menu = self.createStandardContextMenu()
        menu.addSeparator()
        actions = menu.actions()
        first_action = actions[0]
        menu.insertAction(first_action, self._action_pickaxe_search)
        menu.insertAction(first_action, self._action_filter_lines)
        menu.insertAction(first_action, self._action_filter_to_current_author)
        menu.insertAction(first_action, self._action_grep_search)
        menu.insertAction(first_action, self._action_no_merges)
        menu.insertSeparator(first_action)
        menu.exec_(self.mapToGlobal(event_pos))

    def insert(self, text):
        """Insert text at the beginning of the current text"""
        value = self.value()
        if value:
            text = f'{text} {value}'
        self.setText(text)
        self.close_popup()

    def _filter_to_current_author(self):
        """Filter to commits by the current author/user"""
        _, email = self.context.cfg.get_author()
        author_filter = '--author=' + email
        self.insert(author_filter)

    def _filter_to_line_range(self):
        """Filter to commits by line range expressions"""
        range_filter = '-L:funcname:filename'
        self.insert(range_filter)

    def _pickaxe_search(self):
        """Pickaxe search for changes containing text"""
        self.insert('-G"search"')
        start = len('-G"')
        length = len('search')
        self.setSelection(start, length)

    def _grep_search(self):
        """Pickaxe search for changes containing text"""
        self.insert('--grep="search"')
        start = len('--grep="')
        length = len('search')
        self.setSelection(start, length)

    def _no_merges(self):
        """Ignore merge commits"""
        self.insert('--no-merges')


GRAPH_ROW_ROLE = Qt.UserRole + 1
GRAPH_PREV_ROW_ROLE = Qt.UserRole + 2
COMMIT_ROLE = Qt.UserRole + 3


def _parse_ref(ref: str) -> tuple[str, str | None, str | None, RefType]:
    """Return display properties for a decorated ref:

    - display_text - full text to display
    - condensed_text - what will be displayed in condensed mode (optional)
    - branch_name - the branch or tag name ref refers to (optional)
    - ref_type - RefType enum
    """
    if ref.startswith(REMOTES_PREFIX):
        display_text = ref[len(REMOTES_PREFIX) :]
        slash = display_text.find('/')
        remote_name = display_text[:slash]
        branch_name = display_text[slash + 1 :] if slash >= 0 else None
        return display_text, f'{remote_name}/\u2026', branch_name, RefType.REMOTE_BRANCH
    if ref.startswith(TAGS_PREFIX):
        name = ref[len(TAGS_PREFIX) :]
        return name, name, name, RefType.TAG
    if ref.startswith(HEADS_PREFIX):
        name = ref[len(HEADS_PREFIX) :]
        return name, name, name, RefType.LOCAL_BRANCH
    if ref in (CHERRY_PICK_HEAD, HEAD, MERGE_HEAD):
        ref_type = RefType.SYMBOLIC
    else:
        ref_type = RefType.OTHER
    return ref, ref, None, ref_type


def _prepare_labels(refs: list[str]) -> list[tuple[str, str, str | None]]:
    """Decide which labels to condense and return (ref, display_text, condensed_text).

    Refs are grouped into groups with the same branch name. Local branch (if any)
    is placed last. All refs within the group except the last are condensed to
    "remote/\u2026" (horizontal ellipsis).
    """

    # branch name -> (ref, is_local, display, condensed)
    groups: dict[
        str, list[tuple[str, bool, str, str | None]]
    ] = collections.defaultdict(list)

    non_group: list[tuple[str, str]] = []
    for ref in refs:
        if ref == HEAD:
            continue
        display, condensed, branch_name, ref_type = _parse_ref(ref)
        if (
            ref_type in (RefType.OTHER, RefType.SYMBOLIC, RefType.TAG)
            or branch_name is None
        ):
            non_group.append((ref, display))
            continue
        groups[branch_name].append(
            (ref, ref_type == RefType.LOCAL_BRANCH, display, condensed)
        )

    # non grouped special refs go first
    result: list[tuple[str, str, str | None]] = []
    for ref, display in non_group:
        result.append((ref, display, None))

    for branch_name in sorted(groups.keys()):
        remotes = groups.get(branch_name, [])
        # sort by is_local, display -> local branch will always be last
        remotes.sort(key=lambda item: (item[1], item[2]))
        condense_count = len(remotes) - 1

        for i, (ref, _, display, condensed) in enumerate(remotes):
            result.append((ref, display, condensed if i < condense_count else None))

    return result


class GraphDelegate(QtWidgets.QStyledItemDelegate):
    LANE_WIDTH = 16
    DOT_RADIUS = 5
    EDGE_WIDTH = 3
    commit_color = QtGui.QColor(Qt.white)
    merge_color = QtGui.QColor(Qt.lightGray)
    head_color = QtGui.QColor(Qt.green)
    current_head_color = QtGui.QColor(255, 215, 0)  # Gold color. Plain yellow is too close to white
    outline_pen = QtGui.QPen()
    outline_pen.setWidth(2)
    outline_pen.setColor(QtGui.QColor(Qt.white).darker())

    other_color = QtGui.QColor(Qt.white)
    remote_color = QtGui.QColor(Qt.yellow)

    text_pen = QtGui.QPen()
    text_pen.setColor(QtGui.QColor(Qt.black))
    text_pen.setWidth(1)

    head_pen = QtGui.QPen()
    head_pen.setColor(QtGui.QColor(Qt.black))
    head_pen.setWidth(1)

    LABEL_BORDER = 3
    LABEL_SPACING = 4
    LABEL_TEXT_OFFSET = 2
    ANIMATION_DURATION = 50

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._hover_item: object | None = None
        self._hover_label_idx: int = -1
        self._expand_progress: float = 0.0
        self._animation = QtCore.QVariantAnimation(self)
        self._animation.setDuration(self.ANIMATION_DURATION)
        self._animation.valueChanged.connect(self._on_animation_value)
        self._animation.finished.connect(self._on_animation_finished)

    def _on_animation_value(self, value):
        self._expand_progress = value
        parent = self.parent()
        if parent is not None:
            parent.viewport().update()

    def _on_animation_finished(self) -> None:
        if self._expand_progress == 0.0:
            self._hover_item = None
            self._hover_label_idx = -1

    def set_hover(self, item: object | None, label_idx: int) -> None:
        if item == self._hover_item and label_idx == self._hover_label_idx:
            return
        self._animation.stop()
        if label_idx >= 0 and item is not None:
            self._hover_item = item
            self._hover_label_idx = label_idx
            self._animation.setStartValue(0.0)
            self._animation.setEndValue(1.0)
            self._animation.start()
        else:
            self._animation.setStartValue(self._expand_progress)
            self._animation.setEndValue(0.0)
            self._animation.start()

    def paint(self, painter, option, index):
        row = index.data(GRAPH_ROW_ROLE)
        prev_row = index.data(GRAPH_PREV_ROW_ROLE)

        painter.save()
        painter.setRenderHint(QtGui.QPainter.Antialiasing)
        painter.setClipRect(option.rect)

        rect = option.rect
        mid_y = rect.center().y()
        top_y = rect.top()
        # +1 to connect to the next row (FlatCap ends lines exactly at the endpoint)
        bottom_y = rect.bottom() + 1
        lane_w = self.LANE_WIDTH

        if option.state & QtWidgets.QStyle.State_Selected:
            painter.fillRect(rect, option.palette.highlight())

        # Draw the graph if we have graph data.
        if row is not None or prev_row is not None:
            pen = QtGui.QPen()
            pen.setWidth(self.EDGE_WIDTH)
            pen.setCapStyle(Qt.FlatCap)

            # Top half: edges from the previous row arrive vertically.
            if prev_row is not None:
                for edge in prev_row.edges_to_parent:
                    color = EdgeColor.colors[edge.color_index % len(EdgeColor.colors)]
                    pen.setColor(color)
                    painter.setPen(pen)
                    to_x = rect.left() + edge.to_column * lane_w + lane_w // 2
                    painter.drawLine(to_x, top_y, to_x, mid_y)

            # Bottom half: straight or spline depending on diagonal.
            if row is not None:
                for edge in row.edges_to_parent:
                    color = EdgeColor.colors[edge.color_index % len(EdgeColor.colors)]
                    pen.setColor(color)
                    painter.setPen(pen)
                    from_x = rect.left() + edge.from_column * lane_w + lane_w // 2
                    to_x = rect.left() + edge.to_column * lane_w + lane_w // 2
                    if edge.from_column == edge.to_column:
                        painter.drawLine(from_x, mid_y, to_x, bottom_y)
                    else:
                        path = QtGui.QPainterPath()
                        path.moveTo(from_x, mid_y)
                        path.cubicTo(
                            from_x,
                            bottom_y,
                            to_x,
                            mid_y,
                            to_x,
                            bottom_y,
                        )
                        painter.drawPath(path)

            if row is not None:
                cx = rect.left() + row.commit_column * lane_w + lane_w // 2
                color_map = {
                    GraphRowColor.NORMAL: self.commit_color,
                    GraphRowColor.MERGE: self.merge_color,
                    GraphRowColor.HEAD: self.current_head_color,
                }
                painter.setPen(self.outline_pen)
                painter.setBrush(color_map[row.color])
                painter.drawEllipse(
                    QtCore.QPointF(cx, mid_y), self.DOT_RADIUS, self.DOT_RADIUS
                )

        commit = index.data(COMMIT_ROLE)

        label_x = rect.left() + self._graph_width(row, prev_row) + 8
        labels_width = 0

        if commit and commit.refs:
            painter.setFont(option.font)
            tree = self.parent()
            item = tree.itemFromIndex(index) if tree else None
            labels_width = self._draw_labels(
                painter, mid_y, commit.refs, label_x, option.fontMetrics, item
            )

        text = index.data(Qt.DisplayRole)
        if text:
            text_x = int(label_x + labels_width + 8)
            text_rect = rect.adjusted(text_x - rect.left(), 0, 0, 0)
            painter.setPen(option.palette.text().color())
            painter.drawText(
                text_rect,
                Qt.AlignLeft | Qt.AlignVCenter,
                text,
            )

        painter.restore()

    def _get_spacing(self, condensed_text: str | None) -> int:
        if condensed_text is not None:
            return 0
        return self.LABEL_SPACING

    def _draw_labels(
        self,
        painter: QtGui.QPainter | None,
        y: int,
        refs: list[str],
        start_x: int,
        font_metrics: QtGui.QFontMetrics,
        item: object | None,
    ):
        """Draw branch/tag labels and return total width used."""
        current_x = start_x
        x_offset = self.LABEL_TEXT_OFFSET
        y_offset = 0

        for i, (ref, display_text, condensed_text) in enumerate(_prepare_labels(refs)):
            pen = self.text_pen
            brush = self.other_color

            if ref == HEAD:
                brush = self.remote_color
            elif ref.startswith(REMOTES_PREFIX):
                pass
            elif ref.startswith(TAGS_PREFIX):
                brush = self.remote_color
            elif ref.startswith(HEADS_PREFIX):
                pen = self.head_pen
                brush = self.head_color

            if painter is not None:
                painter.setPen(pen)
                painter.setBrush(brush)

            shown, text_width = self._label_shown_text(
                condensed_text, display_text, font_metrics, item, i
            )
            # Use 80% of font height for tighter vertical fit
            text_height = font_metrics.height() * 0.8

            text_rect = QtCore.QRectF(
                current_x, y - text_height / 2, text_width, text_height
            )

            box_rect = text_rect.adjusted(-x_offset, -y_offset, x_offset, y_offset)

            if painter is not None:
                painter.drawRoundedRect(box_rect, self.LABEL_BORDER, self.LABEL_BORDER)
                painter.save()
                painter.setClipRect(box_rect)
                painter.drawText(text_rect, Qt.AlignLeft | Qt.AlignVCenter, shown)
                painter.restore()

            current_x += text_width + x_offset * 2 + self._get_spacing(condensed_text)

        return current_x - start_x

    def _labels_width(self, font_metrics: QtGui.QFontMetrics, refs: list[str]):
        """Calculate total width needed for all labels."""
        return self._draw_labels(None, 0, refs, 0, font_metrics, None)

    def _label_shown_text(
        self,
        condensed_text: str | None,
        display_text: str,
        font_metrics: QtGui.QFontMetrics,
        item: object | None,
        label_idx: int,
    ) -> tuple[str, int]:
        """Return (text_to_draw, pixel_width) for a label"""
        if not condensed_text:
            return display_text, font_metrics.horizontalAdvance(display_text)
        is_hovered = (
            item is not None
            and item is self._hover_item
            and label_idx == self._hover_label_idx
        )
        if not is_hovered or self._expand_progress == 0.0:
            return condensed_text, font_metrics.horizontalAdvance(condensed_text)
        condensed_w = font_metrics.horizontalAdvance(condensed_text)
        full_w = font_metrics.horizontalAdvance(display_text)
        width = condensed_w + (full_w - condensed_w) * self._expand_progress
        return display_text, width

    def _graph_width(self, row, prev_row):
        """Calculate the width needed for the graph."""
        if row is None and prev_row is None:
            return 0
        max_col = 0
        if row is not None:
            max_col = max(max_col, row.commit_column)
            for edge in row.edges_to_parent:
                max_col = max(max_col, edge.from_column, edge.to_column)
        if prev_row is not None:
            for edge in prev_row.edges_to_parent:
                max_col = max(max_col, edge.from_column, edge.to_column)
        return (max_col + 1) * self.LANE_WIDTH

    def sizeHint(self, option, index):
        graph_row = index.data(GRAPH_ROW_ROLE)
        prev_row = index.data(GRAPH_PREV_ROW_ROLE)
        graph_width = self._graph_width(graph_row, prev_row)

        commit = index.data(COMMIT_ROLE)

        labels_width = 0
        if commit and commit.refs:
            labels_width = self._labels_width(option.fontMetrics, commit.refs)

        # Add space for text if present.
        text = index.data(Qt.DisplayRole)
        if text:
            text_width = option.fontMetrics.horizontalAdvance(text) + 16
        else:
            text_width = 0

        total_width = graph_width + 8 + labels_width + 8 + text_width
        total_width = max(total_width, self.LANE_WIDTH * 4)
        height = option.fontMetrics.height()
        return QtCore.QSize(total_width, height)

    def _label_hit_test(
        self,
        pos,
        rect: QtCore.QRectF,
        font_metrics: QtGui.QFontMetrics,
        index: int,
        item: object | None,
    ) -> tuple[int, bool]:
        """Return (index, is_condensed) if pos is over a label, else (-1, False)."""
        commit = index.data(COMMIT_ROLE)
        if not commit or not commit.refs:
            return -1, False
        row = index.data(GRAPH_ROW_ROLE)
        prev_row = index.data(GRAPH_PREV_ROW_ROLE)
        x_offset = self.LABEL_TEXT_OFFSET
        current_x = rect.left() + self._graph_width(row, prev_row) + 8
        mid_y = rect.center().y()
        text_height = font_metrics.height()
        for i, (_, display_text, condensed_text) in enumerate(
            _prepare_labels(commit.refs)
        ):
            _, text_width = self._label_shown_text(
                condensed_text, display_text, font_metrics, item, i
            )
            box_left = current_x - x_offset
            box_right = current_x + text_width + x_offset
            box_top = mid_y - text_height / 2
            box_bottom = mid_y + text_height / 2
            if box_left <= pos.x() <= box_right and box_top <= pos.y() <= box_bottom:
                return i, condensed_text is not None
            current_x += text_width + x_offset * 2 + self._get_spacing(condensed_text)
        return -1, False

    def update_label_hover(
        self,
        pos,
        rect: QtCore.QRectF,
        font_metrics: QtGui.QFontMetrics,
        index: int,
        item: object | None,
    ) -> None:
        if item is None:
            self.set_hover(None, -1)
            return
        label_idx, is_condensed = self._label_hit_test(
            pos, rect, font_metrics, index, item
        )
        if label_idx >= 0 and is_condensed is not None:
            self.set_hover(item, label_idx)
        else:
            self.set_hover(None, -1)


class CommitTreeColumns:
    """The columns displayed in the CommitTreeWidget"""

    SUMMARY = 0
    AUTHOR = 1
    DATE = 2


class CommitTreeWidgetItem(QtWidgets.QTreeWidgetItem):
    """Custom TreeWidgetItem used in to build the commit tree widget"""

    def __init__(self, commit, parent=None):
        QtWidgets.QTreeWidgetItem.__init__(self, parent)
        self.commit = commit
        self.setText(CommitTreeColumns.SUMMARY, commit.summary)
        self.setText(CommitTreeColumns.AUTHOR, commit.author)
        self.setText(CommitTreeColumns.DATE, commit.authdate)


class CommitTreeWidget(standard.TreeWidget, ViewerMixin):
    """Display commits using a flat treewidget in "list" mode"""

    commits_selected = Signal(object)
    diff_commits = Signal(object, object)
    search_line_range_in_oid = Signal(object)
    zoom_to_fit = Signal()

    def __init__(self, context, parent):
        standard.TreeWidget.__init__(self, parent)
        ViewerMixin.__init__(self)

        self.setSelectionMode(QtWidgets.QAbstractItemView.ExtendedSelection)
        # Every row is a single line of text in the same font, so all rows are
        # the same height. Telling Qt this lets it size the view from one row
        # instead of calling the delegate's sizeHint() for every commit, which
        # is a large saving on big histories.
        self.setUniformRowHeights(True)
        self.setHeaderLabels([N_('Summary'), N_('Author'), N_('Date, Time')])
        self.header().setSectionResizeMode(
            CommitTreeColumns.DATE, QtWidgets.QHeaderView.Stretch
        )

        self.graph_delegate = GraphDelegate(self)
        self.context = context
        self.oidmap = {}
        self.menu_actions = None
        self.selecting = False
        self.commits = []
        self._column_init_state = ColumnInitState.NONE
        self.action_up = qtutils.add_action(
            self, N_('Go Up'), self.go_up, hotkeys.MOVE_UP
        )

        self.action_down = qtutils.add_action(
            self, N_('Go Down'), self.go_down, hotkeys.MOVE_DOWN
        )

        self.zoom_to_fit_action = qtutils.add_action(
            self, N_('Zoom to Fit'), self.zoom_to_fit.emit, hotkeys.FIT
        )

        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)

        self.itemSelectionChanged.connect(
            self.selection_changed, type=Qt.QueuedConnection
        )

    def export_state(self):
        """Export the widget's state"""
        # The base class method is intentionally overridden because we only
        # care about the details below for this sub-widget.
        state = {}
        state['column_widths'] = self.column_widths()
        return state

    def apply_state(self, state):
        """Apply the exported widget state"""
        try:
            column_widths = state['column_widths']
        except (KeyError, ValueError):
            column_widths = None
        if column_widths:
            # We only care about the first two columns. This allows the final
            # column to stretch and shrink.
            self.set_column_widths(column_widths[:2])
            self._column_init_state = ColumnInitState.COMPLETE
        return True

    # Qt overrides
    def showEvent(self, event):
        """Override QWidget::showEvent() to size columns when we are shown"""
        standard.TreeWidget.showEvent(self, event)
        # Defer resizing columns until the widget has been shown so that width() returns
        # the correct value.
        if self._column_init_state < ColumnInitState.SHOW_EVENT:
            self._column_init_state = ColumnInitState.SHOW_EVENT
            width = self.header().width()
            one_half = width // 2
            one_quarter = width // 4
            # Set initial SUMMARY column width; it will be adjusted when graph loads.
            self.setColumnWidth(CommitTreeColumns.SUMMARY, one_half)
            self.setColumnWidth(CommitTreeColumns.AUTHOR, one_quarter)

    def display_inline_graph(self, enabled):
        """Enable and disable the display of inline graph in the commit list"""
        if enabled:
            delegate = self.graph_delegate
        else:
            delegate = None
        self.setItemDelegateForColumn(CommitTreeColumns.SUMMARY, delegate)

    # ViewerMixin
    def go_up(self):
        """Select the item above the current item"""
        self.goto(self.itemAbove)

    def go_down(self):
        """Select the item below the current item"""
        self.goto(self.itemBelow)

    def goto(self, finder_fn):
        """Move the selection using a finder strategy"""
        items = self.selected_items()
        item = items[0] if items else None
        if item is None:
            return
        found = finder_fn(item)
        if found:
            self.select([found.commit.oid])

    def selected_commit_range(self):
        """Return a range of selected commits"""
        selected_items = self.selected_items()
        if not selected_items:
            return None, None
        return selected_items[-1].commit.oid, selected_items[0].commit.oid

    def set_selecting(self, selecting):
        """Record the  "are we selecting?" status"""
        self.selecting = selecting

    def selection_changed(self):
        """Respond to itemSelectionChanged notifications"""
        items = self.selected_items()
        if not items:
            self.set_selecting(True)
            self.commits_selected.emit([])
            self.set_selecting(False)
            return
        self.set_selecting(True)
        self.commits_selected.emit(sort_by_generation([i.commit for i in items]))
        self.set_selecting(False)

    def select_commits(self, commits):
        """Select commits that were selected by the sibling tree/graph widget"""
        if self.selecting:
            return
        with qtutils.BlockSignals(self):
            self.select([commit.oid for commit in commits])

    def select(self, oids):
        """Mark items as selected"""
        self.clearSelection()
        if not oids:
            return
        for oid in oids:
            try:
                item = self.oidmap[oid]
            except KeyError:
                continue
            self.scrollToItem(item)
            item.setSelected(True)

    def clear(self):
        """Clear the tree"""
        QtWidgets.QTreeWidget.clear(self)
        self.oidmap.clear()
        self.commits = []

    def add_commits(self, commits):
        """Add commits to the tree"""
        self.commits.extend(commits)
        items = []
        head_oid = None
        for commit in reversed(commits):
            item = CommitTreeWidgetItem(commit)
            items.append(item)
            self.oidmap[commit.oid] = item
            for ref in commit.refs:
                self.oidmap[ref] = item
                if ref == HEAD:
                    head_oid = commit.oid

        self.insertTopLevelItems(0, items)

        graph_result = build_graph(
            [
                (commit.oid, [parent.oid for parent in commit.parents])
                for commit in commits
            ],
            head_oid=head_oid,
        )
        self.apply_graph_result(graph_result)

    def apply_graph_result(self, graph_result) -> None:
        oid_to_index: dict[str, int] = {}
        for i, row in enumerate(graph_result.rows):
            oid_to_index[row.commit_oid] = i
        rows = graph_result.rows
        for i in range(self.topLevelItemCount()):
            item = self.topLevelItem(i)
            if item is None:
                continue
            row_idx = oid_to_index.get(item.commit.oid)
            if row_idx is None:
                continue
            item.setData(CommitTreeColumns.SUMMARY, GRAPH_ROW_ROLE, rows[row_idx])
            item.setData(CommitTreeColumns.SUMMARY, COMMIT_ROLE, item.commit)
            if row_idx > 0:
                item.setData(
                    CommitTreeColumns.SUMMARY,
                    GRAPH_PREV_ROW_ROLE,
                    rows[row_idx - 1],
                )
        # Resize column to fit content after graph data is loaded.
        if self._column_init_state < ColumnInitState.GRAPH:
            self._column_init_state = ColumnInitState.GRAPH
            self.resizeColumnToContents(CommitTreeColumns.SUMMARY)

    def create_patch(self):
        """Export a patch from the selected items"""
        items = self.selectedItems()
        if not items:
            return
        context = self.context
        oids = [item.commit.oid for item in reversed(items)]
        all_oids = [commit.oid for commit in self.commits]
        cmds.do(cmds.FormatPatch, context, oids, all_oids)

    # Qt overrides
    def contextMenuEvent(self, event):
        """Create a custom context menu and execute it"""
        self.context_menu_event(event)

    def mousePressEvent(self, event):
        """Intercept the right-click event to retain selection state"""
        item = self.itemAt(event.pos())
        if item is None:
            self.clicked = None
        else:
            self.clicked = item.commit

        if event.button() == Qt.LeftButton and event.modifiers() & Qt.AltModifier:
            qtutils.set_clipboard(item.commit.oid)
            event.accept()
            return
        if event.button() == Qt.RightButton:
            event.accept()
            return
        QtWidgets.QTreeWidget.mousePressEvent(self, event)

    def mouseMoveEvent(self, event: QtGui.QMouseEvent):
        pos = event.pos()
        item = self.itemAt(pos)
        rect = self.visualItemRect(item) if item is not None else QtCore.QRectF()
        index = (
            self.indexFromItem(item, CommitTreeColumns.SUMMARY)
            if item is not None
            else -1
        )
        self.graph_delegate.update_label_hover(
            pos, rect, self.fontMetrics(), index, item
        )
        QtWidgets.QTreeWidget.mouseMoveEvent(self, event)

    def leaveEvent(self, event):
        self.graph_delegate.set_hover(None, -1)
        QtWidgets.QTreeWidget.leaveEvent(self, event)


class GitDAG(standard.MainWindow):
    """The git-dag widget."""

    commits_selected = Signal(object)

    def __init__(self, context, params, parent=None):
        super().__init__(parent)

        self.setMinimumSize(420, 420)

        # change when widgets are added/removed
        self.widget_version = 2
        self.context = context
        self.params = params
        self.model = context.model

        self.commits = {}
        self.commit_list = []
        self.selection = []
        self.old_selection = []
        self.old_refs = set()
        self.old_oids = None
        self.old_count = 0
        self.old_display_status = None
        self.force_refresh = False
        self._widgets_initialized = False

        self.thread = None
        self.revtext = GitDagLineEdit(context)
        self.maxresults = standard.SpinBox(digits=None, maxi=9999999, wrap=True)

        self.zoom_out = qtutils.create_action_button(
            tooltip=N_('Zoom Out'), icon=icons.zoom_out()
        )

        self.zoom_in = qtutils.create_action_button(
            tooltip=N_('Zoom In'), icon=icons.zoom_in()
        )

        self.zoom_to_fit = qtutils.create_action_button(
            tooltip=N_('Zoom to Fit'), icon=icons.zoom_fit_best()
        )

        self.treewidget = CommitTreeWidget(context, self)
        self.diffwidget = diff.CommitDiffWidget(context, self, is_commit=True)
        self.filewidget = filelist.FileWidget(context, self)
        self.graphview = GraphView(context, self)

        self.treewidget.commits_selected.connect(
            self.commits_selected, type=Qt.QueuedConnection
        )
        self.graphview.commits_selected.connect(
            self.commits_selected, type=Qt.QueuedConnection
        )

        self.commits_selected.connect(self.select_commits, type=Qt.QueuedConnection)
        self.commits_selected.connect(
            self.diffwidget.commits_selected, type=Qt.QueuedConnection
        )
        self.commits_selected.connect(
            self.filewidget.commits_selected, type=Qt.QueuedConnection
        )
        self.commits_selected.connect(
            self.graphview.select_commits, type=Qt.QueuedConnection
        )
        self.commits_selected.connect(
            self.treewidget.select_commits, type=Qt.QueuedConnection
        )
        self.filewidget.files_selected.connect(
            self.diffwidget.files_selected, type=Qt.QueuedConnection
        )
        self.filewidget.difftool_selected.connect(
            self.difftool_selected, type=Qt.QueuedConnection
        )
        self.filewidget.pathspec_selected.connect(
            self.pathspec_selected, type=Qt.QueuedConnection
        )

        self.proxy = FocusRedirectProxy(
            self.treewidget, self.graphview, self.filewidget
        )

        self.treewidget.menu_actions = viewer_actions(self.treewidget, self.proxy)
        self.graphview.menu_actions = viewer_actions(self.graphview, self.proxy)
        self.diffwidget_copy_commit = set_icon(
            icons.copy(),
            qtutils.add_action(
                self.diffwidget.diff,
                N_('Copy Commit'),
                self.treewidget.copy_to_clipboard,
                hotkeys.COPY_COMMIT_ID,
            ),
        )
        self.diffwidget.diff.menu_actions.append(self.diffwidget_copy_commit)

        self.controls_layout = qtutils.hbox(
            defs.no_margin, defs.spacing, self.revtext, self.maxresults
        )
        self.controls_layout.setAlignment(self.maxresults, Qt.AlignTop)

        self.controls_widget = QtWidgets.QWidget()
        self.controls_widget.setLayout(self.controls_layout)

        self.log_dock = qtutils.create_dock(
            'Log', N_('Log'), self, stretch=False, hide_title=True
        )
        self.log_dock.setWidget(self.treewidget)
        log_dock_titlebar = self.log_dock.titleBarWidget()
        log_dock_titlebar.add_corner_widget(self.controls_widget)

        self.file_dock = qtutils.create_dock(
            'Files', N_('Files'), self, hide_title=True
        )
        self.file_dock.setWidget(self.filewidget)

        self.diff_panel = diff.DiffPanel(self.diffwidget, self.diffwidget.diff, self)
        self.diff_options = diff.Options(self.diffwidget)
        self.diffwidget.set_options(self.diff_options)
        self.diff_options.hide_advanced_options()
        self.diff_options.set_diff_type(main.Types.TEXT)

        self.diff_dock = qtutils.create_dock('Diff', N_('Diff'), self, hide_title=True)
        self.diff_dock.setWidget(self.diff_panel)

        diff_titlebar = self.diff_dock.titleBarWidget()
        diff_titlebar.add_title_widget(self.diff_options)

        self.graph_controls_layout = qtutils.hbox(
            defs.no_margin,
            defs.button_spacing,
            self.zoom_out,
            self.zoom_in,
            self.zoom_to_fit,
            defs.spacing,
        )

        self.graph_controls_widget = QtWidgets.QWidget()
        self.graph_controls_widget.setLayout(self.graph_controls_layout)

        self.graphview_dock = qtutils.create_dock(
            'Graph', N_('Graph'), self, hide_title=True
        )
        self.graphview_dock.setWidget(self.graphview)
        graph_titlebar = self.graphview_dock.titleBarWidget()
        graph_titlebar.add_corner_widget(self.graph_controls_widget)

        self.display_inline_graph_action = qtutils.add_action_bool(
            self,
            N_('Display Inline Graph'),
            self.treewidget.display_inline_graph,
            False,
        )
        self.display_status_action = qtutils.add_action_bool(
            self, N_('Display Worktree Status'), self._display_worktree_status, False
        )
        self.lock_layout_action = qtutils.add_action_bool(
            self, N_('Lock Layout'), self.set_lock_layout, False
        )

        self.refresh_action = qtutils.add_action(
            self, N_('Refresh'), self.refresh, hotkeys.REFRESH
        )

        # Create the application menu
        self.menubar = QtWidgets.QMenuBar(self)
        self.setMenuBar(self.menubar)

        # View Menu
        self.view_menu = qtutils.add_menu(N_('View'), self.menubar)
        self.view_menu.addAction(self.refresh_action)
        self.view_menu.addAction(self.display_inline_graph_action)
        self.view_menu.addAction(self.display_status_action)
        self.view_menu.addSeparator()
        self.view_menu.addAction(self.log_dock.toggleViewAction())
        self.view_menu.addAction(self.graphview_dock.toggleViewAction())
        self.view_menu.addAction(self.diff_dock.toggleViewAction())
        self.view_menu.addAction(self.file_dock.toggleViewAction())
        self.view_menu.addSeparator()
        self.view_menu.addAction(self.lock_layout_action)

        left = Qt.LeftDockWidgetArea
        right = Qt.RightDockWidgetArea
        self.addDockWidget(left, self.log_dock)
        self.addDockWidget(left, self.diff_dock)
        self.addDockWidget(right, self.graphview_dock)
        self.addDockWidget(right, self.file_dock)

        # Also re-loads dag.* from the saved state
        self.init_state(context.settings, self.resize_to_desktop)

        qtutils.connect_button(self.zoom_out, self.graphview.zoom_out)
        qtutils.connect_button(self.zoom_in, self.graphview.zoom_in)
        qtutils.connect_button(self.zoom_to_fit, self.graphview.zoom_to_fit)

        self.treewidget.zoom_to_fit.connect(
            self.graphview.zoom_to_fit, type=Qt.QueuedConnection
        )
        self.treewidget.diff_commits.connect(
            self.diff_commits, type=Qt.QueuedConnection
        )
        self.treewidget.search_line_range_in_oid.connect(
            self.search_line_range_in_oid, type=Qt.QueuedConnection
        )
        self.graphview.diff_commits.connect(self.diff_commits, type=Qt.QueuedConnection)
        self.graphview.search_line_range_in_oid.connect(
            self.search_line_range_in_oid, type=Qt.QueuedConnection
        )
        self.filewidget.grab_file.connect(self.grab_file, type=Qt.QueuedConnection)
        self.filewidget.grab_file_from_parent.connect(
            self.grab_file_from_parent, type=Qt.QueuedConnection
        )
        self.filewidget.select_line_range_for_file.connect(
            self.search_line_range_for_file, type=Qt.QueuedConnection
        )
        self.maxresults.editingFinished.connect(self.display, type=Qt.QueuedConnection)
        self.revtext.textChanged.connect(self.text_changed, type=Qt.QueuedConnection)
        self.revtext.activated.connect(self.display, type=Qt.QueuedConnection)
        self.revtext.enter.connect(self.display, type=Qt.QueuedConnection)
        self.revtext.down.connect(self.focus_tree, type=Qt.QueuedConnection)
        # The model is updated in another thread so use
        # signals/slots to bring control back to the main GUI thread
        self.model.updated.connect(self.model_updated, type=Qt.QueuedConnection)

        qtutils.add_action(self, 'FocusInput', self.focus_input, hotkeys.FOCUS_INPUT)
        qtutils.add_action(self, 'FocusTree', self.focus_tree, hotkeys.FOCUS_TREE)
        qtutils.add_action(self, 'FocusDiff', self.focus_diff, hotkeys.FOCUS_DIFF)
        qtutils.add_close_action(self)

        self.set_params(params)

    def set_params(self, params):
        context = self.context
        self.params = params
        # Update fields affected by model
        self.revtext.setText(params.ref)
        self.maxresults.setValue(params.count)
        self.update_window_title()

        self._stop_reader_thread()
        self.thread = ReaderThread(context, params)
        self.thread.begin.connect(self.thread_begin, type=Qt.QueuedConnection)
        self.thread.status.connect(self.thread_status, type=Qt.QueuedConnection)
        self.thread.add.connect(self.add_commits, type=Qt.QueuedConnection)
        self.thread.end.connect(self.thread_end, type=Qt.QueuedConnection)

    def _stop_reader_thread(self):
        """Stop the reader thread if it is currently running"""
        if self.thread is not None and self.thread.isRunning():
            self.thread.requestInterruption()
            QtCore.QThread.currentThread().yieldCurrentThread()
            self.thread.wait(100)

    def _display_worktree_status(self, enabled):
        """Enable and disable the display of the WORKTREE and STAGE pseudo-commits"""
        self.params.display_status = enabled
        self.display()

    def focus_input(self):
        """Focus the revision input field"""
        self.revtext.setFocus()

    def focus_tree(self):
        """Focus the revision tree list widget"""
        self.treewidget.setFocus()

    def focus_diff(self):
        """Focus the diff widget"""
        self.diffwidget.setFocus()

    def text_changed(self, txt):
        """Respond to changes to the revision input text"""
        self.params.ref = txt
        self.update_window_title()

    def update_window_title(self):
        """Update the window title to reflect the displayed ref"""
        project = self.model.project
        if self.params.ref:
            self.setWindowTitle(
                N_('%(project)s: %(ref)s - DAG')
                % {
                    'project': project,
                    'ref': self.params.ref,
                }
            )
        else:
            self.setWindowTitle(project + N_(' - DAG'))

    def export_state(self):
        """Store persistent GUI state"""
        state = standard.MainWindow.export_state(self)
        state['count'] = self.params.count
        state['display_inline_graph'] = self.display_inline_graph_action.isChecked()
        state['display_status'] = self.params.display_status
        state['log'] = self.treewidget.export_state()
        state['word_wrap'] = self.diffwidget.options.enable_word_wrapping.isChecked()
        state['intraline_diff_preset'] = self.diffwidget.options.intraline_diff_preset()
        state[
            'intraline_diff_timing'
        ] = self.diffwidget.options.intraline_diff_timing.isChecked()
        return state

    def apply_state(self, state):
        """Apply persistent GUI state"""
        result = standard.MainWindow.apply_state(self, state)
        try:
            count = state['count']
            if self.params.overridden('count'):
                count = self.params.count
        except (KeyError, TypeError, ValueError, AttributeError):
            count = self.params.count
            result = False
        self.params.set_count(count)

        display_status = state.get('display_status', True)
        self.params.set_display_status(display_status)
        with qtutils.BlockSignals(self.display_status_action):
            self.display_status_action.setChecked(display_status)

        display_inline_graph = state.get('display_inline_graph', True)
        self.treewidget.display_inline_graph(display_inline_graph)
        with qtutils.BlockSignals(self.display_inline_graph_action):
            self.display_inline_graph_action.setChecked(display_inline_graph)

        self.lock_layout_action.setChecked(state.get('lock_layout', False))
        self.diffwidget.set_word_wrapping(state.get('word_wrap', False), update=True)

        try:
            log_state = state['log']
        except (KeyError, ValueError):
            log_state = None
        if log_state:
            self.treewidget.apply_state(log_state)

        intraline_diff_preset = state.get(
            'intraline_diff_preset', diff_intraline.INTRALINE_DIFF_PRESET_DEFAULT_ID
        )
        self.diffwidget.set_intraline_diff_preset(intraline_diff_preset, update=True)

        intraline_diff_timing = bool(state.get('intraline_diff_timing', False))
        self.set_intraline_diff_timing(intraline_diff_timing, update=True)

        return result

    def set_intraline_diff_preset(self, preset_id, update=False):
        """Forward the selected text diff preset to the editor."""
        # only the text editor
        self.diffwidget.set_intraline_diff_preset(preset_id, update=update)

    def set_intraline_diff_timing(self, enabled, update=False):
        """Forward the intra-line diff timing option to the editor."""
        self.diffwidget.set_intraline_diff_timing(enabled, update=update)

    def model_updated(self):
        """Refresh the view when the model is updated"""
        self.display()
        self.update_window_title()

    def refresh(self):
        """Unconditionally refresh the DAG"""
        # self.force_refresh triggers an Unconditional redraw
        self.force_refresh = True
        cmds.do(cmds.Refresh, self.context)

    def display(self):
        """Update the view when the Git refs change"""
        ref = get(self.revtext)
        count = get(self.maxresults)
        context = self.context
        model = self.model
        display_status = get(self.display_status_action)
        # The DAG tries to avoid updating when the object IDs have not
        # changed.  Without doing this the DAG constantly redraws itself
        # whenever inotify sends update events, which hurts usability.
        #
        # To minimize redraws we leverage `git rev-parse`.  The strategy is to
        # use `git rev-parse` on the input line, which converts each argument
        # into object IDs.  From there it's a simple matter of detecting when
        # the object IDs changed.
        #
        # In addition to object IDs, we also need to know when the set of
        # named references (branches, tags) changes so that an update is
        # triggered when new branches and tags are created.
        refs = set(model.local_branches + model.remote_branches + model.tags)
        argv = utils.shell_split(ref or 'HEAD')
        oids = gitcmds.parse_refs(context, argv)
        update = (
            self.force_refresh
            or count != self.old_count
            or oids != self.old_oids
            or refs != self.old_refs
            or display_status != self.old_display_status
        )
        if update:
            self._stop_reader_thread()
            self.params.set_ref(ref)
            self.params.set_count(count)
            self.params.set_display_status(display_status)
            self.thread.start()

        self.old_oids = oids
        self.old_count = count
        self.old_refs = refs
        self.old_display_status = self.params.display_status
        self.force_refresh = False

    def select_commits(self, commits):
        """Commits were selected"""
        self.selection = commits
        enabled = bool(commits)
        self.diffwidget_copy_commit.setEnabled(enabled)

    def clear(self):
        """Clear the view and the list of known commits"""
        self.commits.clear()
        self.commit_list = []
        self.graphview.clear()
        self.treewidget.clear()

    def add_commits(self, commits):
        """Add new commits from the reader thread"""
        self.commit_list.extend(commits)
        # Keep track of commits
        for commit_obj in commits:
            self.commits[commit_obj.oid] = commit_obj
            for ref in commit_obj.refs:
                self.commits[ref] = commit_obj
        # The treewidget is quick to update.  The graphview is slower when updating
        # incrementally so it is updated just once at thread_end() once all commits have
        # been gathered.
        self.treewidget.add_commits(commits)

    def thread_begin(self):
        """The reader thread has begun"""
        if self.selection:
            self.old_selection = self.selection
        self.clear()

    def thread_end(self):
        """The reader thread has completed"""
        self.graphview.add_commits(self.commit_list)
        self.restore_selection()

    def thread_status(self, successful):
        """Indicate an error when the revision input contains an invalid ref"""
        self.revtext.hint.set_error(not successful)

    def restore_selection(self):
        """Restore the selection before the display was refreshed"""
        # The selection can become empty when the widgets are cleared.
        selection = self.selection or self.old_selection
        try:
            commit_obj = self.commit_list[-1]
        except IndexError:
            # No commits, exist, early-out
            return

        raw_commits = [self.commits.get(commit.oid, None) for commit in selection]
        new_commits = [commit for commit in raw_commits if commit is not None]
        if new_commits:
            # The old selection exists in the new state
            self.commits_selected.emit(sort_by_generation(new_commits))
        else:
            # The old selection is now empty.  Select the top-most commit
            self.commits_selected.emit([commit_obj])

        self.graphview.set_initial_view()

    def diff_commits(self, left, right):
        """React to diff_commits signals by displaying a difftool interface"""
        paths = self.params.paths()
        if paths:
            difftool.difftool_launch(self.context, left=left, right=right, paths=paths)
        else:
            difftool.diff_commits(self.context, self, left, right, detect_renames=True)

    def search_line_range_in_oid(self, oid):
        """Open a dialog for generating "git log -L" line range expressions"""
        all_paths = self.filewidget.selected_paths()
        if all_paths:
            paths = all_paths[0]
        else:
            paths = None
        widget = finder.new_finder(
            self.context,
            paths=paths,
            ref=oid,
            title=N_('Trace Evolution of Line Range'),
            ok_text=N_('Select Line Range'),
            parent=self,
        )
        widget.search()
        result = widget.exec_()
        if result != QtWidgets.QDialog.Accepted:
            return
        start, span = widget.selected_line_range()
        filename = widget.filename
        if not filename:
            return
        range_expression = f'-L{start},+{span}:{filename}'
        self.revtext.insert(range_expression)
        self.display()

    def pathspec_selected(self, pathspecs):
        """Respond to file-based history selection from the files widget"""
        refspec = _refspec_cmdline(self.context, self.model.currentbranch)
        pathspec = shlex.join(['--', *pathspecs])
        rev_text = refspec + ' ' + pathspec
        self.revtext.setText(rev_text)
        self.display()

    def difftool_selected(self, files):
        """Launch difftool across a commit range"""
        bottom, top = self.treewidget.selected_commit_range()
        if not top:
            return
        difftool.difftool_launch(
            self.context, left=bottom, left_take_parent=True, right=top, paths=files
        )

    def grab_file(self, filename):
        """Save the selected file from the file list widget"""
        oid = self.treewidget.selected_oid()
        model = browse.BrowseModel(oid, filename=filename)
        browse.save_path(self.context, filename, model)

    def grab_file_from_parent(self, filename):
        """Save the selected file from parent commit in the file list widget"""
        oid = self.treewidget.selected_oid() + '^'
        model = browse.BrowseModel(oid, filename=filename)
        browse.save_path(self.context, filename, model)

    def search_line_range_for_file(self, filename):
        """Generate a line range expression for the specified filename"""
        oid = self.treewidget.selected_oid()
        if not oid or not filename:
            return
        self.search_line_range_in_oid(oid)

    # Qt overrides
    def closeEvent(self, event):
        """Ensure the revision text popup is closed"""
        self.revtext.close_popup()
        self._stop_reader_thread()
        standard.MainWindow.closeEvent(self, event)

    def showEvent(self, event):
        """Resize widgets once their sizes are known"""
        standard.MainWindow.showEvent(self, event)
        if not self._widgets_initialized:
            self._widgets_initialized = True
            self.maxresults.setMinimumHeight(self.revtext.height())


class ReaderThread(QtCore.QThread):
    begin = Signal()
    add = Signal(object)
    end = Signal()
    status = Signal(object)

    def __init__(self, context, params):
        super().__init__()
        self.context = context
        self.params = params

    def run(self):
        """Gather commits and emit them to the main thread"""
        context = self.context
        repo = dag.RepoReader(context, self.params)
        repo.reset()
        self.begin.emit()

        commits = []
        for commit in repo.get():
            if self.isInterruptionRequested():
                repo.reset()
                return
            commits.append(commit)
            if len(commits) >= 2048:
                self.add.emit(commits)
                commits = []

        stage, worktree = repo.get_worktree_commits()
        if stage:
            commits.append(stage)
        if worktree:
            commits.append(worktree)
        if commits:
            self.add.emit(commits)

        self.status.emit(repo.returncode == 0)
        self.end.emit()


class Cache:
    _label_font = None

    @classmethod
    def label_font(cls):
        font = cls._label_font
        if font is None:
            font = cls._label_font = QtWidgets.QApplication.font()
            font.setPointSize(6)
        return font


class Edge(QtWidgets.QGraphicsItem):
    item_type = qtutils.standard_item_type_value(1)
    pen_width = 2.0

    def __init__(self, source, dest):
        QtWidgets.QGraphicsItem.__init__(self)

        self.source = source
        self.dest = dest
        self.commit = source.commit
        self.setFlag(QtWidgets.QGraphicsItem.ItemNegativeZStacksBehindParent)
        self.setZValue(-2)
        self.path = None
        self.path_valid = False
        self.bound = None

        # Choose a new color for new branch edges
        if self.source.x() < self.dest.x():
            color = EdgeColor.cycle()
            line = Qt.SolidLine
        elif self.source.x() != self.dest.x():
            color = EdgeColor.current()
            line = Qt.SolidLine
        else:
            color = EdgeColor.current()
            line = Qt.SolidLine

        self.pen = QtGui.QPen(color, self.pen_width, line, Qt.SquareCap, Qt.RoundJoin)

    def commits_were_invalidated(self):
        self.recompute_bound()
        self.prepareGeometryChange()
        # The path should not be recomputed immediately because just small part
        # of DAG is actually shown at same time. It will be recomputed on
        # demand in course of 'paint' method.
        self.path_valid = False
        # Hence, just queue redrawing.
        self.update()

    def recompute_bound(self):
        self.bound = None

    # Qt overrides
    def type(self):
        return self.item_type

    def boundingRect(self):
        if self.bound is None:
            self.bound = self.hitShape().boundingRect()
        return self.bound

    def recompute_path(self):
        QRectF = QtCore.QRectF
        QPointF = QtCore.QPointF

        arc_rect = 10
        connector_length = 5

        path = QtGui.QPainterPath()

        if self.source.x() == self.dest.x():
            path.moveTo(self.source.x(), self.source.y())
            path.lineTo(self.dest.x(), self.dest.y())
        elif self.source.x() > self.dest.x():
            # Returning from a right-hand branch back toward the left spine:
            # keep the vertical segment in source.x() and bend just below dest
            # so long merge edges do not collapse onto the target column.
            point1 = QPointF(self.dest.x(), self.dest.y())
            point2 = QPointF(point1.x(), point1.y() + connector_length)
            point3 = QPointF(point2.x() + arc_rect, point2.y() + arc_rect)

            point4 = QPointF(self.source.x(), self.source.y())
            point5 = QPointF(point4.x(), point3.y() + arc_rect)
            point6 = QPointF(point5.x() - arc_rect, point3.y())

            path.moveTo(point1)
            path.lineTo(point2)
            path.arcTo(QRectF(point2, point3), 180, 90)
            path.lineTo(point6)
            path.arcTo(QRectF(point6, point5), 90, -90)
            path.lineTo(point4)
        else:
            # Forking outwards to the right: bend just above source and run
            # vertically in dest.x().
            point1 = QPointF(self.source.x(), self.source.y())
            point2 = QPointF(point1.x(), point1.y() - connector_length)
            point3 = QPointF(point2.x() + arc_rect, point2.y() - arc_rect)

            point4 = QPointF(self.dest.x(), self.dest.y())
            point5 = QPointF(point4.x(), point3.y() - arc_rect)
            point6 = QPointF(point5.x() - arc_rect, point5.y() + arc_rect)

            path.moveTo(point1)
            path.lineTo(point2)
            path.arcTo(QRectF(point2, point3), 180, 90)
            path.lineTo(point6)
            path.arcTo(QRectF(point6, point5), 90, -90)
            path.lineTo(point4)

        self.path = path
        self.path_valid = True

    def hitShape(self):
        """Use the stroked shape to provide accurate hit tracking"""
        if not self.path_valid:
            self.recompute_path()
        stroker = QtGui.QPainterPathStroker()
        stroker.setWidth(self.pen_width)
        return stroker.createStroke(self.path)

    def shape(self):
        """An Edge's shape is the same as its hit shape"""
        return self.hitShape()

    def paint(self, painter, _option, _widget):
        """Draw an Edge"""
        if not self.path_valid:
            self.recompute_path()
        painter.setPen(self.pen)
        painter.drawPath(self.path)

    def mousePressEvent(self, event):
        event.accept()
        graphview = self.scene().parent()
        selected = graphview.selected_oids()
        source_commit = self.source.commit
        dest_commit = self.dest.commit
        shift_held = event.modifiers() & Qt.ShiftModifier
        ctrl_held = event.modifiers() & Qt.ControlModifier

        source_selected = source_commit in selected
        dest_selected = dest_commit in selected

        if not source_selected and not dest_selected:
            # If nothing is selected then select the source.
            if ctrl_held or shift_held:
                selected.append(source_commit)
            else:
                selected = [source_commit]
            graphview.clicked = source_commit
            graphview.commits_selected.emit(selected)

        elif source_selected and not dest_selected:
            # If just the source is selected then select the destination.
            if ctrl_held:
                selected.remove(source_commit)
                if graphview.clicked is source_commit:
                    graphview.clicked = None
            elif shift_held:
                selected.append(dest_commit)
                graphview.clicked = dest_commit
            else:
                selected = [dest_commit]
                graphview.clicked = dest_commit
            graphview.commits_selected.emit(selected)

        elif dest_selected and not source_selected:
            # If just the destination is selected then select the source.
            if ctrl_held or shift_held:
                selected.append(source_commit)
            else:
                selected = [source_commit]
            graphview.clicked = source_commit
            graphview.commits_selected.emit(selected)
        elif source_selected and dest_selected and ctrl_held:
            # If both are selected then deselect the source when Ctrl is held.
            selected.remove(source_commit)
            if graphview.clicked is source_commit:
                graphview.clicked = None
            graphview.commits_selected.emit(selected)


class EdgeColor:
    """An edge color factory"""

    current_color_index = 0
    colors = (
        QtGui.QColor(Qt.red),
        QtGui.QColor(Qt.cyan),
        QtGui.QColor(Qt.magenta),
        QtGui.QColor(Qt.green),
        # Orange; Qt.yellow is too low-contrast
        qtutils.rgba(0xFF, 0x66, 0x00),
    )

    @classmethod
    def update_colors(cls, theme):
        """Update the colors based on the color theme"""
        if theme.is_dark or theme.is_palette_dark:
            cls.colors += (
                QtGui.QColor(Qt.red).lighter(),
                QtGui.QColor(Qt.cyan).lighter(),
                QtGui.QColor(Qt.magenta).lighter(),
                QtGui.QColor(Qt.green).lighter(),
                QtGui.QColor(Qt.yellow).lighter(),
            )
        else:
            cls.colors += (
                QtGui.QColor(Qt.blue),
                QtGui.QColor(Qt.darkRed),
                QtGui.QColor(Qt.darkCyan),
                QtGui.QColor(Qt.darkMagenta),
                QtGui.QColor(Qt.darkGreen),
                QtGui.QColor(Qt.darkYellow),
                QtGui.QColor(Qt.darkBlue),
            )

    @classmethod
    def cycle(cls):
        cls.current_color_index += 1
        cls.current_color_index %= len(cls.colors)
        color = cls.colors[cls.current_color_index]
        color.setAlpha(128)
        return color

    @classmethod
    def current(cls):
        return cls.colors[cls.current_color_index]

    @classmethod
    def reset(cls):
        cls.current_color_index = 0


class Commit(QtWidgets.QGraphicsItem):
    item_type = qtutils.standard_item_type_value(2)
    commit_radius = 12.0
    merge_radius = 18.0

    item_shape = QtGui.QPainterPath()
    item_shape.addRect(
        commit_radius / -2.0, commit_radius / -2.0, commit_radius, commit_radius
    )
    item_bbox = item_shape.boundingRect()

    inner_rect = QtGui.QPainterPath()
    inner_rect.addRect(
        commit_radius / -2.0 + 2.0,
        commit_radius / -2.0 + 2.0,
        commit_radius - 4.0,
        commit_radius - 4.0,
    )
    inner_rect = inner_rect.boundingRect()

    commit_color = QtGui.QColor(Qt.white)
    outline_color = commit_color.darker()
    merge_color = QtGui.QColor(Qt.lightGray)

    commit_selected_color = QtGui.QColor(Qt.green)
    selected_outline_color = commit_selected_color.darker()

    commit_pen = QtGui.QPen()
    commit_pen.setWidth(1)
    commit_pen.setColor(outline_color)

    def __init__(
        self,
        commit,
        selectable=QtWidgets.QGraphicsItem.ItemIsSelectable,
        cursor=Qt.PointingHandCursor,
        xpos=commit_radius / 2.0 + 1.0,
        cached_commit_color=commit_color,
        cached_merge_color=merge_color,
    ):
        QtWidgets.QGraphicsItem.__init__(self)

        self.commit = commit
        self.selected = False

        self.setZValue(0)
        self.setFlag(selectable)
        self.setCursor(cursor)
        self.setToolTip(commit.oid[:12] + ': ' + commit.summary)

        if commit.refs:
            self.label = label = Label(commit)
            label.setParentItem(self)
            label.setPos(xpos + 1, -self.commit_radius / 2.0)
        else:
            self.label = None

        if len(commit.parents) > 1:
            self.brush = cached_merge_color
        else:
            self.brush = cached_commit_color

        self.pressed = False
        self.dragged = False
        self.edges = {}

    def itemChange(self, change, value):
        if change == QtWidgets.QGraphicsItem.ItemSelectedHasChanged:
            # Cache the pen for use in paint()
            if value:
                self.brush = self.commit_selected_color
                color = self.selected_outline_color
            else:
                if len(self.commit.parents) > 1:
                    self.brush = self.merge_color
                else:
                    self.brush = self.commit_color
                color = self.outline_color
            commit_pen = QtGui.QPen()
            commit_pen.setWidth(1)
            commit_pen.setColor(color)
            self.commit_pen = commit_pen

        return QtWidgets.QGraphicsItem.itemChange(self, change, value)

    def type(self):
        return self.item_type

    def boundingRect(self):
        return self.item_bbox

    def shape(self):
        return self.item_shape

    def paint(self, painter, option, _widget):
        # Do not draw outside the exposed rectangle.
        painter.setClipRect(option.exposedRect)

        # Draw ellipse
        painter.setPen(self.commit_pen)
        painter.setBrush(self.brush)
        painter.drawEllipse(self.inner_rect)

    def mousePressEvent(self, event):
        QtWidgets.QGraphicsItem.mousePressEvent(self, event)
        self.pressed = True
        self.selected = self.isSelected()

    def mouseMoveEvent(self, event):
        if self.pressed:
            self.dragged = True
        QtWidgets.QGraphicsItem.mouseMoveEvent(self, event)

    def mouseReleaseEvent(self, event):
        QtWidgets.QGraphicsItem.mouseReleaseEvent(self, event)
        if not self.dragged and self.selected and event.button() == Qt.LeftButton:
            return
        self.pressed = False
        self.dragged = False


class Label(QtWidgets.QGraphicsItem):
    item_type = qtutils.graphics_item_type_value(3)

    head_color = QtGui.QColor(Qt.green)
    other_color = QtGui.QColor(Qt.white)
    remote_color = QtGui.QColor(Qt.yellow)

    head_pen = QtGui.QPen()
    head_pen.setColor(QtGui.QColor(Qt.black))
    head_pen.setWidth(1)

    text_pen = QtGui.QPen()
    text_pen.setColor(QtGui.QColor(Qt.black))
    text_pen.setWidth(1)

    border = 1
    item_spacing = 8
    text_x_offset = 3
    text_y_offset = 0

    def __init__(self, commit):
        QtWidgets.QGraphicsItem.__init__(self)
        self.setFlag(QtWidgets.QGraphicsItem.ItemNegativeZStacksBehindParent)
        self.setZValue(-1)
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip(
            commit.oid[:12]
            + ': '
            + commit.summary
            + '\n\n'
            + N_(
                'Alt + Click: copy the commit ID.\nbranch/tag/ref name.\n'
                'Ctrl + Alt + Click: copy the branch/tag/ref name.\n'
                'Shift + Alt Click: copy the fully qualified ref name.'
            )
        )
        self.commit = commit
        # Cached bounding rect and the font it was computed for. The rect only
        # depends on the (immutable) tags and the label font, so it is computed
        # once and reused -- Qt queries boundingRect() often (indexing, hit
        # testing, paint culling) and the per-tag QPainterPath work below is
        # expensive to repeat.
        self._bounding_rect = None
        self._bounding_rect_font = None
        self._text_offsets = []

    def type(self):
        return self.item_type

    def boundingRect(self, cache=Cache):
        font = cache.label_font()
        if self._bounding_rect is not None and self._bounding_rect_font is font:
            return self._bounding_rect

        QPainterPath = QtGui.QPainterPath
        QRectF = QtCore.QRectF

        metrics = QtGui.QFontMetrics(font)
        cap_height = metrics.capHeight()

        border = self.border
        spacing = self.item_spacing
        x_offset = self.text_x_offset
        text_offset = x_offset

        item_shape = QPainterPath()
        base_rect = QRectF(8.0, cap_height, 1.0, 4.25)
        item_shape.addRect(base_rect)

        for ref in self.commit.refs:
            display_ref = gitcmds.shorten_ref(ref)
            text_shape = QPainterPath()
            text_shape.addText(text_offset, cap_height, font, display_ref)
            text_rect = text_shape.boundingRect()
            box_rect = text_rect.adjusted(
                -x_offset - border - 0.25, -border, x_offset + border + 0.25, border
            )
            item_shape.addRect(box_rect)
            text_offset += text_rect.width() + spacing + border

        self._bounding_rect = item_shape.boundingRect()
        self._bounding_rect_font = font
        return self._bounding_rect

    def paint(self, painter, _option, _widget, cache=Cache):
        # Draw tags and branches
        font = cache.label_font()
        painter.setFont(font)

        initial_text_offset = 3.0
        text_offset = initial_text_offset
        border = self.border
        x_offset = self.text_x_offset
        y_offset = self.text_y_offset
        spacing = self.item_spacing
        QRectF = QtCore.QRectF
        self._text_offsets = []

        for ref in self.commit.refs:
            display_ref = gitcmds.shorten_ref(ref)
            if ref == HEAD:
                painter.setPen(self.text_pen)
                painter.setBrush(self.remote_color)
            elif ref.startswith(REMOTES_PREFIX):
                painter.setPen(self.text_pen)
                painter.setBrush(self.other_color)
            elif ref.startswith(TAGS_PREFIX):
                painter.setPen(self.text_pen)
                painter.setBrush(self.remote_color)
            elif ref.startswith(HEADS_PREFIX):
                painter.setPen(self.head_pen)
                painter.setBrush(self.head_color)
            else:
                painter.setPen(self.text_pen)
                painter.setBrush(self.other_color)

            text_rect = painter.boundingRect(
                QRectF(text_offset, 0, 0, 0), Qt.TextSingleLine, display_ref
            )
            box_rect = text_rect.adjusted(-x_offset, -y_offset, x_offset, y_offset)

            painter.drawRoundedRect(box_rect, border, border)
            painter.drawText(text_rect, Qt.TextSingleLine, display_ref)
            self._text_offsets.append(text_offset - initial_text_offset)
            text_offset += text_rect.width() + spacing

    def mousePressEvent(self, event):
        """Select commits and copy to the clipboard when clicking with modifiers"""
        event.accept()

        scene = self.scene()
        graphview = scene.parent()
        selected = graphview.selected_oids()
        modifiers = event.modifiers()
        ctrl_held = modifiers & Qt.ControlModifier
        alt_held = modifiers & Qt.AltModifier
        shift_held = modifiers & Qt.ShiftModifier

        if alt_held:
            clicked_x = event.pos().x()
            ref = self.commit.refs[0] if self.commit.refs else self.commit.oid
            # self._text_offsets is a parallel list to commit.refs and contains the
            # offsets corresponding to each box's left edge. If the click position
            # is past this offset then that is the index corresponding to the
            # ref name that was clicked.
            for idx, offset in reversed(list(enumerate(self._text_offsets))):
                if clicked_x >= offset:
                    ref = self.commit.refs[idx]
                    break
            if ctrl_held:
                # Ctrl + Alt + click: copy the ref name.
                ref = gitcmds.shorten_ref(ref)
                qtutils.set_clipboard(ref)
            elif shift_held:
                # Shift + Alt + click: copy the fully qualified ref name.
                qtutils.set_clipboard(ref)
            else:
                # Alt + click: copy the commit ID.
                qtutils.set_clipboard(self.commit.oid)
            return

        if self.commit in selected:
            # If we are not copying then possibly modify the selection.
            if ctrl_held:
                selected.remove(self.commit)
                graphview.commits_selected.emit(selected)
                if graphview.clicked is self.commit:
                    graphview.clicked = None
            return
        else:
            # Select the commit if it's not selected.
            if shift_held:
                selected.append(self.commit)
            else:
                selected = [self.commit]
            graphview.clicked = self.commit
            graphview.commits_selected.emit(selected)
            return


class GraphView(QtWidgets.QGraphicsView, ViewerMixin):
    commits_selected = Signal(object)
    diff_commits = Signal(object, object)
    search_line_range_in_oid = Signal(object)

    x_adjust = int(Commit.commit_radius * 4 / 3)
    y_adjust = int(Commit.commit_radius * 4 / 3)

    x_off = -18
    y_off = -20

    def __init__(self, context, parent):
        QtWidgets.QGraphicsView.__init__(self, parent)
        ViewerMixin.__init__(self)
        EdgeColor.update_colors(context.app.theme)

        theme = context.app.theme
        highlight = theme.selection_color()
        Commit.commit_selected_color = highlight
        Commit.selected_outline_color = highlight.darker()

        self.context = context
        self.columns = {}
        self.menu_actions = None
        self.commits = []
        self.items = {}
        self.mouse_start = [0, 0]
        self.saved_matrix = self.transform()
        self.max_column = 0
        self.min_column = 0
        self.frontier = {}
        self.tagged_cells = set()

        self.x_start = 24
        self.x_min = 24
        self.x_offsets = collections.defaultdict(lambda: self.x_min)

        self.is_panning = False
        self.pressed = False
        self.selecting = False
        self.last_mouse = [0, 0]
        self.zoom = 2
        self.setDragMode(QtWidgets.QGraphicsView.DragMode.RubberBandDrag)

        scene = QtWidgets.QGraphicsScene(self)
        scene.setItemIndexMethod(QtWidgets.QGraphicsScene.BspTreeIndex)
        scene.selectionChanged.connect(self.selection_changed, type=Qt.QueuedConnection)
        self.setScene(scene)

        self.setRenderHint(QtGui.QPainter.Antialiasing)
        self.setViewportUpdateMode(QtWidgets.QGraphicsView.SmartViewportUpdate)
        self.setCacheMode(QtWidgets.QGraphicsView.CacheBackground)
        self.setTransformationAnchor(QtWidgets.QGraphicsView.AnchorUnderMouse)
        self.setResizeAnchor(QtWidgets.QGraphicsView.NoAnchor)

        background_color = qtutils.css_color(context.app.theme.background_color_rgb())
        self.setBackgroundBrush(background_color)

        qtutils.add_action(
            self,
            N_('Zoom In'),
            self.zoom_in,
            hotkeys.ZOOM_IN,
            hotkeys.ZOOM_IN_SECONDARY,
        )

        qtutils.add_action(self, N_('Zoom Out'), self.zoom_out, hotkeys.ZOOM_OUT)

        qtutils.add_action(self, N_('Zoom to Fit'), self.zoom_to_fit, hotkeys.FIT)

        qtutils.add_action(
            self, N_('Select Parent'), self._select_parent, hotkeys.MOVE_DOWN_TERTIARY
        )

        qtutils.add_action(
            self,
            N_('Select Oldest Parent'),
            self._select_oldest_parent,
            hotkeys.MOVE_DOWN,
        )

        qtutils.add_action(
            self,
            N_('Scroll to Top'),
            self._with_scrollbar(lambda scroll: scroll.setValue(scroll.minimum())),
            hotkeys.HOME,
        )

        qtutils.add_action(
            self,
            N_('Scroll to Bottom'),
            self._with_scrollbar(lambda scroll: scroll.setValue(scroll.maximum())),
            hotkeys.END,
        )

        qtutils.add_action(
            self,
            N_('Scroll Down'),
            self._with_scrollbar(
                lambda scroll: scroll.setValue(
                    min(scroll.value() + scroll.pageStep() // 2, scroll.maximum())
                )
            ),
            hotkeys.PRIMARY_ACTION,
        )

        qtutils.add_action(
            self,
            N_('Scroll Up'),
            self._with_scrollbar(
                lambda scroll: scroll.setValue(
                    max(scroll.value() - scroll.pageStep() // 2, scroll.minimum())
                )
            ),
            hotkeys.SECONDARY_ACTION,
        )

        qtutils.add_action(
            self, N_('Select Child'), self._select_child, hotkeys.MOVE_UP_TERTIARY
        )

        qtutils.add_action(
            self, N_('Select Newest Child'), self._select_newest_child, hotkeys.MOVE_UP
        )

    def refresh_appearance(self) -> None:
        """Update palette-derived colors after a system appearance change."""
        background_color = qtutils.css_color(
            self.context.app.theme.background_color_rgb()
        )
        self.setBackgroundBrush(background_color)
        self.viewport().update()

    def changeEvent(self, event):
        if event.type() == QtCore.QEvent.PaletteChange:
            self.refresh_appearance()
        super().changeEvent(event)

    def clear(self):
        EdgeColor.reset()
        self.scene().clear()
        self.scene().invalidate()
        self.items.clear()
        self.x_offsets.clear()
        self.x_min = 24
        self.commits = []

    # ViewerMixin interface
    def selected_items(self):
        """Return the currently selected items"""
        return self.scene().selectedItems()

    def zoom_in(self):
        self.scale_view(1.5)

    def zoom_out(self):
        self.scale_view(1.0 / 1.5)

    def selection_changed(self):
        # Broadcast selection to other widgets
        selected_items = self.scene().selectedItems()
        commits = sort_by_generation([item.commit for item in selected_items])
        self.set_selecting(True)
        self.commits_selected.emit(commits)
        self.set_selecting(False)

    def select_commits(self, commits):
        if self.selecting:
            return
        with qtutils.BlockSignals(self.scene()):
            self.select([commit.oid for commit in commits])

    def select(self, oids):
        """Select the item for the oids"""
        self.scene().clearSelection()
        for oid in oids:
            try:
                item = self.items[oid]
            except KeyError:
                continue
            item.setSelected(True)
            item_rect = item.sceneTransform().mapRect(item.boundingRect())
            self.ensureVisible(item_rect)

    def _get_item_by_generation(self, commits, criteria_func):
        """Return the item for the commit matching criteria"""
        if not commits:
            return None
        generation = None
        for commit in commits:
            if generation is None or criteria_func(generation, commit.generation):
                oid = commit.oid
                generation = commit.generation
        try:
            return self.items[oid]
        except KeyError:
            return None

    def _oldest_item(self, commits):
        """Return the item for the commit with the oldest generation number"""
        return self._get_item_by_generation(commits, lambda a, b: a > b)

    def _newest_item(self, commits):
        """Return the item for the commit with the newest generation number"""
        return self._get_item_by_generation(commits, lambda a, b: a < b)

    def create_patch(self):
        items = self.selected_items()
        if not items:
            return
        context = self.context
        selected_commits = sort_by_generation([n.commit for n in items])
        oids = [commit.oid for commit in selected_commits]
        all_oids = [commit.oid for commit in sort_by_generation(self.commits)]
        cmds.do(cmds.FormatPatch, context, oids, all_oids)

    def _select_parent(self):
        """Select the parent with the newest generation number"""
        selected_item = self.selected_item()
        if selected_item is None:
            return
        parent_item = self._newest_item(selected_item.commit.parents)
        if parent_item is None:
            return
        selected_item.setSelected(False)
        parent_item.setSelected(True)
        self.ensureVisible(parent_item.mapRectToScene(parent_item.boundingRect()))

    def _select_oldest_parent(self):
        """Select the parent with the oldest generation number"""
        selected_item = self.selected_item()
        if selected_item is None:
            return
        parent_item = self._oldest_item(selected_item.commit.parents)
        if parent_item is None:
            return
        selected_item.setSelected(False)
        parent_item.setSelected(True)
        scene_rect = parent_item.mapRectToScene(parent_item.boundingRect())
        self.ensureVisible(scene_rect)

    def _select_child(self):
        """Select the child with the oldest generation number"""
        selected_item = self.selected_item()
        if selected_item is None:
            return
        child_item = self._oldest_item(selected_item.commit.children)
        if child_item is None:
            return
        selected_item.setSelected(False)
        child_item.setSelected(True)
        scene_rect = child_item.mapRectToScene(child_item.boundingRect())
        self.ensureVisible(scene_rect)

    def _select_newest_child(self):
        """Select the Nth child with the newest generation number (N > 1)"""
        selected_item = self.selected_item()
        if selected_item is None:
            return
        if len(selected_item.commit.children) > 1:
            children = selected_item.commit.children[1:]
        else:
            children = selected_item.commit.children
        child_item = self._newest_item(children)
        if child_item is None:
            return
        selected_item.setSelected(False)
        child_item.setSelected(True)
        scene_rect = child_item.mapRectToScene(child_item.boundingRect())
        self.ensureVisible(scene_rect)

    def set_initial_view(self):
        items = []
        selected = self.selected_items()
        if selected:
            items.extend(selected)

        if not selected and self.commits:
            commit = self.commits[-1]
            items.append(self.items[commit.oid])

        bounds = self.scene().itemsBoundingRect()
        bounds.adjust(-512, -64, 256, 256)
        self.setSceneRect(bounds)
        self.fit_view_to_items(items)

    def zoom_to_fit(self):
        """Fit selected items into the viewport"""
        items = self.selected_items()
        self.fit_view_to_items(items)

    def fit_view_to_items(self, items):
        if not items:
            rect = self.scene().itemsBoundingRect()
        else:
            x_min = y_min = sys.maxsize
            x_max = y_max = -sys.maxsize

            for item in items:
                pos = item.pos()
                x_val = pos.x()
                y_val = pos.y()
                x_min = min(x_min, x_val)
                x_max = max(x_max, x_val)
                y_min = min(y_min, y_val)
                y_max = max(y_max, y_val)

            rect = QtCore.QRectF(x_min, y_min, abs(x_max - x_min), abs(y_max - y_min))

        x_adjust = abs(GraphView.x_adjust)
        y_adjust = abs(GraphView.y_adjust)

        count = max(2.0, 10.0 - len(items) / 2.0)
        y_offset = int(y_adjust * count)
        x_offset = int(x_adjust * count)
        rect.setX(rect.x() - x_offset // 2)
        rect.setY(rect.y() - y_adjust // 2)
        rect.setHeight(rect.height() + y_offset)
        rect.setWidth(rect.width() + x_offset)

        self.fitInView(rect, Qt.KeepAspectRatio)
        self.scene().invalidate()

    def handle_event(self, event_handler, event, update=True):
        event_handler(self, event)
        if update:
            self.update()

    def set_selecting(self, selecting):
        self.selecting = selecting

    def pan(self, event):
        pos = event.pos()
        x_offset = pos.x() - self.mouse_start[0]
        y_offset = pos.y() - self.mouse_start[1]

        if x_offset == 0 and y_offset == 0:
            return

        rect = QtCore.QRect(0, 0, abs(x_offset), abs(y_offset))
        delta = self.mapToScene(rect).boundingRect()

        x_translate = delta.width()
        if x_offset < 0.0:
            x_translate = -x_translate

        y_translate = delta.height()
        if y_offset < 0.0:
            y_translate = -y_translate

        matrix = self.transform()
        matrix.reset()
        matrix *= self.saved_matrix
        matrix.translate(x_translate, y_translate)

        self.setTransformationAnchor(QtWidgets.QGraphicsView.NoAnchor)
        self.setTransform(matrix)

    def wheel_zoom(self, event):
        """Handle mouse wheel zooming."""
        delta = qtcompat.wheel_delta(event)
        zoom = math.pow(2.0, delta / 512.0)
        factor = (
            self.transform()
            .scale(zoom, zoom)
            .mapRect(QtCore.QRectF(0.0, 0.0, 1.0, 1.0))
            .width()
        )
        if factor < 0.014 or factor > 42.0:
            return
        self.setTransformationAnchor(QtWidgets.QGraphicsView.AnchorUnderMouse)
        self.zoom = zoom
        self.scale(zoom, zoom)

    def wheel_pan(self, event):
        """Handle mouse wheel panning."""
        unit = QtCore.QRectF(0.0, 0.0, 1.0, 1.0)
        factor = 1.0 / self.transform().mapRect(unit).width()
        tx, ty = qtcompat.wheel_translation(event)

        matrix = self.transform().translate(tx * factor, ty * factor)
        self.setTransformationAnchor(QtWidgets.QGraphicsView.NoAnchor)
        self.setTransform(matrix)

    def scale_view(self, scale):
        factor = (
            self.transform()
            .scale(scale, scale)
            .mapRect(QtCore.QRectF(0, 0, 1, 1))
            .width()
        )
        if factor < 0.07 or factor > 100.0:
            return
        self.zoom = scale

        adjust_scrollbars = False
        scrollbar = self.verticalScrollBar()
        scrollbar_offset = 1.0
        if scrollbar:
            value = get(scrollbar)
            minimum = scrollbar.minimum()
            maximum = scrollbar.maximum()
            scrollbar_range = maximum - minimum
            distance = value - minimum
            nonzero_range = scrollbar_range > 0.1
            if nonzero_range:
                scrollbar_offset = distance / scrollbar_range
                adjust_scrollbars = True

        self.setTransformationAnchor(QtWidgets.QGraphicsView.NoAnchor)
        self.scale(scale, scale)

        scrollbar = self.verticalScrollBar()
        if scrollbar and adjust_scrollbars:
            minimum = scrollbar.minimum()
            maximum = scrollbar.maximum()
            scrollbar_range = maximum - minimum
            value = minimum + int(float(scrollbar_range) * scrollbar_offset)
            scrollbar.setValue(value)

    def add_commits(self, commits):
        """Traverse commits and add them to the view."""
        self.commits.extend(commits)
        scene = self.scene()
        for commit in commits:
            item = Commit(commit)
            self.items[commit.oid] = item
            for ref in commit.refs:
                self.items[ref] = item
            scene.addItem(item)

        self.layout_commits()
        self.link(commits)

    def link(self, commits):
        """Create edges linking commits with their parents"""
        scene = self.scene()
        for commit in commits:
            try:
                commit_item = self.items[commit.oid]
            except KeyError:
                continue  # The history is truncated.
            for parent in reversed(commit.parents):
                try:
                    parent_item = self.items[parent.oid]
                except KeyError:
                    continue  # The history is truncated.
                try:
                    edge = parent_item.edges[commit.oid]
                except KeyError:
                    edge = Edge(parent_item, commit_item)
                else:
                    continue
                parent_item.edges[commit.oid] = edge
                commit_item.edges[parent.oid] = edge
                scene.addItem(edge)

    def layout_commits(self):
        positions = self.position_nodes()

        # A set is used because each edge is seen twice in the traversal.
        invalid_edges = set()

        for oid, (x_val, y_val) in positions.items():
            item = self.items[oid]

            pos = item.pos()
            if pos != (x_val, y_val):
                item.setPos(x_val, y_val)

                for edge in item.edges.values():
                    invalid_edges.add(edge)

        for edge in invalid_edges:
            edge.commits_were_invalidated()

    # Commit node layout technique
    #
    # Nodes are aligned by a mesh. Columns and rows are distributed using
    # algorithms described below.
    #
    # Row assignment algorithm
    #
    # The algorithm aims consequent.
    #     1. A commit should be above all its parents.
    #     2. No commit should be at right side of a commit with a tag in same row.
    # This prevents overlapping of tag labels with commits and other labels.
    #     3. Commit density should be maximized.
    #
    #     The algorithm requires that all parents of a commit were assigned column.
    # Nodes must be traversed in generation ascend order. This guarantees that all
    # parents of a commit were assigned row. So, the algorithm may operate in
    # course of column assignment algorithm.
    #
    #    Row assignment uses frontier. A frontier is a dictionary that contains
    # minimum available row index for each column. It propagates during the
    # algorithm. Set of cells with tags is also maintained to meet second aim.
    #
    #    Initialization is performed by reset_rows method. Each new column should
    # be declared using declare_column method. Getting row for a cell is
    # implemented in alloc_cell method. Frontier must be propagated for any child
    # of fork commit which occupies different column. This meets first aim.
    #
    # Column assignment algorithm
    #
    #     The algorithm traverses nodes in generation ascend order. This guarantees
    # that a node will be visited after all its parents.
    #
    #     The set of occupied columns are maintained during work. Initially it is
    # empty and no node occupied a column. Empty columns are allocated on demand.
    # Free index for column being allocated is searched in following way.
    #     1. Start from desired column and look towards graph center (0 column).
    #     2. Start from center and look in both directions simultaneously.
    # Desired column is defaulted to 0. Fork node should set desired column for
    # children equal to its one. This prevents branch from jumping too far from
    # its fork.
    #
    #     Initialization is performed by reset_columns method. Column allocation is
    # implemented in alloc_column method. Initialization and main loop are in
    # recompute_grid method. The method also embeds row assignment algorithm by
    # implementation.
    #
    # Actions for each node are follow.
    #     1. If the node was not assigned a column then it is assigned empty one.
    #     2. Allocate row.
    #     3. Allocate columns for children.
    #     If a child have a column assigned then it should no be overridden. One of
    # children is assigned same column as the node. If the node is a fork then the
    # child is chosen in generation descent order. This is a heuristic and it only
    # affects resulting appearance of the graph. Other children are assigned empty
    # columns in same order. It is the heuristic too.
    #     4. If no child occupies column of the node then leave it.
    #     It is possible in consequent situations.
    #     4.1 The node is a leaf.
    #     4.2 The node is a fork and all its children are already assigned side
    # column. It is possible if all the children are merges.
    #     4.3 Single node child is a merge that is already assigned a column.
    #     5. Propagate frontier with respect to this node.
    #     Each frontier entry corresponding to column occupied by any node's child
    # must be gather than node row index. This meets first aim of the row
    # assignment algorithm.
    #     Note that frontier of child that occupies same row was propagated during
    # step 2. Hence, it must be propagated for children on side columns.

    def reset_columns(self):
        # Some children of displayed commits might not be accounted in
        # 'commits' list. It is common case during loading of big graph.
        # But, they are assigned a column that must be reset. Hence, use
        # depth-first traversal to reset all columns assigned.
        for node in self.commits:
            if node.column is None:
                continue
            stack = [node]
            while stack:
                node = stack.pop()
                node.column = None
                for child in node.children:
                    if child.column is not None:
                        stack.append(child)

        self.columns = {}
        self.max_column = 0
        self.min_column = 0

    def reset_rows(self):
        self.frontier = {}
        self.tagged_cells = set()

    def declare_column(self, column):
        if self.frontier:
            # Align new column frontier by frontier of nearest column. If all
            # columns were left then select maximum frontier value.
            if not self.columns:
                self.frontier[column] = max(self.frontier.values())
                return
            # This is heuristic that mostly affects roots. Note that the
            # frontier values for fork children will be overridden in course of
            # propagate_frontier.
            for offset in itertools.count(1):
                for value in (column + offset, column - offset):
                    if value not in self.columns:
                        # Column is not occupied.
                        continue
                    try:
                        frontier = self.frontier[value]
                    except KeyError:
                        # Column 'c' was never allocated.
                        continue

                    frontier -= 1
                    # The frontier of the column may be higher because of
                    # tag overlapping prevention performed for previous head.
                    try:
                        if self.frontier[column] >= frontier:
                            break
                    except KeyError:
                        pass

                    self.frontier[column] = frontier
                    break
                else:
                    continue
                break
        else:
            # First commit must be assigned 0 row.
            self.frontier[column] = 0

    def alloc_column(self, column=0):
        columns = self.columns
        # Keep column 0 as the left spine and allocate branches outwards to
        # the right (in the direction that increases scene X).
        step = 1 if self.x_off > 0 else -1
        start = column if (column * step >= 0) else 0
        for col in itertools.count(start, step):
            if col not in columns:
                self.max_column = max(self.max_column, col)
                self.min_column = min(self.min_column, col)
                break
        self.declare_column(col)
        columns[col] = 1
        return col

    def alloc_cell(self, column, refs):
        # Get empty cell from frontier.
        cell_row = self.frontier[column]

        if refs:
            # Prevent overlapping of tag with cells already allocated a row.
            if self.x_off > 0:
                can_overlap = list(range(column + 1, self.max_column + 1))
            else:
                can_overlap = list(range(column - 1, self.min_column - 1, -1))
            for value in can_overlap:
                if value in self.frontier:
                    cell_row = max(cell_row, self.frontier[value])

        # Avoid overlapping with refs of commits at cell_row.
        if self.x_off > 0:
            can_overlap = range(self.min_column, column)
        else:
            can_overlap = range(self.max_column, column, -1)
        for cell_row_entry in itertools.count(cell_row):
            for value in can_overlap:
                if (value, cell_row_entry) in self.tagged_cells:
                    # Overlapping. Try next row.
                    break
            else:
                # No overlapping was found.
                cell_row = cell_row_entry
                break
            # Note that all checks should be made for new cell_row value.

        if refs:
            self.tagged_cells.add((column, cell_row))

        # Propagate frontier.
        self.frontier[column] = cell_row + 1
        return cell_row

    def propagate_frontier(self, column, value):
        current = self.frontier[column]
        if current < value:
            self.frontier[column] = value

    def leave_column(self, column):
        count = self.columns[column]
        if count == 1:
            del self.columns[column]
        else:
            self.columns[column] = count - 1

    def recompute_grid(self):
        self.reset_columns()
        self.reset_rows()

        commits = sort_by_generation(list(self.commits))
        commits_set = set(commits)

        # Measure each node's longest first-parent chain and total branch span
        # so the primary first-parent spine stays on column 0 while shorter
        # side branches take inner lanes and long-lived branches fan out to the
        # right perimeter.
        fp_height = {}
        branch_span = {}
        for node in reversed(commits):
            height = 0
            span = node.generation
            for child in node.children:
                if child not in commits_set:
                    continue
                if child.parents and child.parents[0] == node:
                    height = max(height, fp_height.get(child, 0))
                    span = max(span, branch_span.get(child, child.generation))
                else:
                    span = max(span, child.generation)
            fp_height[node] = 1 + height
            branch_span[node] = span

        pending_releases = {}

        for node in commits:
            if node.column is None:
                # Node is either root or its parent is not in items. This
                # happens when tree loading is in progress. Allocate new
                # columns for such nodes.
                node.column = self.alloc_column()

            # A commit whose column was deferred to its first parent still
            # needs to be placed strictly above all of its parents.
            for parent in node.parents:
                if parent.row is not None:
                    self.propagate_frontier(node.column, parent.row + 1)

            node.row = self.alloc_cell(node.column, node.refs)

            # Release columns that were kept reserved for branches merging
            # into this commit now that the merge node has been placed.
            for col in pending_releases.pop(node, ()):
                self.propagate_frontier(col, node.row + 1)
                self.leave_column(col)

            loaded_children = [c for c in node.children if c in commits_set]
            fp_children = [
                c for c in loaded_children if c.parents and c.parents[0] == node
            ]
            non_fp_children = [
                c for c in loaded_children if not (c.parents and c.parents[0] == node)
            ]

            kept_column = False
            if fp_children:
                spine_child = max(
                    fp_children, key=lambda c: (fp_height[c], branch_span[c])
                )
                side_children = [c for c in fp_children if c is not spine_child]
                side_children.sort(key=lambda c: (branch_span[c], c.generation))
                ordered_fp = [spine_child] + side_children
            else:
                ordered_fp = []

            for child in ordered_fp:
                if child.column is None:
                    if not kept_column:
                        child.column = node.column
                        kept_column = True
                    else:
                        child.column = self.alloc_column(node.column)
                elif child.column == node.column:
                    kept_column = True

                if child.column != node.column:
                    self.propagate_frontier(child.column, node.row + 1)

            for child in non_fp_children:
                defer_to_first_parent = (
                    bool(child.parents) and child.parents[0] in commits_set
                )
                if defer_to_first_parent:
                    if child.column is not None:
                        self.propagate_frontier(child.column, node.row + 1)
                    else:
                        # Reserve this column until the merge commit is placed
                        # so another branch cannot collapse into the merge edge.
                        self.columns[node.column] += 1
                        pending_releases.setdefault(child, []).append(node.column)
                    continue

                if child.column is None:
                    if not kept_column:
                        child.column = node.column
                        kept_column = True
                    else:
                        child.column = self.alloc_column(node.column)
                elif child.column == node.column:
                    kept_column = True

                if child.column != node.column:
                    self.propagate_frontier(child.column, node.row + 1)

            if not kept_column:
                self.leave_column(node.column)

    def position_nodes(self):
        self.recompute_grid()

        x_start = self.x_start
        x_min = self.x_min
        x_off = self.x_off
        y_off = self.y_off

        positions = {}

        for node in self.commits:
            x_val = x_start + node.column * x_off
            y_val = y_off + node.row * y_off

            positions[node.oid] = (x_val, y_val)
            x_min = min(x_min, x_val)

        self.x_min = x_min

        return positions

    def _with_scrollbar(self, func):
        """Return a continuation function that acts on the vertical scrollbar"""

        def callback():
            scrollbar = self.verticalScrollBar()
            if not scrollbar:
                return
            func(scrollbar)

        return callback

    # Qt overrides
    def contextMenuEvent(self, event):
        self.context_menu_event(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MidButton:
            pos = event.pos()
            self.mouse_start = [pos.x(), pos.y()]
            self.saved_matrix = self.transform()
            self.is_panning = True
            return
        if event.button() == Qt.RightButton:
            event.ignore()
            return
        if event.button() == Qt.LeftButton:
            self.pressed = True
            if event.modifiers() & Qt.AltModifier:
                item = self.itemAt(event.pos())
                if isinstance(item, Commit):
                    qtutils.set_clipboard(item.commit.oid)
                    event.accept()

        self.handle_event(QtWidgets.QGraphicsView.mousePressEvent, event)

    def mouseMoveEvent(self, event):
        if self.is_panning:
            self.pan(event)
            return
        pos = self.mapToScene(event.pos())
        self.last_mouse[0] = pos.x()
        self.last_mouse[1] = pos.y()
        self.handle_event(QtWidgets.QGraphicsView.mouseMoveEvent, event, update=False)

    def mouseReleaseEvent(self, event):
        self.pressed = False
        if event.button() == Qt.MidButton:
            self.is_panning = False
            return
        self.handle_event(QtWidgets.QGraphicsView.mouseReleaseEvent, event)
        self.viewport().repaint()

    def wheelEvent(self, event):
        """Handle Qt mouse wheel events."""
        if event.modifiers() & Qt.ControlModifier:
            self.wheel_zoom(event)
        else:
            self.wheel_pan(event)

    def fitInView(self, rect, flags=Qt.IgnoreAspectRatio):
        """Override fitInView to remove unwanted margins

        https://bugreports.qt.io/browse/QTBUG-42331 - based on QT sources

        """
        if self.scene() is None or rect.isNull():
            return
        unity = self.transform().mapRect(QtCore.QRectF(0, 0, 1, 1))
        self.scale(1.0 / unity.width(), 1.0 / unity.height())
        view_rect = self.viewport().rect()
        scene_rect = self.transform().mapRect(rect)
        xratio = view_rect.width() / scene_rect.width()
        yratio = view_rect.height() / scene_rect.height()
        if flags == Qt.KeepAspectRatio:
            xratio = yratio = min(xratio, yratio)
        elif flags == Qt.KeepAspectRatioByExpanding:
            xratio = yratio = max(xratio, yratio)
        self.scale(xratio, yratio)
        self.centerOn(rect.center())


def sort_by_generation(commits):
    """Sort commits by their generation. Ensures consistent diffs and patch exports"""
    if len(commits) <= 1:
        return commits
    commits.sort(key=lambda x: x.generation)
    return commits


# Glossary
# ========
# oid -- Git objects IDs (i.e. SHA-1 / SHA-256 IDs)
# ref -- Git references that resolve to a commit-ish (HEAD, branches, tags)
