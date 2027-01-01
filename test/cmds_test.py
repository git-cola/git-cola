"""Test the cmds module"""
import os
import time
from unittest.mock import Mock
from unittest.mock import patch

from cola import cmds
from cola import git
from cola import gitcmds
from cola import version

from . import helper
from .helper import app_context

# Prevent unused imports lint errors.
assert app_context is not None


def test_Commit_strip_comments():
    """Ensure that commit messages are stripped of comments"""
    msg = 'subject\n\n#comment\nbody'
    expect = 'subject\n\nbody\n'
    actual = cmds.Commit.strip_comments(msg)
    assert expect == actual


def test_commit_strip_comments_unicode():
    """Ensure that unicode is preserved in stripped commit messages"""
    msg = chr(0x1234) + '\n\n#comment\nbody'
    expect = chr(0x1234) + '\n\nbody\n'
    actual = cmds.Commit.strip_comments(msg)
    assert expect == actual


def test_unix_path_win32():
    path = r'Z:\Program Files\git-cola\bin\git-dag'
    expect = '/Z/Program Files/git-cola/bin/git-dag'
    actual = cmds.unix_path(path, is_win32=True)
    assert expect == actual


def test_unix_path_network_win32():
    path = r'\\Z\Program Files\git-cola\bin\git-dag'
    expect = '//Z/Program Files/git-cola/bin/git-dag'
    actual = cmds.unix_path(path, is_win32=True)
    assert expect == actual


def test_unix_path_is_a_noop_on_sane_platforms():
    path = r'/:we/don\t/need/no/stinking/badgers!'
    expect = path
    actual = cmds.unix_path(path, is_win32=False)
    assert expect == actual


def test_context_edit_command():
    context = Mock()
    context.timestamp = time.time()
    model = context.model

    cmd = cmds.EditModel(context)
    cmd.new_diff_text = 'test_diff_text'
    cmd.new_diff_type = 'test_diff_type'
    cmd.new_mode = 'test_mode'
    cmd.new_filename = 'test_filename'
    cmd.do()

    model.set_diff_text.assert_called_once_with('test_diff_text')
    model.set_diff_type.assert_called_once_with('test_diff_type')
    model.set_mode.assert_called_once_with('test_mode')
    assert model.filename == 'test_filename'


@patch('cola.interaction.Interaction.confirm')
def test_submodule_add(confirm):
    # "git submodule" should not be called if the answer is "no"
    context = Mock()
    url = 'url'
    path = ''
    reference = ''
    branch = ''
    depth = 0
    cmd = cmds.SubmoduleAdd(context, url, path, branch, depth, reference)

    confirm.return_value = False
    cmd.do()
    assert not context.git.submodule.called

    expect = ['--', 'url']
    actual = cmd.get_args()
    assert expect == actual

    cmd.path = 'path'
    expect = ['--', 'url', 'path']
    actual = cmd.get_args()
    assert expect == actual

    cmd.reference = 'ref'
    expect = ['--reference', 'ref', '--', 'url', 'path']
    actual = cmd.get_args()
    assert expect == actual

    cmd.branch = 'branch'
    expect = ['--branch', 'branch', '--reference', 'ref', '--', 'url', 'path']
    actual = cmd.get_args()
    assert expect == actual

    cmd.reference = ''
    cmd.branch = ''
    cmd.depth = 1
    expect = ['--depth', '1', '--', 'url', 'path']
    actual = cmd.get_args()
    assert expect == actual

    # Run the command and assert that "git submodule" was called.
    confirm.return_value = True
    context.cfg.get = Mock(return_value=1)
    context.git.submodule.return_value = (0, '', '')
    cmd.do()
    context.git.submodule.assert_called_once_with('add', *expect)
    assert context.model.update_file_status.called
    assert context.model.update_submodules_list.called


