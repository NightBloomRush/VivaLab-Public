import json
from datetime import date
from decimal import Decimal
from itertools import product

from django import forms
from django.core.signing import BadSignature, Signer
from django.core.validators import FileExtensionValidator
from django.db import models
from django.forms.models import ModelChoiceIterator, ModelChoiceIteratorValue
from django.utils.crypto import constant_time_compare

from .finder import breeding_unavailability
from .labels import is_label, normalize_label
from .models import (
    Animal, AnimalSource, Cage, CustomAlert, Experiment, Highlight, HousingRisk, HousingRiskPermission, Note, Species, Strain, Trait, experiment_key,
)
from .notification_parameters import PARAMETERS, Parameter

GFP_CHOICES = [(value, label.replace("—", "–")) for value, label in Animal.Gfp.choices]
CREATE_CAGE = "create"
WITHOUT_CAGE = "without-cage"
ONE_CAGE_ERROR = "Выберите одну клетку из списка. Для новой клетки выберите «Создать новую клетку»."


class SexSelect(forms.Select):
    def __init__(self, attrs=None):
        super().__init__({"class": "sex-select", **(attrs or {})})

    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        option = super().create_option(name, value, label, selected, index, subindex, attrs)
        if value in (Animal.Sex.FEMALE, Animal.Sex.MALE):
            option["label"] = f"{Animal.Sex(value).label} {label}"
            option["attrs"]["class"] = f"sex-{value}"
        return option


class SearchableModelChoiceField(forms.ModelChoiceField):
    widget = forms.Select(attrs={"data-searchable-select": ""})


class StrainSelect(forms.Select):
    legacy_strain_id = None

    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        option = super().create_option(name, value, label, selected, index, subindex, attrs)
        if isinstance(value, ModelChoiceIteratorValue):
            option["attrs"]["data-strain-species"] = value.instance.species
            names = [trait.field_name for trait in value.instance.traits()]
            if value.instance.pk == self.legacy_strain_id and not names:
                names.append("gfp")
            option["attrs"]["data-trait-fields"] = " ".join(names)
        return option


class NumberSelect(forms.Select):
    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        option = super().create_option(name, value, label, selected, index, subindex, attrs)
        if isinstance(value, ModelChoiceIteratorValue):
            option["attrs"]["data-search-label"] = value.instance.label
        elif value == CREATE_CAGE:
            option["attrs"]["data-create-cage"] = ""
        return option


class AnimalSelect(NumberSelect):
    unavailable_labels = None

    def __init__(self, *, show_species=False):
        super().__init__({"data-searchable-select": "Номер животного"})
        self.show_species = show_species

    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        option = super().create_option(name, value, label, selected, index, subindex, attrs)
        if isinstance(value, ModelChoiceIteratorValue):
            option["attrs"]["data-animal-details"] = json.dumps(self.option_details(value.instance), ensure_ascii=False)
            if self.unavailable_labels and value.value in self.unavailable_labels:
                option["attrs"]["data-unavailable"] = self.unavailable_labels[value.value]
        return option

    def option_details(self, a):
        names = [mark.display for mark in a.visible_trait_marks()]
        traits = f" [{', '.join(names)}]" if names else ""
        count = f" ×{a.count}" if a.count > 1 else ""
        parts = [("number", f"{a.label}{count}"), (f"sex-{a.sex}", a.sex_name())]
        if self.show_species:
            parts.append(("species", a.strain.get_species_display()))
        parts.append(("strain", f"{a.strain}{traits}"))
        if a.birth_date:
            parts.append(("date", f"{a.birth_date:%d.%m.%Y}"))
        if a.cage:
            parts.append(("cage", f"клетка {a.cage}"))
        if a.status != Animal.Status.ALIVE:
            parts.append(("status", a.get_status_display()))
        return parts


class AnimalChoiceField(SearchableModelChoiceField):
    widget = AnimalSelect

    def label_from_instance(self, a):
        return " · ".join(text for _, text in self.widget.option_details(a))


class PairAnimalChoiceField(AnimalChoiceField):
    widget = AnimalSelect(show_species=True)


class PairForm(forms.Form):
    female = PairAnimalChoiceField(label="Самка", queryset=Animal.objects.none())
    male = PairAnimalChoiceField(label="Самец", queryset=Animal.objects.none())

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        alive = Animal.objects.filter(status=Animal.Status.ALIVE).select_related("cage", "strain__trait_1", "strain__trait_2")
        self.fields["female"].queryset = alive.filter(sex=Animal.Sex.FEMALE).order_by("strain__species", "label")
        self.fields["male"].queryset = alive.filter(sex=Animal.Sex.MALE).order_by("strain__species", "label")


class PartnerForm(forms.Form):
    animal = PairAnimalChoiceField(label="Животное", queryset=Animal.objects.none())

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["animal"].queryset = (
            Animal.objects.filter(status=Animal.Status.ALIVE, sex__in=(Animal.Sex.FEMALE, Animal.Sex.MALE))
            .select_related("cage", "strain__trait_1", "strain__trait_2").order_by("strain__species", "label", "pk")
        )


def prepare_pair_choices(form, paired):
    for field in form.fields.values():
        available, unavailable = [], []
        unavailable_labels = {}
        for value, label in field.choices:
            if not value:
                available.append((value, label))
                continue
            reason = breeding_unavailability(value.instance, paired)
            if reason:
                notice = f"Недоступно – {reason}"
                unavailable_labels[value.value] = notice
                unavailable.append((value, f"{label} · {notice}"))
            else:
                available.append((value, label))
        field.widget.unavailable_labels = unavailable_labels
        field.choices = available + unavailable


