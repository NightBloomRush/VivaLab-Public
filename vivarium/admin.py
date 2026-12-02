from django.contrib import admin
from django.forms import modelform_factory

from .forms import GFP_CHOICES
from .models import Animal, Cage, Experiment, ImportIssue, Note, Strain


@admin.register(Strain)
class StrainAdmin(admin.ModelAdmin):
    list_display = ["name", "species"]
    search_fields = ["name"]


@admin.register(Cage)
class CageAdmin(admin.ModelAdmin):
    list_display = ["label", "species", "breeding", "injury", "disease", "aggression"]
    list_filter = ["species", "injury", "disease", "aggression"]
    search_fields = ["label"]

    @admin.display(boolean=True, description="размножение (номер на «Б»)")
    def breeding(self, cage):
        return cage.is_breeding


@admin.register(Animal)
class AnimalAdmin(admin.ModelAdmin):
    form = modelform_factory(
        Animal, fields="__all__", help_texts={"exp_group": "", "ear_mark": ""},
        labels={"pedigree_raw": "Сведения о предках"},
    )
    list_display = ["label", "sex", "count", "birth_date", "strain", "gfp_label", "cage", "status", "experiment"]
    list_filter = ["status", "strain", "sex", "gfp"]
    search_fields = ["label", "comment", "experiment__name", "exp_group"]
    autocomplete_fields = ["mother", "father", "cage", "strain", "experiment"]

    @admin.display(description="GFP", ordering="gfp")
    def gfp_label(self, animal):
        return animal.gfp_display()

    def formfield_for_choice_field(self, db_field, request, **kwargs):
        if db_field.name == "gfp":
            kwargs["choices"] = GFP_CHOICES
        return super().formfield_for_choice_field(db_field, request, **kwargs)


@admin.register(Experiment)
class ExperimentAdmin(admin.ModelAdmin):
    form = modelform_factory(Experiment, fields="__all__", help_texts={"name": ""})
    list_display = ["name", "leader", "start_date", "end_date"]
    search_fields = ["name", "leader"]


@admin.register(Note)
class NoteAdmin(admin.ModelAdmin):
    list_display = ["created", "owner", "text", "author"]
    search_fields = ["text", "author"]
    autocomplete_fields = ["cage", "animal", "experiment"]


@admin.register(ImportIssue)
class ImportIssueAdmin(admin.ModelAdmin):
    list_display = ["kind", "message", "source"]
    list_filter = ["kind"]

    def get_queryset(self, request):
        return super().get_queryset(request).entered_manually()
