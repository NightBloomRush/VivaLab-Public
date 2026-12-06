"""Роды: новый помёт у самки одной кнопкой (PLAN.md, «Что ещё понадобится», п. 1)."""

from django.db import transaction

from .models import Animal, Trait

POSSIBLE_TRAIT_VALUES = {Animal.Gfp.POSITIVE, Animal.Gfp.MIXED, Animal.Gfp.UNKNOWN}


class BirthUnavailable(Exception):
    """У записи больше нет действующей отметки беременности."""


def _line_has_preferred_trait(animal):
    return any(
        trait.birth_policy == Trait.BirthPolicy.LINE and animal.recorded_trait_value(trait) in POSSIBLE_TRAIT_VALUES
        for trait in animal.strain.traits()
    )


def litter_strain(mother, father):
    """Линия отца применяется, если только у него сработало правило признака."""
    if (
        father and father.strain_id != mother.strain_id
        and _line_has_preferred_trait(father) and not _line_has_preferred_trait(mother)
    ):
        return father.strain
    return mother.strain


def litter_trait_value(trait, mother, father):
    if trait.birth_policy == Trait.BirthPolicy.UNKNOWN or father is None:
        return Animal.Gfp.UNKNOWN
    parents = [parent.recorded_trait_value(trait) for parent in (mother, father) if trait in parent.strain.traits()]
    if parents and all(value == Animal.Gfp.NEGATIVE for value in parents):
        return Animal.Gfp.NEGATIVE
    return Animal.Gfp.UNKNOWN


@transaction.atomic
def register_birth(mother, father, birth_date, alive, dead, label, *, strain=None):
    """Записать роды: живые — помёт в клетке матери, погибшие — сразу в архив. Отметка беременности снимается.

    Возвращает (помёт или None, запись погибших или None).
    """
    updated = Animal.objects.filter(
        pk=mother.pk, status=Animal.Status.ALIVE, sex=Animal.Sex.FEMALE, pregnant=True,
    ).update(pregnant=False)
    if not updated:
        raise BirthUnavailable

    strain = strain or litter_strain(mother, father)
    traits = [(trait, litter_trait_value(trait, mother, father)) for trait in strain.traits()]
    common = dict(label=label, sex=Animal.Sex.UNKNOWN, birth_date=birth_date, strain=strain, mother=mother, father=father, cage=mother.cage)
    litter = Animal(count=alive, **common) if alive else None
    lost = None
    if dead:
        lost = Animal(
            count=dead, status=Animal.Status.ARCHIVED, death_date=birth_date,
            death_cause=Animal.Cause.UNKNOWN, death_note="погибли при родах или в первые дни", **common,
        )
    for record in (litter, lost):
        if record is not None:
            for trait, value in traits:
                record.store_trait_value(trait, value)
            record.save()
    members = [record for record in (litter, lost) if record is not None]
    litter_id = members[0].pk
    Animal.objects.filter(pk__in=[record.pk for record in members]).update(litter_id=litter_id)
    for record in members:
        record.litter_id = litter_id
    mother.pregnant = False
    return litter, lost
