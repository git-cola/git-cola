"""Provides the main() routine and ColaApplication"""
from __future__ import annotations
import argparse
import os
import random
import signal
import sys
import time
from collections.abc import Callable
from functools import partial
from typing import TYPE_CHECKING
from typing import Any

from . import winruntime

# Must run before Qt is imported. Otherwise the native file dialogs can crash.
if sys.platform == 'win32':
    winruntime.preload_msvc_runtime()

try:
    from qtpy import QtCore
except ImportError as error:
    sys.stderr.write(
        f"""
Your Python environment does not have qtpy and PyQt (or PySide).
The following error was encountered when importing "qtpy":

    ImportError: {error}

Install qtpy and PyQt (or PySide) into your Python environment.
On a Debian/Ubuntu system you can install these modules using apt:

    sudo apt install python3-pyqt5 python3-pyqt5.qtwebengine python3-qtpy

"""
    )
    sys.exit(1)  # core.EXIT_FAILURE

from qtpy import QtGui
from qtpy import QtWidgets
from qtpy.QtCore import Qt
from qtpy.QtCore import Signal

try:
    # Qt 5.12 / PyQt 5.13 is unable to use QtWebEngineWidgets unless it is
    # imported before QApplication is constructed.
    from qtpy import QtWebEngineWidgets  # noqa
except ImportError:
    # QtWebEngineWidgets / QtWebKit is not available -- no big deal.
    pass

# Import cola modules
from . import cmd
from . import cmds
from . import core
from . import fsmonitor
from . import git
from . import gitcfg
from . import guicmds
from . import hidpi
from . import i18n
from . import icons
from . import operations
from . import operations_local
from . import operations_remote
from . import qtcompat
from . import qtutils
from . import resources
from . import themes
from . import utils
from . import version
from .i18n import N_
from .interaction import Interaction
from .models import main
from .models import selection
from .settings import Session
from .settings import Settings
from .widgets import cfgactions
from .widgets import standard
from .widgets import startup

if TYPE_CHECKING:
    from . import server
    from .types import TextType
    from .types import ViewType


def setup_environment(app_name) -> operations.IOperations:
    """Set environment variables to control git's behavior"""
    ops = operations_local.LocalOperations()

    # Allow Ctrl-C to exit
    random.seed(hash(time.time()))
    signal.signal(signal.SIGINT, signal.SIG_DFL)

    # Session management wants an absolute path when restarting
    sys.argv[0] = sys_argv0 = os.path.abspath(sys.argv[0])
    app_env_variable = app_name.upper().replace(' ', '_')
    core.setenv(ops, app_env_variable, sys_argv0)

    # Spoof an X11 display for SSH
    os.environ.setdefault('DISPLAY', ':0')

    if not core.getenv('SHELL', ''):
        for shell in ('/bin/zsh', '/bin/bash', '/bin/sh'):
            if os.path.exists(shell):
                core.setenv(ops, 'SHELL', shell)
                break

    # Setup the path so that git finds us when we run 'git cola'
    path_entries = core.getenv('PATH', '').split(os.pathsep)
    bindir = core.decode(os.path.dirname(sys_argv0))
    path_entries.append(bindir)
    path = os.pathsep.join(path_entries)
    core.setenv(ops, 'PATH', path)

    # Prevent Windows from executing `git.exe` from the repository cwd.
    if core.IS_WIN32:
        core.setenv(ops, 'NoDefaultCurrentDirectoryInExePath', '1')

    # We don't ever want a pager
    core.setenv(ops, 'GIT_PAGER', '')

    # Setup the openssh askpass credentials helper.
    askpass = _get_askpass(ops)
    core.setenv(ops, 'GIT_ASKPASS', askpass)
    core.setenv(ops, 'SSH_ASKPASS', askpass)

    # Avoid taking optional locks for read-only operations.
    # We assume that proper state-modifying operations continue to take locks.
    core.setenv(ops, 'GIT_OPTIONAL_LOCKS', '0')

    # --- >8 --- >8 ---
    # Git v1.7.10 Release Notes
    # =========================
    #
    # Compatibility Notes
    # -------------------
    #
    #  * From this release on, the "git merge" command in an interactive
    #   session will start an editor when it automatically resolves the
    #   merge for the user to explain the resulting commit, just like the
    #   "git commit" command does when it wasn't given a commit message.
    #
    #   If you have a script that runs "git merge" and keeps its standard
    #   input and output attached to the user's terminal, and if you do not
    #   want the user to explain the resulting merge commits, you can
    #   export GIT_MERGE_AUTOEDIT environment variable set to "no", like
    #   this:
    #
    #        #!/bin/sh
    #        GIT_MERGE_AUTOEDIT=no
    #        export GIT_MERGE_AUTOEDIT
    #
    #   to disable this behavior (if you want your users to explain their
    #   merge commits, you do not have to do anything).  Alternatively, you
    #   can give the "--no-edit" option to individual invocations of the
    #   "git merge" command if you know everybody who uses your script has
    #   Git v1.7.8 or newer.
    # --- >8 --- >8 ---
    # Longer-term: Use `git merge --no-commit` so that we always
    # have a chance to explain our merges.
    core.setenv(ops, 'GIT_MERGE_AUTOEDIT', 'no')

    return ops


