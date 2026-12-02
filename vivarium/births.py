"""Роды: новый помёт у самки одной кнопкой (PLAN.md, «Что ещё понадобится», п. 1)."""

from django.db import transaction

from .models import Animal, Species

GFP_CARRIERS = {Animal.Gfp.POSITIVE, Animal.Gfp.MIXED, Animal.Gfp.UNKNOWN}


class BirthUnavailable(Exception):
    """У записи больше нет действующей отметки беременности."""


def litter_strain(mother, father):
    """Линия помёта. У GFP × C57Bl6 — линия родителя-носителя GFP, иначе линия матери."""
    if father is None or father.strain_id == mother.strain_id:
        return mother.strain
    if father.gfp in GFP_CARRIERS and mother.gfp not in GFP_CARRIERS:
        return father.strain
    return mother.strain


def litter_gfp(mother, father):
    """GFP помёта до проверки фонариком: «не определён», если GFP мог передаться; иначе GFP−."""
    if mother.species != Species.MOUSE:
        return Animal.Gfp.NA
    parents = [mother.gfp] + ([father.gfp] if father else [])
    if all(g == Animal.Gfp.NA for g in parents) and father is not None:
        return Animal.Gfp.NA
    if father is None or any(g in GFP_CARRIERS for g in parents):
        return Animal.Gfp.UNKNOWN
    return Animal.Gfp.NEGATIVE


@transaction.atomic
def register_birth(mother, father, birth_date, alive, dead, label):
    """Записать роды: живые — помёт в клетке матери, погибшие — сразу в архив. Отметка беременности снимается.

    Возвращает (помёт или None, запись погибших или None).
    """
    updated = Animal.objects.filter(
        pk=mother.pk, status=Animal.Status.ALIVE, sex=Animal.Sex.FEMALE, pregnant=True,
    ).update(pregnant=False)
    if not updated:
        raise BirthUnavailable

    common = dict(
        sex=Animal.Sex.UNKNOWN, birth_date=birth_date, strain=litter_strain(mother, father),
        gfp=litter_gfp(mother, father), mother=mother, father=father,
    )
    litter = Animal.objects.create(label=label, count=alive, cage=mother.cage, **common) if alive else None
    lost = None
    if dead:
        lost = Animal.objects.create(
            label=label, count=dead, cage=mother.cage, status=Animal.Status.ARCHIVED, death_date=birth_date,
            death_cause=Animal.Cause.UNKNOWN, death_note="погибли при родах или в первые дни", **common,
        )
    mother.pregnant = False
    return litter, lost
