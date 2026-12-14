"""Installer and dependency package platform variants.

Does not require running AYON server.
"""
from unittest import mock

import pytest

from ayon_api import (
    normalize_arch,
    sanitize_distro_name,
    get_current_distro,
    get_platform_tag,
    parse_platform_tag,
    get_platform_tag_fallbacks,
)
from ayon_api import utils
from ayon_api.server_api import ServerAPI


@pytest.mark.parametrize(
    "machine, expected",
    [
        ("x86_64", "x86_64"),
        ("AMD64", "x86_64"),
        ("amd64", "x86_64"),
        ("x64", "x86_64"),
        ("arm64", "arm64"),
        ("ARM64", "arm64"),
        ("aarch64", "arm64"),
        ("armv8l", "arm64"),
        ("armv8", "arm64"),
        ("i686", "i686"),
        ("RISCV64", "riscv64"),
    ],
)
def test_normalize_arch(machine, expected):
    assert normalize_arch(machine) == expected


def test_normalize_arch_current_machine(monkeypatch):
    monkeypatch.setattr(utils.platform, "machine", lambda: "AMD64")
    assert normalize_arch() == "x86_64"


@pytest.mark.parametrize(
    "name, expected",
    [
        ("rocky9", "rocky9"),
        ("Rocky9", "rocky9"),
        ("ubuntu-22", "ubuntu22"),
        ("Ubuntu 22.04", "ubuntu2204"),
        ("open_suse", "opensuse"),
        ("--", ""),
    ],
)
def test_sanitize_distro_name(name, expected):
    assert sanitize_distro_name(name) == expected


@pytest.mark.parametrize(
    "content, expected",
    [
        (
            'NAME="Rocky Linux"\nID="rocky"\nID_LIKE="rhel centos fedora"\n'
            'VERSION_ID="9.3"\n',
            "rocky9",
        ),
        (
            "NAME=\"Ubuntu\"\nID=ubuntu\nVERSION_ID=\"22.04\"\n",
            "ubuntu22",
        ),
        ("ID=debian\nVERSION_ID='12'\n", "debian12"),
        ("# comment\n\nID=arch\nBUILD_ID=rolling\n", "arch"),
        ("ID=opensuse-leap\nVERSION_ID=\"15.5\"\n", "opensuseleap15"),
        ("NAME=Something\n", None),
        ("", None),
    ],
)
def test_parse_os_release(content, expected):
    assert utils._parse_os_release(content) == expected


def test_get_current_distro_non_linux(monkeypatch):
    for platform_name in ("Windows", "Darwin"):
        monkeypatch.setattr(utils.platform, "system", lambda: platform_name)
        assert get_current_distro() is None


def test_get_current_distro_linux(monkeypatch):
    monkeypatch.setattr(utils.platform, "system", lambda: "Linux")
    content = 'ID="rocky"\nVERSION_ID="9.3"\n'
    with mock.patch("builtins.open", mock.mock_open(read_data=content)):
        assert get_current_distro() == "rocky9"


def test_get_current_distro_linux_missing_file(monkeypatch):
    monkeypatch.setattr(utils.platform, "system", lambda: "Linux")
    with mock.patch("builtins.open", side_effect=OSError):
        assert get_current_distro() is None


@pytest.mark.parametrize(
    "args, expected",
    [
        (("windows", None, None), "windows"),
        (("windows", None, "x86_64"), "windows-x86_64"),
        (("windows", None, "AMD64"), "windows-x86_64"),
        (("windows", None, "arm64"), "windows-arm64"),
        (("darwin", None, "arm64"), "darwin-arm64"),
        (("darwin", None, "x86_64"), "darwin-x86_64"),
        (("linux", None, None), "linux"),
        (("linux", "rocky9", None), "linux-rocky9"),
        (("linux", None, "x86_64"), "linux-x86_64"),
        (("linux", "rocky9", "x86_64"), "linux-rocky9-x86_64"),
        (("linux", "ubuntu22", "aarch64"), "linux-ubuntu22-arm64"),
        (("linux", "Ubuntu-22", "arm64"), "linux-ubuntu22-arm64"),
        (("Linux", "", ""), "linux"),
        # Distro is ignored for non-linux platforms
        (("darwin", "rocky9", "arm64"), "darwin-arm64"),
        (("windows", "rocky9", None), "windows"),
    ],
)
def test_get_platform_tag(args, expected):
    assert get_platform_tag(*args) == expected


def test_get_platform_tag_current_platform(monkeypatch):
    monkeypatch.setattr(utils.platform, "system", lambda: "Darwin")
    assert get_platform_tag() == "darwin"
    assert get_platform_tag(arch="arm64") == "darwin-arm64"


@pytest.mark.parametrize(
    "args",
    [
        ("freebsd", None, None),
        ("linux", None, "riscv64"),
        ("linux", "arm64", None),
        ("linux", "arm64", "x86_64"),
    ],
)
def test_get_platform_tag_invalid(args):
    with pytest.raises(ValueError):
        get_platform_tag(*args)


