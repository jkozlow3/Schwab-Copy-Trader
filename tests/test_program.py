import smtplib

import copy_trade
import emailer
import trading_day


class Mailbox:
    sent = []

    def __init__(self, host, port, **kwargs):
        self.sent.append((host, port))

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def login(self, user, password):
        self.sent.append((user, password))

    def send_message(self, message):
        self.sent.append((message["From"], message["To"], message["Subject"], message.get_content().strip()))


def test_email_contents(monkeypatch):
    monkeypatch.setattr(smtplib, "SMTP_SSL", Mailbox)
    monkeypatch.setenv("EMAIL_PASSWORD", "abcd efgh")
    assert emailer.send_email("Subject", "Body") is True
    me = "someone@example.com"
    assert Mailbox.sent == [("smtp.gmail.com", 465), (me, "abcdefgh"), (me, me, "Subject", "Body")]


def test_email_problem_does_not_raise(monkeypatch):
    def refuse(*args, **kwargs):
        raise OSError("blocked")

    monkeypatch.setattr(smtplib, "SMTP_SSL", refuse)
    assert emailer.send_email("Subject", "Body", tries=1) is False


def test_unexpected_errors_are_retried_then_emailed(monkeypatch):
    class Broken:
        def run(self):
            raise ValueError("surprise")

    emails = []
    monkeypatch.setattr(trading_day, "TradingDay", Broken)
    monkeypatch.setattr(copy_trade.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(emailer, "send_email", lambda subject, body: emails.append(body))
    assert copy_trade.main() == 1
    assert len(emails) == 1 and "surprise" in emails[0]


def test_unexpected_error_once(monkeypatch):
    results = iter([ValueError("surprise"), True])

    class Flaky:
        def run(self):
            result = next(results)
            if isinstance(result, Exception):
                raise result
            return result

    monkeypatch.setattr(trading_day, "TradingDay", Flaky)
    monkeypatch.setattr(copy_trade.time, "sleep", lambda seconds: None)
    assert copy_trade.main() == 0
