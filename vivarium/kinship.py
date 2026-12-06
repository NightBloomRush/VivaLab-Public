"""Расчёт родства по родословной.

Чистые функции без Django: на вход словарь {id: (mother_id, father_id)}.
Коэффициент родства — по Райту: сумма (1/2)^(n1+n2) по всем путям через общих предков,
где пути от двух животных к предку не проходят через одних и тех же особей.
Вклад пути умножается на 1 + F общего предка в пределах известной родословной.
"""

from dataclasses import dataclass, field
from functools import lru_cache

MAX_DEPTH = 8

CLOSE_THRESHOLD = 1 / 8  # кузены = 1/8; родители, сиблинги, тёти/дяди — больше
DISTANT_THRESHOLD = 1 / 64
HIGH_INBREEDING_THRESHOLD = CLOSE_THRESHOLD / 2

SEX_INDEX = {"F": 0, "M": 1}
ANCESTOR_NAMES = {
    1: ("мать", "отец", "родитель"),
    2: ("бабушка", "дедушка", "предок"),
    3: ("прабабушка", "прадедушка", "предок"),
    4: ("прапрабабушка", "прапрадедушка", "предок"),
}
DESCENDANT_NAMES = {
    1: ("дочь", "сын", "потомок"),
    2: ("внучка", "внук", "потомок"),
    3: ("правнучка", "правнук", "потомок"),
    4: ("праправнучка", "праправнук", "потомок"),
}
COUSIN_DEGREES = {2: "двоюродные", 3: "троюродные", 4: "четвероюродные"}
COLLATERAL_NAMES = {
    (1, 2): (("тётя", "дядя", "тётя или дядя"), ("племянница", "племянник", "племянница или племянник")),
    (1, 3): (
        ("двоюродная бабушка", "двоюродный дедушка", "двоюродная бабушка или дедушка"),
        ("внучатая племянница", "внучатый племянник", "внучатая племянница или племянник"),
    ),
    (2, 3): (
        ("двоюродная тётя", "двоюродный дядя", "двоюродная тётя или дядя"),
        ("двоюродная племянница", "двоюродный племянник", "двоюродная племянница или племянник"),
    ),
}


def sexed_name(sex, names):
    return names[SEX_INDEX.get(sex, 2)]


def ancestor_name(generation, sex):
    names = ANCESTOR_NAMES.get(generation)
    return sexed_name(sex, names) if names else "предок"


def format_percentage(coefficient):
    value = f"{100 * coefficient:.3f}".rstrip("0").rstrip(".").replace(".", ",")
    return f"{value} %"


def has_incomplete_pedigree(animal_id, parents):
    """Не все родители, бабушки и дедушки известны."""
    return any(None in parents.get(parent, (None, None)) for parent in parents.get(animal_id, (None, None)))


def upward_paths(start, parents, max_depth=MAX_DEPTH):
    """Все пути вверх по родословной: кортежи (start, родитель, дед, ...), включая (start,)."""
    paths = []
    stack = [(start,)]
    while stack:
        path = stack.pop()
        paths.append(path)
        if len(path) > max_depth:
            continue
        for p in parents.get(path[-1], (None, None)):
            if p is not None and p not in path:
                stack.append(path + (p,))
    return paths