def _get_askpass(ops: operations.IOperations) -> TextType:
    """Get a default askpass program appropriate for the current environment"""
    git_askpass = core.getenv('GIT_ASKPASS')
    ssh_askpass = core.getenv('SSH_ASKPASS')
    if git_askpass:
        return git_askpass
    if ssh_askpass:
        return ssh_askpass
    if sys.platform == 'darwin':
        return resources.package_command('ssh-askpass-darwin')

    kde_askpass = core.find_executable('ksshaskpass')
    gnome_askpass = core.find_executable('gnome-ssh-askpass')
    if gnome_askpass is None:
        gnome_askpass = '/usr/lib/openssh/gnome-ssh-askpass'

    desktop_session = os.environ.get('DESKTOP_SESSION', 'unknown')
    if desktop_session == 'gnome':
        order = (gnome_askpass, kde_askpass)
    else:
        order = (kde_askpass, gnome_askpass)

    for askpass in order:
        if askpass and ops.exists(askpass):
            return askpass

    return resources.package_command('ssh-askpass')


def get_icon_themes(context: ApplicationContext) -> list[str]:
    """Return the default icon theme names"""
    result = []

    icon_themes_env = core.getenv('GIT_COLA_ICON_THEME')
    if icon_themes_env:
        result.extend([x for x in icon_themes_env.split(':') if x])

    icon_themes_cfg = list(reversed(context.cfg.get_all('cola.icontheme')))
    if not icon_themes_cfg or icon_themes_cfg[0] == 'default':
        result.append(detect_system_theme())

    if icon_themes_cfg:
        result.extend(icon_themes_cfg)

    return result


def set_application_name(app_name) -> None:
    """Tell Qt and Cocoa the user-visible application name.

    Without this, a non-bundled launch on macOS (running ``git-cola`` via the
    system ``python3``) shows ``python3`` in the menu bar, the Apple menu
    "Hide" / "Quit" items, and in the dock, because Cocoa derives all of
    those from the executable name.

    Cocoa reads three different sources for the user-visible app name and
    they have to be patched in lock-step:

    * Qt menus: ``QCoreApplication.applicationName``
    * macOS menu bar (title slot, Hide/Quit items): the ``CFBundleName`` key
      of ``[[NSBundle mainBundle] infoDictionary]``, which Qt's Cocoa plugin
      reads when it builds the menu.
    * Dock tile / ``NSRunningApplication.localizedName``: the Cocoa process
      name, set via ``-[NSProcessInfo setProcessName:]``.

    Must run before ``QApplication`` is constructed as Qt snapshots the bundle
    dictionary the first time it builds the Cocoa menu.

    References:

    - https://doc.qt.io/qt-6/qcoreapplication.html
    - https://developer.apple.com/documentation/bundleresources/information-property-list/cfbundlename
    - https://developer.apple.com/documentation/foundation/processinfo/processname
    """
    QtCore.QCoreApplication.setApplicationName(app_name)
    if not core.IS_DARWIN:
        return
    try:
        # PyObjC is a declared darwin dep but stays optional at import-time.
        from AppKit import NSBundle
        from AppKit import NSProcessInfo
    except ImportError:
        return
    try:
        # Inject CFBundleName / CFBundleDisplayName into the main bundle's
        # info dictionary. For a non-bundled launch the dictionary may be
        # nil; replace it via the private _infoDictionary ivar fallback only
        # if the public mutator is unavailable.
        bundle = NSBundle.mainBundle()
        info = bundle.localizedInfoDictionary() or bundle.infoDictionary()
        if info is not None:
            # NSBundle's info dict is an NSMutableDictionary in practice;
            # setObject_forKey_ works even when the public API claims it is
            # read-only.
            info.setObject_forKey_(app_name, 'CFBundleName')
            info.setObject_forKey_(app_name, 'CFBundleDisplayName')
        NSProcessInfo.processInfo().setProcessName_(app_name)
    except Exception:  # noqa: BLE001 -- never let cosmetic naming crash startup
        pass


