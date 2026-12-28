"""Tests for the wifi setup text a Raspberry Pi access point shows on the TV."""

from ganja.lib import raspi_wifi_config

URL = "http://10.0.0.1:5555"


def test_shows_the_network_and_its_password(tmp_path, monkeypatch):
    conf = tmp_path / "raspiwifi.conf"
    conf.write_text("ssid_prefix=Party Pi\nwpa_enabled=1\nwpa_key=sing=loud\nserver_port=80\n")
    monkeypatch.setattr(raspi_wifi_config, "raspi_wifi_conf_file", str(conf))

    assert raspi_wifi_config.get_raspi_wifi_text(URL) == [
        "Wifi Network: Party Pi Password: sing=loud",
        "Configure Wifi: http://10.0.0.1",
    ]


def test_an_open_network_shows_no_password(tmp_path, monkeypatch):
    conf = tmp_path / "raspiwifi.conf"
    conf.write_text("ssid_prefix=Party Pi\nwpa_key=\n")
    monkeypatch.setattr(raspi_wifi_config, "raspi_wifi_conf_file", str(conf))

    assert raspi_wifi_config.get_raspi_wifi_text(URL)[0] == "Wifi Network: Party Pi"
