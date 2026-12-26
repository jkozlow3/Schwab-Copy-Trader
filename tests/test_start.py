import os
import subprocess
import sys
from pathlib import Path

import pytest

import schwab_api


def test_wrong_global_setting_is_reported(tmp_path):
    """The program can't start then, but it must not close without a word"""
    result = subprocess.run([sys.executable, Path(__file__).parent.parent / "copy_trade.py"], cwd=tmp_path,
                            env={**os.environ, "PERIOD": "sixty", "EMAIL_TO": ""}, capture_output=True, text=True)
    assert result.returncode == 1
    assert "Could not start" in result.stdout and "sixty" in result.stdout
    assert "FAILURE - could not start" in (tmp_path / "logs" / "email.log").read_text()


@pytest.mark.parametrize("hosting, function", [("cloud", "client_from_manual_flow"), ("local", "easy_client"),
                                               ("token", "client_from_token_file")])
@pytest.mark.parametrize("settings, keys", [
    ({"SCHWAB_API_KEY": "a", "SCHWAB_SECRET_KEY": "b"}, ("a", "b")),
    ({"SCWAHB_API_KEY": "c", "SCWAHB_SECRET_KEY": "d"}, ("c", "d")),
    ({"SCHWAB_API_KEY": "a", "SCHWAB_SECRET_KEY": "b", "SCWAHB_API_KEY": "c", "SCWAHB_SECRET_KEY": "d"}, ("a", "b")),
    ({"SCHWAB_API_KEY": "", "SCHWAB_SECRET_KEY": "", "SCWAHB_API_KEY": "c", "SCWAHB_SECRET_KEY": "d"}, ("c", "d")),
])
def test_both_spellings_of_the_schwab_keys(tmp_path, monkeypatch, hosting, function, settings, keys):
    monkeypatch.chdir(tmp_path)
    if hosting == "token":
        (tmp_path / "tmp_token").touch()
    monkeypatch.setenv("HOSTING_ENV", "local" if hosting == "local" else "cloud")
    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(schwab_api, function, lambda **given: (given["api_key"], given["app_secret"]))
    assert schwab_api.create_client() == keys