@pytest.mark.parametrize(
    "tag, expected",
    [
        ("windows", ("windows", None, None)),
        ("windows-x86_64", ("windows", None, "x86_64")),
        ("windows-arm64", ("windows", None, "arm64")),
        ("darwin-arm64", ("darwin", None, "arm64")),
        ("darwin-x86_64", ("darwin", None, "x86_64")),
        ("linux", ("linux", None, None)),
        ("linux-rocky9", ("linux", "rocky9", None)),
        ("linux-x86_64", ("linux", None, "x86_64")),
        ("linux-rocky9-x86_64", ("linux", "rocky9", "x86_64")),
        ("linux-ubuntu22-arm64", ("linux", "ubuntu22", "arm64")),
    ],
)
def test_parse_platform_tag(tag, expected):
    assert parse_platform_tag(tag) == expected
    # Roundtrip
    assert get_platform_tag(*expected) == tag


@pytest.mark.parametrize(
    "tag",
    [
        "",
        "freebsd",
        "Windows",
        "windows-rocky9",
        "darwin-rocky9-arm64",
        "linux-",
        "linux-rocky9-",
        "linux-Rocky9",
        "linux-rocky_9",
        "linux-arm64-x86_64",
        "linux-rocky9-riscv64",
        "linux-rocky9-x86_64-extra",
        "linux-rocky-9",
    ],
)
def test_parse_platform_tag_invalid(tag):
    with pytest.raises(ValueError):
        parse_platform_tag(tag)


@pytest.mark.parametrize(
    "args, expected",
    [
        (
            ("linux", "rocky9", "x86_64"),
            [
                "linux-rocky9-x86_64",
                "linux-rocky9",
                "linux-x86_64",
                "linux",
            ],
        ),
        (("linux", "rocky9", None), ["linux-rocky9", "linux"]),
        (("linux", None, "arm64"), ["linux-arm64", "linux"]),
        (("linux", None, None), ["linux"]),
        (("windows", None, "x86_64"), ["windows-x86_64", "windows"]),
        (("darwin", "rocky9", "arm64"), ["darwin-arm64", "darwin"]),
        (("darwin", None, None), ["darwin"]),
    ],
)
def test_get_platform_tag_fallbacks(args, expected):
    assert get_platform_tag_fallbacks(*args) == expected


def test_get_platform_tag_fallbacks_current_platform(monkeypatch):
    monkeypatch.setattr(utils.platform, "system", lambda: "Windows")
    assert get_platform_tag_fallbacks(arch="arm64") == [
        "windows-arm64", "windows"
    ]


# --- Server API request bodies ---
class _FakeResponse:
    data = {}

    def raise_for_status(self, *args, **kwargs):
        pass


def _create_con(monkeypatch):
    con = ServerAPI("http://localhost:0", create_session=False)
    calls = []

    def _fake(method):
        def _func(entrypoint, **kwargs):
            calls.append((method, entrypoint, kwargs))
            return _FakeResponse()
        return _func

    for method in ("get", "post"):
        monkeypatch.setattr(con, method, _fake(method))
    return con, calls


def _installer_kwargs():
    return {
        "filename": "AYON-1.0.0-linux-rocky9-x86_64.tar.gz",
        "version": "1.0.0",
        "python_version": "3.11.9",
        "platform_name": "linux",
        "python_modules": {},
        "runtime_python_modules": {},
        "checksum": "abc",
        "checksum_algorithm": "md5",
        "file_size": 10,
    }


def _package_kwargs():
    return {
        "filename": "package.zip",
        "python_modules": {},
        "source_addons": {},
        "installer_version": "1.0.0",
        "checksum": "abc",
        "checksum_algorithm": "md5",
        "file_size": 10,
        "platform_name": "linux",
    }


def test_get_installers_query(monkeypatch):
    con, calls = _create_con(monkeypatch)
    con.get_installers()
    con.get_installers(
        "1.0.0", "linux", arch="x86_64", distro_short="rocky9"
    )
    assert calls[0][1] == "desktop/installers"
    assert calls[1][1] == (
        "desktop/installers?version=1.0.0&platform=linux"
        "&arch=x86_64&distroShort=rocky9"
    )


def test_create_installer_body(monkeypatch):
    con, calls = _create_con(monkeypatch)
    con.create_installer(**_installer_kwargs())
    body = calls[-1][2]
    # Old servers do not know the keys
    assert "arch" not in body
    assert "distroShort" not in body

    con.create_installer(
        **_installer_kwargs(), arch="x86_64", distro_short="rocky9"
    )
    body = calls[-1][2]
    assert body["arch"] == "x86_64"
    assert body["distroShort"] == "rocky9"


def test_create_dependency_package_body(monkeypatch):
    con, calls = _create_con(monkeypatch)
    con.create_dependency_package(**_package_kwargs())
    body = calls[-1][2]
    assert "arch" not in body
    assert "distroShort" not in body

    con.create_dependency_package(
        **_package_kwargs(), arch="arm64", distro_short="ubuntu22"
    )
    body = calls[-1][2]
    assert body["arch"] == "arm64"
    assert body["distroShort"] == "ubuntu22"
