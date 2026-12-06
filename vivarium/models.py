from calendar import monthrange
from dataclasses import dataclass
from datetime import date

from django.core.validators import MinValueValidator
from django.db import models
from django.db.models.functions import Lower
from django.utils import timezone
from django.utils.functional import cached_property
from django.urls import reverse


class Species(models.TextChoices):
    RAT = "rat", "Крысы"
    MOUSE = "mouse", "Мыши"


class HousingRisk(models.TextChoices):
    MIXED_SPECIES = "mixed_species", "Крысы и мыши в одной клетке"
    OTHER_MALES = "other_males", "Самцы из разных клеток вместе"
    MALES_WITH_FEMALES = "males_with_females", "Несколько самцов с самками"
    GFP_PAIR = "gfp_pair", "Пара GFP+ × GFP+"


class HousingRiskPermission(models.Model):
    risk = models.CharField(max_length=20, choices=HousingRisk.choices, primary_key=True)

    class Meta:
        constraints = [models.CheckConstraint(condition=models.Q(risk__in=HousingRisk.values), name="valid_housing_risk")]

    @classmethod
    def allowed(cls):
        return set(cls.objects.values_list("risk", flat=True))


class BreedingCagePrefix(models.Model):
    species = models.CharField("вид", max_length=10, choices=Species.choices, primary_key=True)
    prefix = models.CharField("начало номера", max_length=30, blank=True)

    class Meta:
        constraints = [models.CheckConstraint(condition=models.Q(species__in=Species.values), name="valid_breeding_prefix_species")]


class Highlight(models.TextChoices):
    """Цвет ручного выделения клетки или животного. Не красный и не жёлтый: их заняли оповещения."""

    NONE = "", "не выделять"
    BLUE = "blue", "синий"
    PURPLE = "purple", "фиолетовый"
    BROWN = "brown", "коричневый"
    GRAY = "gray", "серый"


class TraitPolicy(models.TextChoices):
    ALLOW = "allow", "Разрешить"
    CONFIRM = "confirm", "Разрешить с усиленным подтверждением"
    BLOCK = "block", "Запретить"


class Trait(models.Model):
    class BirthPolicy(models.TextChoices):
        UNKNOWN = "unknown", "Оставлять признак не определённым"
        PARENTS = "parents", "Учитывать отметки родителей"
        LINE = "line", "Учитывать отметки и выбирать линию по признаку"

    name = models.CharField("Название", max_length=40)
    pairing = models.CharField("Скрещивание (+ × +)", max_length=7, choices=TraitPolicy.choices, default=TraitPolicy.ALLOW)
    housing = models.CharField("Подсадка (+ × +)", max_length=7, choices=TraitPolicy.choices, default=TraitPolicy.ALLOW)
    opposite_sex_only = models.BooleanField("Только для животных разного пола", default=False)
    show_negative = models.BooleanField("Показывать −", default=False)
    birth_policy = models.CharField("При записи родов", max_length=7, choices=BirthPolicy.choices, default=BirthPolicy.UNKNOWN)
    legacy_gfp = models.BooleanField(default=False, editable=False)

    class Meta:
        ordering = ["name", "pk"]
        constraints = [
            models.UniqueConstraint(Lower("name"), name="trait_name_unique"),
            models.UniqueConstraint(fields=["legacy_gfp"], condition=models.Q(legacy_gfp=True), name="one_legacy_gfp_trait"),
            models.CheckConstraint(
                condition=models.Q(pairing__in=TraitPolicy.values, housing__in=TraitPolicy.values), name="valid_trait_policies",
            ),
            models.CheckConstraint(condition=models.Q(birth_policy__in=["unknown", "parents", "line"]), name="valid_trait_birth_policy"),
        ]

    def __str__(self):
        return self.name

    def strains(self):
        return Strain.objects.filter(models.Q(trait_1=self) | models.Q(trait_2=self))

    @property
    def field_name(self):
        return "gfp" if self.legacy_gfp else f"trait_{self.pk}"

    def value_choices(self):
        return [
            (Animal.Gfp.POSITIVE, f"{self.name}+"), (Animal.Gfp.NEGATIVE, f"{self.name}−"),
            (Animal.Gfp.UNKNOWN, "Не определён"), (Animal.Gfp.MIXED, "Смешанная группа"),
        ]


