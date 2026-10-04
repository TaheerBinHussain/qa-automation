import pytest

from app.services.scope import Scope, ScopeViolation, validate_target_url


def test_allowlist_exact_and_wildcard():
    s = Scope(allowed_domains=["example.com", "*.cdn.example.net"], allow_private=True)
    s._resolved_ok |= {"example.com", "img.cdn.example.net", "cdn.example.net"}
    assert s.is_url_allowed("https://example.com/a")
    assert s.is_url_allowed("https://img.cdn.example.net/x.png")
    assert not s.is_url_allowed("https://evil.com/")
    assert not s.is_url_allowed("https://example.com.evil.com/")
    assert not s.is_url_allowed("ftp://example.com/")
    assert s.is_url_allowed("data:image/png;base64,AAAA")


def test_metadata_ip_always_blocked():
    s = Scope(allowed_domains=["169.254.169.254"], allow_private=True)
    assert not s.is_url_allowed("http://169.254.169.254/latest/meta-data")


def test_private_network_blocked_when_disallowed():
    s = Scope(allowed_domains=["127.0.0.1"], allow_private=False)
    assert not s.is_url_allowed("http://127.0.0.1:8080/")


def test_excluded_paths():
    s = Scope(allowed_domains=["localhost"], excluded_paths=["/admin*"], allow_private=True)
    with pytest.raises(ScopeViolation):
        s.check_navigation("http://localhost/admin/users")
    s.check_navigation("http://localhost/shop")


def test_target_validation_rejects_bad_config():
    with pytest.raises(ScopeViolation):
        validate_target_url("http://user:pw@localhost/", ["localhost"])
    with pytest.raises(ScopeViolation):
        validate_target_url("http://localhost/", ["other.com"])
    with pytest.raises(ScopeViolation):
        validate_target_url("http://localhost/", ["localhost", "*"])
    validate_target_url("http://localhost/", ["localhost"])


def test_wildcards_cannot_escape_the_registrable_domain():
    import pytest as _pytest

    from app.services.scope import ScopeViolation, _host_matches, validate_target_url

    assert not _host_matches("example.evil.com", "example.*")
    assert not _host_matches("attackerexample.com", "*example.com")
    assert _host_matches("staging-1.example.com", "staging-*.example.com")
    assert not _host_matches("staging-1.evil.com", "staging-*.example.com")
    for bad in ("example.*", "*example.com"):
        with _pytest.raises(ScopeViolation):
            validate_target_url("https://example.com/", ["example.com", bad])


def test_a_dns_failure_is_reported_as_such_not_as_outside_the_allowlist(monkeypatch):
    """Pilot 2 saucedemo: a transient DNS failure refused the run as "outside the target allowlist"."""
    import socket

    from app.services import scope as scope_mod
    from app.services.scope import Scope

    calls = []

    def flaky(host, *a, **k):
        calls.append(host)
        if len(calls) == 1:
            raise socket.gaierror("temporary failure in name resolution")
        return [(socket.AF_INET, None, None, "", ("93.184.216.34", 0))]

    monkeypatch.setattr(scope_mod.socket, "getaddrinfo", flaky)
    monkeypatch.setattr(scope_mod.time, "sleep", lambda s: None)
    assert Scope(allowed_domains=["shop.test"]).is_url_allowed("https://shop.test/")  # retried, then fine
    monkeypatch.setattr(scope_mod.socket, "getaddrinfo", lambda *a, **k: (_ for _ in ()).throw(socket.gaierror("down")))
    s = Scope(allowed_domains=["shop.test"])
    assert not s.is_url_allowed("https://shop.test/") and "DNS" in s.explain("https://shop.test/")
    assert "outside the target's allowed domains" in s.explain("https://other.test/")
