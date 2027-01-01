"""Tests DAG functionality"""
import os
from unittest.mock import Mock
from unittest.mock import patch

import pytest

from cola import git
from cola import utils
from cola.models import dag
from cola.widgets.dag import GitDAG
from cola.widgets.dag import GraphView
from cola.widgets.dag import _prepare_labels
from cola.widgets.dag import _refspec_cmdline
from cola.widgets.dag import git_dag

from .helper import app_context
from .helper import commit_files
from .helper import run_git

# Prevent unused imports lint errors.
assert app_context is not None


LOG_TEXT = """
23e7eab4ba2c94e3155f5d261c693ccac1342eb9^Af4fb8fd5baaa55d9b41faca79be289bb4407281e^A^ADavid Aguilar^AThu Dec 6 18:59:20 2007 -0800^Adavvid@gmail.com^AMerged diffdisplay into main
f4fb8fd5baaa55d9b41faca79be289bb4407281e^Ae3f5a2d0248de6197d6e0e63c901810b8a9af2f8^A^ADavid Aguilar^ATue Dec 4 03:14:56 2007 -0800^Adavvid@gmail.com^ASquashed commit of the following:
e3f5a2d0248de6197d6e0e63c901810b8a9af2f8^Afa5ad6c38be603e2ffd1f9b722a3a5c675f63de2^A^ADavid Aguilar^AMon Dec 3 02:36:06 2007 -0800^Adavvid@gmail.com^AMerged qlistwidgets into main.
103766573cd4e6799d3ee792bcd632b92cf7c6c0^Afa5ad6c38be603e2ffd1f9b722a3a5c675f63de2^A^ADavid Aguilar^ATue Dec 11 05:13:21 2007 -0800^Adavvid@gmail.com^AAdded TODO
fa5ad6c38be603e2ffd1f9b722a3a5c675f63de2^A1ba04ad185cf9f04c56c8482e9a73ef1bd35c695^A^ADavid Aguilar^AFri Nov 30 05:19:05 2007 -0800^Adavvid@gmail.com^AAvoid multiple signoffs
1ba04ad185cf9f04c56c8482e9a73ef1bd35c695^Aad454b189fe5785af397fd6067cf103268b6626e^A^ADavid Aguilar^AFri Nov 30 05:07:47 2007 -0800^Adavvid@gmail.com^Aupdated model/view/controller api
ad454b189fe5785af397fd6067cf103268b6626e^A^A (tag: refs/tags/v0.0)^ADavid Aguilar^AFri Nov 30 00:03:28 2007 -0800^Adavvid@gmail.com^Afirst cut of ugit
""".strip().replace(
    '^A', chr(0x01)
)
LOG_LINES = LOG_TEXT.split('\n')


class DAGTestData:
    """Test data provided by the dag_context fixture"""

    def __init__(self, app_context, head='HEAD', count=1000):
        self.context = app_context
        self.params = dag.DAG(head, count)
        self.reader = dag.RepoReader(app_context, self.params)


@pytest.fixture
def dag_context(app_context):
    """Provide DAGTestData for use by tests"""
    return DAGTestData(app_context)


@patch('cola.models.dag.core')
def test_repo_reader(core, dag_context):
    commit_files()
    dag_context.context.model.update_status()
    expect = len(LOG_LINES)
    actual = 0
    core.run_command.return_value = (0, LOG_TEXT, '')
    for idx, _ in enumerate(dag_context.reader.get()):
        actual += 1

    assert expect == actual


@patch('cola.models.dag.core')
def test_repo_reader_order(core, dag_context):
    commits = [
        'ad454b189fe5785af397fd6067cf103268b6626e',
        '1ba04ad185cf9f04c56c8482e9a73ef1bd35c695',
        'fa5ad6c38be603e2ffd1f9b722a3a5c675f63de2',
        '103766573cd4e6799d3ee792bcd632b92cf7c6c0',
        'e3f5a2d0248de6197d6e0e63c901810b8a9af2f8',
        'f4fb8fd5baaa55d9b41faca79be289bb4407281e',
        '23e7eab4ba2c94e3155f5d261c693ccac1342eb9',
    ]
    core.run_command.return_value = (0, LOG_TEXT, '')
    for idx, commit in enumerate(dag_context.reader.get()):
        assert commits[idx] == commit.oid


