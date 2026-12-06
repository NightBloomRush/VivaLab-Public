from django.db import migrations, models


def restore_split_litters(apps, schema_editor):
    db = schema_editor.connection.alias
    Event = apps.get_model("vivarium", "Event")
    Animal = apps.get_model("vivarium", "Animal")
    # Только действия, в которых все связанные записи происходят из одной группы.
    actions = ("Рассадка помёта", "Разделение группы", "Пол указан", "Перемещение", "Временно без клетки", "Выбытие")
    links = Event.animals.through.objects.using(db).filter(event__action__in=actions)
    sets = {}
    for event, animal in links.values_list("event_id", "animal_id"):
        sets.setdefault(event, []).append(animal)
    roots = {}

    def root(pk):
        while pk in roots and roots[pk] != pk:
            pk = roots[pk]
        return pk

    for members in sets.values():
        if len(members) > 1:
            group = min(root(pk) for pk in members)
            for pk in members:
                roots[root(pk)] = group
                roots[pk] = group
    groups = {}
    for pk in roots:
        groups.setdefault(root(pk), []).append(pk)
    for group, members in groups.items():
        Animal.objects.using(db).filter(pk__in=members).update(litter_id=group)


class Migration(migrations.Migration):
    dependencies = [("vivarium", "0028_animal_source_text")]
    operations = [
        migrations.AddField(
            model_name="animal", name="litter_id",
            field=models.PositiveBigIntegerField(null=True, editable=False, db_index=True),
        ),
        migrations.RunPython(restore_split_litters, migrations.RunPython.noop),
    ]
