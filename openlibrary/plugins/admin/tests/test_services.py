"""
Tests for the services module used by the admin interface.
"""

from unittest.mock import MagicMock

import httpx2
import pytest

from .. import services

NAGIOS_HTML = b"""<html><body>
<table class="status">
  <tr>
    <td class="statusOK">OK</td>
    <td>ol-web0</td>
    <td><table><tr><td><table><tr><td>7071-ol-gunicorn</td></tr></table></td></tr></table></td>
  </tr>
  <tr>
    <td class="statusWARNING">WARNING</td>
    <td>ol-web0</td>
    <td><table><tr><td><table><tr><td>7060-memcached</td></tr></table></td></tr></table></td>
  </tr>
  <tr>
    <td class="statusOK">OK</td>
    <td>ol-web1</td>
    <td><table><tr><td><table><tr><td>7072-ol-gunicorn</td></tr></table></td></tr></table></td>
  </tr>
  <tr>
    <td class="statusOK">OK</td>
    <td>ol-web1</td>
    <td><table><tr><td><table><tr><td>7061-memcached</td></tr></table></td></tr></table></td>
  </tr>
</table>
</body></html>"""


@pytest.fixture
def nagios_get(monkeypatch):
    get = MagicMock(return_value=MagicMock(content=NAGIOS_HTML))
    monkeypatch.setattr(services.httpx2, "get", get)
    return get


def test_loader(serviceconfig, nagios_get):
    "Make sure services are loaded"

    loaded_services = services.load_all(serviceconfig, "http://nagios.url")
    assert len(list(loaded_services)) == 2
    s = sorted(loaded_services)
    assert s[0] == "ol-web0"
    assert s[1] == "ol-web1"
    assert loaded_services["ol-web0"][0].name == "7071-ol-gunicorn"
    assert loaded_services["ol-web0"][1].name == "7060-memcached"
    assert loaded_services["ol-web1"][0].name == "7072-ol-gunicorn"
    assert loaded_services["ol-web1"][1].name == "7061-memcached"
    assert loaded_services["ol-web0"][0].nagios == "OK"
    assert loaded_services["ol-web0"][1].nagios == "WARNING"
    nagios_get.assert_called_once_with("http://nagios.url", timeout=None, follow_redirects=True)


def test_nagios_handles_transport_errors(nagios_get):
    nagios_get.side_effect = httpx2.ConnectError("refused")
    nagios = services.Nagios("http://nagios.url")
    assert nagios.data is None
    assert nagios.get_service_status("anything") == "error-api"
