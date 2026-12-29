from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.api import connections as api
from app.services.configs_manager import ConfigsManager
from app.services.template_service import TemplateService


@pytest.fixture
def records(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, list[str]]:
    monkeypatch.setattr(api, 'CONFIGS_DIR', str(tmp_path))
    monkeypatch.setattr(api.SETTINGS, 'valid_cnames', ['edge.example.com'])
    monkeypatch.setattr(api.SETTINGS, 'valid_ips', ['8.8.8.8'])
    service = TemplateService()
    service.templates_manager = ConfigsManager(str(tmp_path))
    (tmp_path / 'guest.yaml').write_text('{{domain}} {{slug_domain}}')
    monkeypatch.setattr(api, 'TemplateService', lambda: service)
    data = {'A': ['8.8.8.8'], 'TXT': ['lh-proof'], 'CNAME': ['edge.example.com']}
    monkeypatch.setattr(api, 'lookup', lambda host, kind: data.get(kind, []))
    return data


def connection() -> api.Provision:
    return api.Provision(
        domain='menu.example.com',
        connection_id=uuid4(),
        template='guest',
        challenge='lh-proof',
    )


def test_idempotent_lifecycle(records: dict[str, list[str]]) -> None:
    req = connection()
    assert api.inspect_connection(req).route == 'missing'
    assert not req.path.exists()
    assert api.provision(req).route == 'owned'
    assert req.domain in req.path.read_text()
    assert set(ConfigsManager(str(req.path.parent)).list_files()) == {req.path.name, 'guest.yaml'}
    assert api.provision(req).route == 'owned'
    other = connection()
    assert api.provision(other).route == 'external'
    with pytest.raises(HTTPException):
        api.release(other)
    api.release(req)
    api.release(req)
    assert not req.path.exists()


def test_existing_config_and_wrong_dns(records: dict[str, list[str]]) -> None:
    req = connection()
    req.path.write_text('existing')
    assert api.provision(req).route == 'external'
    assert req.path.read_text() == 'existing'
    records['AAAA'] = ['::1']
    assert not api.inspect_connection(req).dns_ok
    records.clear()
    records.update(A=['8.8.8.8'], SOA=['zone'])
    report = api.inspect_connection(req)
    assert report.apex and report.dns_ok and not report.verified
    records['CNAME'] = ['elsewhere.example.com']
    assert not api.inspect_connection(req).dns_ok


def test_reject_invalid_ownership_and_inputs(records: dict[str, list[str]]) -> None:
    req = connection()
    records['TXT'] = ['other']
    assert not api.provision(req).verified
    assert not req.path.exists()
    for change in ({'domain': '../invalid'}, {'template': '../invalid'}):
        with pytest.raises(ValidationError):
            api.Provision.model_validate(req.model_dump() | change)


def test_legacy_write_rechecks_route_after_rendering(
    records: dict[str, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    req = connection()
    service = api.TemplateService()
    service.configs_manager = ConfigsManager(str(req.path.parent))

    def render(template: str, domain: str) -> str:
        # Simulate provisioning after the legacy client started rendering.
        assert api.provision(req).route == 'owned'
        return 'stale legacy config'

    monkeypatch.setattr(service, 'process_template', render)
    success, message = service.create_config_from_template(req.template, req.domain)
    assert not success and 'Managed route' in message
    with pytest.raises(PermissionError):
        service.configs_manager.remove_file(req.path.name)
    assert req.status() == 'owned'
