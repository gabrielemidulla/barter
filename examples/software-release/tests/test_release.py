"""Tries the deal in every situation that it can get into."""

import pytest
from software_release.release import (
    DEPLOY,
    Part,
    ReleaseTerms,
    SoftwareRelease,
)

from barter.simulation.template_check import checker
from barter.simulation.template_check.checker import Example
from barter.templates import Name

API = Part(name=Name("api"), image=f"sha256:{'a' * 64}")
WEBSITE = Part(name=Name("website"), image=f"sha256:{'b' * 64}")


def example(*parts: Part) -> Example:
    terms = ReleaseTerms(version="2.4.0", changes="Faster search.", parts=parts)
    return Example(SoftwareRelease(), terms, moves_nothing=(DEPLOY,))


RELEASE = example(API, WEBSITE)


def test_it_always_ends_completely_or_not_at_all() -> None:
    assert checker.problems(RELEASE) == []


def test_a_part_is_released_only_once() -> None:
    [problem] = checker.problems(example(API, API))
    assert "only once" in problem


def test_a_tag_is_not_enough() -> None:
    with pytest.raises(ValueError, match="image"):
        Part(name=Name("api"), image="shop/api:latest")