@dataclass
class TraitMark:
    trait: Trait
    value: str
    note: str = ""

    @property
    def name(self):
        return self.trait.name

    @property
    def display(self):
        if self.value == Animal.Gfp.POSITIVE:
            return f"{self.name}+"
        if self.value == Animal.Gfp.NEGATIVE:
            return f"{self.name}−"
        return f"{self.name} · {dict(self.trait.value_choices())[self.value].lower()}"


class Strain(models.Model):
    """Линия — запись справочника. Её добавляют и правят на странице «Справочники» (администратор)."""

    BREEDING_CHOICES = ((False, "С любыми линиями своего вида"), (True, "Только с выбранными"))

    name = models.CharField("название", max_length=100, unique=True)
    species = models.CharField("вид", max_length=10, choices=Species.choices)
    cage_capacity = models.PositiveSmallIntegerField(
        "Сколько животных помещается в клетке", null=True, blank=True, validators=[MinValueValidator(1)],
        help_text="При превышении программа предупредит. Для общей клетки действует самый низкий предел её линий. Пустое поле – без ограничения для этой линии.",
    )
    trait_1 = models.ForeignKey(Trait, verbose_name="Первый признак", null=True, blank=True, on_delete=models.PROTECT, related_name="first_strains")
    trait_2 = models.ForeignKey(Trait, verbose_name="Второй признак", null=True, blank=True, on_delete=models.PROTECT, related_name="second_strains")
    breeding_restricted = models.BooleanField("С какими линиями можно скрещивать", choices=BREEDING_CHOICES, default=False)
    breeding_lines = models.ManyToManyField("self", verbose_name="Другие линии", symmetrical=False, blank=True, related_name="breeding_sources")

    class Meta:
        verbose_name = "линия"
        verbose_name_plural = "линии"
        ordering = ["species", "name"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(trait_1__isnull=True) | models.Q(trait_2__isnull=True) | ~models.Q(trait_1=models.F("trait_2")),
                name="strain_distinct_traits",
            ),
            models.CheckConstraint(condition=models.Q(cage_capacity__gte=1), name="strain_cage_capacity_positive"),
        ]

    def __str__(self):
        return self.name

    def traits(self):
        return [trait for trait in (self.trait_1, self.trait_2) if trait is not None]

    def allows_breeding_with(self, other):
        return self == other or not self.breeding_restricted or other in self.breeding_lines.all()


class NotificationParameter(models.Model):
    class Key(models.TextChoices):
        AGE = "months", "Возраст"
        WEANING_DAY = "weaning_day", "Возраст рассадки"
        WEANING_NOTICE = "weaning_notice", "За сколько дней напомнить"
        WEANING_AFTER = "weaning_after", "Показывать после срока"
        SEPARATION_DAY = "separation_day", "Отсадить на день после ссаживания"
        SEPARATION_NOTICE = "separation_notice", "За сколько дней напомнить об отсадке"
        NO_LITTER_DAY = "no_litter_day", "Нет помёта на день после ссаживания"
        CULL_NOTICE = "cull_notice", "За сколько дней напомнить"
        INBREEDING = "inbreeding", "Инбридинг от"

    key = models.CharField(max_length=20, choices=Key.choices)
    strain = models.ForeignKey(Strain, on_delete=models.CASCADE, null=True, blank=True)
    species = models.CharField(max_length=10, choices=Species.choices, null=True, blank=True)
    value = models.PositiveSmallIntegerField()  # для инбридинга – сотые доли процента

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(strain__isnull=True, species__isnull=False, species__in=Species.values)
                    | models.Q(strain__isnull=False, species__isnull=True)
                ),
                name="notification_parameter_has_one_scope",
            ),
            models.UniqueConstraint(fields=["key", "strain"], name="notification_parameter_per_strain"),
            models.UniqueConstraint(fields=["key", "species"], name="notification_parameter_per_species"),
            models.CheckConstraint(
                condition=(
                    models.Q(value__lte=32767) & (
                        models.Q(key__in=["weaning_notice", "weaning_after", "separation_notice", "cull_notice"])
                        | models.Q(key__in=["months", "weaning_day", "separation_day", "no_litter_day"], value__gte=1)
                        | models.Q(key="inbreeding", value__range=(1, 10000))
                    )
                ),
                name="notification_parameter_valid_value",
            ),
        ]