@patch('cola.models.dag.core')
def test_repo_reader_parents(core, dag_context):
    parents = [
        [],
        ['ad454b189fe5785af397fd6067cf103268b6626e'],
        ['1ba04ad185cf9f04c56c8482e9a73ef1bd35c695'],
        ['fa5ad6c38be603e2ffd1f9b722a3a5c675f63de2'],
        ['fa5ad6c38be603e2ffd1f9b722a3a5c675f63de2'],
        ['e3f5a2d0248de6197d6e0e63c901810b8a9af2f8'],
        ['f4fb8fd5baaa55d9b41faca79be289bb4407281e'],
    ]
    core.run_command.return_value = (0, LOG_TEXT, '')
    for idx, commit in enumerate(dag_context.reader.get()):
        assert parents[idx] == [p.oid for p in commit.parents]


@patch('cola.models.dag.core')
def test_repo_reader_contract(core, dag_context):
    commit_files()
    dag_context.context.model.update_status()
    core.exists.return_value = True
    core.run_command.return_value = (0, LOG_TEXT, '')

    for idx, _ in enumerate(dag_context.reader.get()):
        pass

    core.run_command.assert_called()
    call_args = core.run_command.call_args

    assert 'log.abbrevCommit=false' in call_args[0][0]
    assert 'log.showSignature=false' in call_args[0][0]


def test_prepare_labels_single_remote_no_condensing():
    refs = [git.REMOTES_PREFIX + 'origin/main']
    assert _prepare_labels(refs) == [
        (git.REMOTES_PREFIX + 'origin/main', 'origin/main', None),
    ]


def test_prepare_labels_two_remotes_same_branch():
    refs = [git.REMOTES_PREFIX + 'origin/main', git.REMOTES_PREFIX + 'myremote/main']
    assert _prepare_labels(refs) == [
        (git.REMOTES_PREFIX + 'myremote/main', 'myremote/main', 'myremote/\u2026'),
        (git.REMOTES_PREFIX + 'origin/main', 'origin/main', None),
    ]


def test_prepare_labels_three_remotes_same_branch():
    refs = [
        git.REMOTES_PREFIX + 'origin/main',
        git.REMOTES_PREFIX + 'open/main',
        git.REMOTES_PREFIX + 'myremote/main',
    ]
    assert _prepare_labels(refs) == [
        (git.REMOTES_PREFIX + 'myremote/main', 'myremote/main', 'myremote/\u2026'),
        (git.REMOTES_PREFIX + 'open/main', 'open/main', 'open/\u2026'),
        (git.REMOTES_PREFIX + 'origin/main', 'origin/main', None),
    ]


def test_prepare_labels_mixed_refs():
    refs = [
        'HEAD',
        git.REMOTES_PREFIX + 'origin/main',
        git.REMOTES_PREFIX + 'myremote/main',
        git.HEADS_PREFIX + 'main',
        git.TAGS_PREFIX + 'v1.0',
    ]
    assert _prepare_labels(refs) == [
        (git.TAGS_PREFIX + 'v1.0', 'v1.0', None),
        (git.REMOTES_PREFIX + 'myremote/main', 'myremote/main', 'myremote/\u2026'),
        (git.REMOTES_PREFIX + 'origin/main', 'origin/main', 'origin/\u2026'),
        (git.HEADS_PREFIX + 'main', 'main', None),
    ]


