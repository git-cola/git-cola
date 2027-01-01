"""Provides dialogs for comparing branches and commits."""

from qtpy import QtWidgets
from qtpy.QtCore import Qt

from .. import difftool
from .. import gitcmds
from .. import icons
from .. import qtutils
from ..git import HEADS_PREFIX
from ..git import REMOTES_PREFIX
from ..i18n import N_
from ..models import prefs
from ..qtutils import connect_button
from . import defs
from . import standard
from .diff import DiffTextEdit


class FileItem(QtWidgets.QTreeWidgetItem):
    def __init__(self, paths, icon):
        label = ' → '.join(paths) if paths else N_('All')
        QtWidgets.QTreeWidgetItem.__init__(self, [label])
        self.paths = paths
        self.setIcon(0, icon)


def compare_branches(context):
    """Launches a dialog for comparing a pair of branches"""
    view = CompareBranchesDialog(context, qtutils.active_window())
    view.show()
    return view


class CompareBranchesDialog(standard.Dialog):
    def __init__(self, context, parent):
        standard.Dialog.__init__(self, parent=parent)

        self.context = context
        self.BRANCH_POINT = N_('*** Branch Point ***')
        self.SANDBOX = N_('*** Sandbox ***')
        self.diff_arg = ()
        self._diff_request = 0

        self.setWindowTitle(N_('Branch Diff Viewer'))

        self.remote_branches = gitcmds.branch_list(context, remote=True)
        self.local_branches = gitcmds.branch_list(context, remote=False)

        self.left_combo = QtWidgets.QComboBox()
        self.left_combo.addItem(N_('Local'))
        self.left_combo.addItem(N_('Remote'))

        self.right_combo = QtWidgets.QComboBox()
        self.right_combo.addItem(N_('Local'))
        self.right_combo.addItem(N_('Remote'))
        self.right_combo.setCurrentIndex(1)

        self.left_list = QtWidgets.QListWidget()
        self.right_list = QtWidgets.QListWidget()

        self.button_compare = qtutils.create_button(
            text=N_('Launch Diff Tool'), icon=icons.diff(), enabled=False
        )
        self.button_close = qtutils.close_button()

        self.diff_files = standard.TreeWidget()
        self.diff_files.headerItem().setText(0, N_('File Differences'))
        self.diff_files.setRootIsDecorated(False)
        self.diff = DiffTextEdit(context, self)
        self.diff.set_tabwidth(prefs.tabwidth(context))
        self.diff_splitter = qtutils.splitter(Qt.Horizontal, self.diff_files, self.diff)
        self.diff_splitter.setStretchFactor(1, 1)

        top_widget = QtWidgets.QWidget()
        top_widget.setLayout(
            qtutils.grid(
                defs.no_margin,
                defs.spacing,
                (self.left_combo, 0, 0, 1, 1),
                (self.left_list, 1, 0, 1, 1),
                (self.right_combo, 0, 1, 1, 1),
                (self.right_list, 1, 1, 1, 1),
            )
        )
        self.splitter = qtutils.splitter(Qt.Vertical, top_widget, self.diff_splitter)
        self.splitter.setStretchFactor(1, 1)

        button_layout = qtutils.hbox(
            defs.no_margin,
            defs.button_spacing,
            qtutils.STRETCH,
            self.button_close,
            self.button_compare,
        )
        self.setLayout(
            qtutils.vbox(defs.margin, defs.spacing, self.splitter, button_layout)
        )

        connect_button(self.button_close, self.accept)
        connect_button(self.button_compare, self.compare)

        self.diff_files.currentItemChanged.connect(self.update_diff)
        self.diff_files.itemDoubleClicked.connect(lambda _: self.compare())
        self.left_combo.currentIndexChanged.connect(
            lambda _: self.update_combo_boxes(left=True)
        )
        self.right_combo.currentIndexChanged.connect(
            lambda _: self.update_combo_boxes(left=False)
        )
        self.left_list.itemSelectionChanged.connect(self.update_diff_files)
        self.right_list.itemSelectionChanged.connect(self.update_diff_files)

        self.update_combo_boxes(left=True)
        self.update_combo_boxes(left=False)

        self.init_size(parent=parent, width=900, height=650)
        self.splitter.setSizes([200, 400])
        self.diff_splitter.setSizes([250, 650])

    def update_diff_files(self):
        """List changed files for the current pair of endpoints."""
        self.diff_arg = ()
        self.diff_files.clear()
        self.update_diff()

        left = self.selected_ref(self.left_list, self.left_combo)
        right = self.selected_ref(self.right_list, self.right_combo)
        if not left or not right:
            return

        # Preserve the worktree comparison direction regardless of sandbox position.
        paths = []
        if left != right:
            refs = [ref + '^{commit}' for ref in (left, right) if ref != self.SANDBOX]
            git = self.context.git
            status, revisions, error = git.rev_parse(*refs, _readonly=True)
            if status:
                self.diff.set_diff(error)
                return
            # Use the same commit IDs when listing files and previewing patches.
            self.diff_arg = tuple(revisions.splitlines())
            status, out, error = git.diff(
                *self.diff_arg,
                '--',
                name_status=True,
                find_renames=True,
                ignore_submodules='none',
                z=True,
                _readonly=True,
            )
            if status:
                self.diff.set_diff(error)
                return
            fields = iter(out.split('\0')[:-1])
            for change in fields:
                old_path = next(fields)
                if change.startswith(('R', 'C')):
                    paths.append((old_path, next(fields)))
                else:
                    paths.append((old_path,))

        items = [FileItem((), icons.diff())]
        icon = icons.file_code()
        items.extend(FileItem(entry, icon) for entry in paths)
        self.diff_files.addTopLevelItems(items)
        self.diff_files.setCurrentItem(items[0])

    def update_diff(self):
        """Preview the selected file or the full patch inside the dialog."""
        self._diff_request += 1
        request = self._diff_request
        item = self.diff_files.currentItem()
        self.button_compare.setEnabled(bool(item and item.paths))
        self.diff.setPlaceholderText('')
        self.diff.set_diff('')
        if item is None:
            return
        if not self.diff_arg or self.diff_files.topLevelItemCount() == 1:
            self.diff.setPlaceholderText(N_('No differences'))
            return

        self.diff.setPlaceholderText(N_('Loading...'))
        opts = gitcmds.common_diff_opts(self.context)
        for option in (
            'ignore_space_at_eol',
            'ignore_space_change',
            'ignore_all_space',
        ):
            opts.pop(option, None)
        opts['submodule'] = 'short'
        encoding = self.context.cfg.gui_encoding()
        if item.paths:
            encoding = self.context.cfg.file_encoding(item.paths[-1])
        task = qtutils.SimpleTask(
            self.context.git.diff,
            *self.diff_arg,
            '--',
            *self.pathspecs(item.paths),
            patch=True,
            find_renames=True,
            ignore_submodules='none',
            no_textconv=True,
            _encoding=encoding,
            **opts,
        )

        def show_diff(result):
            if request == self._diff_request:
                status, out, error = result
                self.diff.setPlaceholderText(N_('No differences'))
                self.diff.set_diff(error if status else out)

        self.context.runtask.start(task, result=show_diff)

    @staticmethod
    def pathspecs(paths):
        return [f':(top,literal){path}' for path in paths]

    def selected_ref(self, widget, combo):
        item = widget.currentItem()
        if not item or not item.isSelected():
            return None
        branch = item.text()
        if branch == self.BRANCH_POINT:
            return self.branch_point()
        if branch == self.SANDBOX:
            return branch
        if combo.currentIndex() == 0:
            return HEADS_PREFIX + branch
        return REMOTES_PREFIX + branch

    def branch_point(self):
        """Find where the current branch and its upstream diverged."""
        context = self.context
        branch = gitcmds.current_branch(context)
        tracked_branch = gitcmds.tracked_branch(context)
        if tracked_branch:
            return gitcmds.merge_base(context, branch, tracked_branch)
        remote_branch = f'origin/{branch}'
        for candidate in (remote_branch, 'origin/main', 'origin/master'):
            if candidate in self.remote_branches:
                return gitcmds.merge_base(context, branch, candidate)
        return 'HEAD'

    def update_combo_boxes(self, left=False):
        """Populate a branch list for its selected location."""
        combo, widget = (
            (self.left_combo, self.left_list)
            if left
            else (self.right_combo, self.right_list)
        )
        if combo.currentIndex() == 0:
            branches = [self.SANDBOX] + self.local_branches
        else:
            branches = [self.BRANCH_POINT] + self.remote_branches

        widget.clear()
        widget.addItems(branches)
        widget.setCurrentRow(0)

    def compare(self):
        """Open the selected file in the external diff tool."""
        item = self.diff_files.currentItem()
        if item and item.paths:
            left, *right = self.diff_arg
            difftool.difftool_launch(
                self.context,
                left=left,
                right=right[0] if right else None,
                paths=self.pathspecs(item.paths),
            )
