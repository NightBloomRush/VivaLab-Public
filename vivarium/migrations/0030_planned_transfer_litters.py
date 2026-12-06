import re

from django.db import migrations


def recover_planned_transfers(apps, schema_editor):
    db = schema_editor.connection.alias
    animals = apps.get_model("vivarium", "Animal").objects.using(db)
    events = apps.get_model("vivarium", "Event").objects.using(db)
    # При переводе по плану история связывает часть и исходную запись.
    # События изменения плановой даты группы тоже называются «Эксперимент».
    suffix = re.compile(r"; по плану на \d{2}\.\d{2}\.\d{4}(?:, осталось \d+)?\.$")
    for event in events.filter(action="Эксперимент", text__contains="; по плану на ").order_by("pk"):
        if not suffix.search(event.text):
            continue
        pair = list(event.animals.using(db).values_list("pk", "litter_id"))
        if len(pair) != 2:
            continue
        roots = [litter or pk for pk, litter in pair]
        animals.filter(pk__in=[pk for pk, _ in pair]).update(litter_id=min(roots))
        animals.filter(litter_id__in=roots).exclude(litter_id=min(roots)).update(litter_id=min(roots))


class Migration(migrations.Migration):
    dependencies = [("vivarium", "0029_animal_litter_id")]
    operations = [migrations.RunPython(recover_planned_transfers, migrations.RunPython.noop)]