def test_prepare_labels_single_remote_with_local():
    refs = [git.REMOTES_PREFIX + 'origin/main', git.HEADS_PREFIX + 'main']
    assert _prepare_labels(refs) == [
        (git.REMOTES_PREFIX + 'origin/main', 'origin/main', 'origin/\u2026'),
        (git.HEADS_PREFIX + 'main', 'main', None),
    ]


def test_prepare_labels_different_branch_names_no_condensing():
    refs = [git.REMOTES_PREFIX + 'origin/main', git.REMOTES_PREFIX + 'origin/develop']
    assert _prepare_labels(refs) == [
        (git.REMOTES_PREFIX + 'origin/develop', 'origin/develop', None),
        (git.REMOTES_PREFIX + 'origin/main', 'origin/main', None),
    ]


def test_prepare_labels_multiple_groups():
    refs = [
        git.REMOTES_PREFIX + 'origin/main',
        git.REMOTES_PREFIX + 'myremote/main',
        git.REMOTES_PREFIX + 'origin/feat',
        git.REMOTES_PREFIX + 'myremote/feat',
    ]
    assert _prepare_labels(refs) == [
        (git.REMOTES_PREFIX + 'myremote/feat', 'myremote/feat', 'myremote/\u2026'),
        (git.REMOTES_PREFIX + 'origin/feat', 'origin/feat', None),
        (git.REMOTES_PREFIX + 'myremote/main', 'myremote/main', 'myremote/\u2026'),
        (git.REMOTES_PREFIX + 'origin/main', 'origin/main', None),
    ]


def test_prepare_labels_empty():
    assert _prepare_labels([]) == []


def test_prepare_labels_no_remotes():
    refs = ['HEAD', git.HEADS_PREFIX + 'main', git.TAGS_PREFIX + 'v1.0']
    assert _prepare_labels(refs) == [
        (git.TAGS_PREFIX + 'v1.0', 'v1.0', None),
        (git.HEADS_PREFIX + 'main', 'main', None),
    ]


def test_prepare_labels_two_groups_with_locals():
    refs = [
        git.REMOTES_PREFIX + 'origin/main',
        git.REMOTES_PREFIX + 'myremote/main',
        git.HEADS_PREFIX + 'main',
        git.REMOTES_PREFIX + 'origin/feat',
        git.HEADS_PREFIX + 'feat',
    ]
    assert _prepare_labels(refs) == [
        (git.REMOTES_PREFIX + 'origin/feat', 'origin/feat', 'origin/\u2026'),
        (git.HEADS_PREFIX + 'feat', 'feat', None),
        (git.REMOTES_PREFIX + 'myremote/main', 'myremote/main', 'myremote/\u2026'),
        (git.REMOTES_PREFIX + 'origin/main', 'origin/main', 'origin/\u2026'),
        (git.HEADS_PREFIX + 'main', 'main', None),
    ]


def _make_commit(oid, parents=None, generation=None):
    """Create a Commit node with linked parents and children for layout tests."""
    commit = dag.Commit(None, oid=oid)
    commit.parents = list(parents or [])
    for parent in commit.parents:
        parent.children.append(commit)
    if generation is None:
        if commit.parents:
            commit.generation = max(p.generation for p in commit.parents) + 1
        else:
            commit.generation = 1
    else:
        commit.generation = generation
    return commit


def _run_layout(commits):
    """Run GraphView.recompute_grid without constructing a QWidget."""
    view = GraphView.__new__(GraphView)
    view.commits = list(commits)
    view.x_off = GraphView.x_off
    view.recompute_grid()
    return view


def test_recompute_grid_keeps_side_branch_column_when_earlier_commit_merged():
    # main: m0 -> m1 -> m2 (merge earlier d0 from devel)
    # devel: m0 -> d0 -> d1 -> d2
    m0 = _make_commit('m0')
    m1 = _make_commit('m1', parents=[m0])
    d0 = _make_commit('d0', parents=[m0])
    d1 = _make_commit('d1', parents=[d0])
    d2 = _make_commit('d2', parents=[d1])
    m2 = _make_commit('m2', parents=[m1, d0])

    _run_layout([m0, d0, m1, d1, d2, m2])

    assert len({m0.column, m1.column, m2.column, d0.column, d1.column, d2.column}) == 2
    assert m1.column == m2.column
    assert d0.column == d1.column == d2.column
    assert m1.column != d0.column
    assert m0.column in (m1.column, d0.column)
    assert m2.row > max(m1.row, d0.row)


