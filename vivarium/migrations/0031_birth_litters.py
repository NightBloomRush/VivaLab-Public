from django.db import migrations


def link_birth_records(apps, schema_editor):
    db = schema_editor.connection.alias
    events = apps.get_model("vivarium", "Event").objects.using(db)
    animals = apps.get_model("vivarium", "Animal").objects.using(db)
    for event in events.filter(action="Роды").iterator():
        rows = list(event.animals.using(db).values_list("pk", "mother_id", "litter_id"))
        if len(rows) != 3:
            continue
        members = {pk for pk, _, _ in rows}
        offspring = [(pk, mother, litter) for pk, mother, litter in rows if mother in members]
        if len(offspring) != 2 or offspring[0][1] != offspring[1][1]:
            continue
        roots = [litter or pk for pk, _, litter in offspring]
        animals.filter(litter_id__in=roots).update(litter_id=min(roots))
        animals.filter(pk__in=[pk for pk, _, _ in offspring]).update(litter_id=min(roots))


class Migration(migrations.Migration):
    dependencies = [("vivarium", "0030_planned_transfer_litters")]
    operations = [migrations.RunPython(link_birth_records, migrations.RunPython.noop)]
