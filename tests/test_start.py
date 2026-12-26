import os
import subprocess
import sys
from pathlib import Path


def test_wrong_global_setting_is_reported(tmp_path):
    """The program can't start then, but it must not close without a word"""
    result = subprocess.run([sys.executable, Path(__file__).parent.parent / "copy_trade.py"], cwd=tmp_path,
                            env={**os.environ, "PERIOD": "sixty", "EMAIL_TO": ""}, capture_output=True, text=True)
    assert result.returncode == 1
    assert "Could not start" in result.stdout and "sixty" in result.stdout
    assert "FAILURE - could not start" in (tmp_path / "logs" / "email.log").read_text()
