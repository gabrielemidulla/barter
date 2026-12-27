"""The parts of a deal that come from its template and not from its envelope."""

from typing import Any, Self

from transactor.core import template as core_template
from transactor.core.deal import Deal, Plan
from transactor.core.template import Template
from transactor.protocol import canonical
from transactor.protocol.base import Struct
from transactor.protocol.envelope import Content, Envelope, LinkKind
from transactor.protocol.ids import TemplateName


class DealRules(Struct):
    """The template's rules, saved with each deal."""

    continues: LinkKind | None
    reversed_by: TemplateName | None
    refund_seconds: int | None
    personal: bool = False

    @classmethod
    def of(cls, deal: Deal) -> Self:
        """The rules that an existing deal has."""
        return cls(
            continues=deal.continues,
            reversed_by=deal.reversed_by,
            refund_seconds=deal.refund_seconds,
            personal=deal.personal,
        )

    @classmethod
    def from_template(cls, template: Template[Any]) -> Self:
        """As they are for every deal of this kind."""
        period = template.refund_period
        return cls(
            continues=template.continues,
            reversed_by=template.reversed_by,
            refund_seconds=(
                None if period is None else round(period.total_seconds())
            ),
            personal=core_template.has_personal_data(template.terms),
        )

    def deal(
        self, envelope: Envelope, content: Content, *, public: bool
    ) -> Deal:
        """Put a deal together from these rules and what was signed."""
        return Deal(
            envelope=envelope,
            # The preview is the plan itself, so nothing can differ from what
            # was signed.
            plan=Plan.model_validate_json(
                canonical.canonical_json(content.preview)
            ),
            content=content,
            public=public,
            continues=self.continues,
            reversed_by=self.reversed_by,
            refund_seconds=self.refund_seconds,
            personal=self.personal,
        )