def is_breeding_label(label, prefix):
    return bool(prefix) and label.strip().casefold().startswith(prefix.casefold())


@dataclass(frozen=True)
class Mark:
    code: str
    title: str
    note: str
    level: str  # danger | warn — как у оповещений


class HealthMarks(models.Model):
    MARKS = [
        ("injury", "Травма", "danger"),
        ("disease", "Болезнь", "danger"),
        ("aggression", "Агрессия", "warn"),
    ]

    injury = models.BooleanField("травма", default=False)
    injury_note = models.CharField("травма: что случилось", max_length=200, blank=True)
    disease = models.BooleanField("болезнь", default=False)
    disease_note = models.CharField("болезнь: что именно", max_length=200, blank=True)
    aggression = models.BooleanField("агрессия", default=False)
    aggression_note = models.CharField("агрессия: кто, к кому", max_length=200, blank=True)

    class Meta:
        abstract = True

    def marks(self):
        """Поставленные отметки состояния: травма, болезнь, агрессия."""
        return [Mark(code, title, getattr(self, f"{code}_note"), level) for code, title, level in self.MARKS if getattr(self, code)]


class Cage(HealthMarks):
    class Breeding(models.TextChoices):
        AUTO = "auto", "по номеру"
        YES = "yes", "да, всегда"
        NO = "no", "нет, никогда"

    label = models.CharField("номер клетки", max_length=30)
    species = models.CharField("вид", max_length=10, choices=Species.choices)
    breeding = models.CharField(
        "клетка для размножения", max_length=4, choices=Breeding.choices, default=Breeding.AUTO,
        help_text="В режиме «по номеру» используется начало номера из справочника для этого вида.",
    )
    highlight = models.CharField("выделить цветом", max_length=10, choices=Highlight.choices, default="", blank=True)
    highlight_note = models.CharField("выделение: зачем", max_length=200, blank=True)

    class Meta:
        verbose_name = "клетка"
        verbose_name_plural = "клетки"
        ordering = ["species", "label"]
        constraints = [
            models.UniqueConstraint(fields=["species", "label"], name="uniq_cage_label_per_species"),
        ]

    def __str__(self):
        return self.label

    def get_absolute_url(self):
        return reverse("cage_detail", args=[self.pk])

    @cached_property
    def breeding_prefix(self):
        from .cage_prefixes import breeding_prefix

        return breeding_prefix(self.species)

    @property
    def is_breeding(self):
        if self.breeding == self.Breeding.YES:
            return True
        if self.breeding == self.Breeding.NO:
            return False
        return is_breeding_label(self.label, self.breeding_prefix)

    def alive_animals(self):
        return self.animals.filter(status=Animal.Status.ALIVE)


class Experiment(models.Model):
    """Эксперимент: название, ответственный, даты. Животные ссылаются на него и делятся на группы.

    В старых таблицах эксперимент — текст в колонке «эксперимент», например «Эксперимент 1 (Контроль)»:
    название и группа в скобках. Группа у животного — текст (Animal.exp_group), отдельного списка групп нет.
    """

    name = models.CharField("название", max_length=100, unique=True, help_text="Например: «Наблюдение за поведением».")
    leader = models.CharField("ответственный", max_length=100, blank=True)
    start_date = models.DateField("начало", null=True, blank=True)
    end_date = models.DateField(
        "окончание", null=True, blank=True,
        help_text="Заполните, когда эксперимент закончен: он уйдёт в список законченных.",
    )
    description = models.TextField("что изучаем", blank=True)

    class Meta:
        verbose_name = "эксперимент"
        verbose_name_plural = "эксперименты"
        ordering = ["name"]

    def __str__(self):
        return self.name

    def get_absolute_url(self):
        return reverse("experiment_detail", args=[self.pk])

    @property
    def finished(self):
        return self.end_date is not None


def experiment_key(name):
    """Название для сравнения: «EXP1» и «exp 1» — один эксперимент."""
    return "".join(str(name or "").split()).casefold()


class AnimalSource(models.Model):
    name = models.CharField("название", max_length=100)

    class Meta:
        verbose_name = "источник животных"
        verbose_name_plural = "источники животных"
        ordering = [Lower("name"), "pk"]
        constraints = [models.UniqueConstraint(Lower("name"), name="animal_source_name_unique")]

    def __str__(self):
        return self.name