@patch('cola.version.check_git')
@patch('cola.interaction.Interaction.confirm')
def test_submodule_update(confirm, check_git):
    context = Mock()
    path = 'sub/path'
    update_path_cmd = cmds.SubmoduleUpdate(context, path)
    update_all_cmd = cmds.SubmodulesUpdate(context)

    # Nothing is called when confirm() returns False.
    confirm.return_value = False

    update_path_cmd.do()
    assert not context.git.submodule.called

    update_all_cmd.do()
    assert not context.git.submodule.called

    # Confirm command execution.
    confirm.return_value = True

    # Test the old command-line arguments first
    check_git.return_value = False

    expect = ['update', '--', 'sub/path']
    actual = update_path_cmd.get_args()
    assert expect == actual

    context.model.update_file_status = Mock()
    context.cfg.get = Mock(return_value=1)
    context.git.submodule = Mock(return_value=(0, '', ''))
    update_path_cmd.do()
    context.git.submodule.assert_called_once_with(*expect)
    assert context.model.update_file_status.called

    expect = ['update']
    actual = update_all_cmd.get_args()
    assert expect == actual

    context.model.update_file_status = Mock()
    context.git.submodule = Mock(return_value=(0, '', ''))
    update_all_cmd.do()
    context.git.submodule.assert_called_once_with(*expect)
    assert context.model.update_file_status.called

    # Test the new command-line arguments (git v1.6.5+)
    check_git.return_value = True

    expect = ['update', '--recursive', '--', 'sub/path']
    actual = update_path_cmd.get_args()
    assert expect == actual

    context.model.update_file_status = Mock()
    context.git.submodule = Mock(return_value=(0, '', ''))
    update_path_cmd.do()
    context.git.submodule.assert_called_once_with(*expect)
    assert context.model.update_file_status.called

    expect = ['update', '--recursive']
    actual = update_all_cmd.get_args()
    assert expect == actual

    context.model.update_file_status = Mock()
    context.git.submodule = Mock(return_value=(0, '', ''))
    update_all_cmd.do()
    context.git.submodule.assert_called_once_with(*expect)
    assert context.model.update_file_status.called


@patch('cola.cmds.Interaction')
@patch('cola.cmds.prefs')
def test_undo_last_commit_confirms_action(prefs, interaction):
    """Test the behavior around confirmation of UndoLastCommit actions"""
    context = Mock()
    context.model = Mock()
    # First, test what happens when the commit is published and we say "yes".
    prefs.check_published_commits = Mock(return_value=True)
    context.model.is_commit_published = Mock(return_value=True)
    interaction.confirm = Mock(return_value=True)

    cmd = cmds.UndoLastCommit(context)
    assert cmd.confirm()
    context.model.is_commit_published.assert_called_once()
    interaction.confirm.assert_called_once()

    # Now, test what happens when we say "no".
    interaction.confirm = Mock(return_value=False)
    assert not cmd.confirm()
    interaction.confirm.assert_called_once()

    # Now check what happens when the commit is published but our preferences
    # say to not check for published commits.
    prefs.check_published_commits = Mock(return_value=False)
    context.model.is_commit_published = Mock(return_value=True)
    interaction.confirm = Mock(return_value=True)

    assert cmd.confirm()
    context.model.is_commit_published.assert_not_called()
    interaction.confirm.assert_called_once()

    # Lastly, check what when the commit is not published and we do check
    # for published commits.
    prefs.check_published_commits = Mock(return_value=True)
    context.model.is_commit_published = Mock(return_value=False)
    interaction.confirm = Mock(return_value=True)

    assert cmd.confirm()
    context.model.is_commit_published.assert_called_once()
    interaction.confirm.assert_called_once()


def test_stage_undo_restores_untracked_state(app_context):
    """Undoing a Stage on a new file returns it to untracked"""
    app_context.timestamp = time.time()
    model = app_context.model
    helper.touch('new_file.txt')
    model.update_status()
    assert 'new_file.txt' in model.untracked

    cmd = cmds.Stage(app_context, ['new_file.txt'])
    cmd.do()
    model.update_status()
    assert 'new_file.txt' in model.staged

    cmd.undo()
    model.update_status()
    assert 'new_file.txt' not in model.staged
    assert 'new_file.txt' in model.untracked


def test_unstage_undo_restores_staged_state(app_context):
    """Undoing an Unstage on a modified file returns it to staged"""
    app_context.timestamp = time.time()
    helper.commit_files()
    helper.write_file('A', 'change')
    helper.run_git('add', 'A')
    model = app_context.model
    model.update_status()
    assert 'A' in model.staged

    cmd = cmds.Unstage(app_context, ['A'])
    cmd.do()
    model.update_status()
    assert 'A' not in model.staged
    assert 'A' in model.modified

    cmd.undo()
    model.update_status()
    assert 'A' in model.staged


