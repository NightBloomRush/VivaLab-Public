"""Правила вивария: что запрещено, о чём предупредить.

block — действие невозможно; danger и warn — нужно подтверждение; info — к сведению.
"""

from dataclasses import dataclass

from .kinship import format_percentage, has_incomplete_pedigree, kinship
from .models import Animal, Event, Species

MAX_MICE_PER_CAGE = 6
CAGE_CHANGE_ACTIONS = ("Перемещение", "Рассадка помёта", "Разделение группы", "Возврат из архива")


@dataclass
class Verdict:
    level: str  # block | danger | warn | info | ok
    text: str


def parent_map():
    return {a: (m, f) for a, m, f in Animal.objects.values_list("id", "mother_id", "father_id")}


def kinship_verdicts(female, male, parents=None, *, name_ancestors=True):
    parents = parents if parents is not None else parent_map()
    k = kinship(female.pk, male.pk, parents, sexes=(female.sex, male.sex))
    detail = (
        f"{k.relation}. Родство {format_percentage(k.r)}, "
        f"инбридинг потомства {format_percentage(k.inbreeding_of_offspring)}."
    )
    if name_ancestors and k.common_ancestors:
        labels = dict(Animal.objects.filter(pk__in=k.common_ancestors).values_list("pk", "label"))
        detail += " Общие предки – " + ", ".join(labels.get(i, "?") for i in k.common_ancestors) + "."
    if k.level == "close":
        return [Verdict("warn", f"Близкое родство – {detail}")], k
    if k.r > 0:
        return [Verdict("info", f"Дальнее родство – {detail}")], k
    if k.level == "unknown":
        return [Verdict("info", f"Родство не установить: {k.unknown_reason}.")], k
    if any(has_incomplete_pedigree(a.pk, parents) for a in (female, male)):
        return [Verdict("info", "Общих предков не найдено, родословная неполная.")], k
    return [Verdict("ok", "Общих предков в известных записях не найдено.")], k


def gfp_verdicts(a, b):
    G = Animal.Gfp
    pair = {a.gfp, b.gfp}
    if a.gfp == G.POSITIVE and b.gfp == G.POSITIVE:
        return [Verdict("block", "Оба животных GFP+: гомозиготы по GFP нежизнеспособны, пару GFP × GFP ссаживать нельзя.")]
    if G.POSITIVE in pair and (G.MIXED in pair or G.UNKNOWN in pair):
        return [Verdict("warn", "Один GFP+, у второго GFP-статус не определён (смешанная группа): возможна пара GFP × GFP.")]
    if pair <= {G.MIXED, G.UNKNOWN} and pair & {G.MIXED, G.UNKNOWN}:
        return [Verdict("warn", "GFP-статус обоих не определён: возможна пара GFP × GFP.")]
    return []


def check_pair(female, male):
    verdicts, _ = assess_pair(female, male)
    return verdicts


def assess_pair(female, male, parents=None, *, name_ancestors=True):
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
            Verdict(
                "block",
                f"В записи {male.label} {male.count} самцов – к самкам можно подсадить только одного. "
                "Сначала отсадите одного самца в отдельную клетку.",
            )
        )
    v += gfp_verdicts(female, male)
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


def _were_split_between_cages(animal, males, target):
    """Части одной группы жили вместе до переноса и с тех пор остались в этих клетках."""
    if animal.status != Animal.Status.ALIVE or animal.cage_id is None or len(males) != 1:
        return False
    other = males[0]
    move = (
        Event.objects.filter(action="Перемещение", animals=animal, cages=animal.cage_id)
        .filter(animals=other, cages=target).first()
    )
    return move is not None and not Event.objects.filter(
        pk__gt=move.pk, animals__in=(animal, other), action__in=CAGE_CHANGE_ACTIONS,
    ).exists()


def check_move(animal, count, target, parents=None, *, moving_together=(), staying=False):
    """Проверка переноса count животных из записи animal в клетку target."""
    v = []
    if target.species != animal.species:
        v.append(Verdict("block", "Крысы и мыши содержатся раздельно: нельзя перенести в клетку другого вида."))
        return v
    same_cage = target.pk is not None and animal.cage_id == target.pk
    # Архивная запись занимает место в клетке только после возврата.
    if same_cage and not staying and animal.status != Animal.Status.ARCHIVED:
        v.append(Verdict("block", "Животное уже в этой клетке."))
        return v

    occupants = list(target.alive_animals().select_related("strain")) if target.pk else []
    if staying:
        occupants = [other for other in occupants if other.pk != animal.pk]
    moving_sex = animal.sex
    males = [a for a in occupants if a.sex == Animal.Sex.MALE]
    males_there = sum(a.count for a in males)
    females_there = sum(a.count for a in occupants if a.sex == Animal.Sex.FEMALE)
    males_after = males_there + (count if moving_sex == Animal.Sex.MALE else 0)
    females_after = females_there + (count if moving_sex == Animal.Sex.FEMALE else 0)

    if not staying and moving_sex == Animal.Sex.MALE and males and not (same_cage and _rejoins_original_group(animal, males)):
        same_group = len(males) == len(occupants) and (
            all(other.pk in moving_together for other in males) or _were_split_between_cages(animal, males, target)
        )
        if same_group:
            v.append(Verdict(
                "danger", f"В клетке {target.label} уже есть самцы из той же группы ({males_there}). "
                "Даже знакомые самцы могут подраться.",
            ))
        else:
            v.append(Verdict("block", "В клетке уже есть самцы. Самцов из разных клеток ссаживать нельзя – подерутся."))
    if males_after > 1 and females_after > 0:
        v.append(Verdict("block", "С самками может сидеть только один самец."))

    if males_after and females_after:
        if not target.is_breeding:
            v.append(Verdict("warn", f"Самцы и самки окажутся вместе в клетке {target.label}, а клетки для размножения нумеруются с «Б» (Б1, Б2…)."))
        parents = parents if parents is not None else parent_map()
        partners = [a for a in occupants if a.sex != moving_sex and a.sex != Animal.Sex.UNKNOWN]
        if moving_sex != Animal.Sex.UNKNOWN:
            for other in partners:
                female, male = (animal, other) if moving_sex == Animal.Sex.FEMALE else (other, animal)
                v += gfp_verdicts(female, male)
                kv, _ = kinship_verdicts(female, male, parents)
                v += [Verdict(x.level, f"{female.label} × {male.label}: {x.text}") for x in kv if x.level != "ok"]

    total_after = sum(a.count for a in occupants) + count
    if not staying and target.species == Species.MOUSE and total_after > MAX_MICE_PER_CAGE:
        v.append(Verdict("warn", f"В клетке станет {total_after} мышей (норма – не больше {MAX_MICE_PER_CAGE})."))
    return v


def has_blocks(verdicts):
    return any(x.level == "block" for x in verdicts)


def has_warnings(verdicts):
    return any(x.level in ("danger", "warn") for x in verdicts)
