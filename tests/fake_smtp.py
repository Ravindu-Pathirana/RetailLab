"""A tiny SMTP server for tests (Task 37): it accepts every mail and keeps it in memory.

The standard library no longer has smtpd (removed in Python 3.12) and the CI runner has no mail server, so the
alert tests send to this one, on a free local port, through the real smtplib code in brightmart.alerts.
smtp4dev or Papercut play the same part on the laptop for the demo.
"""

from __future__ import annotations

import socketserver
import threading
from email import message_from_bytes, policy
from email.message import EmailMessage

import pytest


class _Handler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        self._reply("220 fake-smtp ready")
        data: list[bytes] | None = None  # lines of the message while in DATA
        while line := self.rfile.readline():
            if data is not None:
                if line.rstrip(b"\r\n") == b".":
                    self.server.messages.append(message_from_bytes(b"".join(data), policy=policy.default))
                    data = None
                    self._reply("250 OK: queued")
                else:
                    data.append(line[1:] if line.startswith(b"..") else line)  # undo dot-stuffing
                continue
            command = line[:4].upper()
            if command == b"DATA":
                data = []
                self._reply("354 End data with <CR><LF>.<CR><LF>")
            elif command == b"QUIT":
                self._reply("221 Bye")
                return
            else:  # EHLO, HELO, MAIL, RCPT, RSET, NOOP
                self._reply("250 OK")

    def _reply(self, text: str) -> None:
        self.wfile.write(text.encode() + b"\r\n")


class FakeSmtpServer(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.messages: list[EmailMessage] = []

    @property
    def port(self) -> int:
        return self.server_address[1]


@pytest.fixture
def smtp(env, monkeypatch):
    """A running fake mail server; SMTP_HOST/SMTP_PORT/ALERT_TO point at it. Yields the server (.messages)."""
    server = FakeSmtpServer()
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    monkeypatch.setenv("SMTP_HOST", "127.0.0.1")
    monkeypatch.setenv("SMTP_PORT", str(server.port))
    monkeypatch.setenv("SMTP_USER", "")
    monkeypatch.setenv("ALERT_TO", "ops@brightmart.local")
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
