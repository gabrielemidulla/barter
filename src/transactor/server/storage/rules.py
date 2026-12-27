"""The parts of a deal that come from its template and not from its envelope."""

from typing import Any, Self

from transactor.core.deal import Deal, Plan
from transactor.core.template import Template, has_personal_data
from transactor.protocol.canonical import canonical_json
from transactor.protocol.envelope import Content, Envelope, LinkKind
from transactor.protocol.ids import TemplateName
from transactor.protocol.struct import Struct


class DealRules(Struct):
    continues: LinkKind | None
    reversed_by: TemplateName | None
    refund_seconds: int | None
    personal: bool = False

    @classmethod
    def of(cls, deal: Deal) -> Self:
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
            refund_seconds=None if period is None else round(period.total_seconds()),
            personal=has_personal_data(template.terms),
        )

    def deal(self, envelope: Envelope, content: Content, *, public: bool) -> Deal:
        return Deal(
            envelope=envelope,
            # The preview is the plan itself, so nothing can differ from what was signed.
            plan=Plan.model_validate_json(canonical_json(content.preview)),
            content=content,
            public=public,
            continues=self.continues,
            reversed_by=self.reversed_by,
            refund_seconds=self.refund_seconds,
            personal=self.personal,
        )