class TraitFilterForm(forms.Form):
    trait = forms.ChoiceField(label="Признак", required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        traits = Trait.objects.filter(models.Q(first_strains__isnull=False) | models.Q(second_strains__isnull=False)).distinct()
        self.fields["trait"].choices = [("", "Любой"), *(
            (f"{trait.pk}:{value}", label if value in (Animal.Gfp.POSITIVE, Animal.Gfp.NEGATIVE) else f"{trait}: {label.lower()}")
            for trait in traits for value, label in trait.value_choices()
        )]
        if len(self.fields["trait"].choices) == 1:
            self.fields["trait"].widget = forms.HiddenInput()


class PickForm(TraitFilterForm):
    """Подбор животных для эксперимента: все поля необязательные."""

    strain = SearchableModelChoiceField(label="Линия", queryset=Strain.objects.all(), required=False, empty_label="Все линии")
    sex = forms.ChoiceField(
        label="Пол", required=False, widget=SexSelect,
        choices=[("", "Любой"), (Animal.Sex.FEMALE, "Самки"), (Animal.Sex.MALE, "Самцы")],
    )
    gfp = forms.ChoiceField(
        label="GFP", required=False, widget=forms.HiddenInput,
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


class CageSelect(NumberSelect):
    filter_species = None

    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        option = super().create_option(name, value, label, selected, index, subindex, attrs)
        if self.filter_species is not None and isinstance(value, ModelChoiceIteratorValue):
            species = value.instance.species
            option["attrs"]["data-cage-species"] = species
            if species != self.filter_species:
                option["attrs"]["hidden"] = True
        return option


class CageChoiceField(SearchableModelChoiceField):
    widget = CageSelect(attrs={"data-searchable-select": "Номер клетки"})
    show_species = False

    def label_from_instance(self, cage):
        return f"{cage.label} ({cage.get_species_display().lower()})" if self.show_species else str(cage)


class CageWithSpeciesChoiceField(CageChoiceField):
    show_species = True


class CageDestinationIterator(ModelChoiceIterator):
    def __iter__(self):
        choices = iter(super().__iter__())
        if self.field.empty_label is not None:
            yield next(choices)
        yield CREATE_CAGE, "Создать новую клетку"
        if self.field.allow_without_cage:
            yield WITHOUT_CAGE, "Временно без клетки"
        yield from choices

    def __len__(self):
        return super().__len__() + 1 + self.field.allow_without_cage


class CageDestinationField(CageChoiceField):
    iterator = CageDestinationIterator
    allow_without_cage = False

    def to_python(self, value):
        if value == CREATE_CAGE or (value == WITHOUT_CAGE and self.allow_without_cage):
            return value
        return super().to_python(value)


class CageDestinationWithSpeciesField(CageDestinationField, CageWithSpeciesChoiceField):
    pass


def cages_for_housing(species, permitted):
    cages = Cage.objects.order_by("species", "label")
    return cages if HousingRisk.MIXED_SPECIES in permitted else cages.filter(species=species)


class HousingRiskForm(forms.Form):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for risk in HousingRisk:
            self.fields[risk.value] = forms.BooleanField(label=risk.label, required=False)
        self.fields[HousingRisk.GFP_PAIR].disabled = True


class BreedingCagePrefixForm(forms.Form):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for species, label in Species.choices:
            self.fields[species] = forms.CharField(label=label, max_length=30, required=False)

    def clean(self):
        return {species: normalize_label(prefix) for species, prefix in super().clean().items()}


def clean_cage_destination(form, name, *, required=False):
    data = form.cleaned_data
    cage = data.get(name)
    label = normalize_label(data.get("new_cage"))
    data["new_cage"] = label
    if cage == CREATE_CAGE:
        data[name] = None
        if not label and "new_cage" not in form.errors:
            form.add_error("new_cage", "Укажите номер новой клетки.")
    elif cage and label:
        form.add_error("new_cage", ONE_CAGE_ERROR)
    elif required and not cage and not label and not ({name, "new_cage"} & form.errors.keys()):
        raise forms.ValidationError(ONE_CAGE_ERROR)


class RegistryFilterForm(TraitFilterForm):
    field_order = ["cage", "strain", "sex", "trait", "experiment", "gfp"]
    cage = CageWithSpeciesChoiceField(label="Клетка", queryset=Cage.objects.all(), required=False, empty_label="Все клетки")
    strain = SearchableModelChoiceField(label="Линия", queryset=Strain.objects.all(), required=False, empty_label="Все линии")
    sex = forms.ChoiceField(label="Пол", required=False, widget=SexSelect, choices=[
        ("", "любой"), (Animal.Sex.FEMALE, "самки"), (Animal.Sex.MALE, "самцы"), (Animal.Sex.UNKNOWN, "не определён"),
    ])
    gfp = forms.ChoiceField(label="GFP", required=False, widget=forms.HiddenInput, choices=[("", "любой"), *GFP_CHOICES])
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


class CageAnimalChoiceForm(forms.Form):
    animal = AnimalChoiceField(label="Подсадить из реестра", queryset=Animal.objects.none(), empty_label="Выберите животное")

    def __init__(self, *args, cage, permitted, **kwargs):
        super().__init__(*args, **kwargs)
        animals = Animal.objects.filter(status=Animal.Status.ALIVE).exclude(cage=cage)
        if HousingRisk.MIXED_SPECIES in permitted:
            self.fields["animal"].widget.show_species = True
        else:
            animals = animals.filter(strain__species=cage.species)
        self.fields["animal"].queryset = (
            animals.select_related("cage", "strain__trait_1", "strain__trait_2").order_by("label", "pk")
        )


class MoveForm(forms.Form):
    target = CageDestinationField(label="Клетка назначения", queryset=Cage.objects.none(), required=False)
    new_cage = forms.CharField(
        label="Номер новой клетки", max_length=30, required=False,
    )
    count = forms.IntegerField(label="Сколько животных", min_value=1)
    confirm = forms.BooleanField(label="Предупреждения прочитаны, всё равно переместить", required=False)

    def __init__(self, *args, animal, destination=None, permitted=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.animal = animal
        permitted = HousingRiskPermission.allowed() if permitted is None else permitted
        self.fields["target"].queryset = cages_for_housing(animal.species, permitted).exclude(pk=animal.cage_id)
        self.fields["target"].widget.attrs["aria-describedby"] = "cage-destination-hint"
        if destination:
            self.fields["target"] = CageChoiceField(queryset=self.fields["target"].queryset, disabled=True)
            self.initial["target"] = destination.pk
            self.fields.pop("new_cage")
            if animal.count == 1:
                self.fields["count"].widget = forms.HiddenInput()
        else:
            self.fields["target"].allow_without_cage = animal.cage_id is not None
        self.fields["target"].show_species = HousingRisk.MIXED_SPECIES in permitted
        self.fields["count"].max_value = animal.count
        self.fields["count"].initial = animal.count
        self.fields["count"].widget.attrs["max"] = animal.count
        if destination and animal.count > 1:
            self.fields["count"].widget.attrs["data-move-count"] = ""

    def clean(self):
        data = super().clean()
        without_cage = data.get("target") == WITHOUT_CAGE
        if without_cage:
            data["target"] = None
            if normalize_label(data.get("new_cage")):
                self.add_error("new_cage", "Для временного переноса оставьте номер новой клетки пустым.")
        else:
            clean_cage_destination(self, "target", required=True)
        if (without_cage or "source" in self.data) and (
            self.data.get("source") != str(self.animal.cage_id or "") or self.data.get("available") != str(self.animal.count)
        ):
            raise forms.ValidationError("Клетка или количество животных изменились. Проверьте данные и повторите перенос.")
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
        try:
            original = self.marks_signer().unsign_object(self.data.get("marks_snapshot", ""))
        except BadSignature:
            raise forms.ValidationError("Откройте карточку заново и сверьте отметки.")
        for name in ("injury", "disease", "aggression", "highlight"):
            fields = (name, f"{name}_note")
            if any(key not in data for key in fields):
                continue
            before = tuple(original[key] for key in fields)
            current = tuple(self.initial[key] for key in fields)
            submitted = tuple(data[key] for key in fields)
            if submitted == before:
                data.update(zip(fields, current))
            elif current not in (before, submitted):
                self.add_error(None, f"Отметка «{self.fields[name].label}» изменилась. Откройте карточку заново и сверьте данные.")
        return data

    def marks_signer(self):
        return Signer(salt=f"vivarium.health-marks.{self.instance._meta.model_name}.{self.instance.pk}")

    def marks_snapshot(self):
        if self.is_bound:
            return self.data.get("marks_snapshot", "")
        return self.marks_signer().sign_object({name: self.initial[name] for name in MarksForm.Meta.fields})

    def health_mark_fields(self):
        return [(self[code], self[f"{code}_note"]) for code, _, _ in self.instance.MARKS]


class CageMarksForm(MarksForm):
    class Meta(MarksForm.Meta):
        model = Cage


def trait_choice(trait, *, empty=False):
    choices = trait.value_choices()
    if empty:
        choices = [("", "Выберите значение"), *choices]
    return forms.ChoiceField(label=trait.name, required=False, choices=choices)


def save_trait_fields(animal, data, traits):
    """Значения закреплены за признаком, поэтому перестановка полей линии их не меняет."""
    changed = []
    for trait in traits:
        value = data.get(trait.field_name)
        if value and value not in (animal.recorded_trait_value(trait), animal.trait_mark(trait).value):
            field = animal.store_trait_value(trait, value)
            if field not in changed:
                changed.append(field)
    return changed


class AnimalMarksForm(MarksForm):
    class Meta(MarksForm.Meta):
        model = Animal
        fields = [*MarksForm.Meta.fields, "pregnant"]
        labels = {"pregnant": "Беременна"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.sex != Animal.Sex.FEMALE:
            self.fields.pop("pregnant")
        self.traits = [mark.trait for mark in self.instance.trait_marks()]
        for trait in self.traits:
            self.fields[trait.field_name] = trait_choice(trait)
            self.initial[trait.field_name] = self.instance.trait_mark(trait).value

    def trait_fields(self):
        return [self[trait.field_name] for trait in self.traits]

    def trait_version(self):
        values = [self.instance.pk, self.instance.strain_id, [(t.field_name, self.initial[t.field_name]) for t in self.traits]]
        return Signer(salt="vivarium.trait.marks").signature(json.dumps(values))

    def displayed_trait_version(self):
        return self.data.get("trait_version", "") if self.is_bound else self.trait_version()

    def pregnancy_initial(self):
        return self.data.get("pregnancy_initial", str(int(self.initial["pregnant"])))

    def clean(self):
        data = super().clean()
        if "pregnant" in data and self.data.get("pregnancy_initial") == str(int(data["pregnant"])):
            data["pregnant"] = self.instance.pregnant
        version = self.data.get("trait_version")
        if (version or any(self.data.get(t.field_name) for t in self.traits)) and not constant_time_compare(version or "", self.trait_version()):
            self.add_error(None, "Признаки записи изменились. Откройте карточку заново и сверьте значения.")
        for trait in self.traits:
            if not data.get(trait.field_name):
                data.pop(trait.field_name, None)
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


def check_departure_date(form, born, departure, transferred=None):
    if born and departure and departure < born:
        form.add_error("death_date", "Дата выбытия раньше рождения.")
    if transferred and departure and departure < transferred:
        form.add_error("death_date", "Дата выбытия раньше перевода в эксперимент.")


def group_state(animal):
    return f"{animal.pk}:{animal.count}:{animal.cage_id}:{animal.sex}"


class GroupStateForm(forms.Form):
    group_state = forms.CharField(widget=forms.HiddenInput, required=False)

    def __init__(self, *args, animal, **kwargs):
        super().__init__(*args, **kwargs)
        self.animal = animal
        self.initial["group_state"] = group_state(animal)

    def clean(self):
        data = super().clean()
        if data.get("group_state") != self.initial["group_state"]:
            self.stale = True
            raise forms.ValidationError("Состав или клетка группы изменились. Откройте форму заново.")
        return data


class RemoveForm(GroupStateForm):
    count = forms.IntegerField(label="Сколько животных", min_value=1)
    death_date = forms.DateField(label="Дата", initial=date.today, widget=DATE_WIDGET)
    death_cause = forms.ChoiceField(label="Причина", choices=Animal.Cause.choices)
    death_note = forms.CharField(label="Подробности", max_length=200, required=False)

    def __init__(self, *args, animal, **kwargs):
        super().__init__(*args, animal=animal, **kwargs)
        self.fields["count"].initial = animal.count
        self.fields["count"].widget.attrs["max"] = animal.count

    def clean_count(self):
        n = self.cleaned_data["count"]
        if n > self.animal.count:
            raise forms.ValidationError(f"В записи всего {self.animal.count}.")
        return n

    def clean(self):
        data = super().clean()
        check_departure_date(self, self.animal.birth_date, data.get("death_date"), self.animal.experiment_date)
        return data


class ArchiveFilterForm(forms.Form):
    cause = forms.ChoiceField(label="Причина выбытия", choices=[("", "Все причины"), *Animal.Cause.choices], required=False)


class RestoreAnimalForm(forms.Form):
    cage = CageChoiceField(label="Клетка", queryset=Cage.objects.none(), required=False, empty_label="Без клетки")
    confirm = forms.BooleanField(label="Предупреждения прочитаны, всё равно вернуть", required=False)

    def __init__(self, *args, animal, permitted=None, **kwargs):
        super().__init__(*args, **kwargs)
        permitted = HousingRiskPermission.allowed() if permitted is None else permitted
        self.fields["cage"].queryset = cages_for_housing(animal.species, permitted)
        self.fields["cage"].show_species = HousingRisk.MIXED_SPECIES in permitted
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
            "label", "sex", "count", "strain", "birth_date", "mother", "father",
            "source", "mating_date", "highlight", "highlight_note", "comment",
            "death_date", "death_cause", "death_note",
        ]
        widgets = {
            "sex": SexSelect,
            "birth_date": DATE_WIDGET,
            "source": forms.TextInput(attrs={"list": "animal-source-options", "autocomplete": "off"}),
            "mating_date": DATE_WIDGET,
            "death_date": DATE_WIDGET,
            "comment": forms.Textarea(attrs={"rows": 3}),
        }
        labels = {"count": "Сколько животных в записи", "comment": "Комментарий"}
        help_texts = {
            "count": "В одной записи могут быть животные одного пола из одного помёта.",
            "highlight": "Чтобы запись было видно в клетке. Красный и жёлтый – только у оповещений.",
        }

    def __init__(self, *args, creating=False, permitted=(), cage_species="", **kwargs):
        super().__init__(*args, **kwargs)
        self.creating = creating
        self.source_suggestions = AnimalSource.objects.values_list("name", flat=True)
        self.fields["sex"].choices = Animal.SEX_NAMES.items()
        self.setup_traits()
        if self.instance.status != Animal.Status.ARCHIVED:
            for name in ("death_date", "death_cause", "death_note"):
                self.fields.pop(name)
        animal = self.instance
        if (
            animal.mating_date_review_at and animal.mating_date and animal.status == Animal.Status.ALIVE
            and animal.sex == Animal.Sex.FEMALE and animal.cage and animal.cage.is_breeding
            and animal.cage.alive_animals().filter(sex=Animal.Sex.MALE, strain__species=animal.species).exists()
        ):
            self.fields["confirm_mating_date"] = forms.BooleanField(label="Оставить эту дату ссаживания", required=False)
        others = Animal.objects.select_related("cage", "strain__trait_1", "strain__trait_2").order_by("strain__species", "label", "birth_date")
        if self.instance.pk:
            others = others.exclude(pk=self.instance.pk)
        self.fields["mother"].queryset = others.filter(sex=Animal.Sex.FEMALE)
        self.fields["father"].queryset = others.filter(sex=Animal.Sex.MALE)
        if creating:
            self.allow_mixed_species = HousingRisk.MIXED_SPECIES in permitted
            self.fields["cage"] = CageDestinationWithSpeciesField(
                label="Клетка для животного", queryset=Cage.objects.order_by("species", "label"), required=False,
                empty_label="Временно без клетки",
            )
            self.fields["cage"].widget.attrs["aria-describedby"] = "cage-destination-hint"
            if not self.allow_mixed_species:
                self.fields["strain"].widget.attrs["data-housing-strain"] = ""
                cage_widget = self.fields["cage"].widget
                cage_widget.filter_species = self.selected_strain.species if self.selected_strain else cage_species
                cage_widget.attrs["data-filter-cage-by-strain"] = ""
            self.fields["new_cage"] = forms.CharField(label="Номер новой клетки", max_length=30, required=False)
            self.fields["confirm"] = forms.BooleanField(
                label="Предупреждения прочитаны, всё равно добавить", required=False
            )

    def setup_traits(self):
        animal = self.instance
        strain_field = self.fields["strain"]
        strain_field.queryset = strain_field.queryset.select_related("trait_1", "trait_2")
        strain_field.widget = StrainSelect(attrs={"data-searchable-select": "", "data-trait-strain": ""})
        strain_field.widget.choices = strain_field.choices
        raw = self.data.get(self.add_prefix("strain"), "") if self.is_bound else self.initial.get("strain", "")
        key = str(getattr(raw, "pk", raw))
        self.selected_strain = strain_field.queryset.filter(pk=key).first() if key.isascii() and key.isdecimal() and len(key) < 19 else None
        self.original_marks = animal.trait_marks()
        configured = {trait.field_name: trait for trait in Trait.objects.all()}
        legacy = next((mark.trait for mark in self.original_marks if mark.trait.legacy_gfp and mark.trait.pk is None), None)
        if "gfp" not in configured and self.selected_strain and not self.selected_strain.traits() and (legacy or self.add_prefix("gfp") in self.data):
            legacy = legacy or Trait(name="GFP", legacy_gfp=True)
            strain_field.widget.legacy_strain_id = self.selected_strain.pk
        self.active_traits = self.selected_strain.traits() if self.selected_strain else []
        if legacy and self.selected_strain and not self.active_traits:
            self.active_traits = [legacy]
        if legacy:
            configured.setdefault("gfp", legacy)
        self.trait_field_names = list(configured)
        for name, trait in configured.items():
            self.fields[name] = trait_choice(trait)
            self.initial[name] = animal.trait_mark(trait).value
            if trait.legacy_gfp:
                if legacy and legacy in self.active_traits:
                    self.fields[name].choices = GFP_CHOICES
                    self.initial[name] = animal.gfp
                self.fields["gfp_note"] = forms.CharField(label=f"{trait.name}: уточнение", max_length=100, required=False)
                self.initial["gfp_note"] = animal.gfp_note
                self.trait_field_names.append("gfp_note")

    def trait_fields(self):
        active = {trait.field_name for trait in self.active_traits}
        return [(self[name], ("gfp" if name == "gfp_note" else name) in active) for name in self.trait_field_names]

    def clean_label(self):
        label = animal_label(self.cleaned_data["label"])
        if not label:
            raise forms.ValidationError("Укажите номер животного.")
        return label

    def clean(self):
        data = super().clean()
        if not data.get("highlight"):
            data["highlight_note"] = ""
        strain, born = data.get("strain"), data.get("birth_date")
        check_departure_date(self, born, data.get("death_date"), self.instance.experiment_date)
        if born and self.instance.experiment_date and born > self.instance.experiment_date:
            self.add_error("birth_date", "Дата рождения позже перевода в эксперимент.")
        if self.instance.pk:
            animal = self.instance
            if animal.cage_id and strain and strain.species != animal.species and animal.cage.species != strain.species:
                self.add_error("strain", "Вид линии должен совпадать с видом клетки.")
            if (strain and animal.litter_id and strain.species != animal.species
                    and Animal.objects.filter(litter_id=animal.litter_id).exclude(pk=animal.pk)
                    .exclude(strain__species=strain.species).exists()):
                self.add_error("strain", "Другие животные этого помёта относятся к другому виду.")
            if animal.ear_mark and "count" in self.changed_data and (data.get("count") or 0) > 1:
                self.add_error("count", "Ушную метку ставят одному животному. Сначала снимите метку.")
            children = animal.children()
            if "strain" in self.changed_data and strain and children.exclude(strain__species=strain.species).exists():
                self.add_error("strain", "У записи есть потомки другого вида.")
            if "birth_date" in self.changed_data and born and children.filter(birth_date__lte=born).exists():
                self.add_error("birth_date", "Родитель должен быть старше каждого своего потомка.")
            if "sex" in self.changed_data:
                sex = data.get("sex")
                if sex and sex != Animal.Sex.FEMALE and animal.pregnant:
                    self.add_error("sex", "У записи отмечена беременность. Проверьте отметку перед изменением пола.")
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
            elif self.instance.litter_id and self.instance.litter_id == parent.litter_id:
                self.add_error(field, f"{role} из того же помёта.")
            elif field in self.changed_data and self.instance.litter_id and Animal.objects.filter(
                litter_id=self.instance.litter_id, **{f"{field}__isnull": False},
            ).exclude(pk=self.instance.pk).exclude(**{field: parent}).exists():
                self.add_error(field, f"В другой части этого помёта в поле «{role}» указана другая запись.")
            elif born and parent.birth_date and parent.birth_date >= born:
                self.add_error(field, f"{role} {parent.label} {verb} не раньше этой записи.")
        changed_parents = [field for field in ("mother", "father") if field in self.changed_data]
        if self.instance.pk and changed_parents:
            from .rules import parent_map

            proposed = tuple(data[key].pk if data.get(key) else None for key in ("mother", "father"))
            parents = parent_map(changed=(self.instance.pk, proposed))
            members = [self.instance.pk]
            if self.instance.litter_id:
                members = list(Animal.objects.filter(litter_id=self.instance.litter_id).values_list("pk", flat=True))
            graphs = [parents]
            if parents.litter_parents:
                graphs.append(parents.litter_parents)
            if any(pk in ancestors(pk, graph) for graph in graphs for pk in members):
                self.add_error(changed_parents[0], "Родитель – потомок этой записи или другой части помёта: родословная замкнётся в круг.")
        if self.creating:
            clean_cage_destination(self, "cage")
            cage = data.get("cage")
            if cage and strain and cage.species != strain.species and not self.allow_mixed_species:
                self.add_error("cage", "Крысы и мыши содержатся раздельно: клетка другого вида.")
        active = {trait.field_name for trait in self.active_traits}
        for name in self.trait_field_names:
            if ("gfp" if name == "gfp_note" else name) not in active or (name != "gfp_note" and not data.get(name)):
                data.pop(name, None)
        if self.add_prefix("gfp_note") not in self.data:
            data.pop("gfp_note", None)
        if self.add_prefix("source") not in self.data:
            data.pop("source", None)
        return data

    def save(self, commit=True):
        animal = super().save(commit=False)
        save_trait_fields(animal, self.cleaned_data, self.active_traits)
        if "gfp_note" in self.cleaned_data:
            animal.gfp_note = self.cleaned_data["gfp_note"]
        if commit:
            animal.save()
            self.save_m2m()
        return animal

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
    snapshot = forms.CharField(required=False, widget=forms.HiddenInput)

    class Meta:
        model = Experiment
        fields = ["name", "leader", "start_date", "end_date", "description"]
        help_texts = {"name": "", "end_date": "Укажите дату, когда эксперимент завершён."}
        widgets = {
            "start_date": DATE_WIDGET,
            "end_date": DATE_WIDGET,
            "description": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            values = [self.instance.pk, *(self.initial[name] for name in self.Meta.fields)]
            self.initial["snapshot"] = Signer(salt="vivarium.experiment.edit").signature(json.dumps(values, default=str))
        else:
            del self.fields["snapshot"]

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
        if self.instance.pk and not constant_time_compare(data.get("snapshot", ""), self.initial["snapshot"]):
            self.stale = True
            self.add_error(None, "Карточка эксперимента изменилась. Откройте свежую форму и сверьте данные.")
        start, end = data.get("start_date"), data.get("end_date")
        if start and end and end < start:
            self.add_error("end_date", "Окончание раньше начала.")
        if (self.instance.pk and start and "start_date" in self.changed_data
                and self.instance.animals.filter(experiment_date__lt=start).exists()):
            self.add_error("start_date", "В эксперимент уже переводили животных раньше этой даты.")
        if self.instance.pk and end and self.instance.animals.filter(experiment_date__gt=end).exists():
            self.add_error("end_date", "В эксперимент переводили животных позже этой даты.")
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
    available = forms.IntegerField(widget=forms.HiddenInput)
    assignment = forms.CharField(widget=forms.HiddenInput, required=False)

    def __init__(self, *args, animal, creating_group=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.animal = animal
        state = [animal.pk, animal.experiment_id, animal.exp_group, animal.ear_mark,
                 animal.experiment_date, animal.cull_date]
        self.initial["assignment"] = Signer(salt="vivarium.experiment.assignment").signature(json.dumps(state, default=str))
        self.creating_group = creating_group
        self.fields["experiment"].queryset = Experiment.objects.filter(
            models.Q(end_date__isnull=True) | models.Q(pk=animal.experiment_id)
        )
        if creating_group:
            self.fields["experiment"].disabled = True
            group = self.fields["exp_group"]
            group.label = "Название группы"
            group.required = True
            group.help_text = ""
        else:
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
            ("available", animal.count),
        ):
            self.initial.setdefault(name, value)

    def clean_available(self):
        if self.cleaned_data["available"] != self.animal.count:
            self.stale = True
            raise forms.ValidationError("Численность записи изменилась. Откройте форму перевода заново.")
        return self.cleaned_data["available"]

    def clean_count(self):
        n = self.cleaned_data["count"]
        if n > self.animal.count:
            raise forms.ValidationError(f"В записи всего {self.animal.count}.")
        return n

    def clean_exp_group(self):
        name = self.cleaned_data["exp_group"]
        if not self.creating_group:
            return name
        name = " ".join(name.split())
        if not name:
            raise forms.ValidationError("Введите название группы.")
        experiment = self.cleaned_data.get("experiment")
        if experiment and experiment.animals.filter(status=Animal.Status.ALIVE, exp_group=name).exists():
            raise forms.ValidationError("Такая группа уже есть. Введите новое название.")
        return name

    def clean(self):
        data = super().clean()
        if not constant_time_compare(data.get("assignment", ""), self.initial["assignment"]):
            self.stale = True
            self.add_error(None, "Назначение записи изменилось. Откройте форму перевода заново.")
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
        if data.get("ear_mark") and data.get("count", 1) > 1:
            self.add_error("ear_mark", "Ушную метку ставят одному животному. Укажите количество 1.")
        start, cull = data.get("experiment_date"), data.get("cull_date")
        if start and self.animal.birth_date and start < self.animal.birth_date:
            self.add_error("experiment_date", "Дата перевода раньше рождения животного.")
        if start and experiment and experiment.start_date and start < experiment.start_date:
            self.add_error("experiment_date", "Дата перевода раньше начала эксперимента.")
        if start and experiment and experiment.end_date and start > experiment.end_date:
            self.add_error("experiment_date", "Дата перевода позже окончания эксперимента.")
        if start and cull and cull < start:
            self.add_error("cull_date", "Дата выведения раньше, чем животные попали в эксперимент.")
        return data


class GroupPlanForm(forms.Form):
    """Плановая дата выведения сразу для всей группы. Пустая дата снимает план."""

    group = forms.CharField(required=False, strip=False, widget=forms.HiddenInput)
    snapshot = forms.CharField(required=False, widget=forms.HiddenInput)
    cull_date = forms.DateField(label="Вывести по плану", required=False, widget=DATE_WIDGET)

    @staticmethod
    def signature(experiment, group, members):
        rows = sorted((a.pk, a.count, a.cull_date) for a in members)
        return Signer(salt="vivarium.group.plan").signature(json.dumps([experiment.pk, group, rows], default=str))


class TransferPlanForm(forms.Form):
    animal = AnimalChoiceField(label="Из какой записи", queryset=Animal.objects.filter(
        status=Animal.Status.ALIVE, experiment__isnull=True, count__gt=0,
    ).select_related("cage", "strain"))
    count = forms.IntegerField(label="Сколько взять", min_value=1)
    planned_date = forms.DateField(label="Когда взять", initial=date.today, widget=DATE_WIDGET)


class TransferConfirmForm(AnimalExperimentForm):
    available = None  # План уже сверяет остаток при подтверждении.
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
    snapshot = forms.CharField(widget=forms.HiddenInput, required=False)
    signer = Signer(salt="vivarium.experiment.cull")
    death_date = forms.DateField(label="Дата", initial=date.today, widget=DATE_WIDGET)
    death_note = forms.CharField(label="Подробности", max_length=200, required=False)

    def __init__(self, *args, experiment, group=None, **kwargs):
        super().__init__(*args, **kwargs)
        qs = experiment.animals.filter(status=Animal.Status.ALIVE).select_related("cage", "strain")
        if group is not None:
            qs = qs.filter(exp_group=group)
        qs = qs.order_by("exp_group", "cage__label", "label")
        self.fields["animals"].queryset = qs.select_for_update(of=("self",)) if self.is_bound else qs
        if not self.is_bound:
            field = self.fields["animals"]
            field.choices = [(a.pk, field.label_from_instance(a)) for a in qs]
            field.initial = [a.pk for a in qs]
            self.initial["snapshot"] = self.signer.sign_object({str(a.pk): self.member_state(a) for a in qs}, compress=True)

    @staticmethod
    def member_state(animal):
        return [animal.count, animal.experiment_id, animal.exp_group, animal.cage_id, animal.ear_mark]

    def clean(self):
        data = super().clean()
        chosen = data.get("animals")
        try:
            original = self.signer.unsign_object(data.get("snapshot", ""))
        except BadSignature:
            original = {}
        selection_unavailable = chosen is None and self.data.get(self.add_prefix("animals"))
        if selection_unavailable or (chosen is not None and any(original.get(str(a.pk)) != self.member_state(a) for a in chosen)):
            self.stale = True
            self.add_error(None, "Выбранные записи изменились. Откройте список заново и сверьте количество животных.")
        if chosen is not None and data.get("death_date"):
            born = max((a.birth_date for a in chosen if a.birth_date), default=None)
            transferred = max((a.experiment_date for a in chosen if a.experiment_date), default=None)
            check_departure_date(self, born, data["death_date"], transferred)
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
    """Одна часть помёта при рассадке."""

    count = forms.IntegerField(label="Сколько", min_value=1, required=False)
    sex = forms.ChoiceField(label="Пол", required=False, widget=SexSelect(attrs={"aria-label": "Пол"}), choices=[
        ("", "Выберите пол"),
        *((value, Animal.SEX_NAMES[value]) for value in (Animal.Sex.FEMALE, Animal.Sex.MALE)),
    ])
    gfp = forms.ChoiceField(label="GFP", required=False, choices=[("", "Выберите GFP"), *GFP_CHOICES])
    label = forms.CharField(label="Номер животного", max_length=30, required=False)
    cage = CageDestinationField(label="Клетка для этой строки", queryset=Cage.objects.none(), required=False)
    new_cage = forms.CharField(
        label="Номер новой клетки", max_length=30, required=False,
        widget=forms.TextInput(attrs={"placeholder": "Номер новой клетки", "aria-label": "Номер новой клетки"}),
    )

    def __init__(self, *args, animal, permitted=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.animal = animal
        if animal.count == 1:
            self.fields["count"].widget = forms.HiddenInput()
        if animal.sex != Animal.Sex.UNKNOWN:
            self.initial.setdefault("sex", animal.sex)
        self.fields["cage"].queryset = cages_for_housing(animal.species, permitted)
        self.fields["cage"].show_species = HousingRisk.MIXED_SPECIES in permitted
        self.fields["cage"].empty_label = f"Оставить в клетке {animal.cage}" if animal.cage else "Без клетки"
        self.fields["cage"].widget.attrs["aria-label"] = "Клетка для этой строки"
        self.fields["cage"].widget.attrs["aria-describedby"] = "litter-cage-hint"
        self.traits = [mark.trait for mark in animal.trait_marks()]
        if not self.traits and animal.species == Species.RAT and animal.gfp == Animal.Gfp.NA:
            self.fields["gfp"].choices = [(Animal.Gfp.NA, "–")]
        for trait in self.traits:
            name = trait.field_name
            self.fields[name] = trait_choice(trait, empty=True)
            if trait.legacy_gfp and trait.pk is None:
                self.fields[name].choices = [("", "Выберите значение"), *GFP_CHOICES]
            self.fields[name].widget.attrs["aria-label"] = trait.name
            value = animal.trait_mark(trait).value
            if value in (Animal.Gfp.POSITIVE, Animal.Gfp.NEGATIVE):
                self.initial.setdefault(name, value)
        self.fields["label"].widget.attrs["placeholder"] = animal.label
        self.fields["label"].widget.attrs["aria-label"] = (
            "Номер животного" if animal.count == 1 else "Номер группы животных"
        )

    def clean(self):
        data = super().clean()
        if data.get("count"):
            for name in ("sex", *(trait.field_name for trait in self.traits)):
                if data.get(name) == "":
                    self.add_error(name, self.fields[name].error_messages["required"])
        data["label"] = animal_label(data.get("label")) or self.animal.label
        clean_cage_destination(self, "cage")
        return data

    def trait_fields(self):
        return [self[trait.field_name] for trait in self.traits]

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
    def __init__(self, *args, animal, permitted=None, **kwargs):
        self.animal = animal
        self.permitted = HousingRiskPermission.allowed() if permitted is None else permitted
        super().__init__(*args, **kwargs)
        self.max_num = min(self.max_num, max(animal.count, len(self.initial or ())))
        self.absolute_max = self.max_num
        self.source_form = GroupStateForm(self.data if self.is_bound else None, animal=animal)

    def get_form_kwargs(self, index):
        return {**super().get_form_kwargs(index), "animal": self.animal, "permitted": self.permitted}

    def groups(self):
        return [f for f in self.forms if f.cleaned_data.get("count")]

    def clean(self):
        if not self.source_form.is_valid():
            raise forms.ValidationError(self.source_form.non_field_errors())
        if any(self.errors):
            return
        groups = self.groups()
        if not groups:
            raise forms.ValidationError("Укажите, сколько животных в какую часть.")
        total = sum(f.cleaned_data["count"] for f in groups)
        if total > self.animal.count:
            raise forms.ValidationError(f"В записи {self.animal.count}, а расписано {total}.")
        if self.animal.pregnant and any(f.cleaned_data["sex"] != Animal.Sex.FEMALE for f in groups):
            raise forms.ValidationError("У записи отмечена беременность. Проверьте отметку перед изменением пола.")
        if total == self.animal.count:
            # Последняя часть сохраняет исходный ID и связи с потомками.
            sex = groups[-1].cleaned_data["sex"]
            if sex != Animal.Sex.FEMALE and self.animal.children_as_mother.exists():
                raise forms.ValidationError("Последняя строка должна сохранить пол самки: она указана матерью потомка.")
            if sex != Animal.Sex.MALE and self.animal.children_as_father.exists():
                raise forms.ValidationError("Последняя строка должна сохранить пол самца: он указан отцом потомка.")


LitterFormSet = forms.formset_factory(LitterGroupForm, formset=BaseLitterFormSet, extra=0)


def litter_initial(animal):
    """Строки по полу и возможным сочетаниям признаков линии."""
    marks = animal.trait_marks()
    if animal.count == 1:
        sex = "" if animal.sex == Animal.Sex.UNKNOWN else animal.sex
        return [{"count": 1, "sex": sex, **{mark.trait.field_name: mark.value for mark in marks}}]
    choices = [(mark.value,) if mark.value == Animal.Gfp.NEGATIVE else (Animal.Gfp.POSITIVE, Animal.Gfp.NEGATIVE) for mark in marks]
    return [
        {"sex": sex, **{mark.trait.field_name: value for mark, value in zip(marks, values)}}
        for sex, *values in product((Animal.Sex.FEMALE, Animal.Sex.MALE), *choices)
    ]


class BirthForm(forms.Form):
    """Роды у самки: дата, численность и сведения о помёте."""

    birth_date = forms.DateField(label="Дата родов", initial=date.today, widget=DATE_WIDGET)
    alive = forms.IntegerField(label="Сколько детёнышей живы", min_value=0, max_value=30)
    dead = forms.IntegerField(
        label="Сколько погибло", min_value=0, max_value=30, required=False,
        help_text="Если все живы, оставьте пустым. Погибшие сразу попадут в архив.",
    )
    father = AnimalChoiceField(label="Отец", queryset=Animal.objects.none(), required=False, empty_label="неизвестен")
    strain = SearchableModelChoiceField(
        label="Линия помёта", queryset=Strain.objects.none(), required=False, empty_label="По правилам вивария",
        help_text="Обычно программа берёт линию матери. При необходимости выберите другую линию этого вида.",
    )
    label = forms.CharField(label="Номер помёта", max_length=30)

    def __init__(self, *args, mother, **kwargs):
        super().__init__(*args, **kwargs)
        self.mother = mother
        males = (
            Animal.objects.filter(sex=Animal.Sex.MALE, strain__species=mother.species)
            .exclude(status=Animal.Status.ANCESTOR)
            .select_related("cage", "strain__trait_1", "strain__trait_2")
        )
        mates = [m for m in males if mother.cage_id and m.cage_id == mother.cage_id and m.status == Animal.Status.ALIVE]
        self.fields["father"].queryset = males.order_by("status", "label", "birth_date")
        self.fields["strain"].queryset = Strain.objects.filter(species=mother.species).select_related("trait_1", "trait_2")
        if len(mates) == 1:
            self.fields["father"].initial = mates[0].pk
        self.fields["father"].help_text = (
            "Самец из этой клетки уже выбран." if len(mates) == 1 else "Самца в клетке нет или их несколько: выберите отца."
        )
        self.fields["label"].initial = f"{mother.label}-дети"
        self.fields["label"].help_text = "Как в реестре. При рассадке можно указать номер каждой части помёта."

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


class NotificationParametersForm(forms.Form):
    def __init__(self, *args, keys, name, **kwargs):
        super().__init__(*args, **kwargs)
        for key in keys:
            spec = PARAMETERS[key]
            attrs = {"form": f"notification-{self.prefix}", "aria-label": f"{key.label} для «{name}», {spec.unit}"}
            if key == Parameter.INBREEDING:
                self.fields[key] = forms.DecimalField(
                    label=key.label, required=False, min_value=Decimal("0.01"), max_value=100,
                    decimal_places=2, localize=True, widget=forms.TextInput(attrs={**attrs, "inputmode": "decimal"}),
                )
                if self.initial[key] is not None:
                    self.initial[key] = Decimal(self.initial[key]) / 100
            else:
                self.fields[key] = forms.IntegerField(
                    label=key.label, required=False, min_value=spec.minimum, max_value=32767,
                    widget=forms.NumberInput(attrs=attrs),
                )

    def clean(self):
        data = super().clean()
        percent = data.get(Parameter.INBREEDING)
        if percent is not None:
            data[Parameter.INBREEDING] = int(percent * 100)
        return data


class BreedingLineSelect(forms.CheckboxSelectMultiple):
    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        option = super().create_option(name, value, label, selected, index, subindex, attrs)
        if isinstance(value, ModelChoiceIteratorValue):
            option["attrs"]["data-line-species"] = value.instance.species
        return option


class StrainForm(forms.ModelForm):
    """Линия в справочнике. Вид можно поменять, только пока у линии нет животных."""

    class Meta:
        model = Strain
        fields = ["name", "species", "cage_capacity", "trait_1", "trait_2", "breeding_restricted", "breeding_lines"]
        widgets = {
            "species": forms.Select(attrs={"data-line-kind": ""}),
            "breeding_restricted": forms.Select(attrs={"data-breeding-mode": ""}),
            "breeding_lines": BreedingLineSelect,
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["species"].choices = Species.choices
        self.fields["breeding_restricted"].required = False
        self.fields["breeding_lines"].queryset = Strain.objects.exclude(pk=self.instance.pk)
        for name in ("trait_1", "trait_2"):
            self.fields[name].empty_label = "Без признака"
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

    def clean_breeding_restricted(self):
        mode = self.cleaned_data["breeding_restricted"]
        return mode if isinstance(mode, bool) else self.instance.breeding_restricted

    def clean_cage_capacity(self):
        if self.add_prefix("cage_capacity") not in self.data:
            return self.instance.cage_capacity
        return self.cleaned_data["cage_capacity"]

    def clean(self):
        data = super().clean()
        selected = [data[name] for name in ("trait_1", "trait_2") if data.get(name)]
        if len(selected) == 2 and selected[0] == selected[1]:
            self.add_error("trait_2", "Выберите другой признак.")
        species = data.get("species")
        if self.add_prefix("breeding_restricted") not in self.data:
            data["breeding_lines"] = [line for line in self.initial.get("breeding_lines", []) if line.species == species]
        elif not data.get("breeding_restricted"):
            data["breeding_lines"] = []
        if species and any(line.species != species for line in data.get("breeding_lines", ())):
            self.add_error("breeding_lines", "Выберите линии того же вида.")
        return data

    def _save_m2m(self):
        super()._save_m2m()
        if "species" in self.changed_data:
            links = Strain.breeding_lines.through.objects.filter(to_strain=self.instance)
            links.exclude(from_strain__species=self.instance.species).delete()


class AnimalSourceForm(forms.ModelForm):
    class Meta:
        model = AnimalSource
        fields = ["name"]

    def clean_name(self):
        name = " ".join(self.cleaned_data["name"].split())
        names = AnimalSource.objects.exclude(pk=self.instance.pk).values_list("name", flat=True)
        if any(other.casefold() == name.casefold() for other in names):
            raise forms.ValidationError("Источник с таким названием уже есть.")
        return name


class TraitForm(forms.ModelForm):
    class Meta:
        model = Trait
        fields = ["name", "pairing", "housing", "opposite_sex_only", "show_negative", "birth_policy"]
        help_texts = {
            "show_negative": "Показывать отсутствие признака на клетках и в списках животных.",
            "birth_policy": "При учёте отметок ставится «−», если отец указан и у родителей, чьи линии учитывают признак, стоит «−». Режим выбора линии предлагает линию отца, если признак возможен только у него.",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["birth_policy"].required = False

    def clean_birth_policy(self):
        return self.cleaned_data["birth_policy"] or self.instance.birth_policy

    def clean_name(self):
        name = " ".join(self.cleaned_data["name"].split())
        if any(other.casefold() == name.casefold() for other in Trait.objects.exclude(pk=self.instance.pk).values_list("name", flat=True)):
            raise forms.ValidationError("Признак с таким названием уже есть.")
        return name
