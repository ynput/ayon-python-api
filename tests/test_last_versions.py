"""Tests of latest version queries with inactive versions.

Latest version must be the latest version with the requested active state,
also when the newest version is inactive. Servers 1.18.0 and newer resolve it,
older servers use a client side fallback. Both are tested.

To run use: pytest --envfile {environment path}.
Make sure you have set AYON_SERVER_URL and AYON_API_KEY in your environment.
"""

import pytest

from ayon_api import (
    create_folder,
    create_product,
    create_version,
    delete_folder,
    get_last_version_by_product_id,
    get_last_version_by_product_name,
    get_last_versions,
    get_versions,
    get_server_api_connection,
)

from .conftest import project_entity_fixture  # noqa: F401

# Active state of versions v001, v002, ... of each product
PRODUCTS = {
    "allActive": [True, True],
    "newestInactive": [True, False],
    "twoNewestInactive": [True, True, False, False],
    "allInactive": [False, False],
}
# Product with a hero version pointing to v002
HERO_PRODUCT = "twoNewestInactive"


def _expected_version(actives, active):
    """Highest version number with matching active state."""
    versions = [
        version
        for version, version_active in enumerate(actives, start=1)
        if active is None or version_active is active
    ]
    if versions:
        return max(versions)
    return None


@pytest.fixture(autouse=True, params=["server", "fallback"])
def latest_resolution(request, monkeypatch):
    """Run each test with server and client side resolution of latest."""
    con = get_server_api_connection()
    if request.param == "fallback":
        monkeypatch.setattr(
            con, "get_server_version_tuple", lambda: (1, 17, 0, "", "")
        )
    elif con.get_server_version_tuple() < (1, 18, 0):
        pytest.skip("Server resolves latest active version since 1.18.0")


@pytest.fixture
def products_fixture(project_entity_fixture):  # noqa: F811
    project_name = project_entity_fixture["name"]
    folder_id = create_folder(
        project_name, "last_versions", folder_type="Folder"
    )
    product_ids = {}
    for product_name, actives in PRODUCTS.items():
        product_id = create_product(
            project_name, product_name, "model", folder_id
        )
        product_ids[product_name] = product_id
        for version, active in enumerate(actives, start=1):
            create_version(project_name, version, product_id, active=active)

    create_version(project_name, -2, product_ids[HERO_PRODUCT])

    yield project_name, folder_id, product_ids

    delete_folder(project_name, folder_id, force=True)


@pytest.mark.parametrize("active", [True, False, None])
def test_get_last_versions(products_fixture, active):
    """Latest version of each product with the requested active state."""
    project_name, _, product_ids = products_fixture

    last_versions = get_last_versions(
        project_name,
        product_ids.values(),
        active=active,
        fields={"id", "version", "active"},
    )

    assert set(last_versions) == set(product_ids.values())
    for product_name, actives in PRODUCTS.items():
        version_entity = last_versions[product_ids[product_name]]
        expected = _expected_version(actives, active)
        if expected is None:
            assert version_entity is None, product_name
            continue

        assert version_entity is not None, product_name
        assert version_entity["version"] == expected, product_name
        if active is not None:
            assert version_entity["active"] is active, product_name


@pytest.mark.parametrize("active", [True, False, None])
def test_get_last_version_by_product_id(products_fixture, active):
    project_name, _, product_ids = products_fixture

    for product_name, actives in PRODUCTS.items():
        version_entity = get_last_version_by_product_id(
            project_name,
            product_ids[product_name],
            active=active,
            fields={"id", "version"},
        )
        expected = _expected_version(actives, active)
        if expected is None:
            assert version_entity is None, product_name
        else:
            assert version_entity["version"] == expected, product_name


def test_get_last_version_by_product_name(products_fixture):
    """Latest active version with all default fields."""
    project_name, folder_id, _ = products_fixture

    for product_name, actives in PRODUCTS.items():
        version_entity = get_last_version_by_product_name(
            project_name, product_name, folder_id
        )
        expected = _expected_version(actives, True)
        if expected is None:
            assert version_entity is None, product_name
            continue

        assert version_entity["version"] == expected, product_name
        assert version_entity["active"] is True
        # Default fields are queried for the latest version
        assert "attrib" in version_entity


@pytest.mark.parametrize("hero", [True, False])
def test_get_versions_latest_with_hero(products_fixture, hero):
    """Hero version is still returned next to the latest active version."""
    project_name, _, product_ids = products_fixture

    versions = {
        version_entity["version"]
        for version_entity in get_versions(
            project_name,
            product_ids=[product_ids[HERO_PRODUCT]],
            latest=True,
            hero=hero,
            fields={"id", "version"},
        )
    }

    if hero:
        assert versions == {-2, 2}
    else:
        assert versions == {2}
