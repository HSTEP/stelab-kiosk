"""Run the actual ingress startup block with a simulated Supervisor."""
from pathlib import Path
import subprocess
import unittest


class IngressStartup(unittest.TestCase):
    def test_ingress_does_not_abort_desktop(self):
        script = (Path(__file__).resolve().parents[1] / "stelab-kiosk/run.sh").read_text()
        block = script.split("#### Home Assistant Ingress:", 1)[1].split("\n", 1)[1]
        block = block.split("#### Optionally start legacy", 1)[0]
        harness = """
set -eu
REMOTE_ACCESS=true
bashio::app.ingress_port() { echo "$port"; return "$status"; }
bashio::log.error() { echo closed; }
python3() { echo "$*"; }
"""
        for port, status in [("62001", 1), ("", 1), ("invalid", 0), ("61999", 0),
                             ("65501", 0), ("62000", 0), ("65500", 0)]:
            with self.subTest(port=port, status=status):
                result = subprocess.run(
                    ["bash", "-c", harness + block + "\nwait; echo continued"],
                    env={"port": port, "status": str(status)}, check=True,
                    capture_output=True, text=True)
                expected = "closed"
                if status == 0 and port in ("62000", "65500"):
                    expected = f"-u /remote_access.py --port {port} --enabled"
                self.assertEqual(result.stdout.splitlines(), [expected, "continued"])
