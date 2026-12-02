"""Эксперимент — отдельная запись. Текст «Эксперимент 1 (Контроль)» у животных становится экспериментом «Эксперимент 1» и группой «Контроль»."""

import re

import django.db.models.deletion
from django.db import migrations, models

EXP_RE = re.compile(r"^(?P<name>[^(]*?)\s*\((?P<group>.*)\)\s*$", re.S)


def parse_experiment(raw):
    """Копия importer.parse_experiment на 18.11.2026: миграция не должна зависеть от того, как код изменится потом."""
    text = " ".join(str(raw or "").split())
    if not text or text.casefold().startswith("на лин"):
        return None
    m = EXP_RE.match(text)
    name, group = (m["name"], m["group"]) if m and m["name"].strip() else (text, "")
    name = re.sub(r"^(EXP)\s*(\d)", r"\1 \2", name.strip(" ,;-"), flags=re.I)
    return name[:100], " ".join(group.split()).strip(" ,;-")[:100]


def text_to_experiments(apps, schema_editor):
    Animal = apps.get_model("vivarium", "Animal")
    Experiment = apps.get_model("vivarium", "Experiment")
    by_key = {}
    for animal in Animal.objects.exclude(old_experiment="").order_by("pk"):
        parsed = parse_experiment(animal.old_experiment)
        if parsed is None:
            continue
        name, group = parsed
        key = "".join(name.split()).casefold()
        if key not in by_key:
            by_key[key] = Experiment.objects.create(name=name)
        animal.experiment = by_key[key]
        animal.exp_group = group
        animal.save(update_fields=["experiment", "exp_group"])


def experiments_to_text(apps, schema_editor):
    Animal = apps.get_model("vivarium", "Animal")
    for animal in Animal.objects.exclude(experiment=None).select_related("experiment"):
        group = f" ({animal.exp_group})" if animal.exp_group else ""
        animal.old_experiment = f"{animal.experiment.name}{group}"[:100]
        animal.save(update_fields=["old_experiment"])


class Migration(migrations.Migration):

    dependencies = [
        ("vivarium", "0006_manual_marks"),
    ]

    operations = [
        migrations.CreateModel(
            name="Experiment",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("name", models.CharField(help_text="Например: «Наблюдение за поведением».", max_length=100, unique=True, verbose_name="название")),
                ("leader", models.CharField(blank=True, max_length=100, verbose_name="ответственный")),
                ("start_date", models.DateField(blank=True, null=True, verbose_name="начало")),
                ("end_date", models.DateField(blank=True, help_text="Заполните, когда эксперимент закончен: он уйдёт в список законченных.", null=True, verbose_name="окончание")),
                ("description", models.TextField(blank=True, verbose_name="что изучаем")),
            ],
            options={"verbose_name": "эксперимент", "verbose_name_plural": "эксперименты", "ordering": ["name"]},
        ),
        migrations.RenameField(model_name="animal", old_name="experiment", new_name="old_experiment"),
        migrations.AddField(
            model_name="animal",
            name="experiment",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="animals", to="vivarium.experiment", verbose_name="эксперимент"),
        ),
        migrations.AddField(
            model_name="animal",
            name="exp_group",
            field=models.CharField(blank=True, help_text="Например: «Контроль», «Наблюдение».", max_length=100, verbose_name="группа"),
        ),
        migrations.AddField(
            model_name="animal",
            name="ear_mark",
            field=models.CharField(blank=True, help_text="Например: «левое ухо», «два прокола справа».", max_length=60, verbose_name="ушная метка"),
        ),
        migrations.AlterField(
            model_name="animal",
            name="experiment_date",
            field=models.DateField(blank=True, null=True, verbose_name="в эксперименте с"),
        ),
        migrations.RunPython(text_to_experiments, experiments_to_text),
        migrations.RemoveField(model_name="animal", name="old_experiment"),
        migrations.RemoveConstraint(model_name="note", name="note_belongs_to_cage_or_animal"),
        migrations.AddField(
            model_name="note",
            name="experiment",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, related_name="notes", to="vivarium.experiment"),
        ),
        migrations.AddConstraint(
            model_name="note",
            constraint=models.CheckConstraint(
                condition=models.Q(("animal__isnull", True), ("cage__isnull", False), ("experiment__isnull", True))
                | models.Q(("animal__isnull", False), ("cage__isnull", True), ("experiment__isnull", True))
                | models.Q(("animal__isnull", True), ("cage__isnull", True), ("experiment__isnull", False)),
                name="note_has_one_owner",
            ),
        ),
        migrations.AddField(
            model_name="event",
            name="experiments",
            field=models.ManyToManyField(blank=True, related_name="events", to="vivarium.experiment", verbose_name="эксперименты"),
        ),
        migrations.AlterField(
            model_name="importissue",
            name="kind",
            field=models.CharField(choices=[("pedigree", "Родословная не разобрана"), ("placeholder", "Родитель не найден в реестре"), ("ambiguous", "Номер повторяется"), ("order", "Порядок мать/отец"), ("dates", "Противоречие в датах"), ("gfp", "GFP-статус группы"), ("experiment", "Группы эксперимента"), ("other", "Прочее")], max_length=20, verbose_name="тип"),
        ),
    ]
