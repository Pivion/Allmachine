"""The bundled Windows runtime: a Python that carries everything the client needs.

Built with PyInstaller into two programs that behave like the interpreter's
own, python.exe with a console and pythonw.exe without. They stand where the
client's private Python environment would be, so the client, its helpers and
its updates work unchanged: the client's own files stay ordinary .py files
beside them and are run from disk, never from inside this bundle.

Only what the client uses of the interpreter's command line is understood:
a script with arguments, -c CODE and -m MODULE, and the switches -I, -u, -E
and -s, which are accepted and mean nothing here.
"""

import os
import runpy
import sys

if False:  # Never run: tells the build what the client's files will import.
    pass


def main():
    for name in ("stdin", "stdout", "stderr"):
        if getattr(sys, name) is None:
            # The program without a console has no streams of its own.
            setattr(sys, name, open(os.devnull, "r" if name == "stdin" else "w"))  # noqa: SIM115
    args = sys.argv[1:]
    while args and args[0] in ("-I", "-u", "-E", "-s"):
        args.pop(0)
    if not args:
        raise SystemExit("This is the Allmachine runtime. Start Allmachine from the Start menu.")
    if args[0] in ("-c", "-m"):
        # As the interpreter does: the folder it was started in is searched first.
        sys.path.insert(0, os.getcwd())
    if args[0] == "-c" and len(args) > 1:
        sys.argv = ["-c", *args[2:]]
        exec(compile(args[1], "<string>", "exec"), {"__name__": "__main__"})
        return
    if args[0] == "-m" and len(args) > 1:
        sys.argv = args[1:]
        runpy.run_module(args[1], run_name="__main__", alter_sys=True)
        return
    script = os.path.abspath(args[0])
    sys.argv = [script, *args[1:]]
    # As the interpreter does: the script's own folder is searched first.
    sys.path.insert(0, os.path.dirname(script))
    runpy.run_path(script, run_name="__main__")


if __name__ == "__main__":
    main()