@dataclass
class Kinship:
    r: float = 0.0
    n1: int | None = None  # поколений от первого животного до ближайшего общего предка
    n2: int | None = None
    full_siblings: bool = False
    common_ancestors: list = field(default_factory=list)  # id ближайших общих предков
    unknown_reason: str = ""
    ancestor_paths: list = field(default_factory=list)  # кратчайшая пара путей для каждого предка, который вошёл в расчёт
    sexes: tuple[str | None, str | None] = (None, None)

    @property
    def closest_paths(self):
        return self.ancestor_paths[:len(self.common_ancestors)]

    @property
    def inbreeding_of_offspring(self):
        return self.r / 2

    @property
    def level(self):
        if self.unknown_reason and self.r == 0:
            return "unknown"
        if self.r >= CLOSE_THRESHOLD:
            return "close"
        if self.r >= DISTANT_THRESHOLD:
            return "distant"
        return "none"

    @property
    def relation(self):
        if self.n1 is None:
            return "общих предков не найдено"
        a, b = self.n1, self.n2
        first_sex, second_sex = self.sexes
        if a > b:
            a, b = b, a
            first_sex, second_sex = second_sex, first_sex
        if a == 0:
            if b not in DESCENDANT_NAMES:
                return f"предок и потомок ({b} поколений)"
            return f"{ancestor_name(b, first_sex)} и {sexed_name(second_sex, DESCENDANT_NAMES[b])}"
        if a == b and (a == 1 or a in COUSIN_DEGREES):
            siblings = "братья и сёстры"
            if first_sex in SEX_INDEX and second_sex in SEX_INDEX:
                siblings = sexed_name(first_sex, ("сёстры", "братья", "")) if first_sex == second_sex else "брат и сестра"
            if a == 1:
                return f"родные {siblings}" if self.full_siblings else f"{siblings} с одним общим родителем"
            return f"{COUSIN_DEGREES[a]} {siblings}"
        if (a, b) in COLLATERAL_NAMES:
            older, younger = COLLATERAL_NAMES[a, b]
            return f"{sexed_name(first_sex, older)} и {sexed_name(second_sex, younger)}"
        return f"дальние родственники ({a}+{b} поколений до общего предка)"


def common_paths(x, y, parents, depth):
    by_end = {}
    for path in upward_paths(y, parents, depth):
        by_end.setdefault(path[-1], []).append(path)
    for first in upward_paths(x, parents, depth):
        for second in by_end.get(first[-1], ()):
            if set(first).intersection(second) == {first[-1]}:
                yield first, second


def kinship(x, y, parents, *, sexes=(None, None)):
    """Родство между двумя записями. x == y — сиблинги из одной группы."""
    @lru_cache(maxsize=None)
    def inbreeding(node, depth):
        mother, father = parents.get(node, (None, None))
        if depth < 1 or mother is None or father is None:
            return 0.0
        return sum(contribution(p1, p2, depth - 1) for p1, p2 in common_paths(mother, father, parents, depth - 1)) / 2

    def contribution(p1, p2, depth):
        n1, n2 = len(p1) - 1, len(p2) - 1
        return 0.5 ** (n1 + n2) * (1 + inbreeding(p1[-1], depth - max(n1, n2)))

    if x == y:
        known = [p for p in parents.get(x, ()) if p is not None]
        if not known:
            return Kinship(unknown_reason="одна группа, родители неизвестны – могут быть и неродственными")
        # Для двух животных одной группы каждый общий родитель даёт вклад (1+F)/4.
        r = 0.5 + sum(inbreeding(p, MAX_DEPTH - 1) for p in known) / 4 + inbreeding(x, MAX_DEPTH)
        return Kinship(r=r, n1=1, n2=1, full_siblings=len(known) == 2, sexes=sexes, common_ancestors=known)

    result = Kinship(sexes=sexes)
    best = None
    paths_by_ancestor = {}
    for p1, p2 in common_paths(x, y, parents, MAX_DEPTH):
        n1, n2 = len(p1) - 1, len(p2) - 1
        result.r += contribution(p1, p2, MAX_DEPTH)
        key = (n1 + n2, max(n1, n2))
        ancestor = p1[-1]
        known = paths_by_ancestor.get(ancestor)
        if known is None or key < known[0]:
            paths_by_ancestor[ancestor] = (key, (p1, p2))
        if best is None or key < best:
            best = key
            result.n1, result.n2 = n1, n2

    ordered = sorted(paths_by_ancestor, key=lambda ancestor: (paths_by_ancestor[ancestor][0], ancestor))
    result.ancestor_paths = [paths_by_ancestor[ancestor][1] for ancestor in ordered]
    result.common_ancestors = [ancestor for ancestor in ordered if paths_by_ancestor[ancestor][0] == best]
    result.full_siblings = result.n1 == 1 and result.n2 == 1 and len(result.common_ancestors) >= 2

    if best is None:
        missing = [lbl for lbl, node in (("первого", x), ("второго", y)) if parents.get(node, (None, None)) == (None, None)]
        if missing:
            result.unknown_reason = "нет данных о родителях " + " и ".join(missing) + " животного"
    return result