def test_set_upstream_branch_refreshes_the_model(app_context):
    """Changing the upstream updates the tracked branch and notifies observers"""
    helper.commit_files()
    helper.run_git('remote', 'add', 'origin', '.')
    helper.run_git('update-ref', git.REMOTES_PREFIX + 'origin/old', git.HEAD)
    helper.run_git('checkout', '-b', 'topic')
    helper.touch('upstream.txt')
    helper.run_git('add', 'upstream.txt')
    helper.run_git('commit', '-m', 'upstream change')
    helper.run_git('update-ref', git.REMOTES_PREFIX + 'origin/new', git.HEAD)
    helper.run_git('checkout', 'main')
    helper.run_git('branch', '--set-upstream-to=origin/old')

    model = app_context.model
    model.update_status()
    assert gitcmds.tracked_branch(app_context, 'main') == 'origin/old'
    assert model.upstream_changed == []

    tracked_branches = []
    model.updated.connect(
        lambda: tracked_branches.append(gitcmds.tracked_branch(app_context, 'main'))
    )
    cmds.SetUpstreamBranch(app_context, 'main', 'origin', 'new').do()

    assert tracked_branches == ['origin/new']
    assert model.upstream_changed == ['upstream.txt']


def test_open_repo_loads_prepared_commit_message(app_context):
    """Switching to a linked worktree loads that worktree's GIT_COLA_MSG"""
    app_context.timestamp = time.time()
    helper.commit_files()
    worktree = os.path.join(os.getcwd(), 'wt')
    helper.run_git('worktree', 'add', '--quiet', worktree, '-b', 'feature')
    helper.write_file(
        os.path.join(os.getcwd(), '.git', 'worktrees', 'wt', 'GIT_COLA_MSG'),
        'prepared\n',
    )
    model = app_context.model
    model.set_commitmsg('message for the old repository')

    cmds.OpenRepo(app_context, worktree).do()

    assert model.commitmsg == 'prepared\n'


def test_open_repo_preserves_edited_commit_message(app_context):
    """A message typed by hand survives switching repositories and back"""
    app_context.timestamp = time.time()
    helper.commit_files()
    worktree = os.path.join(os.getcwd(), 'wt')
    main_repo = os.getcwd()
    helper.run_git('worktree', 'add', '--quiet', worktree, '-b', 'feature')
    model = app_context.model
    model.set_commitmsg('typed by hand')

    cmds.OpenRepo(app_context, worktree).do()
    assert model.commitmsg != 'typed by hand'

    cmds.OpenRepo(app_context, main_repo).do()
    assert model.commitmsg == 'typed by hand\n'


def test_open_repo_reports_safe_directory_errors(app_context, monkeypatch):
    """Repositories rejected by safe.directory are reported, not ignored"""
    # This test stopped passing under github actions when ubuntu-latest switched
    # to ubuntu-24.04 circa October/November 2026.
    if os.environ.get('CI', ''):
        return
    app_context.timestamp = time.time()
    helper.commit_files()
    main_repo = os.getcwd()
    worktree = os.path.join(main_repo, 'wt')
    helper.run_git('worktree', 'add', '--quiet', worktree, '-b', 'feature')
    # Git's test suite uses this variable to simulate a repository that is owned
    # by another user.
    if not version.check_git(app_context, 'git-test-assume-different-owner'):
        return
    monkeypatch.setenv('GIT_TEST_ASSUME_DIFFERENT_OWNER', '1')

    with patch('cola.cmds.Interaction') as interaction:
        cmds.OpenRepo(app_context, worktree).do()

    interaction.critical.assert_called_once()
    details = interaction.critical.call_args.kwargs['details']
    assert 'dubious ownership' in details
    # We stay in the original repository.
    assert os.path.samefile(app_context.git.worktree(), main_repo)


def test_open_repo_reports_missing_repositories(app_context, tmp_path):
    """Paths that are not Git repositories are reported, not ignored"""
    app_context.timestamp = time.time()
    helper.commit_files()
    main_repo = os.getcwd()
    model = app_context.model
    # Stale errors from previous attempts must not be reported.
    model.error = 'stale error'

    with patch('cola.cmds.Interaction') as interaction:
        cmds.OpenRepo(app_context, str(tmp_path)).do()

    interaction.critical.assert_called_once()
    details = interaction.critical.call_args.kwargs['details']
    assert details != 'stale error'
    assert str(tmp_path) in details
    assert os.path.samefile(app_context.git.worktree(), main_repo)