def test_recompute_grid_keeps_first_parent_column_when_shorter_branch_merges():
    # devel (d0) has lower generation than main's pre-merge commit (m2)
    m0 = _make_commit('m0')
    m1 = _make_commit('m1', parents=[m0])
    m2 = _make_commit('m2', parents=[m1])
    d0 = _make_commit('d0', parents=[m0])
    m3 = _make_commit('m3', parents=[m2, d0])

    _run_layout([m0, m1, m2, d0, m3])

    assert m0.column == m1.column == m2.column == m3.column == 0
    assert d0.column != m0.column
    assert m3.row > max(m2.row, d0.row)


def test_recompute_grid_handles_merge_when_first_parent_is_not_loaded():
    missing_main = _make_commit('missing_main', generation=1)
    d0 = _make_commit('d0', generation=1)
    merge_commit = _make_commit(
        'merge_commit', parents=[missing_main, d0], generation=2
    )

    _run_layout([d0, merge_commit])

    assert d0.column is not None
    assert merge_commit.column is not None
    assert merge_commit.row > d0.row


def test_recompute_grid_grows_branches_to_the_right_only():
    root = _make_commit('root')
    m1 = _make_commit('m1', parents=[root])
    b1 = _make_commit('b1', parents=[root])
    b2 = _make_commit('b2', parents=[root])
    b3 = _make_commit('b3', parents=[root])
    commits = [root, m1, b1, b2, b3]

    view = _run_layout(commits)

    # With GraphView.x_off < 0, rightward scene X corresponds to column <= 0.
    assert all(c.column * view.x_off >= 0 for c in commits)
    assert len({m1.column, b1.column, b2.column, b3.column}) == 4


def test_recompute_grid_keeps_spine_and_fans_long_branches_to_right_perimeter():
    # Multiple branches fork from m0 and merge back at different times.
    # The first-parent spine must stay on column 0 while the longer-lived
    # branch stays outside the shorter-lived branch on the right perimeter.
    m0 = _make_commit('m0')
    m1 = _make_commit('m1', parents=[m0])
    short_b = _make_commit('short_b', parents=[m0])
    long_b = _make_commit('long_b', parents=[m0])
    m2 = _make_commit('m2', parents=[m1, short_b])
    m3 = _make_commit('m3', parents=[m2])
    m4 = _make_commit('m4', parents=[m3, long_b])
    commits = [m0, long_b, short_b, m1, m2, m3, m4]

    view = _run_layout(commits)

    assert m0.column == m1.column == m2.column == m3.column == m4.column == 0
    assert short_b.column * view.x_off > 0
    assert long_b.column * view.x_off > short_b.column * view.x_off


def test_recompute_grid_reserves_column_until_merge_lands():
    # b0 branches off m0 and merges into m3; c0 branches off m1 before the merge.
    # b0's column must stay reserved until m3 is placed so c0 cannot reuse it
    # and collapse the edge from b0 to m3.
    m0 = _make_commit('m0')
    m1 = _make_commit('m1', parents=[m0])
    b0 = _make_commit('b0', parents=[m0])
    m2 = _make_commit('m2', parents=[m1])
    c0 = _make_commit('c0', parents=[m1])
    m3 = _make_commit('m3', parents=[m2, b0])
    commits = [m0, m1, b0, m2, c0, m3]

    view = _run_layout(commits)

    assert m0.column == m1.column == m2.column == m3.column == 0
    assert b0.column * view.x_off > 0
    assert c0.column * view.x_off > 0
    assert c0.column != b0.column