# style note: we use camelCase here since we're masquerading a Qt class
class ColaApplication:
    """The main cola application

    ColaApplication handles i18n of user-visible data
    """

    def __init__(
        self,
        context: ApplicationContext,
        argv: list[str],
        locale: None = None,
        icon_themes: list[Any] | None = None,
        gui_theme: None = None,
    ) -> None:
        set_application_name(context.app_name)
        cfgactions.install()
        i18n.install(locale)
        qtcompat.install()
        guicmds.install()
        standard.install()

        self.context = context
        self.theme: themes.Theme | None = None
        self._install_hidpi_config()
        self._app = ColaQApplication(context, list(argv))
        icons.install(icon_themes or get_icon_themes(context))
        # Icons must be installed before setting icons.
        self._app.setWindowIcon(icons.cola())
        self._app.setDesktopFileName('git-cola')
        self._install_style(gui_theme)

    def _install_style(self, theme_str: None) -> None:
        """Generate and apply a stylesheet to the app"""
        if theme_str is None:
            theme_str = self.context.cfg.get('cola.theme', default='default')
        theme = themes.find_theme(theme_str)
        self.theme = theme

        bold_fonts = self.context.cfg.get('cola.boldfonts', default=False)
        theme_stylesheet = theme.build_style_sheet(self._app.palette(), bold_fonts)
        self._app.setStyleSheet(theme_stylesheet)

        is_macos_theme = theme_str.startswith('macos-')
        if is_macos_theme:
            themes.apply_platform_theme(theme_str)
        elif theme_str != 'default':
            self._app.setPalette(theme.build_palette(self._app.palette()))

    def refresh_system_appearance(self) -> None:
        """Rebuild styles that follow the system palette."""
        theme_str = self.context.cfg.get('cola.theme', default='default')
        if theme_str != 'default':
            return

        self._install_style(None)

    def _install_hidpi_config(self) -> None:
        """Sets QT HiDPI scaling (requires Qt 5.6)"""
        value = self.context.cfg.get('cola.hidpi', default=hidpi.Option.AUTO)
        hidpi.apply_choice(value)

    def activeWindow(self) -> QtWidgets | None:
        """QApplication::activeWindow() pass-through"""
        return self._app.activeWindow()

    def palette(self) -> QtGui.QPalette:
        """QApplication::palette() pass-through"""
        return self._app.palette()

    def start(self) -> int:
        """Wrap exec_() and start the application"""
        # Defer connection so that local cola.inotify is honored
        context = self.context
        monitor = context.fsmonitor
        monitor.files_changed.connect(
            cmds.run(cmds.Refresh, context), type=Qt.QueuedConnection
        )
        monitor.config_changed.connect(
            cmds.run(cmds.RefreshConfig, context), type=Qt.QueuedConnection
        )
        # Start the filesystem monitor thread
        monitor.start()
        return self._app.exec_()

    def stop(self) -> None:
        """Finalize the application"""
        self.context.fsmonitor.stop()
        # Workaround QTBUG-52988 by deleting the app manually to prevent a
        # crash during app shutdown.
        # https://bugreports.qt.io/browse/QTBUG-52988
        try:
            del self._app
        except (AttributeError, RuntimeError):
            pass
        self._app = None

    def exit(self, status) -> None:
        """QApplication::exit(status) pass-through"""
        return self._app.exit(status)


