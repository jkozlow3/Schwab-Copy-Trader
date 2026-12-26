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


@pytest.mark.parametrize("settings, expected", [
    ({}, "1 10 10.0"),
    ({"SOURCE_RETRIES": "", "SOURCE_RETRY_WAIT": "", "SOURCE_TIMEOUT": ""}, "1 10 10.0"),
    ({"BACKUP_FAILOVER_SECONDS": "7"}, "1 7 10.0"),
    ({"SOURCE_RETRIES": "2", "SOURCE_RETRY_WAIT": "5", "SOURCE_TIMEOUT": "20"}, "2 5 20.0"),
    ({"BACKUP_FAILOVER_SECONDS": "7", "SOURCE_RETRY_WAIT": "5"}, "1 5 10.0"),
])
def test_source_settings(tmp_path, settings, expected):
    names = ("SOURCE_RETRIES", "SOURCE_RETRY_WAIT", "SOURCE_TIMEOUT", "BACKUP_FAILOVER_SECONDS")
    code = "import holdings_source as h; print(h.SOURCE_RETRIES, h.SOURCE_RETRY_WAIT, h.SOURCE_TIMEOUT)"
    result = subprocess.run([sys.executable, "-c", code], cwd=tmp_path, capture_output=True, text=True,
                            env={**{k: v for k, v in os.environ.items() if k not in names}, **settings,
                                 "PYTHONPATH": str(Path(__file__).parent.parent)})
    assert result.stdout.strip() == expected, result.stderr


@pytest.mark.parametrize("seconds, answers", [("0.5", False), ("5", True)])
def test_source_timeout_applies_to_the_composer_request(tmp_path, seconds, answers):
    """Composer answers after 1.5 seconds here"""
    code = """
import http.server, threading, time
import composer_api, holdings_source
class Slow(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        time.sleep(1.5)
        self.send_response(200); self.end_headers(); self.wfile.write(b'{"ok": 1}')
    def log_message(self, *args): pass
server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Slow)
threading.Thread(target=server.serve_forever, daemon=True).start()
composer_api.COMPOSER_API_BASE = f"http://127.0.0.1:{server.server_port}"
started = time.monotonic()
try: print(composer_api._get("/x"))
except Exception as e: print(type(e).__name__, time.monotonic() - started < 1.4)
"""
    result = subprocess.run([sys.executable, "-c", code], cwd=tmp_path, capture_output=True, text=True,
                            env={**{k: v for k, v in os.environ.items() if "proxy" not in k.lower()}, "SOURCE_TIMEOUT": seconds, "COMPOSER_API_SECRET": "x",
                                 "PYTHONPATH": str(Path(__file__).parent.parent)})
    assert result.stdout.strip() == ("{'ok': 1}" if answers else "ReadTimeout True"), result.stderr


@pytest.mark.parametrize("settings, expected", [
    ({}, "60 60 60"),
    ({"CONNECT_RETRY_WAIT": "", "OPEN_ORDER_WAIT": ""}, "60 60 60"),
    ({"CONNECT_RETRY_WAIT": "10", "OPEN_ORDER_WAIT": "45"}, "60 10 45"),
])
def test_wait_settings(tmp_path, settings, expected):
    code = "import copy_trade as c, trading as t; print(c.PERIOD, c.CONNECT_RETRY_WAIT, t.OPEN_ORDER_WAIT)"
    result = subprocess.run([sys.executable, "-c", code], cwd=tmp_path, capture_output=True, text=True,
                            env={**{k: v for k, v in os.environ.items() if k not in ("CONNECT_RETRY_WAIT", "OPEN_ORDER_WAIT")},
                                 "PERIOD": "60", **settings, "PYTHONPATH": str(Path(__file__).parent.parent)})
    assert result.stdout.strip() == expected, result.stderr
