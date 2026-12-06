from django.db import migrations


def identify_births(apps, schema_editor):
    db = schema_editor.connection.alias
    events = apps.get_model("vivarium", "Event").objects.using(db)
    animals = apps.get_model("vivarium", "Animal").objects.using(db)
    for event in events.filter(action="Роды").iterator():
        rows = dict(event.animals.using(db).values_list("pk", "mother_id"))
        children = [pk for pk, mother in rows.items() if mother in rows]
        if len(rows) == 2 and len(children) == 1:
            child = children[0]
            animals.filter(pk=child, litter_id__isnull=True).update(litter_id=child)


class Migration(migrations.Migration):
    dependencies = [("vivarium", "0031_birth_litters")]
    operations = [migrations.RunPython(identify_births, migrations.RunPython.noop)]
