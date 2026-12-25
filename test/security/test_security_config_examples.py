"""Keep shipped configuration examples on the documented TLS/network defaults.

TLS certificate verification is on by default (credentials travel on these
connections), so examples ship VERIFY_TLS=true and must say how to turn it
off behind an intercepting proxy.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_tls_examples_default_to_verification_on():
    for name in (".env.example", "README.md", "README_fa.md"):
        text = (ROOT / name).read_text(encoding="utf-8")
        assert "VERIFY_TLS=true" in text, name
    # the opt-out stays documented for intercepting proxies
    assert "VERIFY_TLS=false" in (ROOT / "README.md").read_text(encoding="utf-8")


def test_docker_quickstart_is_loopback_published_and_authenticated():
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "REMS_HOST=0.0.0.0" in dockerfile
    assert "-p 127.0.0.1:5000:5000" in readme
    assert "REMS_ACCESS_TOKEN" in readme
    assert "REMS_ALLOWED_HOSTS" in readme


def test_headless_docs_explain_loopback_ssh_tunnel_and_opt_in_network_bind():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "ssh -L 5000:127.0.0.1:5000" in readme
    assert "REMS_ALLOWED_HOSTS" in readme
    assert "database/rems_access_token" in readme