class ColaQApplication(QtWidgets.QApplication):
    """QApplication implementation for handling custom events"""

    def __init__(self, context: ApplicationContext, argv: list[str]) -> None:
        super().__init__(argv)
        self.context = context
        # Make icons sharp in HiDPI screen
        if hasattr(Qt, 'AA_UseHighDpiPixmaps'):
            self.setAttribute(Qt.AA_UseHighDpiPixmaps, True)

    def event(self, event: QtCore.QEvent) -> bool:
        """Respond to focus events for the cola.refreshonfocus feature"""
        event_type = event.type()
        if (
            hasattr(QtCore.QEvent, 'ApplicationPaletteChange')
            and event_type == QtCore.QEvent.ApplicationPaletteChange
        ):
            cola_app = getattr(self.context, 'app', None)
            if cola_app:
                QtCore.QTimer.singleShot(0, cola_app.refresh_system_appearance)

        elif event_type == QtCore.QEvent.ApplicationActivate:
            context = self.context
            if context:
                cfg = context.cfg
                if context.git.is_valid() and cfg.get(
                    'cola.refreshonfocus', default=False
                ):
                    cmds.do(cmds.Refresh, context)
        return super().event(event)

    def commitData(self, session_mgr) -> None:
        """Save session data"""
        if not self.context or not self.context.view:
            return
        view = self.context.view
        if not hasattr(view, 'save_state'):
            return
        sid = session_mgr.sessionId()
        skey = session_mgr.sessionKey()
        session_id = f'{sid}_{skey}'
        session = Session(session_id, repo=self.context.ops.getcwd())
        session.update()
        view.save_state(settings=session)


def process_args(
    ops: operations.IOperations,
    args: argparse.Namespace,
    setup_repo: bool = False,
) -> None:
    """Process and verify command-line arguments"""
    if args.version:
        # Accept 'git cola --version' or 'git cola version'
        version.print_version()
        sys.exit(core.EXIT_SUCCESS)

    # Handle session management
    restore_session(ops, args)

    # Initialize args.repo. If a repository was specified as a
    # positional argument then we will use that value.
    # If unspecified, the current directory is used.
    if (
        setup_repo
        and not args.repo
        and args.args
        and git.is_git_repository(ops, args.args[0])
    ):
        args.repo = args.args.pop(0)
    if not args.repo:
        args.repo = ops.getcwd()

    # Bail out if --repo does not exist.  A path to a file is allowed so that
    # Windows shell integration can open the repository containing a file.
    repo: TextType = core.decode(args.repo)
    repo = repo.removeprefix('file:')
    repo = ops.realpath(repo)
    is_file = ops.isfile(repo)
    if not ops.isdir(repo) and not is_file:
        errmsg = (
            N_(
                'fatal: "%s" is not a directory.  '
                'Please specify a correct --repo <path>.'
            )
            % repo
        )
        ops.print_stderr(errmsg)
        sys.exit(core.EXIT_USAGE)

    if is_file:
        set_path_filter(args, repo)


def set_path_filter(args: argparse.Namespace, path: TextType) -> None:
    """Use a selected file as the initial path filter"""
    if core.IS_WIN32:
        # Git pathspecs use forward slashes, not Windows backslashes.
        path = path.replace('\\', '/')

    status_filter = getattr(args, 'status_filter', None)
    if status_filter is not None and not status_filter:
        args.status_filter = path

    # The DAG commands use "args" as their git-log arguments.
    if hasattr(args, 'args') and isinstance(args.args, list):
        if core.IS_WIN32:
            args.args = [
                value.replace('\\', '/')
                for value in args.args
                if not value.startswith('-')
            ]
        args.args.insert(0, path)


def restore_session(ops: operations.IOperations, args: argparse.Namespace) -> None:
    """Load a session based on the window-manager provided arguments"""
    # args.settings is provided when restoring from a session.
    args.settings = None
    if args.session is None:
        return
    session = Session(args.session, ops)
    if session.load():
        args.settings = session
        args.repo = session.repo


