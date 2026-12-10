"""The dashboard's container has no browser, scheduler or HTTP client
(those belong to the worker). Importing anything that needs them would
break the dashboard only once deployed, so check it here."""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent

GUARD = """
import builtins, importlib, pathlib, sys
blocked = ("playwright", "apscheduler", "httpx")
real = builtins.__import__
def guard(name, *a, **k):
    if name.split(".")[0] in blocked:
        raise ImportError(name + " is not installed in the dashboard image")
    return real(name, *a, **k)
builtins.__import__ = guard
sys.path.insert(0, ".")
for m in ["dashboard.data", "dashboard.ui", "dashboard.wording", "pipeline.insights",
          "pipeline.digest"]:
    importlib.import_module(m)
for page in pathlib.Path("dashboard/views").glob("*.py"):
    for line in page.read_text().splitlines():
        line = line.strip()
        if line.startswith(("from pipeline", "import pipeline", "from dashboard")):
            exec(line)
"""


def test_dashboard_needs_nothing_from_the_worker_image():
    result = subprocess.run([sys.executable, "-c", GUARD], cwd=ROOT,
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr[-2000:]