def test_alloc_cell_avoids_overlapping_branch_labels():
    m0 = _make_commit('m0')
    m1 = _make_commit('m1', parents=[m0])
    m1.refs = ['refs/heads/main']
    b0 = _make_commit('b0', parents=[m0])

    view = _run_layout([m0, m1, b0])

    assert m1.column * view.x_off < b0.column * view.x_off
    assert b0.row != m1.row


def test_edge_recompute_path_keeps_merge_line_on_branch_column():
    from cola.widgets.dag import Edge

    class _Point:
        def __init__(self, x, y):
            self._x = x
            self._y = y

        def x(self):
            return self._x

        def y(self):
            return self._y

    edge = Edge.__new__(Edge)
    # Right-hand branch (x=60, y=-40) merging back into spine (x=24, y=-200)
    edge.source = _Point(60.0, -40.0)
    edge.dest = _Point(24.0, -200.0)
    edge.path = None
    edge.path_valid = False
    edge.recompute_path()

    # Midpoint along the vertical rise (y=-120) must stay near source.x (60),
    # not collapse onto dest.x (24).
    mid = edge.path.pointAtPercent(0.5)
    assert mid.x() == 60.0
    assert edge.path_valid is True


BRANCH_NAMES = ['main', 'caf\u00e9', "it's", '--output=written', "'--output=written'"]


def _checkout_branch(context, name):
    commit_files()
    run_git('update-ref', 'refs/heads/' + name, 'HEAD')
    run_git('symbolic-ref', 'HEAD', 'refs/heads/' + name)
    context.model.update_status()
    assert context.model.currentbranch == name


@pytest.mark.parametrize('name', BRANCH_NAMES)
def test_git_dag_does_not_pass_branch_names_as_options(app_context, name):
    """Branches that look like Git options must not be parsed as options"""
    _checkout_branch(app_context, name)

    view = Mock()
    git_dag(app_context, existing_view=view, show=False)
    params = view.set_params.call_args[0][0]
    commits = list(dag.RepoReader(app_context, params).get())

    assert not os.path.exists('written')
    assert [commit.summary for commit in commits] == ['initial commit']


@pytest.mark.parametrize('name', BRANCH_NAMES)
def test_file_history_does_not_pass_branch_names_as_options(app_context, name):
    """The "Show History" action uses the current branch in the same way"""
    _checkout_branch(app_context, name)

    view = Mock(model=app_context.model, context=app_context)
    GitDAG.pathspec_selected(view, ['A', 'a file'])
    params = dag.DAG(view.revtext.setText.call_args[0][0], 1000)
    commits = list(dag.RepoReader(app_context, params).get())

    assert not os.path.exists('written')
    assert [commit.summary for commit in commits] == ['initial commit']


@pytest.mark.parametrize(
    'name,ref',
    [
        ('main', 'main'),
        ("it's", "it's"),
        ('5"', '5"'),
        ('--output=written', 'refs/heads/--output=written'),
        ("'--output=written'", "'--output=written'"),
    ],
)
def test_file_history_arguments(app_context, name, ref):
    view = Mock(context=app_context)
    view.model.currentbranch = name
    paths = ['A', 'a file', "rock'n'roll"]
    GitDAG.pathspec_selected(view, paths)
    text = view.revtext.setText.call_args[0][0]
    if name.startswith('-'):
        assert utils.shell_split(text) == ['--end-of-options', name, '--', *paths]
    else:
        assert utils.shell_split(text) == [name, '--', *paths]


def test_file_history_without_a_branch():
    view = Mock()
    view.model.currentbranch = ''
    GitDAG.pathspec_selected(view, ['a file'])
    text = view.revtext.setText.call_args[0][0]
    assert utils.shell_split(text) == ['--', 'a file']


def test_normal_branch_names_are_not_changed(app_context):
    for name in ('main', 'topic/one', 'cat-cafe'):
        assert _refspec_cmdline(app_context, name) == name