def application_init(
    args: argparse.Namespace,
    socket: server.SocketClient | None = None,
    update: bool = False,
    app_name: str = 'Git Cola',
    setup_worktree: bool = True,
    setup_repo: bool = False,
) -> ApplicationContext:
    """Parses the command-line arguments and starts git-cola"""
    local_ops = setup_environment(app_name)
    if socket:
        ops: operations.IOperations = operations.RemoteOperations(socket)
    else:
        ops = local_ops
    process_args(ops, args, setup_repo=setup_repo)

    # Ensure that we're working in a valid git repository.
    # If not, try to find one.  When found, chdir there.
    context = new_context(ops, args, app_name=app_name)
    enforce_single_instance(context)

    timer = context.timer
    timer.start('init')

    if setup_worktree:
        new_worktree(context, args.repo, args.prompt)
        if update:
            context.model.update_status()

    timer.stop('init')
    if args.perf:
        timer.display('init')
    return context


def new_context(
    ops: operations.IOperations,
    args: argparse.Namespace,
    app_name: str = 'Git Cola',
) -> ApplicationContext:
    """Create top-level ApplicationContext objects"""
    context = ApplicationContext(args)
    context.timestamp = time.time()
    context.settings = args.settings or Settings.read()
    context.ops = ops
    context.git = git.create(context.ops)
    context.cfg = gitcfg.create(context)
    context.fsmonitor = fsmonitor.create(context)
    context.selection = selection.create()
    context.model = main.create(context)
    context.app_name = app_name
    context.app = new_application(context, args)
    context.timer = Timer()

    return context


def create_context() -> ApplicationContext:
    """Create a one-off context from the current directory"""
    ops = operations_local.LocalOperations()
    args = null_args(ops)
    return new_context(ops, args)  # type: ignore[arg-type]


def enforce_single_instance(context: ApplicationContext) -> None:
    """Ensure that only a single instance of the application is running"""
    if not context.args.single_instance:
        return
    window_id = context.app_name.replace(' ', '-')
    semaphore = QtCore.QSystemSemaphore(window_id, 1)
    semaphore.acquire()  # Prevent other instances from interacting with shared memory.

    # We want to prevent the same instance from launching from the same directory.
    # This is not foolproof, as users can still change repositories while the app
    # is running, but this at least provides a workflow where users can launch
    # the app from within their repository and we will prevent multiple instances
    # from being launched from within that same repository.
    shared_mem_id = window_id + '-'
    current_dir_hash = utils.sha256hex(context.ops.getcwd())
    # Shared memory IDs can be max 30 characters on macOS.
    remaining_bytes = 30 - len(shared_mem_id)
    shared_mem_id += current_dir_hash[:-remaining_bytes]

    # Shared memory may is not freed when the application terminates abnormally on
    # Linux/UNIX so we workaround that by detaching here.
    if not core.IS_WIN32:
        fix_shared_mem = QtCore.QSharedMemory(shared_mem_id)
        if fix_shared_mem.attach():
            fix_shared_mem.detach()

    # If the shared memory segment can be attached then we are already running.
    context.shared_memory = QtCore.QSharedMemory(shared_mem_id)
    if context.shared_memory.attach():
        is_running = True
    else:
        # Create a one-byte shared memory segment.
        context.shared_memory.create(1)
        is_running = False

    semaphore.release()

    if is_running:
        format_vars = {
            'app_name': context.app_name,
            'dirname': context.ops.getcwd(),
        }
        QtWidgets.QMessageBox.warning(
            None,
            N_('%(app_name)s is already running') % format_vars,
            N_('%(app_name)s is already running in %(dirname)s (--single-instance).')
            % format_vars,
        )
        sys.exit(core.EXIT_FAILURE)


def application_run(
    context: ApplicationContext,
    view: ViewType,
    start: Callable | None = None,
    stop: Callable | None = None,
) -> int:
    """Run the application main loop"""
    initialize_view(context, view)
    # Startup callbacks
    if start:
        start(context, view)
    # Start the event loop
    result = context.app.start()
    # Finish
    if stop:
        stop(context, view)
    context.app.stop()

    return result


