"""Keep historical protocol fixtures explicit; cloud tests exercise the new default."""
import pytest

@pytest.fixture(autouse=True)
def legacy_speech_protocol_fixture(monkeypatch):
    # Existing local-ASR fixtures describe frozen pre-cloud tasks. Tests of new
    # cloud behavior explicitly enable or remove this override themselves.
    monkeypatch.setenv("SUPERIP_CLOUD_SPEECH_ENABLED", "false")


@pytest.fixture(autouse=True)
def withdrawn_adu_fixture(request, monkeypatch):
    # 2026-11-16 the built-in ADu methods were withdrawn from new tasks.
    # Many shared-behaviour tests (resume, batch guard, workflow replacement…)
    # use ADu only as a convenient native fixture. Those modules opt in with
    # `pytestmark = pytest.mark.adu_fixture`; withdrawal itself is tested
    # without the marker.
    if request.node.get_closest_marker('adu_fixture') is None:
        return
    from superip import editing_methods
    monkeypatch.setattr(editing_methods, 'VISIBLE_IDS', editing_methods.ADU_IDS)
    monkeypatch.setattr(editing_methods, 'WITHDRAWN_IDS', frozenset())


def pytest_configure(config):
    config.addinivalue_line('markers', 'adu_fixture: test uses built-in ADu as a fixture for shared editing behaviour')


@pytest.fixture(autouse=True)
def community_sandbox(tmp_path, monkeypatch):
    # Keep every process and every simulated Windows account off the real data anchor.
    monkeypatch.setenv("SIP_COMMUNITY_HOME",str(tmp_path/"community-profile"))
