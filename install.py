#!/usr/bin/env python3
"""Set up the court booker on a new machine.

Copy this whole folder to the other PC first (it includes the login in tfl.py),
then from inside the folder run:

    python3 install.py
"""
import os
import platform
import subprocess
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
REQ = os.path.join(ROOT, "requirements.txt")
VENV = os.path.join(ROOT, ".venv")


def run(cmd):
    print("+", " ".join(cmd), flush=True)
    subprocess.check_call(cmd, cwd=ROOT)


def venv_python():
    if platform.system() == "Windows":
        return os.path.join(VENV, "Scripts", "python.exe")
    return os.path.join(VENV, "bin", "python")


def start_command(python):
    if platform.system() == "Windows":
        return 'start "tfl-booker" /MIN %s -u auto.py 1>> auto.log 2>> auto.err' % python
    return "setsid nohup %s -u auto.py >> auto.log 2>> auto.err < /dev/null &" % python


def main():
    if sys.version_info < (3, 7):
        sys.exit("Python 3.7 or newer is required. This is %s." % sys.version.split()[0])
    for name in ("tfl.py", "auto.py", "requirements.txt"):
        if not os.path.exists(os.path.join(ROOT, name)):
            sys.exit("Missing %s. Copy the whole tfl folder, then run install.py inside it." % name)

    py = venv_python()
    if not os.path.exists(py):
        try:
            run([sys.executable, "-m", "venv", VENV])
        except subprocess.CalledProcessError:
            print("Could not create .venv; installing for the current Python instead.")
            py = sys.executable
            run([py, "-m", "pip", "install", "--user", "-r", REQ])
    if os.path.exists(py) and py != sys.executable:
        run([py, "-m", "pip", "install", "-r", REQ])

    print("Checking that the booker can load...", flush=True)
    run([py, "-c",
         "import auto, tfl\n"
         "print('Mountain time now:', auto.local_now().strftime('%a %Y-%m-%d %H:%M'))\n"
         "print('next weekday target: 9:30 pm for 90 min')\n"])

    rel = os.path.relpath(py, ROOT)
    print("""
Setup complete. Python: %s

Run the booker from this folder with:
    %s

Watch it with:
    tail -f auto.log

Only run ONE copy. If a copy is already running on another PC, stop it first.
Both would book the same slot and each would charge the saved card.

Copy the folder without .venv or __pycache__; this script rebuilds .venv.
The login is stored in tfl.py. Keep this folder private.
Times are Mountain time (America/Edmonton) even if this PC is set to another zone.
""" % (rel, start_command(rel)))


if __name__ == "__main__":
    main()
