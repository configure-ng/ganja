"""Tests for the splash-screen browser launcher."""

import subprocess
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from ganja.lib.browser import Browser


def _fake_karaoke(**overrides) -> SimpleNamespace:
    defaults = {
        "url": "http://192.168.1.50:5555",
        "port": 5555,
        "is_raspberry_pi": False,
        "log_level": 20,
    }
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


def test_splash_url_uses_loopback_not_the_advertised_url():
    browser = Browser(_fake_karaoke())
    assert browser.splash_url == "http://127.0.0.1:5555/splash"


def test_splash_url_ignores_url_override_and_base_path():
    karaoke = _fake_karaoke(url="https://karaoke.example.com/karaoke", port=5555)
    browser = Browser(karaoke)
    assert browser.splash_url == "http://127.0.0.1:5555/splash"


def test_splash_url_follows_the_configured_port():
    browser = Browser(_fake_karaoke(url="http://192.168.1.50:8080", port=8080))
    assert browser.splash_url == "http://127.0.0.1:8080/splash"


def _launched_command(browser: Browser, installed: str | None = "/usr/bin/chromium") -> list[str]:
    with (
        patch("ganja.lib.browser.is_linux", return_value=True),
        patch("ganja.lib.browser.is_windows", return_value=False),
        patch("ganja.lib.browser.shutil.which", return_value=installed),
        patch("ganja.lib.browser.subprocess.Popen") as popen,
    ):
        browser.launch_splash_screen()
    return popen.call_args.args[0]


def test_the_tv_opens_full_screen_with_sound_allowed():
    cmd = _launched_command(Browser(_fake_karaoke()))

    assert cmd[0] == "/usr/bin/chromium"
    assert "--kiosk" in cmd
    assert "--autoplay-policy=no-user-gesture-required" in cmd
    assert any(arg.startswith("--user-data-dir=") for arg in cmd)
    # Kiosk mode opens only the last argument.
    assert cmd[-1] == "http://127.0.0.1:5555/splash"


def test_a_window_size_opens_a_plain_window():
    cmd = _launched_command(Browser(_fake_karaoke(), window_size="800,600"))

    assert "--kiosk" not in cmd
    assert "--window-size=800,600" in cmd
    assert "--app=http://127.0.0.1:5555/splash" in cmd


def test_a_second_monitor_gets_the_window():
    assert "--window-position=2000,0" in _launched_command(
        Browser(_fake_karaoke(), external_monitor=True)
    )


def test_a_pi_uses_its_own_profile():
    cmd = _launched_command(Browser(_fake_karaoke(is_raspberry_pi=True)))

    assert not any(arg.startswith("--user-data-dir=") for arg in cmd)
    assert "--disable-dev-shm-usage" in cmd


def test_without_chrome_the_default_browser_opens():
    with (
        patch("ganja.lib.browser.is_linux", return_value=True),
        patch("ganja.lib.browser.is_windows", return_value=False),
        patch("ganja.lib.browser.shutil.which", return_value=None),
        patch("ganja.lib.browser.webbrowser.open") as opened,
    ):
        Browser(_fake_karaoke()).launch_splash_screen()

    assert opened.call_args.args[0] == "http://127.0.0.1:5555/splash"


def test_a_browser_that_will_not_close_is_killed():
    """Ganja would otherwise never finish quitting."""
    browser = Browser(_fake_karaoke())
    process = MagicMock()
    process.wait.side_effect = subprocess.TimeoutExpired("chromium", 5)
    browser.browser_process = process

    with patch("ganja.lib.browser.is_windows", return_value=False):
        browser.close()

    process.kill.assert_called_once()
    assert browser.browser_process is None
