from django.db import migrations, models


def copy_source_names(apps, schema_editor):
    database = schema_editor.connection.alias
    animals = apps.get_model('vivarium', 'Animal').objects.using(database)
    sources = apps.get_model('vivarium', 'AnimalSource').objects.using(database)
    for pk, name in sources.order_by().values_list('pk', 'name'):
        animals.filter(source_id=pk).update(source_text=name)


def restore_source_links(apps, schema_editor):
    database = schema_editor.connection.alias
    animals = apps.get_model('vivarium', 'Animal').objects.using(database)
    sources = apps.get_model('vivarium', 'AnimalSource').objects.using(database)
    by_name = {name.casefold(): pk for pk, name in sources.values_list('pk', 'name')}
    names = list(animals.exclude(source_text='').order_by('source_text').values_list('source_text', flat=True).distinct())
    for name in names:
        key = name.casefold()
        if key not in by_name:
            by_name[key] = sources.create(name=name).pk
        animals.filter(source_text=name).update(source_id=by_name[key])


class Migration(migrations.Migration):

    dependencies = [
        ('vivarium', '0027_trait_birth_policy'),
    ]

    operations = [
        migrations.AddField(
            model_name='animal',
            name='source_text',
            field=models.CharField(blank=True, help_text='Введите свой источник или выберите подсказку.', max_length=100, verbose_name='источник'),
        ),
        migrations.RunPython(copy_source_names, restore_source_links),
        migrations.RemoveField(model_name='animal', name='source'),
        migrations.RenameField(model_name='animal', old_name='source_text', new_name='source'),
    ]
