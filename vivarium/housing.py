from json import dumps

from django.core.signing import Signer
from django.utils.crypto import constant_time_compare

from .rules import has_blocks, has_warnings


def target_key(cage, *, new=False):
    if cage is not None:
        return [None if new else cage.pk, cage.species, cage.label]


class HousingConfirmation:
    """Сверяет подтверждение с действием и рисками, рассчитанными при сохранении."""

    def __init__(self, request, animal, placement, verdicts, *, new=False):
        self.blocked = has_blocks(verdicts)
        self.required = not self.blocked and has_warnings(verdicts)
        self.critical = self.required and any(v.level == "critical" for v in verdicts)
        self.fight = self.required and any(v.level == "danger" for v in verdicts)
        self.token = ""
        if self.required:
            risks = [(v.level, v.text) for v in verdicts if v.level in ("critical", "danger", "warn")]
            subject = [None if new else animal.pk, animal.cage_id, animal.count, animal.label,
                       animal.sex, animal.gfp, animal.strain_id, animal.status, animal.trait_values]
            value = dumps([request.user.pk, request.resolver_match.url_name, subject, placement, risks], sort_keys=True)
            self.token = Signer(salt="vivarium.housing").signature(value)

        self.accepted = not self.blocked and (
            not self.required or constant_time_compare(request.POST.get("confirm", ""), self.token)
        )
        if self.critical:
            self.accepted = self.accepted and request.POST.get("confirm_risk", "").strip().casefold() == "подтверждаю"

        self.history = ""
        if self.accepted and self.critical:
            risks = dict.fromkeys(v.text for v in verdicts if v.level in ("critical", "danger"))
            self.history = " Особый риск подтверждён. " + " ".join(risks)
        elif self.accepted and self.fight:
            self.history = " Риск драки подтверждён."
