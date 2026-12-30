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


def test_env_example_documents_every_operator_env_var():
    """Env vars the code reads must be discoverable in .env.example.

    Undocumented knobs (REMS_TRUST_PROXY, REMS_DATA_DIR, publish timing)
    are exactly the ones operators guess at -- and guessing wrong on
    TRUST_PROXY spoofs client addresses.
    """
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    for name in ("REMS_TRUST_PROXY", "REMS_DATA_DIR", "REMS_WEBVIEW_GUI",
                 "PUBLISH_GRACE_S", "PUBLISH_HOLD_MAX_S", "ZEROCHAN_USERNAME",
                 "REM_DL_ALLOW_UNVERIFIED_EXTENSIONS",
                 "REM_DL_ALLOW_INPROCESS_DECODE"):
        assert name in text, name


def test_ignore_files_cover_secrets_and_personal_data():
    dockerignore = (ROOT / ".dockerignore").read_text(encoding="utf-8")
    for pattern in (".env.*", "web/wallpaper/personal/", "x_accounts.db*",
                    "*.sqlite3-wal", "*.pem", "*.key"):
        assert pattern in dockerignore, pattern
    gitignore = (ROOT / ".gitignore").read_bytes()
    assert not gitignore.startswith(b"\xef\xbb\xbf"), "BOM breaks first pattern"
    # Windows checkouts may use CRLF; pattern adjacency is what matters.
    text = gitignore.decode("utf-8").replace("\r\n", "\n")
    assert ".env.*\n!.env.example" in text
    # bare .env is not matched by .env.* -- it needs its own line
    assert "\n.env\n" in "\n" + text
    assert "*.pem" in text and "*.key" in text


def test_requirements_files_stay_in_sync():
    """Docker deps = desktop deps minus pywebview, same bounds.

    The two files are synced by hand; drift ships an untested major
    in one image only.
    """
    def pins(name):
        out = {}
        for line in (ROOT / name).read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                pkg = line.split(">")[0].split("<")[0].split("=")[0].strip().lower()
                out[pkg] = line
        return out
    desktop, docker = pins("requirements.txt"), pins("requirements.docker.txt")
    assert set(desktop) - set(docker) == {"pywebview"}
    assert not set(docker) - set(desktop)
    for pkg in docker:
        assert docker[pkg] == desktop[pkg], pkg