def initialize_view(context: ApplicationContext, view: ViewType) -> None:
    """Register the main widget and display it"""
    context.set_view(view)
    view.show()
    if sys.platform == 'darwin':
        view.raise_()


def application_start(context, view) -> int:
    """Show the GUI and start the main event loop"""
    # Store the view for session management
    return application_run(context, view, start=default_start, stop=default_stop)


def default_start(context: ApplicationContext, _view: ViewType) -> None:
    """Scan for the first time"""
    QtCore.QTimer.singleShot(0, startup_message)
    QtCore.QTimer.singleShot(0, lambda: async_update(context))


def default_stop(_context: ApplicationContext, _view: ViewType) -> None:
    """All done, cleanup"""
    QtCore.QThreadPool.globalInstance().waitForDone()


def add_common_arguments(parser: argparse.ArgumentParser) -> None:
    """Add command arguments to the ArgumentParser"""
    # We also accept 'git cola version'
    parser.add_argument(
        '--version', default=False, action='store_true', help='print version number'
    )

    # Specifies a git repository to open
    parser.add_argument(
        '-r',
        '--repo',
        metavar='<repo>',
        help='open the specified git repository',
    )

    # Specifies that we should prompt for a repository at startup
    parser.add_argument(
        '--prompt', action='store_true', default=False, help='prompt for a repository'
    )

    # Specify the icon theme
    parser.add_argument(
        '--icon-theme',
        metavar='<theme>',
        dest='icon_themes',
        action='append',
        default=[],
        help='specify an icon theme (name or directory)',
    )

    # Resume an X Session Management session
    parser.add_argument(
        '-session', metavar='<session>', default=None, help=argparse.SUPPRESS
    )

    # Enable timing information
    parser.add_argument(
        '--perf', action='store_true', default=False, help=argparse.SUPPRESS
    )

    # Specify the GUI theme
    parser.add_argument(
        '--theme', metavar='<name>', default=None, help='specify a GUI theme name'
    )

    # Allow only a single instance
    parser.add_argument(
        '-S',
        '--single-instance',
        action='store_true',
        help='only allow a single instance to be running',
    )


def new_application(
    context: ApplicationContext, args: argparse.Namespace
) -> ColaApplication:
    """Create a new ColaApplication"""
    return ColaApplication(
        context, sys.argv, icon_themes=args.icon_themes, gui_theme=args.theme
    )


def new_worktree(context: ApplicationContext, repo: str, prompt: bool) -> None:
    """Find a Git repository, or prompt for one when not found"""
    model = context.model
    cfg = context.cfg
    parent = qtutils.active_window()
    valid = False

    if not prompt:
        valid = model.set_worktree(repo)
        if not valid:
            # We are not currently in a git repository so we need to find one.
            # Before prompting the user for a repository, check if they've
            # configured a default repository and attempt to use it.
            default_repo = cfg.get('cola.defaultrepo')
            if default_repo:
                valid = model.set_worktree(default_repo)

    while not valid:
        # If we've gotten into this loop then that means that neither the
        # current directory nor the default repository were available.
        # Prompt the user for a repository.
        startup_dlg = startup.StartupDialog(context, parent)
        gitdir = startup_dlg.find_git_repo()
        if not gitdir:
            sys.exit(core.EXIT_NOINPUT)

        if not context.ops.exists(os.path.join(gitdir, '.git')):
            offer_to_create_repo(context, gitdir)
            valid = model.set_worktree(gitdir)
            continue

        valid = model.set_worktree(gitdir)
        if not valid:
            err = model.error
            standard.critical(
                N_('Error Opening Repository'),
                message=N_(f'Could not open {gitdir}.'),
                details=err,
            )


def offer_to_create_repo(context, gitdir) -> None:
    """Offer to create a new repo"""
    title = N_('Repository Not Found')
    text = N_('%s is not a Git repository.') % gitdir
    informative_text = N_('Create a new repository at that location?')
    if standard.confirm(title, text, informative_text, N_('Create')):
        status, out, err = context.git.init(gitdir)
        title = N_('Error Creating Repository')
        if status != 0:
            Interaction.command_error(title, 'git init', status, out, err)


