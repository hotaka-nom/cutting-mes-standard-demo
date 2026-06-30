import socket
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parent
CHECK_HOST = "127.0.0.1"
BIND_HOST = "0.0.0.0"
PORT = 8000


def is_running() -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(1)
        return sock.connect_ex((CHECK_HOST, PORT)) == 0


if is_running():
    sys.exit(0)

python_exe = sys.executable.replace("pythonw.exe", "python.exe")
out_log = ROOT / "uvicorn.out.log"
err_log = ROOT / "uvicorn.err.log"

creationflags = 0
if sys.platform == "win32":
    creationflags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS

with out_log.open("ab") as stdout, err_log.open("ab") as stderr:
    subprocess.Popen(
        [
            python_exe,
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            BIND_HOST,
            "--port",
            str(PORT),
            "--log-level",
            "warning",
        ],
        cwd=ROOT,
        stdin=subprocess.DEVNULL,
        stdout=stdout,
        stderr=stderr,
        creationflags=creationflags,
        close_fds=True,
    )
