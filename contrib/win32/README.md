Windows Tips
============
* git-cola is tested on Git for Windows.
* Other git environments should work fine as long as `git`
  can be found in the $PATH.
* The provided `cola` shell script can be used to launch *git-cola*
  if you do not want to keep `python.exe` in your $PATH.
* If your python is installed in a location other than `/c/Python*/`
  then you can tell the `cola` script about it by setting the
  `cola.pythonlocation` git configuration variable.  e.g.:

   $ git config --global cola.pythonlocation "/c/Python27/python.exe"

Windows Explorer Context Menu
=============================

The `-r`/`--repo` option accepts both directories and files. When a file
is selected, the repository containing the file is opened. This makes simple
Explorer context menu entries possible, without PowerShell or path rewriting.

For example, the following commands can be used in the `command` key for
`HKEY_CURRENT_USER\Software\Classes` entries:

File context menu (`*\shell`):

    "C:\path\to\git-cola.exe" -r "%1"
    "C:\path\to\git-dag.exe" -r "%1"

Folder context menu (`Directory\shell`):

    "C:\path\to\git-cola.exe" -r "%1"
    "C:\path\to\git-dag.exe" -r "%1"

Folder background context menu (`Directory\Background\shell`):

    "C:\path\to\git-cola.exe" -r "%V"
    "C:\path\to\git-dag.exe" -r "%V"

Replace `C:\path\to` with the installation directory, or use the
`git-cola` and `git-dag` command names when that directory is on `PATH`.
