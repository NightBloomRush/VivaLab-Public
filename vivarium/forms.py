import json
from datetime import date

from django import forms
from django.core.validators import FileExtensionValidator
from django.db import models

from .finder import breeding_unavailability
from .labels import is_label, normalize_label
from .models import Animal, Cage, CustomAlert, Experiment, Highlight, Note, Species, Strain, experiment_key

GFP_CHOICES = [(value, label.replace("—", "–")) for value, label in Animal.Gfp.choices]


class SearchableModelChoiceField(forms.ModelChoiceField):
    widget = forms.Select(attrs={"data-searchable-select": ""})


class NumberSelect(forms.Select):
    animal_details = None
    unavailable_labels = None

    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        option = super().create_option(name, value, label, selected, index, subindex, attrs)
        if value:
            option["attrs"]["data-search-label"] = value.instance.label
            if self.animal_details and value.value in self.animal_details:
                option["attrs"]["data-animal-details"] = json.dumps(self.animal_details[value.value], ensure_ascii=False)
            if self.unavailable_labels and value.value in self.unavailable_labels:
                option["attrs"]["data-unavailable"] = self.unavailable_labels[value.value]
        return option


class AnimalChoiceField(SearchableModelChoiceField):
    widget = NumberSelect(attrs={"data-searchable-select": "Номер животного"})
    show_species = False

    def option_details(self, a):
        gfp = f" [{a.get_gfp_display()}]" if a.gfp not in (Animal.Gfp.NA, Animal.Gfp.NEGATIVE) else ""
        count = f" ×{a.count}" if a.count > 1 else ""
        parts = [("number", f"{a.label}{count}"), (f"sex-{a.sex}", a.sex_name())]
        if self.show_species:
            parts.append(("species", a.strain.get_species_display()))
        parts.append(("strain", f"{a.strain}{gfp}"))
        if a.birth_date:
            parts.append(("date", f"{a.birth_date:%d.%m.%Y}"))
        if a.cage:
            parts.append(("cage", f"клетка {a.cage}"))
        if a.status != Animal.Status.ALIVE:
            parts.append(("status", a.get_status_display()))
        return parts

    def label_from_instance(self, a):
        return " · ".join(text for _, text in self.option_details(a))


class PairAnimalChoiceField(AnimalChoiceField):
    show_species = True


class PairForm(forms.Form):
    female = PairAnimalChoiceField(label="Самка", queryset=Animal.objects.none())
    male = PairAnimalChoiceField(label="Самец", queryset=Animal.objects.none())

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        alive = Animal.objects.filter(status=Animal.Status.ALIVE).select_related("cage", "strain")
        self.fields["female"].queryset = alive.filter(sex=Animal.Sex.FEMALE).order_by("strain__species", "label")
        self.fields["male"].queryset = alive.filter(sex=Animal.Sex.MALE).order_by("strain__species", "label")


class PartnerForm(forms.Form):
    animal = PairAnimalChoiceField(label="Животное", queryset=Animal.objects.none())

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["animal"].queryset = (
            Animal.objects.filter(status=Animal.Status.ALIVE, sex__in=(Animal.Sex.FEMALE, Animal.Sex.MALE))
            .select_related("cage", "strain").order_by("strain__species", "label", "pk")
        )


def prepare_pair_choices(form, paired):
    for field in form.fields.values():
        available, unavailable = [], []
        animal_details = {}
        unavailable_labels = {}
        for value, label in field.choices:
            if not value:
                available.append((value, label))
                continue
            animal_details[value.value] = field.option_details(value.instance)
            reason = breeding_unavailability(value.instance, paired)
            if reason:
                notice = f"Недоступно – {reason}"
                unavailable_labels[value.value] = notice
                unavailable.append((value, f"{label} · {notice}"))
            else:
                available.append((value, label))
        field.widget.animal_details = animal_details
        field.widget.unavailable_labels = unavailable_labels
        field.choices = available + unavailable


class PickForm(forms.Form):
    """Подбор животных для эксперимента: все поля необязательные."""

    strain = SearchableModelChoiceField(label="Линия", queryset=Strain.objects.all(), required=False, empty_label="Все линии")
    sex = forms.ChoiceField(
        label="Пол", required=False,
        choices=[("", "Любой"), (Animal.Sex.FEMALE, "Самки"), (Animal.Sex.MALE, "Самцы")],
    )
    gfp = forms.ChoiceField(
        label="GFP", required=False,
        choices=[("", "Любой"), (Animal.Gfp.POSITIVE, "GFP+"), (Animal.Gfp.NEGATIVE, "GFP−")],
    )
    age_from = forms.IntegerField(label="Возраст от, недель", min_value=0, max_value=200, required=False)
    age_to = forms.IntegerField(label="до, недель", min_value=0, max_value=200, required=False)
    need = forms.IntegerField(label="Сколько нужно", min_value=1, max_value=500, required=False)

    def clean(self):
        data = super().clean()
        low, high = data.get("age_from"), data.get("age_to")
        if low is not None and high is not None and low > high:
            raise forms.ValidationError("Возраст «от» больше, чем «до».")
        return data