def async_update(context: ApplicationContext) -> None:
    """Update the model in the background

    git-cola should startup as quickly as possible.
    """
    update_index = context.cfg.get('cola.updateindex', True)
    update_status = partial(context.model.update_status, update_index=update_index)
    task = qtutils.SimpleTask(update_status)
    context.runtask.start(task)


def startup_message() -> None:
    """Print debug startup messages"""
    trace = git.GIT_COLA_TRACE
    if trace in ('2', 'trace'):
        msg1 = 'info: debug level 2: trace mode enabled'
        msg2 = 'info: set GIT_COLA_TRACE=1 for less-verbose output'
        Interaction.log(msg1)
        Interaction.log(msg2)
    elif trace:
        msg1 = 'info: debug level 1'
        msg2 = 'info: set GIT_COLA_TRACE=2 for trace mode'
        Interaction.log(msg1)
        Interaction.log(msg2)


def initialize(socket: server.SocketClient | None = None) -> str:
    """System-level initialization"""
    # We support ~/.config/git-cola/git-bindir on Windows for configuring
    # a custom location for finding the "git" executable.
    if socket:
        ops: operations.IOperations = operations_remote.RemoteOperations(socket)
    else:
        ops: operations.IOperations = operations_local.LocalOperations()

    git_path = find_git(ops)
    if git_path:
        prepend_path(ops, git_path)

    # The current directory may have been deleted while we are still
    # in that directory.  We rectify this situation by walking up the
    # directory tree and retrying.
    #
    # This is needed because  because Python throws exceptions in lots of
    # stdlib functions when in this situation, e.g. ops.abspath() and
    # os.path.realpath(), so it's simpler to mitigate the damage by changing
    # the current directory to one that actually exists.
    while True:
        try:
            return ops.getcwd()
        except OSError:
            ops.chdir('..')


class Timer:
    """Simple performance timer"""

    def __init__(self) -> None:
        self._data = {}

    def start(self, key: str) -> None:
        """Start a timer"""
        now = time.time()
        self._data[key] = [now, now]

    def stop(self, key: str) -> float:
        """Stop a timer and return its elapsed time"""
        entry = self._data[key]
        entry[1] = time.time()
        return self.elapsed(key)

    def elapsed(self, key: str) -> float:
        """Return the elapsed time for a timer"""
        entry = self._data[key]
        return entry[1] - entry[0]

    def display(self, key) -> None:
        """Display a timer"""
        elapsed = self.elapsed(key)
        sys.stdout.write(f'{key}: {elapsed:.5f}s\n')


class NullArgs:
    """Stub arguments for interactive API use"""

    def __init__(self, ops: operations.IOperations) -> None:
        self.icon_themes = []
        self.perf = False
        self.prompt = False
        self.repo = ops.getcwd()
        self.session = None
        self.settings = None
        self.theme = None
        self.version = False


def null_args(ops: operations.IOperations) -> NullArgs:
    """Create a new instance of application arguments"""
    return NullArgs(ops)