class Animal(HealthMarks):
    """Одно животное или группа однополых животных из одного помёта."""

    # ID исходной записи при первом разделении. Сохраняется и после её удаления.
    litter_id = models.PositiveBigIntegerField(null=True, editable=False, db_index=True)

    class Sex(models.TextChoices):
        FEMALE = "F", "♀"
        MALE = "M", "♂"
        UNKNOWN = "U", "?"

    SEX_NAMES = {Sex.FEMALE: "Самка", Sex.MALE: "Самец", Sex.UNKNOWN: "Пол не определён"}

    class Gfp(models.TextChoices):
        NA = "na", "—"
        NEGATIVE = "neg", "GFP−"
        POSITIVE = "pos", "GFP+"
        MIXED = "mixed", "смешанная группа"
        UNKNOWN = "unknown", "не определён"

    class Hat(models.TextChoices):
        NONE = "", "Без шапочки"
        CAP = "cap", "Кепка"
        BEANIE = "beanie", "Шапка с помпоном"
        TOP_HAT = "top-hat", "Цилиндр"
        CROWN = "crown", "Корона"
        SANTA = "santa", "Новогодняя шапка"

    class Status(models.TextChoices):
        ALIVE = "alive", "в виварии"
        ARCHIVED = "archived", "выбыло"
        ANCESTOR = "ancestor", "только в родословной"

    class Cause(models.TextChoices):
        EXPERIMENT = "experiment", "выведено из эксперимента"
        CULLED = "culled", "выбраковка"
        TUMOR = "tumor", "онкология"
        INJURY = "injury", "травма"
        DISEASE = "disease", "болезнь"
        UNKNOWN = "unknown", "причина неизвестна"
        OTHER = "other", "другое"

    label = models.CharField("номер животного", max_length=30)
    sex = models.CharField("пол", max_length=1, choices=Sex.choices, default=Sex.UNKNOWN)
    count = models.PositiveSmallIntegerField("кол-во", default=1, validators=[MinValueValidator(1)])
    birth_date = models.DateField("дата рождения", null=True, blank=True)
    strain = models.ForeignKey(Strain, verbose_name="линия", on_delete=models.PROTECT, related_name="animals")
    gfp = models.CharField("GFP", max_length=10, choices=Gfp.choices, default=Gfp.NA)
    gfp_note = models.CharField("GFP: уточнение", max_length=100, blank=True)
    trait_values = models.JSONField(default=dict, blank=True, editable=False)

    mother = models.ForeignKey(
        "self", verbose_name="мать", null=True, blank=True, on_delete=models.SET_NULL, related_name="children_as_mother"
    )
    father = models.ForeignKey(
        "self", verbose_name="отец", null=True, blank=True, on_delete=models.SET_NULL, related_name="children_as_father"
    )
    source = models.CharField(
        "источник", max_length=100, blank=True,
        help_text="Введите свой источник или выберите подсказку.",
    )
    pedigree_raw = models.CharField("родословная (как в таблице)", max_length=200, blank=True)

    cage = models.ForeignKey(
        Cage, verbose_name="клетка", null=True, blank=True, on_delete=models.SET_NULL, related_name="animals"
    )
    experiment = models.ForeignKey(
        Experiment, verbose_name="эксперимент", null=True, blank=True, on_delete=models.PROTECT, related_name="animals"
    )
    exp_group = models.CharField("группа", max_length=100, blank=True, help_text="Например: «Контроль», «Наблюдение».")
    ear_mark = models.CharField("ушная метка", max_length=60, blank=True, help_text="Например: «левое ухо», «два прокола справа».")
    experiment_date = models.DateField("в эксперименте с", null=True, blank=True)
    cull_date = models.DateField(
        "вывести по плану", null=True, blank=True,
        help_text="Необязательно. Программа напомнит о сроке. В этот день клетка станет красной.",
    )
    mating_date = models.DateField("дата ссаживания", null=True, blank=True)
    mating_date_review_at = models.DateTimeField(null=True, blank=True, editable=False)
    pregnant = models.BooleanField("беременная", default=False)
    comment = models.TextField("комментарий", blank=True)
    highlight = models.CharField("выделить цветом", max_length=10, choices=Highlight.choices, default="", blank=True)
    highlight_note = models.CharField("выделение: зачем", max_length=200, blank=True)
    hat = models.CharField("Шапочка на аватарке", max_length=7, choices=Hat.choices, default=Hat.NONE, blank=True)

    status = models.CharField("статус", max_length=10, choices=Status.choices, default=Status.ALIVE)
    death_date = models.DateField("дата выбытия", null=True, blank=True)
    death_cause = models.CharField("причина выбытия", max_length=20, choices=Cause.choices, blank=True)
    death_note = models.CharField("подробности", max_length=200, blank=True)

    class Meta:
        verbose_name = "животное / группа"
        verbose_name_plural = "животные"
        ordering = ["cage__label", "label"]
        constraints = [models.CheckConstraint(condition=models.Q(count__gte=1), name="animal_count_positive")]

    def __str__(self):
        s = f"{self.label} {self.get_sex_display()}"
        if self.count > 1:
            s += f" ×{self.count}"
        if self.birth_date:
            s += f" ({self.birth_date:%d.%m.%Y})"
        return s

    def get_absolute_url(self):
        return reverse("animal_detail", args=[self.pk])

    def sex_name(self):
        return self.SEX_NAMES.get(self.sex, self.SEX_NAMES[self.Sex.UNKNOWN])

    def gfp_display(self):
        return "–" if self.gfp == self.Gfp.NA else self.get_gfp_display()

    def recorded_trait_value(self, trait):
        return self.gfp if trait.legacy_gfp else self.trait_values.get(trait.field_name, self.Gfp.UNKNOWN)

    def store_trait_value(self, trait, value):
        if trait.legacy_gfp:
            self.gfp = value
            return "gfp"
        self.trait_values = {**self.trait_values, trait.field_name: value}
        return "trait_values"

    def trait_mark(self, trait):
        value = self.recorded_trait_value(trait)
        return TraitMark(trait, self.Gfp.UNKNOWN if value == self.Gfp.NA else value, self.gfp_note if trait.legacy_gfp else "")

    def trait_marks(self):
        traits = self.strain.traits() if self.strain_id else []
        if not traits and (self.gfp != self.Gfp.NA or self.gfp_note) and not Trait.objects.filter(legacy_gfp=True).exists():
            # Старые записи, созданные напрямую через ORM. При обновлении базы GFP назначается линии.
            traits = [Trait(name="GFP", legacy_gfp=True, pairing=TraitPolicy.BLOCK)]
        return [self.trait_mark(trait) for trait in traits]

    def visible_trait_marks(self):
        return [mark for mark in self.trait_marks() if mark.value != self.Gfp.NEGATIVE or mark.trait.show_negative]

    def trait_text(self):
        return "; ".join(f"{mark.display} ({mark.note})" if mark.note else mark.display for mark in self.trait_marks())

    def positive_trait(self):
        return any(mark.value == self.Gfp.POSITIVE for mark in self.trait_marks())

    @property
    def species(self):
        return self.strain.species

    @property
    def is_with_mother(self):
        return (
            self.cage_id is not None and self.mother_id is not None
            and self.mother.status == self.Status.ALIVE and self.mother.cage_id == self.cage_id
        )

    def age_days(self, today=None):
        if not self.birth_date:
            return None
        return ((today or date.today()) - self.birth_date).days

    def age_display(self, today=None):
        end = self.death_date if self.status == self.Status.ARCHIVED else (today or date.today())
        born = self.birth_date
        if not born or not end or born > end:
            return "–"

        months = (end.year - born.year) * 12 + end.month - born.month
        year, month = end.year, end.month
        anniversary = date(year, month, min(born.day, monthrange(year, month)[1]))
        if anniversary > end:
            months -= 1
            year, month = (year, month - 1) if month > 1 else (year - 1, 12)
            anniversary = date(year, month, min(born.day, monthrange(year, month)[1]))
        years, months = divmod(months, 12)
        parts = []
        if years:
            parts.append(f"{years} г.")
        if years or months:
            parts.append(f"{months} мес.")
        parts.append(f"{(end - anniversary).days} дн.")
        return " ".join(parts)

    def children(self):
        return Animal.objects.filter(models.Q(mother=self) | models.Q(father=self))

    def siblings(self):
        by_parents = models.Q()
        if self.mother_id:
            by_parents &= models.Q(mother_id=self.mother_id)
        if self.father_id:
            by_parents &= models.Q(father_id=self.father_id)
        if self.litter_id:
            by_parents |= models.Q(litter_id=self.litter_id)
        return Animal.objects.exclude(pk=self.pk).filter(by_parents) if by_parents else Animal.objects.none()

    def experiment_display(self):
        """«Эксперимент 1 · Контроль» или пустая строка, если животное на линии."""
        if not self.experiment_id:
            return ""
        return " · ".join(x for x in (self.experiment.name, self.exp_group) if x)


