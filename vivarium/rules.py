"""Правила вивария: что запрещено, о чём предупредить.

block — запрет; critical — усиленное подтверждение; danger и warn — подтверждение; info — к сведению.
"""

from dataclasses import dataclass
from itertools import combinations

from django.db.models import prefetch_related_objects

from .history import TEMPORARY_MOVE_ACTION
from .kinship import format_percentage, has_incomplete_pedigree, kinship
from .models import Animal, Cage, Event, HousingRisk, HousingRiskPermission, Species, TraitPolicy

CAGE_CHANGE_ACTIONS = ("Перемещение", TEMPORARY_MOVE_ACTION, "Рассадка помёта", "Разделение группы", "Возврат из архива")


@dataclass
class Verdict:
    level: str  # block | critical | danger | warn | info | ok
    text: str


class ParentMap(dict):
    # Альтернативная родословная сохраняет установленное родство помёта при спорных именах родителей.
    litter_parents = None


def parent_map(*, changed=None):
    parents = ParentMap()
    litters = {}
    for pk, mother, father, litter in Animal.objects.values_list("pk", "mother_id", "father_id", "litter_id"):
        parents[pk] = changed[1] if changed and changed[0] == pk else (mother, father)
        if litter:
            litters.setdefault(litter, []).append(pk)
    disputed = {}
    for litter, members in litters.items():
        shared = []
        for slot in range(2):
            known = {parents[pk][slot] for pk in members if parents[pk][slot] is not None}
            # Отрицательный ID обозначает общего, ещё не записанного родителя.
            if not known:
                shared.append(-2 * litter - slot)
            elif len(known) == 1:
                shared.append(known.pop())
            else:
                shared.append(None)
        for pk in members:
            parents[pk] = tuple(parent or shared[i] for i, parent in enumerate(parents[pk]))
            if None in shared:
                disputed[pk] = tuple(value if value is not None else -2 * litter - i for i, value in enumerate(shared))
    if disputed:
        parents.litter_parents = {**parents, **disputed}
    return parents


def record_kinship(first, second, parents):
    sexes = (first.sex, second.sex)
    recorded = kinship(first.pk, second.pk, parents, sexes=sexes)
    alternative = getattr(parents, "litter_parents", None)
    if alternative:
        related = kinship(first.pk, second.pk, alternative, sexes=sexes)
        if related.r > recorded.r:
            return related
    return recorded


def kinship_verdicts(female, male, parents=None, *, name_ancestors=True):
    parents = parents if parents is not None else parent_map()
    k = record_kinship(female, male, parents)
    detail = (
        f"{k.relation}. Родство {format_percentage(k.r)}, "
        f"инбридинг потомства {format_percentage(k.inbreeding_of_offspring)}."
    )
    if name_ancestors and k.common_ancestors:
        ids = [pk for pk in k.common_ancestors if pk > 0]
        labels = dict(Animal.objects.filter(pk__in=ids).values_list("pk", "label"))
        if labels:
            detail += " Общие предки – " + ", ".join(labels[i] for i in k.common_ancestors if i in labels) + "."
        if any(i < 0 for i in k.common_ancestors):
            detail += " Связь установлена по разделению одного помёта."
    if k.level == "close":
        return [Verdict("warn", f"Близкое родство – {detail}")], k
    if k.r > 0:
        return [Verdict("info", f"Дальнее родство – {detail}")], k
    if k.level == "unknown":
        return [Verdict("info", f"Родство не установить: {k.unknown_reason}.")], k
    if any(has_incomplete_pedigree(a.pk, parents) for a in (female, male)):
        return [Verdict("info", "Общих предков не найдено, родословная неполная.")], k
    return [Verdict("ok", "Общих предков в известных записях не найдено.")], k


def housing_risk(risk, permitted, blocked, warning):
    return Verdict("critical", warning) if risk in permitted else Verdict("block", blocked)


def opposite_sexes(a, b):
    return {a.sex, b.sex} == {Animal.Sex.FEMALE, Animal.Sex.MALE}


def trait_verdicts(a, b, *, pairing=False, housing=False, permitted=()):
    G = Animal.Gfp
    second = {mark.trait.field_name: mark for mark in b.trait_marks()}
    for first in a.trait_marks():
        other = second.get(first.trait.field_name)
        if other is None or G.NEGATIVE in (first.value, other.value):
            continue
        trait = first.trait if first.trait.pk is not None else other.trait
        if trait.opposite_sex_only and not opposite_sexes(a, b):
            continue
        pair_policy = trait.pairing if pairing else TraitPolicy.ALLOW
        housing_policy = trait.housing if housing else TraitPolicy.ALLOW
        if pairing and trait.pk is None and HousingRisk.GFP_PAIR in permitted:
            pair_policy = TraitPolicy.CONFIRM
        policy, action = pair_policy, "Скрещивание"
        if pair_policy == TraitPolicy.ALLOW or (pair_policy == TraitPolicy.CONFIRM and housing_policy == TraitPolicy.BLOCK):
            policy, action = housing_policy, "Подсадка"
        if policy == TraitPolicy.ALLOW:
            continue
        name = trait.name
        if first.value == other.value == G.POSITIVE:
            level = "block" if policy == TraitPolicy.BLOCK else "critical"
            rule = "запрещена" if action == "Подсадка" else "запрещено"
            if level == "critical":
                rule = "требует усиленного подтверждения"
            yield Verdict(level, f"Оба животных {name}+. {action} {rule} по настройке признака.")
        elif G.POSITIVE in (first.value, other.value):
            yield Verdict("warn", f"Один {name}+, у второго {name}-статус не определён или группа смешанная. Возможна пара {name}+ × {name}+.")
        else:
            yield Verdict("warn", f"{name}-статус обоих не определён или группы смешанные. Возможна пара {name}+ × {name}+.")