class ApplicationContext:
    """Context for performing operations on Git and related data models"""

    def __init__(self, args: argparse.Namespace) -> None:
        self.ops: operations.IOperations = None
        self.args = args
        self.app: ColaApplication | None = None  # ColaApplication
        self.shared_memory = None  # QSharedMemory
        self.command_bus = cmd.CommandBus()
        self.git: git.Git | None = None
        self.cfg: gitcfg.GitConfig | None = None
        self.model: main.MainModel | None = None
        self.notifier = Notifier(self)
        self.timer: Timer | None = None  # Timer
        self.runtask: qtutils.RunTask | None = None
        self.settings: Settings | None = None
        self.selection: selection.SelectionModel | None = None
        self.fsmonitor: fsmonitor.Monitor | None = None
        self.view: ViewType | None = None  # QWidget
        self.browser_windows = []  # list of browse.Browser

    def set_view(self, view: ViewType) -> None:
        """Initialize view-specific members"""
        self.view = view
        self.notifier.setParent(view)
        self.command_bus.setParent(view)
        self.runtask = qtutils.RunTask(parent=view)
        self.notifier.command.connect(self._command, Qt.QueuedConnection)
        self.notifier.critical.connect(self._critical, Qt.QueuedConnection)
        self.notifier.information.connect(self._information, Qt.QueuedConnection)
        self.notifier.log.connect(self._log, Qt.QueuedConnection)

    def reset_view(self, view: ViewType) -> None:
        """Reparent the context under a new top-level widget"""
        # This is used when the DAG is left open after the main window is closed.
        self.view = view
        self.notifier.setParent(view)
        self.command_bus.setParent(view)
        self.runtask.setParent(view)

    def _command(self, title, cmd, status, out, err) -> None:
        Interaction.command(title, cmd, status, out, err)

    def _critical(self, title, kwargs) -> None:
        Interaction.critical(title, **kwargs)

    def _information(self, title, kwargs) -> None:
        Interaction.information(title, **kwargs)

    def _log(self, message) -> None:
        Interaction.log(message)


class Notifier(QtCore.QObject):
    """Message bus for generic one-off notifications"""

    command = Signal(str, str, int, str, str)
    critical = Signal(object, object)
    information = Signal(object, object)
    log = Signal(object)
    message = Signal(object)

    def __init__(self, context: ApplicationContext, parent: None = None) -> None:
        super().__init__(parent)
        self.context = context

    def notify(self, message) -> None:
        """Send messages to listeners"""
        self.message.emit(message)

    def listen(self, message: object, callback: Callable) -> None:
        """Subscribe a callback specific messages"""

        def listener(current_message, message=message, callback=callback) -> None:
            """Fire a callback when specific messages are seen"""
            if current_message is message:
                callback()

        self.message.connect(listener, type=Qt.QueuedConnection)

    def emit_log(self, message) -> None:
        """Emit a log message"""
        self.log.emit(message)

    def git_cmd(self, message) -> None:
        """Emit a log message"""
        self.emit_log(f'[git] {message}')


def find_git(ops: operations.IOperations) -> str | None:
    """Return the path of git.exe, or None if we can't find it."""
    if not core.IS_WIN32:
        return None  # UNIX systems have git in their $PATH

    # If the user wants to use a Git/bin/ directory from a non-standard
    # directory then they can write its location into
    # ~/.config/git-cola/git-bindir
    git_bindir = resources.config_home('git-bindir')
    if ops.exists(git_bindir):
        custom_path = core.read(git_bindir).strip()
        if custom_path and ops.exists(custom_path):
            return custom_path

    # Try to find Git's bin/ directory in one of the typical locations
    pf = os.environ.get('ProgramFiles', 'C:\\Program Files')
    pf32 = os.environ.get('ProgramFiles(x86)', 'C:\\Program Files (x86)')
    pf64 = os.environ.get('ProgramW6432', 'C:\\Program Files')
    for p in [pf64, pf32, pf, 'C:\\']:
        candidate = os.path.join(p, 'Git\\bin')
        if os.path.isdir(candidate):
            return candidate

    return None


def prepend_path(ops: operations.IOperations, path) -> None:
    """Adds git to the PATH.  This is needed on Windows."""
    path = core.decode(path)
    path_entries = core.getenv('PATH', '').split(os.pathsep)
    if path not in path_entries:
        path_entries.insert(0, path)
        core.setenv(ops, 'PATH', os.pathsep.join(path_entries))


def detect_system_theme() -> str:
    """Detect the current application theme"""
    # Use colorScheme() when available.  Fallback to QPalette probing.
    app = qtutils.app()
    hints = app.styleHints()
    if hasattr(hints, 'colorScheme'):
        scheme = hints.colorScheme()
        if scheme == Qt.ColorScheme.Dark:
            return 'dark'
        if scheme == Qt.ColorScheme.Light:
            return 'light'

    palette = app.palette()
    window_text = palette.color(QtGui.QPalette.ColorRole.WindowText).lightness()
    window = palette.color(QtGui.QPalette.ColorRole.Window).lightness()
    if window_text > window:
        return 'dark'

    return 'light'
