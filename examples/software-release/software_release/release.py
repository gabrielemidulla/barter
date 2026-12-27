"""One version of a product, which goes live completely or not at all."""

from collections.abc import Sequence
from datetime import timedelta
from typing import override

from pydantic import Field

from barter.templates import (
    OPERATOR,
    Action,
    Amount,
    Asset,
    AssetName,
    AtLeast,
    Call,
    Name,
    Request,
    RoleName,
    ServiceName,
    Template,
    TemplateError,
    TemplateName,
    Terms,
)

DEVELOPER = RoleName("developer")
SECURITY, OPERATIONS = RoleName("security"), RoleName("operations")
DEPLOYMENTS, DEPLOY = ServiceName("deployments"), Name("deploy")


# --8<-- [start:terms]
class Part(Terms):
    """One program of the product."""

    name: Name
    """Such as api or website."""
    image: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    """The digest of the image. A tag could point to another image later."""


class ReleaseTerms(Terms):
    """What all three teams sign."""

    version: str = Field(min_length=1, max_length=50)
    changes: str = Field(min_length=1, max_length=5000)
    """What is new, for the teams that review it."""
    parts: tuple[Part, ...] = Field(min_length=1, max_length=20)
    """In the order in which they go live."""


# --8<-- [end:terms]


class SoftwareRelease(Template[ReleaseTerms]):
    """A deal that puts every part of one version live."""

    name = TemplateName("software-release")
    version = 1
    about = (
        "Put a new version live. The developer creates it. Security and"
        " operations review the images and accept. At the commit, the parts go"
        " live one after the other. If one fails, the earlier ones go back to"
        " the version before. Only teams that hold a badge can review."
    )
    initiator = DEVELOPER
    others = (SECURITY, OPERATIONS)
    services = (DEPLOYMENTS,)
    expires_after = timedelta(days=1)
    expires_at_most = timedelta(days=7)

    @property
    @override
    def terms(self) -> type[ReleaseTerms]:
        return ReleaseTerms

    # --8<-- [start:badges]
    @override
    def conditions(self, request: Request[ReleaseTerms]) -> Sequence[AtLeast]:
        """The developer chooses the reviewers, so they have to prove it."""
        return [
            AtLeast(
                role, Asset(OPERATOR, AssetName(f"{role}-badge")), Amount("1")
            )
            for role in (SECURITY, OPERATIONS)
        ]

    # --8<-- [end:badges]

    # --8<-- [start:actions]
    @override
    def actions(self, request: Request[ReleaseTerms]) -> Sequence[Action]:
        """One call for each part. If one fails, the earlier ones are undone."""
        terms = request.terms
        if len({part.name for part in terms.parts}) < len(terms.parts):
            raise TemplateError("each part can be in a release only once")
        return [
            Call(
                service=DEPLOYMENTS,
                operation=DEPLOY,
                request={
                    "part": part.name,
                    "image": part.image,
                    "version": terms.version,
                },
                amounts=[],
                wait_at_most=timedelta(minutes=30),
            )
            for part in terms.parts
        ]

    # --8<-- [end:actions]