def breeding_pair(a, b):
    return a.species == b.species and opposite_sexes(a, b)


def preload_breeding_lines(animals):
    strains = [animal.strain for animal in animals if animal.strain.breeding_restricted]
    prefetch_related_objects(strains, "breeding_lines")


def line_breeding_verdicts(a, b):
    return [
        Verdict("block", f"Линия «{line}» не разрешает скрещивание с линией «{partner}».")
        for line, partner in ((a.strain, b.strain), (b.strain, a.strain))
        if not line.allows_breeding_with(partner)
    ]


def housed_pair_warnings(occupants, parents):
    """Предупреждения о записях, которые уже находятся в одной клетке."""
    for a, b in combinations(occupants, 2):
        pairing = breeding_pair(a, b)
        if pairing and a.sex == Animal.Sex.MALE:
            a, b = b, a
        verdicts = list(trait_verdicts(a, b, pairing=pairing, housing=True))
        if pairing:
            verdicts += line_breeding_verdicts(a, b)
            if parents is None:
                parents = parent_map()
            relatedness, _ = kinship_verdicts(a, b, parents, name_ancestors=False)
            verdicts += relatedness
        reasons = " ".join(v.text for v in verdicts if v.level in ("block", "critical", "warn"))
        if reasons:
            yield f"{a.label} × {b.label}: {reasons}"


def check_pair(female, male):
    verdicts, _ = assess_pair(female, male, permitted=HousingRiskPermission.allowed())
    return verdicts


def assess_pair(female, male, parents=None, *, name_ancestors=True, permitted=()):
    v = []
    if female.sex != Animal.Sex.FEMALE or male.sex != Animal.Sex.MALE:
        v.append(Verdict("block", "Нужно выбрать самку и самца."))
        return v, None
    if female.species != male.species:
        v.append(Verdict("block", "Крыс и мышей ссаживать нельзя."))
        return v, None
    for a in (female, male):
        if a.status != Animal.Status.ALIVE:
            v.append(Verdict("block", f"{a.label} нет в виварии ({a.get_status_display()})."))
    if male.count > 1:
        v.append(
            housing_risk(
                HousingRisk.MALES_WITH_FEMALES, permitted,
                f"В записи {male.label} {male.count} самцов – к самкам можно подсадить только одного. "
                "Сначала отсадите одного самца в отдельную клетку.",
                f"В записи {male.label} {male.count} самцов. При размещении с самкой возможны драки.",
            )
        )
    v += line_breeding_verdicts(female, male)
    v.extend(trait_verdicts(female, male, pairing=True, housing=True, permitted=permitted))
    if female.pregnant:
        v.append(Verdict("warn", f"{female.label} отмечена как беременная."))
    kv, relationship = kinship_verdicts(female, male, parents, name_ancestors=name_ancestors)
    v += kv
    return v, relationship


def _rejoins_original_group(animal, males):
    """При частичном выбытии история связывает архивную запись с остатком группы."""
    if len(males) != 1:
        return False
    departure = animal.events.filter(action__in=("Выбытие", "Выведение", "Возврат из архива")).first()
    if departure is None or departure.action != "Выбытие" or not departure.animals.filter(pk=males[0].pk).exists():
        return False
    return not males[0].events.filter(pk__gt=departure.pk, action__in=CAGE_CHANGE_ACTIONS).exists()


def _were_split_from_same_group(animal, males, target):
    """Части одной группы жили вместе до переноса и с тех пор больше не перемещались."""
    if animal.status != Animal.Status.ALIVE or len(males) != 1:
        return False
    other = males[0]
    moves = Event.objects.filter(animals=animal, cages=target).filter(animals=other)
    if animal.cage_id is None:
        moves = moves.filter(action=TEMPORARY_MOVE_ACTION)
    else:
        moves = moves.filter(action="Перемещение").filter(cages=animal.cage_id)
    move = moves.first()
    return move is not None and not Event.objects.filter(
        pk__gt=move.pk, animals__in=(animal, other), action__in=CAGE_CHANGE_ACTIONS,
    ).exists()


def _destination_health_warnings(target, occupants):
    owners = [(target, f"У клетки {target.label}")]
    owners.extend((animal, f"В клетке {target.label} у записи {animal}") for animal in occupants)
    for owner, description in owners:
        for mark in owner.marks():
            note = f" ({mark.note})" if mark.note else ""
            yield Verdict("warn", f"{description} есть отметка «{mark.title}»{note}.")


