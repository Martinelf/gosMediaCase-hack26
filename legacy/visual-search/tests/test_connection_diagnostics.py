import asyncio
import json
import socket

from scripts.check_connection import network_diagnostics


class Writer:
    def close(self):
        pass

    async def wait_closed(self):
        pass


def test_diagnostics_distinguish_tcp_timeout_from_dns_failure(monkeypatch):
    async def dns(*args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('192.0.2.1', 443))]

    async def connect(*args, **kwargs):
        raise TimeoutError('PRIVATE_ERROR_CONTENT')

    async def run():
        monkeypatch.setattr(asyncio.get_running_loop(), 'getaddrinfo', dns)
        monkeypatch.setattr(asyncio, 'open_connection', connect)
        return await network_diagnostics('https://ai.api.cloud.yandex.net')

    monkeypatch.setenv('HTTPS_PROXY', 'http://user:PRIVATE_PASSWORD@proxy.example:1234')
    report=asyncio.run(run())
    assert report['dns']['ok'] is True
    assert report['tcp']=={'ok':False,'error_type':'TimeoutError'}
    assert 'tls' not in report
    assert report['proxy_environment_present'] is True
    assert 'PRIVATE' not in json.dumps(report)
    assert 'proxy.example' not in json.dumps(report)


def test_diagnostics_stop_after_failed_dns(monkeypatch):
    async def dns(*args, **kwargs):
        raise socket.gaierror('PRIVATE_DNS_ERROR')

    async def run():
        monkeypatch.setattr(asyncio.get_running_loop(), 'getaddrinfo', dns)
        return await network_diagnostics('https://ai.api.cloud.yandex.net')

    report=asyncio.run(run())
    assert report['dns']=={'ok':False,'error_type':'gaierror'}
    assert 'tcp' not in report and 'tls' not in report
    assert 'PRIVATE' not in json.dumps(report)


def test_diagnostics_separate_tls_failure(monkeypatch):
    async def dns(*args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('192.0.2.1', 443))]

    async def connect(*args, **kwargs):
        if kwargs.get('ssl'):
            raise TimeoutError()
        return None,Writer()

    async def run():
        monkeypatch.setattr(asyncio.get_running_loop(), 'getaddrinfo', dns)
        monkeypatch.setattr(asyncio, 'open_connection', connect)
        return await network_diagnostics('https://ai.api.cloud.yandex.net')

    report=asyncio.run(run())
    assert report['tcp']['ok'] is True
    assert report['tls']['ok'] is False
