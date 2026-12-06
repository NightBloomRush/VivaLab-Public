from datetime import date

from django.contrib import admin
from django.db.models import Q, Sum
from django.urls import reverse
from django.utils.html import format_html, format_html_join

from accounts.roles import is_admin

from . import history
from .models import Animal, Cage, CustomAlert, Event, Experiment, ImportIssue, Note, Strain, Trait, TransferPlan


def workspace_link(url, label="Открыть карточку"):
    return format_html('<a href="{}">{}</a>', url, label)


class RegistryAdmin(admin.ModelAdmin):
    actions = None
    change_list_template = "vivarium/admin_registry.html"
    section_title = ""
    workspace_action = None

    def has_module_permission(self, request):
        return is_admin(request.user) or super().has_module_permission(request)

    def has_view_permission(self, request, obj=None):
        return is_admin(request.user) or super().has_view_permission(request, obj)

    def changelist_view(self, request, extra_context=None):
        context = {"title": self.section_title, **(extra_context or {})}
        if self.workspace_action:
            url_name, label = self.workspace_action
            context.update(workspace_url=reverse(url_name), workspace_label=label)
        return super().changelist_view(request, context)


class RegistryViewAdmin(RegistryAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.display(description="В VivaLab")
    def open_record(self, obj):
        return workspace_link(obj.get_absolute_url())


@admin.register(Strain)
class StrainAdmin(RegistryViewAdmin):
    section_title = "Линии"
    workspace_action = ("strain_create", "Добавить линию")
    list_display = ["name", "species", "trait_1", "trait_2", "breeding_restricted", "open_record"]
    list_filter = ["species", "breeding_restricted"]
    list_select_related = ["trait_1", "trait_2"]
    search_fields = ["name"]

    @admin.display(description="В VivaLab")
    def open_record(self, strain):
        return workspace_link(reverse("strain_edit", args=[strain.pk]), "Настроить линию")


@admin.register(Trait)
class TraitAdmin(RegistryViewAdmin):
    section_title = "Признаки линий"
    workspace_action = ("trait_settings", "Настроить признаки")
    list_display = ["name", "pairing", "housing", "opposite_sex_only", "show_negative", "open_record"]
    list_filter = ["pairing", "housing", "opposite_sex_only", "show_negative"]
    search_fields = ["name"]

    @admin.display(description="В VivaLab")
    def open_record(self, trait):
        return workspace_link(reverse("trait_edit", args=[trait.pk]), "Настроить признак")


@admin.register(Cage)
class CageAdmin(RegistryViewAdmin):
    section_title = "Клетки"
    workspace_action = ("cage_create", "Добавить клетку")
    list_display = ["label", "species", "breeding_cage", "animal_total", "highlight", "health", "open_record"]
    list_filter = ["species", "breeding", "highlight", "injury", "disease", "aggression"]
    search_fields = ["label", "highlight_note"]

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(live_total=Sum(
            "animals__count", filter=Q(animals__status=Animal.Status.ALIVE), default=0,
        ))

    @admin.display(boolean=True, description="Для размножения")
    def breeding_cage(self, cage):
        return cage.is_breeding

    @admin.display(ordering="live_total", description="Животных")
    def animal_total(self, cage):
        return cage.live_total

    @admin.display(description="Состояние", empty_value="–")
    def health(self, cage):
        return ", ".join(mark.title for mark in cage.marks()) or None


@admin.register(Animal)
class AnimalAdmin(RegistryViewAdmin):
    section_title = "Животные и предки"
    workspace_action = ("animal_create", "Добавить животное")
    list_display = ["label", "sex", "count", "birth_date", "strain", "trait_text", "cage", "status", "experiment", "open_record"]
    list_filter = [
        "status", "strain__species", "strain", "sex", ("cage", admin.EmptyFieldListFilter),
        "experiment", "pregnant", "death_cause",
    ]
    list_select_related = ["strain__trait_1", "strain__trait_2", "cage", "experiment"]
    search_fields = ["label", "cage__label", "comment", "experiment__name", "exp_group", "ear_mark", "death_note"]
    exclude = ["gfp", "gfp_note"]
    readonly_fields = ["trait_text"]

    @admin.display(description="Признаки")
    def trait_text(self, animal):
        return animal.trait_text()


@admin.register(Experiment)
class ExperimentAdmin(RegistryViewAdmin):
    section_title = "Эксперименты"
    workspace_action = ("experiment_create", "Создать эксперимент")
    list_display = ["name", "leader", "start_date", "end_date", "open_record"]
    list_filter = [("end_date", admin.EmptyFieldListFilter)]
    search_fields = ["name", "leader", "description"]


@admin.register(TransferPlan)
class TransferPlanAdmin(RegistryViewAdmin):
    section_title = "Планы перевода"
    workspace_action = ("experiment_list", "К экспериментам")
    list_display = ["planned_date", "experiment", "animal", "count", "available", "open_record"]
    list_filter = ["experiment", "planned_date"]
    list_select_related = ["animal", "experiment"]
    search_fields = ["animal__label", "experiment__name"]

    @admin.display(description="Доступно для перевода")
    def available(self, plan):
        return 0 if plan.experiment.finished else plan.available_count

    @admin.display(description="В VivaLab")
    def open_record(self, plan):
        if self.available(plan):
            return workspace_link(reverse("experiment_confirm_transfer", args=[plan.pk]), "Подтвердить перевод")
        return workspace_link(plan.experiment.get_absolute_url(), "Открыть эксперимент")


class AlertPhaseFilter(admin.SimpleListFilter):
    title = "срок"
    parameter_name = "phase"

    def lookups(self, request, model_admin):
        return [("upcoming", "Предстоящие"), ("warning", "Предупреждения"), ("urgent", "Срочные")]

    def queryset(self, request, queryset):
        today = date.today()
        if self.value() == "upcoming":
            return queryset.filter(warning_on__gt=today)
        if self.value() == "warning":
            return queryset.filter(warning_on__lte=today, urgent_on__gt=today)
        if self.value() == "urgent":
            return queryset.filter(urgent_on__lte=today)
        return queryset


@admin.register(CustomAlert)
class CustomAlertAdmin(RegistryViewAdmin):
    section_title = "Свои оповещения"
    workspace_action = ("alert_list", "Все оповещения")
    list_display = ["text", "owner", "warning_on", "urgent_on", "phase", "open_record"]
    list_filter = [AlertPhaseFilter, "warning_color", "urgent_color"]
    list_select_related = ["animal", "cage"]
    search_fields = ["text", "animal__label", "cage__label"]

    @admin.display(description="Где установлено")
    def owner(self, alert):
        owner = alert.cage or alert.animal
        return workspace_link(owner.get_absolute_url(), owner)

    @admin.display(description="Срок")
    def phase(self, alert):
        return {"danger": "Срочно", "warn": "Предупреждение", "": "Предстоит"}[alert.level()]

    @admin.display(description="В VivaLab")
    def open_record(self, alert):
        return workspace_link(alert.get_absolute_url(), "Изменить оповещение")


@admin.register(Event)
class EventAdmin(RegistryViewAdmin):
    section_title = "История изменений"
    list_display = ["created", "author", "action", "text"]
    list_filter = ["action", "created"]
    search_fields = ["author", "action", "text", "animals__label", "cages__label", "experiments__name"]
    fields = ["created", "author", "action", "text", "record_links"]
    readonly_fields = ["record_links"]

    @admin.display(description="Карточки", empty_value="–")
    def record_links(self, event):
        records = [*event.animals.all(), *event.cages.all(), *event.experiments.all()]
        return format_html_join(", ", '<a href="{}">{}</a>', ((obj.get_absolute_url(), obj) for obj in records)) or None


@admin.register(Note)
class NoteAdmin(RegistryAdmin):
    section_title = "Заметки"
    list_display = ["created", "owner_link", "text", "author"]
    list_filter = ["created"]
    list_select_related = ["cage", "animal", "experiment"]
    search_fields = ["text", "author", "cage__label", "animal__label", "experiment__name"]
    fields = ["owner_link", "text", "author", "created"]
    readonly_fields = ["owner_link", "author", "created"]

    def has_add_permission(self, request):
        return False

    @admin.display(description="Карточка")
    def owner_link(self, note):
        return workspace_link(note.owner.get_absolute_url(), note.owner)

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        if form.has_changed():
            history.record(request, "Заметка изменена", f"{obj.owner} – {history.describe_changes(form)}",
                           animals=[obj.animal], cages=[obj.cage], experiments=[obj.experiment])

    def delete_model(self, request, obj):
        history.record(request, "Заметка удалена", f"{obj.owner} – {obj.text}",
                       animals=[obj.animal], cages=[obj.cage], experiments=[obj.experiment])
        super().delete_model(request, obj)


@admin.register(ImportIssue)
class ImportIssueAdmin(RegistryAdmin):
    section_title = "Ручные замечания"
    list_display = ["kind", "message", "animal", "source"]
    list_filter = ["kind"]
    list_select_related = ["animal"]
    search_fields = ["message", "animal__label", "source"]
    autocomplete_fields = ["animal"]

    def get_queryset(self, request):
        return super().get_queryset(request).entered_manually()

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        if not change or form.has_changed():
            action = "Замечание изменено" if change else "Замечание добавлено"
            details = history.describe_changes(form) if change else obj.message
            history.record(request, action, details, animals=[obj.animal])

    def delete_model(self, request, obj):
        history.record(request, "Замечание удалено", obj.message, animals=[obj.animal])
        super().delete_model(request, obj)