def check_move(animal, count, target, parents=None, *, moving_together=(), staying=False, permitted=None):
    """Проверка переноса count животных из записи animal в клетку target."""
    v = []
    if permitted is None:
        permitted = HousingRiskPermission.allowed()
    same_cage = target.pk is not None and animal.cage_id == target.pk
    # Архивная запись занимает место в клетке только после возврата.
    if same_cage and not staying and animal.status != Animal.Status.ARCHIVED:
        v.append(Verdict("block", "Животное уже в этой клетке."))
        return v

    occupants = list(target.alive_animals().select_related("strain__trait_1", "strain__trait_2")) if target.pk else []
    if staying:
        occupants = [other for other in occupants if other.pk != animal.pk]
    same_species = [other for other in occupants if other.species == animal.species]
    if not staying and (target.species != animal.species or len(same_species) != len(occupants)):
        v.append(housing_risk(
            HousingRisk.MIXED_SPECIES, permitted,
            "Крысы и мыши содержатся раздельно: нельзя разместить вместе или в клетке другого вида.",
            f"Клетка {target.label} ({target.get_species_display().lower()}). Перенос между видами или размещение крыс и мышей вместе.",
        ))
        if has_blocks(v):
            return v
    if not staying and occupants:
        v.extend(_destination_health_warnings(target, occupants))
    if occupants:
        preload_breeding_lines([animal, *occupants])
    moving_sex = animal.sex
    males = [a for a in same_species if a.sex == Animal.Sex.MALE]
    females = [a for a in same_species if a.sex == Animal.Sex.FEMALE]
    males_there = sum(a.count for a in males)
    females_there = sum(a.count for a in females)
    males_after = males_there + (count if moving_sex == Animal.Sex.MALE else 0)
    females_after = females_there + (count if moving_sex == Animal.Sex.FEMALE else 0)

    if not staying and moving_sex == Animal.Sex.MALE and males and not (same_cage and _rejoins_original_group(animal, males)):
        same_group = len(males) == len(occupants) and (
            all(other.pk in moving_together for other in males) or _were_split_from_same_group(animal, males, target)
        )
        if same_group:
            v.append(Verdict(
                "danger", f"В клетке {target.label} уже есть самцы из той же группы ({males_there}). "
                "Даже знакомые самцы могут подраться.",
            ))
        else:
            v.append(housing_risk(
                HousingRisk.OTHER_MALES, permitted,
                "В клетке уже есть самцы. Самцов из разных клеток ссаживать нельзя – подерутся.",
                f"В клетке {target.label} уже есть самцы ({males_there}). Есть риск серьёзной драки.",
            ))
    if males_after > 1 and females_after > 0:
        v.append(housing_risk(
            HousingRisk.MALES_WITH_FEMALES, permitted,
            "С самками может сидеть только один самец.",
            f"В клетке {target.label} окажутся самки ({females_after}) и несколько самцов ({males_after}). Есть риск драки.",
        ))

    if males_after and females_after:
        if not target.is_breeding:
            text = f"Самцы и самки окажутся вместе в клетке {target.label}, которая не отмечена для размножения."
            if target.breeding == Cage.Breeding.AUTO and target.breeding_prefix:
                text = f"Самцы и самки окажутся вместе в клетке {target.label}, а клетки для размножения нумеруются с «{target.breeding_prefix}»."
            v.append(Verdict("warn", text))
        parents = parents if parents is not None else parent_map()
    if not staying and len(occupants) > 1:
        for warning in housed_pair_warnings(occupants, parents):
            v.append(Verdict("warn", f"В клетке {target.label} уже вместе {warning}"))

    for other in occupants:
        pairing = breeding_pair(animal, other)
        a, b = (other, animal) if pairing and moving_sex == Animal.Sex.MALE else (animal, other)
        verdicts = list(trait_verdicts(a, b, pairing=pairing, housing=True, permitted=permitted))
        if pairing:
            verdicts += line_breeding_verdicts(a, b)
            relatedness, _ = kinship_verdicts(a, b, parents)
            verdicts += relatedness
        v.extend(Verdict(verdict.level, f"{a.label} × {b.label}: {verdict.text}") for verdict in verdicts if verdict.level != "ok")

    if not staying:
        capacities = [a.strain.cage_capacity for a in [animal, *occupants] if a.strain.cage_capacity is not None]
        capacity = min(capacities, default=None)
        total_after = sum(a.count for a in occupants) + count
        if capacity is not None and total_after > capacity:
            noun = "животных"
            if len(same_species) == len(occupants):
                noun = "мышей" if animal.species == Species.MOUSE else "крыс"
            v.append(Verdict("warn", f"В клетке станет {total_after} {noun} (норма – не больше {capacity})."))
    return v


def has_blocks(verdicts):
    return any(x.level == "block" for x in verdicts)


def has_warnings(verdicts):
    return any(x.level in ("critical", "danger", "warn") for x in verdicts)