class CageChoiceField(SearchableModelChoiceField):
    widget = NumberSelect(attrs={"data-searchable-select": "Номер клетки"})


class CageWithSpeciesChoiceField(CageChoiceField):
    def label_from_instance(self, cage):
        return f"{cage.label} ({cage.get_species_display().lower()})"


class RegistryFilterForm(forms.Form):
    cage = CageWithSpeciesChoiceField(label="Клетка", queryset=Cage.objects.all(), required=False, empty_label="Все клетки")
    strain = SearchableModelChoiceField(label="Линия", queryset=Strain.objects.all(), required=False, empty_label="Все линии")
    sex = forms.ChoiceField(label="Пол", required=False, choices=[
        ("", "любой"), (Animal.Sex.FEMALE, "самки"), (Animal.Sex.MALE, "самцы"), (Animal.Sex.UNKNOWN, "не определён"),
    ])
    gfp = forms.ChoiceField(label="GFP", required=False, choices=[("", "любой"), *GFP_CHOICES])
    experiment = forms.ChoiceField(
        label="Эксперимент", required=False, widget=forms.Select(attrs={"data-searchable-select": ""}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["experiment"].choices = [
            ("", "Все эксперименты"), ("line", "На линии"), *Experiment.objects.values_list("pk", "name"),
        ]


class RegistryDatabaseForm(forms.Form):
    database = forms.FileField(
        label="Файл базы VivaLab",
        validators=[FileExtensionValidator(["sqlite3"], message="Выберите файл базы VivaLab (.sqlite3).")],
        widget=forms.ClearableFileInput(attrs={"accept": ".sqlite3"}),
    )

    def clean_database(self):
        database = self.cleaned_data["database"]
        if database.size > 64 * 1024 * 1024:
            raise forms.ValidationError("Файл базы больше 64 МБ.")
        return database


class MoveForm(forms.Form):
    target = CageChoiceField(label="В клетку", queryset=Cage.objects.none(), required=False)
    new_cage = forms.CharField(
        label="…или новая клетка", max_length=30, required=False,
        help_text="По умолчанию «Б» в начале номера означает клетку для размножения.",
    )
    count = forms.IntegerField(label="Сколько животных", min_value=1)
    confirm = forms.BooleanField(label="Предупреждения прочитаны, всё равно переместить", required=False)

    def __init__(self, *args, animal, destination=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.animal = animal
        self.fields["target"].queryset = Cage.objects.filter(species=animal.species).exclude(pk=animal.cage_id)
        if destination:
            self.initial["target"] = destination.pk
            self.fields["target"].disabled = True
            self.fields.pop("new_cage")
            if animal.count == 1:
                self.fields["count"].widget = forms.HiddenInput()
        self.fields["count"].max_value = animal.count
        self.fields["count"].initial = animal.count
        self.fields["count"].widget.attrs["max"] = animal.count
        if destination and animal.count > 1:
            self.fields["count"].widget.attrs["data-move-count"] = ""

    def clean(self):
        data = super().clean()
        target = data.get("target")
        data["new_cage"] = normalize_label(data.get("new_cage"))
        if not target and not data["new_cage"] and "target" not in self.errors:
            raise forms.ValidationError("Выберите клетку или введите номер новой.")
        if target and data["new_cage"]:
            self.add_error("new_cage", "Выберите одну клетку назначения.")
        if data.get("count") and data["count"] > self.animal.count:
            raise forms.ValidationError(f"В записи всего {self.animal.count}.")
        return data


class MarksForm(forms.ModelForm):
    class Meta:
        fields = [
            "injury", "injury_note", "disease", "disease_note", "aggression", "aggression_note", "highlight", "highlight_note",
        ]
        widgets = {
            "highlight_note": forms.TextInput(attrs={"placeholder": "Причина выделения", "aria-label": "Причина выделения"}),
            "injury_note": forms.TextInput(attrs={"placeholder": "Опишите травму", "aria-label": "Описание травмы"}),
            "disease_note": forms.TextInput(attrs={"placeholder": "Опишите признаки болезни", "aria-label": "Признаки болезни"}),
            "aggression_note": forms.TextInput(attrs={"placeholder": "Опишите поведение", "aria-label": "Признаки агрессии"}),
        }

    def clean(self):
        data = super().clean()
        for code, _, _ in self.instance.MARKS:  # снятая отметка не хранит старое пояснение
            if not data.get(code):
                data[f"{code}_note"] = ""
        if not data.get("highlight"):
            data["highlight_note"] = ""
        return data

    def health_mark_fields(self):
        return [(self[code], self[f"{code}_note"]) for code, _, _ in self.instance.MARKS]


class CageMarksForm(MarksForm):
    class Meta(MarksForm.Meta):
        model = Cage


class AnimalMarksForm(MarksForm):
    class Meta(MarksForm.Meta):
        model = Animal
        fields = [*MarksForm.Meta.fields, "pregnant"]
        labels = {"pregnant": "Беременна"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.sex != Animal.Sex.FEMALE:
            self.fields.pop("pregnant")

    def pregnancy_initial(self):
        return self.data.get("pregnancy_initial", str(int(self.initial["pregnant"])))

    def clean(self):
        data = super().clean()
        if "pregnant" in data and self.data.get("pregnancy_initial") == str(int(data["pregnant"])):
            data["pregnant"] = self.instance.pregnant
        return data


class AnimalHatForm(forms.ModelForm):
    class Meta:
        model = Animal
        fields = ["hat"]
        widgets = {"hat": forms.RadioSelect(attrs={"class": "sr-only"})}

    def clean_hat(self):
        if self.add_prefix("hat") not in self.data:
            raise forms.ValidationError("Выберите шапочку или вариант «Без шапочки».")
        return self.cleaned_data["hat"]


DATE_WIDGET = forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"})


def check_departure_date(form, born, departure):
    if born and departure and departure < born:
        form.add_error("death_date", "Дата выбытия раньше рождения.")


class RemoveForm(forms.Form):
    count = forms.IntegerField(label="Сколько животных", min_value=1)
    death_date = forms.DateField(label="Дата", initial=date.today, widget=DATE_WIDGET)
    death_cause = forms.ChoiceField(label="Причина", choices=Animal.Cause.choices)
    death_note = forms.CharField(label="Подробности", max_length=200, required=False)

    def __init__(self, *args, animal, **kwargs):
        super().__init__(*args, **kwargs)
        self.animal = animal
        self.fields["count"].initial = animal.count
        self.fields["count"].widget.attrs["max"] = animal.count

    def clean_count(self):
        n = self.cleaned_data["count"]
        if n > self.animal.count:
            raise forms.ValidationError(f"В записи всего {self.animal.count}.")
        return n

    def clean(self):
        data = super().clean()
        check_departure_date(self, self.animal.birth_date, data.get("death_date"))
        return data


class ArchiveFilterForm(forms.Form):
    cause = forms.ChoiceField(label="Причина выбытия", choices=[("", "Все причины"), *Animal.Cause.choices], required=False)


class RestoreAnimalForm(forms.Form):
    cage = CageChoiceField(label="Клетка", queryset=Cage.objects.none(), required=False, empty_label="Без клетки")
    confirm = forms.BooleanField(label="Предупреждения прочитаны, всё равно вернуть", required=False)

    def __init__(self, *args, animal, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["cage"].queryset = Cage.objects.filter(species=animal.species)
        self.fields["cage"].initial = animal.cage_id


def animal_label(raw):
    """Метку вида K3 или AG6 приводим к виду из импорта (кириллица, похожая на латиницу, — в латиницу),
    а слова вроде «1-дети» оставляем как ввели."""
    raw = (raw or "").strip()
    label = normalize_label(raw)
    return label if is_label(label) else raw


def ancestors(pk, parents):
    """Все предки записи по словарю {id: (mother_id, father_id)}."""
    seen, stack = set(), [pk]
    while stack:
        for p in parents.get(stack.pop(), (None, None)):
            if p is not None and p not in seen:
                seen.add(p)
                stack.append(p)
    return seen


class CageForm(forms.ModelForm):
    """Новая клетка или новый номер клетки. Вид меняется только при создании."""

    class Meta:
        model = Cage
        fields = ["label", "species", "breeding"]
        help_texts = {"breeding": ""}
        widgets = {"breeding": forms.RadioSelect}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            del self.fields["species"]
        self.fields["breeding"].required = False  # не выбрано — по номеру

    def clean_breeding(self):
        return self.cleaned_data.get("breeding") or Cage.Breeding.AUTO

    def clean_label(self):
        label = normalize_label(self.cleaned_data["label"])
        if not label:
            raise forms.ValidationError("Укажите номер клетки.")
        species = self.instance.species if self.instance.pk else self.data.get(self.add_prefix("species"))
        clash = Cage.objects.filter(species=species, label=label).exclude(pk=self.instance.pk)
        if clash.exists():
            raise forms.ValidationError(f"Клетка {label} уже есть.")
        return label


class AnimalForm(forms.ModelForm):
    """Новое животное (группа) или правка записи. Клетку новой записи выбирают здесь же,
    существующую запись переносят кнопкой «Переместить»: там проверяются правила ссаживания."""

    mother = AnimalChoiceField(label="Мать", queryset=Animal.objects.none(), required=False)
    father = AnimalChoiceField(label="Отец", queryset=Animal.objects.none(), required=False)
    strain = SearchableModelChoiceField(label="Линия", queryset=Strain.objects.all())

    class Meta:
        model = Animal
        fields = [
            "label", "sex", "count", "strain", "gfp", "gfp_note", "birth_date", "mother", "father",
            "origin", "mating_date", "highlight", "highlight_note", "comment",
            "death_date", "death_cause", "death_note",
        ]
        widgets = {
            "birth_date": DATE_WIDGET,
            "mating_date": DATE_WIDGET,
            "death_date": DATE_WIDGET,
            "comment": forms.Textarea(attrs={"rows": 3}),
        }
        labels = {"label": "Номер", "count": "Сколько животных в записи", "comment": "Комментарий"}
        help_texts = {
            "count": "В одной записи могут быть животные одного пола из одного помёта.",
            "highlight": "Чтобы запись было видно в клетке. Красный и жёлтый – только у оповещений.",
        }

    def __init__(self, *args, creating=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.creating = creating
        self.fields["sex"].choices = Animal.SEX_NAMES.items()
        self.fields["gfp"].choices = GFP_CHOICES
        if self.instance.status != Animal.Status.ARCHIVED:
            for name in ("death_date", "death_cause", "death_note"):
                self.fields.pop(name)
        others = Animal.objects.select_related("cage", "strain").order_by("strain__species", "label", "birth_date")
        if self.instance.pk:
            others = others.exclude(pk=self.instance.pk)
        self.fields["mother"].queryset = others.filter(sex=Animal.Sex.FEMALE)
        self.fields["father"].queryset = others.filter(sex=Animal.Sex.MALE)
        if creating:
            self.fields["cage"] = CageWithSpeciesChoiceField(
                label="Клетка", queryset=Cage.objects.order_by("species", "label"), required=False, empty_label="Без клетки",
            )
            self.fields["new_cage"] = forms.CharField(label="…или новая клетка", max_length=30, required=False)
            self.fields["confirm"] = forms.BooleanField(
                label="Предупреждения прочитаны, всё равно добавить", required=False
            )

    def clean_label(self):
        label = animal_label(self.cleaned_data["label"])
        if not label:
            raise forms.ValidationError("Укажите номер.")
        return label

    def clean(self):
        data = super().clean()
        if not data.get("highlight"):
            data["highlight_note"] = ""
        strain, born = data.get("strain"), data.get("birth_date")
        check_departure_date(self, born, data.get("death_date"))
        if self.instance.pk:
            animal = self.instance
            if animal.cage_id and strain and animal.cage.species != strain.species:
                self.add_error("strain", "Вид линии должен совпадать с видом клетки.")
            children = animal.children()
            if "strain" in self.changed_data and strain and children.exclude(strain__species=strain.species).exists():
                self.add_error("strain", "У записи есть потомки другого вида.")
            if "birth_date" in self.changed_data and born and children.filter(birth_date__lte=born).exists():
                self.add_error("birth_date", "Родитель должен быть старше каждого своего потомка.")
            if "sex" in self.changed_data:
                sex = data.get("sex")
                if sex != Animal.Sex.FEMALE and animal.children_as_mother.exists():
                    self.add_error("sex", "Запись указана как мать в родословной потомка.")
                if sex != Animal.Sex.MALE and animal.children_as_father.exists():
                    self.add_error("sex", "Запись указана как отец в родословной потомка.")
        for field, role, verb in (("mother", "Мать", "родилась"), ("father", "Отец", "родился")):
            parent = data.get(field)
            if not parent:
                continue
            if strain and parent.strain.species != strain.species:
                self.add_error(field, f"{role} другого вида.")
            elif born and parent.birth_date and parent.birth_date >= born:
                self.add_error(field, f"{role} {parent.label} {verb} не раньше этой записи.")
        if self.instance.pk and (data.get("mother") or data.get("father")):
            from .rules import parent_map

            parents = parent_map()
            for field in ("mother", "father"):
                parent = data.get(field)
                if parent and self.instance.pk in ancestors(parent.pk, parents) | {parent.pk}:
                    self.add_error(field, f"{parent.label} – потомок этой записи: родословная замкнётся в круг.")
        if self.creating and strain:
            cage, new = data.get("cage"), normalize_label(data.get("new_cage"))
            if cage and new:
                self.add_error("new_cage", "Выберите клетку из списка или введите новую, но не то и другое.")
            if cage and cage.species != strain.species:
                self.add_error("cage", "Крысы и мыши содержатся раздельно: клетка другого вида.")
            data["new_cage"] = new
        return data

    def target_cage(self):
        """Клетка для новой записи: существующая, новая (ещё не сохранённая) или None."""
        data = self.cleaned_data
        if data.get("cage"):
            return data["cage"]
        if data.get("new_cage"):
            species = data["strain"].species
            return Cage.objects.filter(species=species, label=data["new_cage"]).first() or Cage(
                species=species, label=data["new_cage"]
            )
        return None


class ExperimentForm(forms.ModelForm):
    class Meta:
        model = Experiment
        fields = ["name", "leader", "start_date", "end_date", "description"]
        help_texts = {"name": "", "end_date": "Укажите дату, когда эксперимент завершён."}
        widgets = {
            "start_date": DATE_WIDGET,
            "end_date": DATE_WIDGET,
            "description": forms.Textarea(attrs={"rows": 3}),
        }

    def clean_name(self):
        name = " ".join(self.cleaned_data["name"].split())
        if not name:
            raise forms.ValidationError("Укажите название.")
        key = experiment_key(name)
        for other in Experiment.objects.exclude(pk=self.instance.pk):
            if experiment_key(other.name) == key:
                raise forms.ValidationError(f"Эксперимент {other.name} уже есть.")
        return name

    def clean(self):
        data = super().clean()
        start, end = data.get("start_date"), data.get("end_date")
        if start and end and end < start:
            self.add_error("end_date", "Окончание раньше начала.")
        return data


def group_suggestions():
    """Группы открытых экспериментов: подсказки в поле «Группа»."""
    names = (
        Animal.objects.filter(experiment__end_date__isnull=True)
        .exclude(exp_group="")
        .values_list("exp_group", flat=True)
        .distinct()
    )
    return sorted(set(names))


def ear_mark_suggestions():
    """Метки, которые уже писали: подсказки в поле «Ушная метка». Писать можно и любую другую."""
    return sorted(set(Animal.objects.exclude(ear_mark="").values_list("ear_mark", flat=True).distinct()))


def group_cull_date(experiment, group, exclude=None):
    """Плановая дата выведения группы, если у её живых записей она одна и та же. Иначе None."""
    qs = Animal.objects.filter(experiment=experiment, exp_group=group, status=Animal.Status.ALIVE)
    if exclude is not None:
        qs = qs.exclude(pk=exclude.pk)
    dates = set(qs.values_list("cull_date", flat=True))
    return dates.pop() if len(dates) == 1 else None


class AnimalExperimentForm(forms.Form):
    """Взять животных в эксперимент, сменить группу или ушную метку, вернуть на линию.

    Если указать не всех животных записи, они отделяются в новую запись: так в эксперимент берут
    часть группы или ставят метку одному животному.
    """

    experiment = SearchableModelChoiceField(
        label="Эксперимент", queryset=Experiment.objects.none(), required=False, empty_label="На линии",
    )
    exp_group = forms.CharField(
        label="Группа", max_length=100, required=False, strip=False,
        help_text="Выберите группу из подсказок, введите новое название или оставьте поле пустым.",
    )
    ear_mark = forms.CharField(
        label="Ушная метка", max_length=60, required=False,
        help_text="Чтобы указать метку одного животного, выберите количество 1.",
    )
    experiment_date = forms.DateField(label="В эксперименте с", required=False, widget=DATE_WIDGET)
    cull_date = forms.DateField(
        label="Вывести по плану", required=False, widget=DATE_WIDGET,
        help_text="Необязательно. Если пусто, а у группы дата уже есть, возьмётся она.",
    )
    count = forms.IntegerField(label="Сколько животных", min_value=1)

    def __init__(self, *args, animal, **kwargs):
        super().__init__(*args, **kwargs)
        self.animal = animal
        self.fields["experiment"].queryset = Experiment.objects.filter(
            models.Q(end_date__isnull=True) | models.Q(pk=animal.experiment_id)
        )
        self.fields["exp_group"].widget.attrs["list"] = "exp-groups"
        self.fields["ear_mark"].widget.attrs["list"] = "ear-marks"
        self.fields["count"].widget.attrs["max"] = animal.count
        if animal.count > 1:
            self.fields["count"].help_text = f"В записи {animal.count}. Можно выбрать часть животных."
        for name, value in (
            ("experiment", animal.experiment_id),
            ("exp_group", animal.exp_group),
            ("ear_mark", animal.ear_mark),
            ("experiment_date", animal.experiment_date or (None if animal.experiment_id else date.today())),
            ("cull_date", animal.cull_date),
            ("count", animal.count),
        ):
            self.initial.setdefault(name, value)

    def clean_count(self):
        n = self.cleaned_data["count"]
        if n > self.animal.count:
            raise forms.ValidationError(f"В записи всего {self.animal.count}.")
        return n

    def clean(self):
        data = super().clean()
        experiment = data.get("experiment")
        if not experiment:  # на линии нет ни группы, ни метки, ни плановой даты
            data.update(exp_group="", ear_mark="", experiment_date=None, cull_date=None)
        else:
            group = data.get("exp_group", "")
            normalized = " ".join(group.split())
            # При выборе уже существующей группы сохраняем её название из базы.
            if group != normalized and not experiment.animals.filter(status=Animal.Status.ALIVE, exp_group=group).exists():
                group = normalized
            data["exp_group"] = group
            data["ear_mark"] = " ".join(data.get("ear_mark", "").split())
            if not data.get("cull_date"):
                data["cull_date"] = group_cull_date(experiment, group, exclude=self.animal)
        start, cull = data.get("experiment_date"), data.get("cull_date")
        if start and cull and cull < start:
            self.add_error("cull_date", "Дата выведения раньше, чем животные попали в эксперимент.")
        return data


class GroupPlanForm(forms.Form):
    """Плановая дата выведения сразу для всей группы. Пустая дата снимает план."""

    group = forms.CharField(required=False, widget=forms.HiddenInput)
    cull_date = forms.DateField(label="Вывести по плану", required=False, widget=DATE_WIDGET)


class TransferPlanForm(forms.Form):
    animal = AnimalChoiceField(label="Из какой записи", queryset=Animal.objects.filter(
        status=Animal.Status.ALIVE, experiment__isnull=True, count__gt=0,
    ).select_related("cage", "strain"))
    count = forms.IntegerField(label="Сколько взять", min_value=1)
    planned_date = forms.DateField(label="Когда взять", initial=date.today, widget=DATE_WIDGET)


class TransferConfirmForm(AnimalExperimentForm):
    remaining = forms.IntegerField(widget=forms.HiddenInput)

    def __init__(self, *args, plan, **kwargs):
        self.plan = plan
        super().__init__(
            *args, animal=plan.animal,
            initial={"experiment": plan.experiment_id, "count": plan.available_count, "remaining": plan.count},
            **kwargs,
        )
        self.fields["experiment"].disabled = True
        self.fields["count"].widget.attrs["max"] = plan.available_count
        self.fields["count"].help_text = f"По плану осталось {plan.count}, сейчас доступно {plan.available_count}."
        self.fields["experiment_date"].required = True

    def clean_count(self):
        count = super().clean_count()
        if count > self.plan.available_count:
            raise forms.ValidationError(f"Сейчас можно перевести до {self.plan.available_count} животных по этому плану.")
        return count

    def clean(self):
        data = super().clean()
        if data.get("remaining") != self.plan.count:
            self.add_error(None, "План уже изменился. Откройте подтверждение заново.")
        if data.get("ear_mark") and data.get("count", 1) > 1:
            self.add_error("ear_mark", "Ушную метку ставят одному животному. Укажите количество 1.")
        return data


class CullChoiceField(forms.ModelMultipleChoiceField):
    def label_from_instance(self, a):
        parts = [str(a)]
        if a.cage:
            parts.append(f"клетка {a.cage}")
        if a.ear_mark:
            parts.append(f"метка: {a.ear_mark}")
        return " – ".join(parts)


class ExperimentCullForm(forms.Form):
    """Вывести из эксперимента всю группу или выбранных животных: они уходят в архив."""

    animals = CullChoiceField(label="Кого выводим", queryset=Animal.objects.none(), widget=forms.CheckboxSelectMultiple)
    death_date = forms.DateField(label="Дата", initial=date.today, widget=DATE_WIDGET)
    death_note = forms.CharField(label="Подробности", max_length=200, required=False)

    def __init__(self, *args, experiment, group=None, **kwargs):
        super().__init__(*args, **kwargs)
        qs = experiment.animals.filter(status=Animal.Status.ALIVE).select_related("cage", "strain")
        if group is not None:
            qs = qs.filter(exp_group=group)
        qs = qs.order_by("exp_group", "cage__label", "label")
        self.fields["animals"].queryset = qs
        self.fields["animals"].initial = [a.pk for a in qs]

    def clean(self):
        data = super().clean()
        chosen = data.get("animals")
        if chosen is not None and data.get("death_date"):
            latest = chosen.aggregate(latest=models.Max("birth_date"))["latest"]
            check_departure_date(self, latest, data["death_date"])
        return data


class CustomAlertForm(forms.ModelForm):
    class Meta:
        model = CustomAlert
        fields = ["text", "warning_on", "warning_color", "urgent_on", "urgent_color"]
        widgets = {
            "text": forms.Textarea(attrs={"rows": 2}),
            "warning_on": DATE_WIDGET,
            "urgent_on": DATE_WIDGET,
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.is_bound:
            # Форма, открытая до обновления, сохраняется с прежними цветами.
            self.data = self.data.copy()
            for name in ("warning_color", "urgent_color"):
                self.data.setdefault(self.add_prefix(name), getattr(self.instance, name))

    def clean(self):
        cleaned = super().clean()
        warning = cleaned.get("warning_on")
        urgent = cleaned.get("urgent_on")
        if warning and urgent and urgent < warning:
            self.add_error("urgent_on", "Срочная дата должна быть в день предупреждения или позже.")
        return cleaned


class NoteForm(forms.ModelForm):
    class Meta:
        model = Note
        fields = ["text"]
        widgets = {"text": forms.Textarea(attrs={"rows": 2, "id": "note-text", "placeholder": "Что заметили"})}
        labels = {"text": "Новая заметка"}


class LitterGroupForm(forms.Form):
    """Одна часть помёта при рассадке: сколько, какого пола и GFP, под каким номером и в какую клетку."""

    count = forms.IntegerField(label="Сколько", min_value=1, required=False)
    sex = forms.ChoiceField(label="Пол", choices=[(value, Animal.SEX_NAMES[value]) for value in (Animal.Sex.FEMALE, Animal.Sex.MALE)])
    gfp = forms.ChoiceField(label="GFP", choices=GFP_CHOICES)
    label = forms.CharField(label="Номер", max_length=30, required=False)
    cage = CageChoiceField(label="Клетка", queryset=Cage.objects.none(), required=False)
    new_cage = forms.CharField(
        label="Номер новой клетки", max_length=30, required=False,
        widget=forms.TextInput(attrs={"placeholder": "Номер новой клетки", "aria-label": "Номер новой клетки"}),
    )

    def __init__(self, *args, animal, **kwargs):
        super().__init__(*args, **kwargs)
        self.animal = animal
        if animal.count == 1:
            self.fields["count"].widget = forms.HiddenInput()
            self.fields["sex"].choices = [("", "Выберите пол"), *self.fields["sex"].choices]
        self.fields["cage"].queryset = Cage.objects.filter(species=animal.species).order_by("label")
        self.fields["cage"].empty_label = "Текущая клетка" if animal.cage else "Без клетки"
        self.fields["cage"].widget.attrs["aria-label"] = "Выбрать клетку из списка"
        if animal.species == Species.RAT and animal.gfp == Animal.Gfp.NA:
            self.fields["gfp"].choices = [(Animal.Gfp.NA, "–")]
        self.fields["label"].widget.attrs["placeholder"] = animal.label

    def clean(self):
        data = super().clean()
        data["label"] = animal_label(data.get("label")) or self.animal.label
        data["new_cage"] = normalize_label(data.get("new_cage"))
        if data.get("cage") and data["new_cage"]:
            self.add_error("new_cage", "Выберите клетку из списка или введите новую, но не то и другое.")
        return data

    def target(self):
        """Клетка части: существующая, новая (ещё не сохранённая) или текущая клетка помёта."""
        data = self.cleaned_data
        if data.get("cage"):
            return data["cage"]
        if data.get("new_cage"):
            species = self.animal.species
            return Cage.objects.filter(species=species, label=data["new_cage"]).first() or Cage(
                species=species, label=data["new_cage"]
            )
        return self.animal.cage


class BaseLitterFormSet(forms.BaseFormSet):
    def __init__(self, *args, animal, **kwargs):
        self.animal = animal
        super().__init__(*args, **kwargs)

    def get_form_kwargs(self, index):
        return {**super().get_form_kwargs(index), "animal": self.animal}

    def groups(self):
        return [f for f in self.forms if f.cleaned_data.get("count")]

    def clean(self):
        if any(self.errors):
            return
        groups = self.groups()
        if not groups:
            raise forms.ValidationError("Укажите, сколько животных в какую часть.")
        total = sum(f.cleaned_data["count"] for f in groups)
        if total > self.animal.count:
            raise forms.ValidationError(f"В записи {self.animal.count}, а расписано {total}.")


LitterFormSet = forms.formset_factory(LitterGroupForm, formset=BaseLitterFormSet, extra=0)


def litter_initial(animal):
    """Строки по полу и, когда указан соответствующий статус, по GFP."""
    if animal.count == 1:
        return [{"count": 1, "sex": "" if animal.sex == Animal.Sex.UNKNOWN else animal.sex, "gfp": animal.gfp}]
    if animal.gfp in (Animal.Gfp.MIXED, Animal.Gfp.UNKNOWN, Animal.Gfp.POSITIVE):
        return [
            {"sex": "F", "gfp": Animal.Gfp.POSITIVE}, {"sex": "F", "gfp": Animal.Gfp.NEGATIVE},
            {"sex": "M", "gfp": Animal.Gfp.POSITIVE}, {"sex": "M", "gfp": Animal.Gfp.NEGATIVE},
        ]
    return [{"sex": "F", "gfp": animal.gfp}, {"sex": "M", "gfp": animal.gfp}]


class BirthForm(forms.Form):
    """Роды у самки: дата, сколько родилось живыми и сколько погибло, отец и номер помёта."""

    birth_date = forms.DateField(label="Дата родов", initial=date.today, widget=DATE_WIDGET)
    alive = forms.IntegerField(label="Сколько детёнышей живы", min_value=0, max_value=30)
    dead = forms.IntegerField(
        label="Сколько погибло", min_value=0, max_value=30, required=False,
        help_text="Если все живы, оставьте пустым. Погибшие сразу попадут в архив.",
    )
    father = AnimalChoiceField(label="Отец", queryset=Animal.objects.none(), required=False, empty_label="неизвестен")
    label = forms.CharField(label="Номер помёта", max_length=30)

    def __init__(self, *args, mother, **kwargs):
        super().__init__(*args, **kwargs)
        self.mother = mother
        males = (
            Animal.objects.filter(sex=Animal.Sex.MALE, strain__species=mother.species)
            .exclude(status=Animal.Status.ANCESTOR)
            .select_related("cage", "strain")
        )
        mates = [m for m in males if mother.cage_id and m.cage_id == mother.cage_id and m.status == Animal.Status.ALIVE]
        self.fields["father"].queryset = males.order_by("status", "label", "birth_date")
        if len(mates) == 1:
            self.fields["father"].initial = mates[0].pk
        self.fields["father"].help_text = (
            "Самец из этой клетки уже выбран." if len(mates) == 1 else "Самца в клетке нет или их несколько: выберите отца."
        )
        self.fields["label"].initial = f"{mother.label}-дети"
        self.fields["label"].help_text = "Как в реестре. При рассадке у каждой части будет свой номер."

    def clean_label(self):
        label = animal_label(self.cleaned_data["label"])
        if not label:
            raise forms.ValidationError("Укажите номер помёта.")
        return label

    def clean(self):
        data = super().clean()
        data["dead"] = data.get("dead") or 0
        born, mother = data.get("birth_date"), self.mother
        if data.get("alive") is not None and data["alive"] + data["dead"] == 0:
            self.add_error("alive", "Укажите, сколько родилось.")
        if born and born > date.today():
            self.add_error("birth_date", "Дата родов ещё не наступила.")
        if born and mother.birth_date and mother.birth_date >= born:
            self.add_error("birth_date", f"Самка {mother.label} родилась не раньше этой даты.")
        father = data.get("father")
        if born and father and father.birth_date and father.birth_date >= born:
            self.add_error("father", f"Самец {father.label} родился не раньше этой даты.")
        return data


class StrainForm(forms.ModelForm):
    """Линия в справочнике. Вид можно поменять, только пока у линии нет животных."""

    class Meta:
        model = Strain
        fields = ["name", "species"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["species"].choices = Species.choices
        if self.instance.pk and self.instance.animals.exists():
            self.fields["species"].disabled = True
            self.fields["species"].help_text = "У линии уже есть животные, поэтому вид не меняется."

    def clean_name(self):
        name = " ".join(self.cleaned_data["name"].split())
        if not name:
            raise forms.ValidationError("Укажите название.")
        key = name.casefold().replace(" ", "")
        for other in Strain.objects.exclude(pk=self.instance.pk):
            if other.name.casefold().replace(" ", "") == key:
                raise forms.ValidationError(f"Линия {other.name} уже есть.")
        return name
