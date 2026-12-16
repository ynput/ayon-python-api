"""Slugified names must be valid on the AYON server."""
from __future__ import annotations

import re

import pytest

from ayon_api import slugify_project_name, slugify_string
from ayon_api.constants import PROJECT_NAME_REGEX
from ayon_api.entity_hub import ProjectStatus

# 'NAME_REGEX' of the AYON server, used for folder, task, product names
ENTITY_NAME_REGEX = re.compile(
    r"^[a-zA-Z0-9_]([a-zA-Z0-9_\.\-]*[a-zA-Z0-9_])?$"
)


@pytest.mark.parametrize(
    "label, expected",
    [
        ("sh010", "sh010"),
        ("sq-01", "sq-01"),
        ("sh010.v2", "sh010.v2"),
        ("my seq", "my_seq"),
        ("-sq-01.", "sq-01"),
        ("a. b", "a_b"),
        ("a .-. b", "a_b"),
        ("Šot 01/sub", "Sot_01_sub"),
    ],
)
def test_slugify_string(label, expected):
    name = slugify_string(label)
    assert name == expected
    assert ENTITY_NAME_REGEX.match(name)


def test_slugify_string_without_strip():
    assert slugify_string("-sq-01. b", strip_chars="") == "-sq-01._b"


@pytest.mark.parametrize(
    "label, expected",
    [
        ("my_project", "my_project"),
        ("my-project", "my_project"),
        ("my.project 2", "my_project_2"),
        ("-Prój.", "Proj"),
    ],
)
def test_slugify_project_name(label, expected):
    name = slugify_project_name(label)
    assert name == expected
    assert PROJECT_NAME_REGEX.match(name)


def test_status_names_match_across_separators():
    assert (
        ProjectStatus.slugify_name("In Progress")
        == ProjectStatus.slugify_name("in-progress")
        == ProjectStatus.slugify_name("In.Progress")
    )
