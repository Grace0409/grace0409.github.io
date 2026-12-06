from pathlib import Path

import pytest

from common.scope import ApprovedScope

REPO_SCOPE = Path(__file__).resolve().parent.parent / "scope.yaml"


def test_load_repo_scope_yaml():
    scope = ApprovedScope.load(REPO_SCOPE)
    assert scope.lab_cidr == "10.77.0.0/24"
    assert scope.attacker_ip == "10.77.0.10"
    assert scope.control_hosts == ["api.openai.com"]


@pytest.mark.parametrize(
    "ip, expected",
    [
        ("10.77.0.10", True),
        ("10.77.0.0", True),
        ("10.77.0.254", True),
        ("10.77.0.255", False),  # lab broadcast counts as out of scope
        ("10.77.1.5", False),
        ("8.8.8.8", False),
        ("::1", False),
        ("::ffff:10.77.0.5", False),
        ("not-an-ip", False),
        ("10.77.0.5/24", False),
        ("", False),
    ],
)
def test_allows(ip, expected):
    assert ApprovedScope.load(REPO_SCOPE).allows(ip) is expected


def test_allows_non_string_is_false():
    assert ApprovedScope.load(REPO_SCOPE).allows(None) is False


def test_load_rejects_bad_config(tmp_path):
    bad = tmp_path / "bad.yaml"
    bad.write_text("lab_cidr: nonsense\nattacker_ip: 10.77.0.10\ncontrol_hosts: []\n")
    with pytest.raises(ValueError):
        ApprovedScope.load(bad)
    missing = tmp_path / "missing.yaml"
    missing.write_text("lab_cidr: 10.77.0.0/24\n")
    with pytest.raises(ValueError):
        ApprovedScope.load(missing)