class TransferPlan(models.Model):
    experiment = models.ForeignKey(Experiment, on_delete=models.CASCADE, related_name="transfer_plans")
    animal = models.ForeignKey(Animal, on_delete=models.CASCADE, related_name="transfer_plans")
    count = models.PositiveSmallIntegerField("сколько взять", validators=[MinValueValidator(1)])
    planned_date = models.DateField("когда взять")

    class Meta:
        ordering = ["planned_date", "pk"]
        constraints = [
            models.UniqueConstraint(fields=["experiment", "animal", "planned_date"], name="one_transfer_plan_per_date"),
        ]

    def __str__(self):
        return f"{self.animal} → {self.experiment}"

    @property
    def available_count(self):
        if self.animal.status != Animal.Status.ALIVE or self.animal.experiment_id:
            return 0
        return min(self.count, self.animal.count)


class AlertColor(models.TextChoices):
    YELLOW = "yellow", "жёлтый"
    RED = "red", "красный"
    BLUE = Highlight.BLUE.value, Highlight.BLUE.label
    PURPLE = Highlight.PURPLE.value, Highlight.PURPLE.label
    BROWN = Highlight.BROWN.value, Highlight.BROWN.label
    GRAY = Highlight.GRAY.value, Highlight.GRAY.label


class CustomAlert(models.Model):
    cage = models.ForeignKey(Cage, null=True, blank=True, on_delete=models.CASCADE, related_name="custom_alerts")
    animal = models.ForeignKey(Animal, null=True, blank=True, on_delete=models.CASCADE, related_name="custom_alerts")
    text = models.CharField("Текст оповещения", max_length=250)
    warning_on = models.DateField("Дата предупреждения")
    urgent_on = models.DateField("Срочная дата")
    warning_color = models.CharField("Цвет предупреждения", max_length=6, choices=AlertColor.choices, default=AlertColor.YELLOW)
    urgent_color = models.CharField("Цвет срочного оповещения", max_length=6, choices=AlertColor.choices, default=AlertColor.RED)

    class Meta:
        ordering = ["urgent_on", "warning_on", "pk"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(cage__isnull=False, animal__isnull=True)
                | models.Q(cage__isnull=True, animal__isnull=False),
                name="custom_alert_has_one_owner",
            ),
            models.CheckConstraint(
                condition=models.Q(urgent_on__gte=models.F("warning_on")),
                name="custom_alert_dates_in_order",
            ),
        ]

    def __str__(self):
        return self.text

    def get_absolute_url(self):
        kind, owner_id = ("cage", self.cage_id) if self.cage_id else ("animal", self.animal_id)
        return reverse("custom_alert_edit", args=[kind, owner_id, self.pk])

    def level(self, today=None):
        today = today or date.today()
        if self.urgent_on <= today:
            return "danger"
        if self.warning_on <= today:
            return "warn"
        return ""

    def color_class(self, level=None):
        colors = {"warn": self.warning_color, "danger": self.urgent_color}
        color = colors.get(self.level() if level is None else level)
        return f"alert-color-{color}" if color else ""


