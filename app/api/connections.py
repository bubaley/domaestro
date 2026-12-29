"""Inspect DNS before registration and manage only routes created for a verified request."""

from ipaddress import ip_address
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import UUID

import dns.exception
import dns.resolver
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.core.auth import validate_auth_token
from app.core.config import CONFIGS_DIR
from app.core.settings import SETTINGS
from app.services.configs_manager import MARKER, ConfigsManager, route_lock
from app.services.template_service import TemplateService

router = APIRouter(dependencies=[Depends(validate_auth_token)])
LABEL = r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?'


class Route(BaseModel):
    domain: str = Field(
        max_length=128,
        pattern=rf'^(?:{LABEL}\.)+(?:[a-z]{{2,63}}|xn--[a-z0-9-]{{1,59}})$',
    )
    connection_id: UUID

    @property
    def path(self) -> Path:
        return ConfigsManager(CONFIGS_DIR).folder_path / f'{self.domain}.yaml'

    @property
    def marker(self) -> str:
        return f'{MARKER}{self.connection_id}'

    def status(self) -> str:
        if self.path.is_symlink() or self.path.with_suffix('.yml').exists():
            return 'external'
        try:
            content = self.path.read_text(encoding='utf-8')
        except FileNotFoundError:
            return 'missing'
        return 'owned' if self.marker in content.splitlines() else 'external'


class Inspection(Route):
    challenge: str = Field(default='', max_length=100)


class Provision(Inspection):
    template: str = Field(default='default', pattern=r'^[A-Za-z0-9_-]{1,64}$')


class Report(BaseModel):
    cname: str
    ip: str
    apex: bool
    observed: list[str]
    addresses: list[str]
    dns_ok: bool
    verified: bool
    route: str


def lookup(host: str, kind: str) -> list[str]:
    try:
        answer = dns.resolver.resolve(host, kind, search=False, lifetime=2)
    except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer):
        return []
    except dns.exception.DNSException as exc:
        raise HTTPException(503, 'DNS lookup temporarily unavailable') from exc
    if kind == 'SOA' and answer.canonical_name != answer.qname:
        return []
    if kind == 'TXT':
        return [r.to_text().strip('"') for r in answer]
    return [r.to_text().lower().rstrip('.') for r in answer]


@router.post('/inspect')
def inspect_connection(request: Inspection) -> Report:
    host = request.domain
    names = [name.strip().lower().rstrip('.') for name in SETTINGS.valid_cnames if name.strip()]
    ips = [ip_address(value.strip()) for value in SETTINGS.valid_ips if value.strip()]
    allowed = {str(ip) for ip in ips if ip.is_global and not ip.is_multicast}
    cname = lookup(host, 'CNAME')
    addresses = lookup(host, 'A') + lookup(host, 'AAAA')
    valid = bool(addresses) and set(addresses) <= allowed and (not cname or set(cname) <= set(names))
    return Report(
        cname=next(iter(names), ''),
        ip=next((str(ip) for ip in ips if ip.version == 4 and str(ip) in allowed), ''),
        apex=not cname and bool(lookup(host, 'SOA')),
        observed=cname or addresses,
        addresses=addresses if valid else [],
        dns_ok=valid,
        verified=bool(request.challenge) and request.challenge in lookup(f'_loyalhub.{host}', 'TXT'),
        route=request.status(),
    )


@router.post('/provision')
def provision(request: Provision) -> Report:
    report = inspect_connection(request)
    if not report.verified or not report.dns_ok:
        return report
    with route_lock(request.path):
        report.route = request.status()
        if report.route != 'missing':
            return report
        service = TemplateService()
        if not service.template_exists(request.template):
            raise HTTPException(503, 'Template not configured')
        # A UUID avoids collisions between dotted and hyphenated hostnames.
        template = service.load_template(request.template)
        body = template.replace('{{slug_domain}}', f'lh-{request.connection_id.hex}').replace(
            '{{domain}}', request.domain
        )
        content = f'# TEMPLATE_NAME: {request.template}\n{request.marker}\n{body}'
        with NamedTemporaryFile(
            dir=request.path.parent, prefix='.connections.', delete=False, mode='w', encoding='utf-8'
        ) as file:
            file.write(content)
        temp = Path(file.name)
        try:
            temp.chmod(0o644)
            request.path.hardlink_to(temp)
        except FileExistsError:
            pass
        finally:
            temp.unlink(missing_ok=True)
        report.route = request.status()
        return report


@router.post('/release')
def release(request: Route) -> dict[str, bool]:
    with route_lock(request.path):
        state = request.status()
        if state == 'external':
            raise HTTPException(409, 'Route is not owned by this connection')
        if state == 'owned':
            request.path.unlink()
    return {'released': True}
