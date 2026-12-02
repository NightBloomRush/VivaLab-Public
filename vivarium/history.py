"""История изменений: кто, когда и что сделал. Пишется из страниц правки, читается на карточках и на странице «История».

Записываем то, что человек сделал в программе. Правка в стандартной админке и импорт по строкам сюда не попадают:
импорт оставляет одну запись «Реестр загружен из Excel».
"""

from datetime import date

from django import forms
from django.db import models

from accounts.roles import display_name

from .models import Event

EMPTY = "–"


def record(request, action, text, animals=(), cages=(), experiments=()):
    """Записать событие. Клетки и эксперименты животных добавляются сами. request может быть None (команды manage.py)."""
    author = display_name(request.user) if request is not None and request.user.is_authenticated else ""
    animals = [a for a in animals if a is not None and a.pk]
    cages = {c.pk: c for c in [*cages, *(a.cage for a in animals)] if c is not None and c.pk}
    experiments = {e.pk: e for e in [*experiments, *(a.experiment for a in animals)] if e is not None and e.pk}
    event = Event.objects.create(author=author, action=action, text=text[:1000])
    event.animals.set(animals)
    event.cages.set(cages.values())
    event.experiments.set(experiments.values())
    return event


def value_display(field, value):
    """Значение поля формы так, как его поймёт человек: название вместо кода, дата по-русски."""
    if value in (None, "", []):
        return EMPTY
    if isinstance(field, forms.ModelChoiceField):
        if not isinstance(value, models.Model):
            value = field.queryset.filter(pk=value).first() or value
        return str(value)
    if isinstance(field, forms.ChoiceField):
        return str(dict(field.choices).get(value, value))
    if isinstance(field, forms.BooleanField) or isinstance(value, bool):
        return "да" if value else "нет"
    if isinstance(value, date):
        return f"{value:%d.%m.%Y}"
    text = str(value).replace("\r\n", " ").replace("\n", " ")
    return text if len(text) <= 60 else text[:57] + "…"


def describe_changes(form, skip=()):
    """«пол: ? → ♂; кол-во: 5 → 3» по изменённым полям формы. Пустая строка, если ничего не изменилось."""
    parts = []
    for name in form.changed_data:
        if name in skip or name not in form.cleaned_data:
            continue
        field = form.fields[name]
        old = value_display(field, form.initial.get(name))
        new = value_display(field, form.cleaned_data[name])
        if old != new:
            parts.append(f"{(field.label or name).lower()}: {old} → {new}")
    return "; ".join(parts)


def for_animal(animal):
    return animal.events.all()


def for_cage(cage):
    return cage.events.all()


def for_experiment(experiment):
    return experiment.events.all()