class Note(models.Model):
    """Заметка о клетке, животном или эксперименте: запись с датой, как в журнале. Их может быть сколько угодно.

    В журнале эксперимента так отмечают инъекции, обезболивание, витамины в поилке.
    """

    cage = models.ForeignKey(Cage, null=True, blank=True, on_delete=models.CASCADE, related_name="notes")
    animal = models.ForeignKey(Animal, null=True, blank=True, on_delete=models.CASCADE, related_name="notes")
    experiment = models.ForeignKey(Experiment, null=True, blank=True, on_delete=models.CASCADE, related_name="notes")
    text = models.TextField("заметка")
    author = models.CharField("автор", max_length=100, blank=True)
    created = models.DateTimeField("когда", default=timezone.now)

    class Meta:
        verbose_name = "заметка"
        verbose_name_plural = "заметки"
        ordering = ["-created", "-id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(cage__isnull=False, animal__isnull=True, experiment__isnull=True)
                | models.Q(cage__isnull=True, animal__isnull=False, experiment__isnull=True)
                | models.Q(cage__isnull=True, animal__isnull=True, experiment__isnull=False),
                name="note_has_one_owner",
            ),
        ]

    def __str__(self):
        return self.text[:60]

    @property
    def owner(self):
        return self.cage or self.animal or self.experiment


