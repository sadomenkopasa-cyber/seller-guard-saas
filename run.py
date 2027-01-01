"""One-command local bootstrap. Uses an isolated interpreter on every platform."""
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import venv

root = Path(__file__).resolve().parent
os.chdir(root)
env = root / ".venv"
python = env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
stamp = env / ".requirements"

if __name__ == "__main__":
    if not python.exists():
        venv.create(env, with_pip=True)
    digest = hashlib.sha256(Path("requirements.txt").read_bytes()).hexdigest()
    if not stamp.exists() or stamp.read_text() != digest:
        subprocess.run([python, "-m", "pip", "install", "-r", "requirements.txt"], check=True)
        stamp.write_text(digest)
    try:
        sys.exit(subprocess.call([python, "-m", "uvicorn", "app.main:app",
                                  "--no-access-log", "--no-proxy-headers", "--host", "127.0.0.1", "--port", os.getenv("PORT", "8000")]))
    except KeyboardInterrupt:
        pass
