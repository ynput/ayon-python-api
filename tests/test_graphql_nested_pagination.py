"""Pagination of edge fields nested in items of another edge field.

Does not require running AYON server.
"""
import pytest

from ayon_api.graphql_queries import (
    entity_lists_graphql_query,
    versions_graphql_query,
)

from .graphql_fake_server import FakeServer


def _query_link_ids(link_counts, limit=None, links_limit=None):
    versions = [
        {
            "id": f"v{idx}",
            "links": [{"id": f"v{idx}-l{n}"} for n in range(count)],
        }
        for idx, count in enumerate(link_counts)
    ]
    query = versions_graphql_query({"id", "links.id"})
    query.set_variable_value("projectName", "proj")
    query.get_field_by_path("project/versions").set_limit(limit)
    query.get_field_by_path("project/versions/links").set_limit(links_limit)

    server = FakeServer({"project": {"versions": versions}})
    output = query.query(server)
    link_ids = {
        version["id"]: [link["id"] for link in version["links"]]
        for version in output["project"]["versions"]
    }
    return link_ids, len(server.queries)


def _link_ids(link_counts):
    return {
        f"v{idx}": [f"v{idx}-l{n}" for n in range(count)]
        for idx, count in enumerate(link_counts)
    }


@pytest.mark.parametrize("link_counts, query_count", [
    ([5] * 100, 1),
    ([5] * 250, 3),
    # One query for all versions, then all pages of 301 and 700 links
    ([0, 5, 300, 301, 5, 700, 0], 6),
    ([700, 301], 6),
])
def test_only_unfinished_items_are_queried_alone(link_counts, query_count):
    assert _query_link_ids(link_counts) == (
        _link_ids(link_counts), query_count
    )


def test_limit_of_items_with_nested_pages():
    link_ids, _ = _query_link_ids([700] * 5, limit=3)
    assert link_ids == _link_ids([700] * 3)


def test_limit_of_nested_items_is_per_item():
    link_ids, _ = _query_link_ids([5, 0, 5, 1], links_limit=2)
    assert link_ids == _link_ids([2, 0, 2, 1])


def test_unfinished_item_after_inaccessible_items():
    item_counts = [1, 1, 1, 350, 1]
    entity_lists = [
        {
            "id": f"list{idx}",
            "hidden": idx in (1, 2),
            "items": [{"id": f"list{idx}-i{n}"} for n in range(count)],
        }
        for idx, count in enumerate(item_counts)
    ]
    query = entity_lists_graphql_query({"id", "items.id"})
    query.set_variable_value("projectName", "proj")

    server = FakeServer({"project": {"entityLists": entity_lists}})
    output = query.query(server)

    assert [
        (entity_list["id"], len(entity_list["items"]))
        for entity_list in output["project"]["entityLists"]
    ] == [("list0", 1), ("list3", 350), ("list4", 1)]