class RegistrySnapshot(models.Model):
    """Датированный лист исходного реестра, независимо от последующих правок животных."""

    species = models.CharField(max_length=5, choices=Species.choices)
    source_file = models.CharField(max_length=255)
    sheet_name = models.CharField(max_length=31)
    taken_on = models.DateField()
    rows = models.JSONField(default=list, blank=True)

    class Meta:
        ordering = ["species", "source_file", "-taken_on"]
        constraints = [
            models.UniqueConstraint(fields=["species", "source_file", "taken_on"], name="unique_registry_snapshot_date"),
        ]


LEGACY_SPREADSHEET_SOURCES = (".xlsx / ", ".xlsm / ", ".xltx / ", ".xltm / ")


class ImportIssueQuerySet(models.QuerySet):
    def entered_manually(self):
        generated = models.Q()
        for marker in LEGACY_SPREADSHEET_SOURCES:
            generated |= models.Q(source__icontains=marker)
        return self.exclude(generated)


class ImportIssue(models.Model):
    """Замечание к записи. Старые разборы таблиц распознаются по источнику."""

    objects = ImportIssueQuerySet.as_manager()

    class Kind(models.TextChoices):
        PEDIGREE = "pedigree", "Родословная не разобрана"
        PLACEHOLDER = "placeholder", "Родитель не найден в реестре"
        AMBIGUOUS = "ambiguous", "Номер повторяется"
        ORDER = "order", "Порядок мать/отец"
        DATES = "dates", "Противоречие в датах"
        GFP = "gfp", "GFP-статус группы"
        EXPERIMENT = "experiment", "Группы эксперимента"
        SNAPSHOT = "snapshot", "Сопоставление снимков"
        OTHER = "other", "Прочее"

    source = models.CharField("файл / лист / строка", max_length=200)
    kind = models.CharField("тип", max_length=20, choices=Kind.choices)
    message = models.CharField("описание", max_length=400)
    animal = models.ForeignKey(Animal, null=True, blank=True, on_delete=models.CASCADE, related_name="import_issues")

    class Meta:
        verbose_name = "замечание импорта"
        verbose_name_plural = "замечания импорта"
        ordering = ["kind", "id"]

    def __str__(self):
        return f"{self.get_kind_display()}: {self.message}"


class Event(models.Model):
    """Запись истории: кто, когда и что изменил. Её пишут страницы правки (vivarium/history.py).

    Одно действие — одна запись, даже если оно затронуло несколько животных и клеток (рассадка, роды):
    она видна на карточке каждого из них. Удалённые клетки и животные из ссылок пропадают, текст остаётся.
    """

    created = models.DateTimeField("когда", default=timezone.now, db_index=True)
    author = models.CharField("кто", max_length=100, blank=True)
    action = models.CharField("действие", max_length=40)
    text = models.CharField("что изменилось", max_length=1000)
    animals = models.ManyToManyField(Animal, verbose_name="животные", blank=True, related_name="events")
    cages = models.ManyToManyField(Cage, verbose_name="клетки", blank=True, related_name="events")
    experiments = models.ManyToManyField(Experiment, verbose_name="эксперименты", blank=True, related_name="events")

    class Meta:
        verbose_name = "запись истории"
        verbose_name_plural = "история изменений"
        ordering = ["-created", "-id"]

    def __str__(self):
        return f"{self.action}: {self.text[:60]}"

    def display_text(self):
        return self.text.replace("—", "–")
