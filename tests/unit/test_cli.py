"""Tests for the ganja command's front door."""

import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from ganja import cli


def test_setting_the_admin_password_does_not_start_the_server(monkeypatch):
    server = MagicMock()
    monkeypatch.setitem(sys.modules, "ganja.app", SimpleNamespace(main=server))
    monkeypatch.setattr(sys, "argv", ["ganja", "set-admin-password", "--clear"])

    with (
        patch(
            "ganja.lib.set_admin_password.set_admin_password_command", return_value=3
        ) as command,
        pytest.raises(SystemExit) as stopped,
    ):
        cli.main()

    command.assert_called_once_with(["--clear"])
    assert stopped.value.code == 3
    server.assert_not_called()


def test_anything_else_starts_the_server(monkeypatch):
    server = MagicMock()
    monkeypatch.setitem(sys.modules, "ganja.app", SimpleNamespace(main=server))
    monkeypatch.setattr(sys, "argv", ["ganja", "--port", "5599"])

    cli.main()

    server.assert_called_once_with()
