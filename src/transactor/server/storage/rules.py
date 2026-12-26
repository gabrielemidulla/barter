"""The parts of a deal that come from its template and not from its envelope."""

from typing import Self

from transactor.core.deal import Deal, Plan
from transactor.protocol.canonical import canonical_json
from transactor.protocol.envelope import Content, Envelope, LinkKind
from transactor.protocol.ids import TemplateName
from transactor.protocol.struct import Struct


class DealRules(Struct):
    continues: LinkKind | None
    reversed_by: TemplateName | None
    refund_seconds: int | None

    @classmethod
    def of(cls, deal: Deal) -> Self:
        return cls(
            continues=deal.continues,
            reversed_by=deal.reversed_by,
            refund_seconds=deal.refund_seconds,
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
        )
