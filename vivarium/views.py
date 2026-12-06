from collections import Counter, defaultdict
from datetime import date
from json import dumps
from urllib.parse import quote

from django.conf import settings
from django.contrib import messages
from django.core.signing import Signer
from django.db import models, transaction
from django.db.models import prefetch_related_objects
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from accounts.roles import admin_required, can_edit, display_name, editor_required

from . import history
from .alerts import INBREEDING_CATEGORY, MATING_DATE_CATEGORY, WITHOUT_CAGE_CATEGORY, compute_alerts, inbreeding_alerts
from .births import BirthUnavailable, register_birth
from .export import registry_filename, registry_xlsx
from .finder import filter_trait, paired_cages, pick_animals, search, search_key, suggest_partners
from .forms import (
    AnimalExperimentForm, AnimalForm, AnimalHatForm, AnimalMarksForm, AnimalSourceForm, ArchiveFilterForm, BirthForm,
    BreedingCagePrefixForm, CageAnimalChoiceForm,
    CageForm, CageMarksForm, CustomAlertForm, ExperimentCullForm, ExperimentForm, GroupPlanForm, HousingRiskForm,
    LitterFormSet, MoveForm, NoteForm, NotificationParametersForm, PairForm, PartnerForm, PickForm,
    RegistryDatabaseForm, RegistryFilterForm, RemoveForm, RestoreAnimalForm, StrainForm, TraitForm, TransferConfirmForm, TransferPlanForm,
    cages_for_housing, ear_mark_suggestions, group_suggestions, litter_initial, prepare_pair_choices, save_trait_fields,
)
from .history import record
from .housing import HousingConfirmation, target_key
from .kinship import ancestor_name
from .models import (
    Animal, AnimalSource, BreedingCagePrefix, Cage, CustomAlert, Event, Experiment, Highlight, HousingRisk, HousingRiskPermission,
    Note, NotificationParameter, Species, Strain, Trait, TransferPlan,
)
from .notification_parameters import NOTIFICATION_SECTIONS, PARAMETERS, NotificationThresholds, Parameter, display_value
from .registry_database import RegistryImportError, import_registry_database
from .rules import Verdict, assess_pair, check_move, parent_map, record_kinship
from .summary import AGE_BANDS, DEFAULT_PERIOD, NO_AGE, PERIODS, build_summary

PEDIGREE_DEPTH = 4
HISTORY_ON_CARD = 15  # последних событий на карточке клетки и животного
HISTORY_PAGE = 300  # событий на странице «История»


def nav_context(alerts=None):
    if alerts is None:
        alerts = compute_alerts()
    return {"nav_alerts": sum(1 for a in alerts if a.level in ("danger", "warn"))}


def alert_level(alerts):
    """Самый срочный уровень оповещений клетки: от него зависит цвет карточки."""
    levels = {a.level for a in alerts}
    return next((level for level in ("danger", "warn", "info") if level in levels), "")


def cage_list(request):
    alerts = compute_alerts()
    by_cage = defaultdict(list)
    for a in alerts:
        if a.cage:
            by_cage[a.cage.pk].append(a)
    sections = []
    empty_cages = []
    for species, title in Species.choices:
        cages = []
        for cage in Cage.objects.filter(species=species).prefetch_related("animals__strain__trait_1", "animals__strain__trait_2", "animals__experiment", "notes"):
            animals = [a for a in cage.animals.all() if a.status == Animal.Status.ALIVE]
            if not animals:
                empty_cages.append(cage)
                continue
            experiments = sorted({a.experiment_display() for a in animals if a.experiment_id})
            cages.append(
                {
                    "cage": cage,
                    "animals": animals,
                    "total": sum(a.count for a in animals),
                    "experiments": experiments,
                    "pregnant": any(a.pregnant for a in animals),
                    "highlighted": bool(cage.highlight) or any(a.highlight for a in animals),
                    "marks": cage.marks(),
                    "mark_titles": [m.title for m in cage.marks()],
                    "notes": list(cage.notes.all()),
                    "alerts": by_cage.get(cage.pk, []),
                    "alert_level": alert_level(by_cage.get(cage.pk, [])),
                }
            )
        cages.sort(key=lambda c: (not c["cage"].is_breeding, bool(c["experiments"]), c["cage"].label))
        sections.append({"species": species, "title": title, "cages": cages, "animals": sum(c["total"] for c in cages)})
    without_cage = [a.animal for a in alerts if a.category == WITHOUT_CAGE_CATEGORY]
    without_cage_total = sum(animal.count for animal in without_cage)
    top = [a for a in alerts if a.level == "danger" and a.category != WITHOUT_CAGE_CATEGORY][:3]
    onboarding_cookie = f"{settings.SESSION_COOKIE_NAME}_intro"
    show_intro = onboarding_cookie not in request.COOKIES
    response = render(request, "vivarium/cage_list.html", {
        "sections": sections,
        "empty_cages": empty_cages,
        "top_alerts": top,
        "without_cage": without_cage,
        "without_cage_total": without_cage_total,
        "total_animals": sum(s["animals"] for s in sections) + without_cage_total,
        "total_cages": sum(len(s["cages"]) for s in sections),
        "breeding_cages": sum(c["cage"].is_breeding for s in sections for c in s["cages"]),
        "show_intro": show_intro,
        "allow_mixed_species": can_edit(request.user) and HousingRisk.MIXED_SPECIES in HousingRiskPermission.allowed(),
        **nav_context(alerts),
    })
    if show_intro:
        response.set_cookie(onboarding_cookie, "1", max_age=365 * 86400, httponly=True, samesite="Lax")
    return response


def cage_detail(request, pk):
    cage = get_object_or_404(Cage, pk=pk)
    all_alerts = compute_alerts()
    alerts = [a for a in all_alerts if a.cage and a.cage.pk == cage.pk]
    animals = cage.animals.filter(status=Animal.Status.ALIVE).select_related("strain__trait_1", "strain__trait_2", "mother", "father", "experiment")
    form = CageMarksForm(instance=cage)
    return render(request, "vivarium/cage_detail.html", {
        "cage": cage,
        "animals": animals,
        "females": [a for a in animals if a.sex == Animal.Sex.FEMALE],
        "alerts": [a for a in alerts if a.custom_alert is None or a.animal is not None],
        "alert_level": alert_level(alerts),
        "custom_alerts": cage.custom_alerts.all(),
        "form": form,
        "notes": cage.notes.all(),
        "note_form": NoteForm(),
        "events": history.for_cage(cage)[:HISTORY_ON_CARD],
        **nav_context(all_alerts),
    })


@editor_required
@require_POST
@transaction.atomic
def cage_marks(request, pk):
    """Отметки состояния клетки (травма, болезнь, агрессия) и беременность самок в ней."""
    cage = get_object_or_404(Cage.objects.select_for_update(), pk=pk)
    form = CageMarksForm(request.POST, instance=cage)
    if not form.is_valid():
        messages.error(request, "Отметки не сохранены: " + "; ".join(e for errs in form.errors.values() for e in errs))
        return redirect(cage)
    pregnant_ids = set(request.POST.getlist("pregnant"))
    pregnancy_initial = dict(value.split(":", 1) for value in request.POST.getlist("pregnancy_initial") if ":" in value)
    with transaction.atomic():
        changes = mark_changes(form)
        form.save()
        changed_females = []
        for female in cage.alive_animals().select_for_update().filter(sex=Animal.Sex.FEMALE).order_by("pk"):
            female_id = str(female.pk)
            is_pregnant = female_id in pregnant_ids
            if "pregnancy_initial" in request.POST and pregnancy_initial.get(female_id) in (None, str(int(is_pregnant))):
                continue  # Сохранение других отметок не отменяет правку из карточки самки.
            if female.pregnant != is_pregnant:
                female.pregnant = is_pregnant
                female.save(update_fields=["pregnant"])
                changes.append(f"{female.label} – {'беременна' if is_pregnant else 'не беременна'}")
                changed_females.append(female)
        if changes:
            record(request, "Отметки", f"Клетка {cage}: " + "; ".join(changes) + ".", animals=changed_females, cages=[cage])
    titles = [m.title.lower() for m in cage.marks()] + (["выделена"] if cage.highlight else [])
    messages.success(request, f"Клетка {cage}: " + (f"отмечено – {', '.join(titles)}." if titles else "отметок нет."))
    return redirect(cage)


def mark_changes(form):
    """Что поменялось в отметках: «травма – отмечена (хвост)», «агрессия – снята»."""
    out = []
    for code, title, _ in form.instance.MARKS:
        was, now = form.initial.get(code), form.cleaned_data.get(code)
        note = form.cleaned_data.get(f"{code}_note")
        if now and not was:
            out.append(f"{title.lower()} – отмечена" + (f" ({note})" if note else ""))
        elif was and not now:
            out.append(f"{title.lower()} – снята")
        elif now and note != form.initial.get(f"{code}_note"):
            out.append(f"{title.lower()}: {note or 'без пояснения'}")
    was, now = form.initial.get("highlight") or "", form.cleaned_data.get("highlight") or ""
    note = form.cleaned_data.get("highlight_note")
    if now and now != was:
        out.append(f"выделена, {Highlight(now).label}" + (f" ({note})" if note else ""))
    elif was and not now:
        out.append("выделение снято")
    elif now and note != form.initial.get("highlight_note"):
        out.append(f"выделение: {note or 'без пояснения'}")
    return out


def build_tree(animal, seen, generation=0, slot_sex=None):
    role = "Это животное"
    if generation:
        role = ancestor_name(generation, animal.sex if animal else slot_sex).capitalize()
    node = {"a": animal, "role": role, "generation": generation, "parents": []}
    if animal is None:
        return node
    if generation:
        seen[animal.pk] += 1
    if generation < PEDIGREE_DEPTH and (animal.mother_id or animal.father_id):
        node["parents"] = [
            build_tree(animal.mother, seen, generation + 1, Animal.Sex.FEMALE),
            build_tree(animal.father, seen, generation + 1, Animal.Sex.MALE),
        ]
    return node


def animal_detail(request, pk, *, marks_form=None, hat_form=None):
    animal = get_object_or_404(Animal.objects.select_related("cage", "strain__trait_1", "strain__trait_2", "mother", "father", "experiment"), pk=pk)
    if animal.status == Animal.Status.ALIVE and can_edit(request.user):
        if marks_form is None:
            marks_form = AnimalMarksForm(instance=animal)
        if hat_form is None:
            hat_form = AnimalHatForm(instance=animal)
    seen = Counter()
    pedigree = build_tree(animal, seen)
    grandparents = [node for parent in pedigree["parents"] for node in parent["parents"]]
    great_grandparents = [node for grandparent in grandparents for node in grandparent["parents"]]
    repeated = {k for k, v in seen.items() if v > 1}

    relatives_archived = []
    parents = None
    if animal.status != Animal.Status.ANCESTOR:
        parents = parent_map()
        for other in Animal.objects.filter(status=Animal.Status.ARCHIVED).exclude(pk=animal.pk).select_related("strain"):
            if other.strain.species != animal.species:
                continue
            k = record_kinship(animal, other, parents)
            if k.level == "close":
                relatives_archived.append({"a": other, "k": k})

    alerts = compute_alerts(parents=parents)
    inbreeding_alert = next((a for a in alerts if a.category == INBREEDING_CATEGORY and a.animal.pk == animal.pk), None)
    male_cage_id = animal.cage_id if animal.status == Animal.Status.ALIVE and animal.sex == Animal.Sex.MALE else None
    card_alerts = [
        a for a in alerts
        if (a.category == WITHOUT_CAGE_CATEGORY and a.animal.pk == animal.pk)
        or (a.category == MATING_DATE_CATEGORY and (a.animal.pk == animal.pk or a.cage.pk == male_cage_id))
    ]
    if animal.status != Animal.Status.ALIVE:
        inbreeding_alert = next(iter(inbreeding_alerts([animal], parents)), None)
    inbreeding_paths = []
    if inbreeding_alert:
        inbreeding_paths = relationship_diagrams(
            (animal.mother, animal.father), inbreeding_alert.relationship.ancestor_paths,
            ("Мать", "Отец"), ("матери", "отца"),
        )
    return render(
        request,
        "vivarium/animal_detail.html",
        {
            "animal": animal,
            "marks_form": marks_form,
            "hat_form": hat_form,
            "pedigree": pedigree,
            "has_grandparents": bool(grandparents),
            "has_older_ancestors": bool(great_grandparents),
            "has_fourth_generation": any(node["parents"] for node in great_grandparents),
            "repeated": repeated,
            "inbreeding_alert": inbreeding_alert,
            "inbreeding_paths": inbreeding_paths,
            "card_alerts": card_alerts,
            "custom_alerts": animal.custom_alerts.all(),
            "siblings": animal.siblings().select_related("cage"),
            "children": animal.children().select_related("cage"),
            "relatives_archived": relatives_archived,
            "record_notes": animal.import_issues.entered_manually(),
            "notes": animal.notes.all(),
            "note_form": NoteForm(),
            "events": history.for_animal(animal)[:HISTORY_ON_CARD],
            **nav_context(alerts),
        },
        status=400 if any(form is not None and form.is_bound for form in (marks_form, hat_form)) else 200,
    )


@editor_required
@require_POST
def animal_marks(request, pk):
    with transaction.atomic():
        animal = get_object_or_404(Animal.objects.select_for_update(), pk=pk, status=Animal.Status.ALIVE)
        form = AnimalMarksForm(request.POST, instance=animal)
        if form.is_valid():
            changes = mark_changes(form)
            if "pregnant" in form.cleaned_data and animal.pregnant != form.initial["pregnant"]:
                changes.append("беременна" if animal.pregnant else "отметка беременности снята")
            trait_names = [trait.field_name for trait in form.traits]
            trait_changes = history.describe_changes(form, skip=set(form.fields) - set(trait_names))
            if trait_changes:
                changes.append(trait_changes)
            updated_fields = [name for name, value in form.cleaned_data.items() if name not in trait_names and form.initial[name] != value]
            updated_fields += save_trait_fields(animal, form.cleaned_data, form.traits)
            if updated_fields:
                animal.save(update_fields=updated_fields)
            if changes:
                record(request, "Отметки", f"Запись {animal.label} – " + ", ".join(changes) + ".", animals=[animal])
            messages.success(request, "Отметки сохранены.")
            return redirect(animal)
    return animal_detail(request, pk, marks_form=form)


@editor_required
@require_POST
def animal_hat(request, pk):
    with transaction.atomic():
        animal = get_object_or_404(Animal.objects.select_for_update(), pk=pk, status=Animal.Status.ALIVE)
        form = AnimalHatForm(request.POST, instance=animal)
        if form.is_valid():
            if animal.hat != form.initial["hat"]:
                animal.save(update_fields=["hat"])
                change = f"шапочка – {animal.get_hat_display()}" if animal.hat else "шапочка снята"
                record(request, "Отметки", f"Запись {animal.label} – {change}.", animals=[animal])
            messages.success(request, "Шапочка сохранена." if animal.hat else "Шапочка снята.")
            return redirect(animal)
    return animal_detail(request, pk, hat_form=form)


def relationship_diagrams(pair, paths, endpoint_labels, endpoint_genitives):
    endpoints = {animal.pk: animal for animal in pair}
    path_ids = {pk for path_pair in paths for path in path_pair for pk in path if pk > 0}
    animals = Animal.objects.in_bulk(path_ids - endpoints.keys())
    animals.update(endpoints)

    diagrams = []
    for path_pair in paths:
        ancestor = animals.get(path_pair[0][-1])
        role = "Общий предок"
        if path_pair[0][-1] < 0:
            role = "Общий отец помёта" if path_pair[0][-1] % 2 else "Общая мать помёта"
        branches = []
        for side, path in enumerate(path_pair):
            if len(path) == 1:
                generation = len(path_pair[1 - side]) - 1
                title = ancestor_name(generation, pair[side].sex)
                role = f"{endpoint_labels[side]} · {title} {endpoint_genitives[1 - side]}"
                continue
            branch = []
            for generation in range(len(path) - 2, -1, -1):
                member = animals.get(path[generation])
                label = endpoint_labels[side]
                if generation:
                    title = ancestor_name(generation, member.sex if member else None)
                    label = f"{title.capitalize()} {endpoint_genitives[side]}"
                branch.append({"a": member, "role": label})
            branches.append(branch)
        diagrams.append({"ancestor": {"a": ancestor, "role": role}, "branches": branches})
    return diagrams


def pair_check(request):
    selected = {name: request.GET.get(name) for name in ("female", "male")}
    editing_pair = request.GET.get("mode") == "manual"
    checking_pair = not editing_pair and all(name in request.GET for name in selected)
    verdicts = None
    suggestions = None
    source = None
    pair = ()
    pedigree_paths = []
    result_level = ""
    if editing_pair or checking_pair:
        form = PairForm(request.GET if checking_pair else None, initial=selected)
        if form.is_valid():
            pair = (form.cleaned_data["female"], form.cleaned_data["male"])
            verdicts, relationship = assess_pair(*pair, permitted=HousingRiskPermission.allowed())
            if relationship and relationship.closest_paths:
                pedigree_paths = relationship_diagrams(
                    pair, relationship.closest_paths, ("Самка пары", "Самец пары"), ("самки", "самца"),
                )
            severity = {v.level for v in verdicts}
            result_level = next((level for level in ("block", "critical", "warn") if level in severity), "ok")
            source = next((a for a in pair if str(a.pk) == request.GET.get("animal")), None)
        mode = "auto" if source else "manual"
    else:
        mode = "auto"
        if "animal" in request.GET:
            form = PartnerForm(request.GET)
        else:
            # Старые ссылки с карточек передавали самку или самца отдельным полем.
            animal_id = selected["female"] or selected["male"]
            form = PartnerForm({"animal": animal_id} if animal_id else None)
    if not verdicts:
        paired = paired_cages()
        if mode == "auto" and form.is_valid():
            suggestions = suggest_partners(form.cleaned_data["animal"], paired=paired)
        prepare_pair_choices(form, paired)
    return render(
        request,
        "vivarium/pair.html",
        {"form": form, "mode": mode, "pair": pair, "verdicts": verdicts, "result_level": result_level,
         "pedigree_paths": pedigree_paths, "suggestions": suggestions, "source": source, **nav_context()},
    )


def split(animal, count):
    """Отделить count животных от записи в новую запись с теми же данными."""
    if count >= animal.count:
        return animal
    animal.count -= count
    if animal.litter_id is None:
        animal.litter_id = animal.pk
    animal.save(update_fields=["count", "litter_id"])
    part = Animal.objects.get(pk=animal.pk)
    part.pk = None
    part.count = count
    part.save()
    return part


def request_mating_date_review(placed):
    """При новом ссаживании попросить проверить уже указанные даты у самок."""
    cage = placed.cage
    if cage is None or not cage.is_breeding:
        return
    occupants = cage.alive_animals().filter(strain__species=placed.species)
    females = occupants.filter(sex=Animal.Sex.FEMALE, mating_date__isnull=False)
    if placed.sex == Animal.Sex.MALE:
        females.update(mating_date_review_at=timezone.now())
    elif placed.sex == Animal.Sex.FEMALE and placed.mating_date and occupants.filter(sex=Animal.Sex.MALE).exists():
        females.filter(pk=placed.pk).update(mating_date_review_at=timezone.now())


@editor_required
@require_safe
def cage_add_animal(request, pk):
    cage = get_object_or_404(Cage, pk=pk)
    form = CageAnimalChoiceForm(
        request.GET if "animal" in request.GET else None, cage=cage, permitted=HousingRiskPermission.allowed(),
    )
    if form.is_valid():
        animal = form.cleaned_data["animal"]
        return redirect(reverse("cage_move_animal", args=[cage.pk, animal.pk], query={"source": animal.cage_id or ""}))
    return render(request, "vivarium/cage_add_animal.html", {
        "cage": cage, "form": form, "has_animals": form.fields["animal"].queryset.exists(), **nav_context(),
    })


@editor_required
@transaction.atomic
def animal_move(request, pk, cage_pk=None):
    is_post = request.method == "POST"
    animals = Animal.objects.select_for_update() if is_post else Animal.objects.all()
    choose_url = reverse("cage_add_animal", args=[cage_pk]) if cage_pk is not None else ""
    animal = animals.filter(pk=pk, status=Animal.Status.ALIVE).first()
    if animal is None:
        if not choose_url:
            raise Http404
        messages.warning(request, "Животное больше недоступно. Выберите другое.")
        return redirect(choose_url)
    permitted = HousingRiskPermission.allowed()
    destination = None
    raw_target = str(cage_pk) if choose_url else request.GET.get("target")
    if raw_target is not None:
        if (not choose_url and animal.cage_id is None) or request.GET.get("source") != str(animal.cage_id or ""):
            messages.warning(request, "Место размещения изменилось. Выберите животное заново.")
            return redirect(choose_url or "cage_list")
        if raw_target.isascii() and raw_target.isdecimal() and len(raw_target) <= 19:
            destination = cages_for_housing(animal.species, permitted).filter(pk=raw_target).exclude(pk=animal.cage_id).first()
        if destination is None:
            messages.warning(request, "Клетка назначения недоступна. Выберите другую.")
            return redirect(choose_url or reverse("animal_move", args=[pk]))
        if is_post and request.POST.get("available") != str(animal.count):
            messages.warning(request, "Количество животных изменилось. Проверьте его и подтвердите перенос снова.")
            return redirect(request.get_full_path())
    form = MoveForm(request.POST if is_post else None, animal=animal, destination=destination, permitted=permitted)
    verdicts = []
    housing = None
    if form.is_valid():
        with transaction.atomic():
            d = form.cleaned_data
            cages = Cage.objects.select_for_update()
            target, created = None, False
            if d["target"]:
                target = get_object_or_404(cages, pk=d["target"].pk)
            elif d.get("new_cage"):
                target, created = cages.get_or_create(
                    species=animal.species, label=d["new_cage"],
                )
            if target is not None:
                verdicts = check_move(animal, d["count"], target, permitted=permitted)
            placement = [target_key(target, new=created), d["count"]]
            housing = HousingConfirmation(request, animal, placement, verdicts)
            if housing.accepted:
                if created:
                    record(request, "Новая клетка", f"Клетка {target} добавлена при перемещении.", cages=[target])
                source = animal.cage
                part = split(animal, d["count"])
                part.cage = target
                part.save(update_fields=["cage"])
                request_mating_date_review(part)
                origin = f"клетка {source}" if source else "без клетки"
                arrival = str(target) if target else "временно без клетки"
                action = "Перемещение" if target else history.TEMPORARY_MOVE_ACTION
                record(request, action, f"{part}: {origin} → {arrival}.{housing.history}",
                       animals=[part, animal], cages=[source, target])
                messages.success(request, f"{part} → {'клетка ' if target else ''}{arrival}.")
                return redirect(target or part)
            if created:
                transaction.set_rollback(True)
    back_url = choose_url or (reverse("cage_list") if destination else animal.get_absolute_url())
    return render(
        request,
        "vivarium/move.html",
        {
            "animal": animal, "form": form, "destination": destination, "verdicts": verdicts,
            "back_url": back_url, "from_cage": bool(choose_url),
            "move_label": "Переместить" if animal.cage_id else "Поместить в клетку",
            "housing": housing, "confirmation": housing.token if housing else "",
            "allow_mixed_species": HousingRisk.MIXED_SPECIES in permitted, **nav_context(),
        },
    )


@editor_required
@transaction.atomic
def animal_remove(request, pk):
    animals = Animal.objects.select_for_update() if request.method == "POST" else Animal.objects.all()
    animal = get_object_or_404(animals, pk=pk, status=Animal.Status.ALIVE)
    form = RemoveForm(request.POST or None, animal=animal)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        cage = animal.cage
        part = split(animal, d["count"])
        part.status = Animal.Status.ARCHIVED
        part.death_date = d["death_date"]
        part.death_cause = d["death_cause"]
        part.death_note = d["death_note"]
        part.save()
        note = f": {part.death_note}" if part.death_note else ""
        record(
            request, "Выбытие",
            f"{part} – в архив, {part.death_date:%d.%m.%Y}, {part.get_death_cause_display()}{note}.",
            animals=[part, animal] if part.pk != animal.pk else [part], cages=[cage],
        )
        messages.success(request, f"{part} перенесено в архив.")
        return redirect(cage or part)
    return render(request, "vivarium/remove.html", {"animal": animal, "form": form, **nav_context()})


@editor_required
@transaction.atomic
def animal_restore(request, pk):
    animal = get_object_or_404(Animal.objects.select_for_update(), pk=pk, status=Animal.Status.ARCHIVED)
    permitted = HousingRiskPermission.allowed()
    form = RestoreAnimalForm(request.POST if request.method == "POST" else None, animal=animal, permitted=permitted)
    verdicts = []
    housing = None
    if form.is_valid():
        target = form.cleaned_data["cage"]
        if target is not None:
            target = get_object_or_404(Cage.objects.select_for_update(), pk=target.pk)
            verdicts = check_move(animal, animal.count, target, permitted=permitted)
        housing = HousingConfirmation(request, animal, target_key(target), verdicts)
        if housing.accepted:
            old_cage = animal.cage
            previous = ", ".join(filter(None, (
                animal.death_date.strftime("%d.%m.%Y") if animal.death_date else "",
                animal.get_death_cause_display(), animal.death_note,
            )))
            animal.status = Animal.Status.ALIVE
            animal.cage = target
            animal.death_date = None
            animal.death_cause = animal.death_note = ""
            animal.save(update_fields=["status", "cage", "death_date", "death_cause", "death_note"])
            request_mating_date_review(animal)
            destination = f"в клетку {target}" if target else "без клетки"
            note = f" Прежняя запись о выбытии: {previous}." if previous else ""
            record(request, "Возврат из архива", f"{animal} – {destination}.{note}{housing.history}",
                   animals=[animal], cages=[old_cage])
            messages.success(request, f"{animal} возвращено из архива.")
            return redirect(animal)
    return render(request, "vivarium/animal_restore.html", {
        "animal": animal, "form": form, "verdicts": verdicts, "housing": housing,
        **nav_context(),
    })


def alert_list(request):
    alerts = compute_alerts()
    return render(request, "vivarium/alerts.html", {"alerts": alerts, **nav_context(alerts)})


def archive(request):
    form = ArchiveFilterForm(request.GET or None)
    archived = (
        Animal.objects.filter(status=Animal.Status.ARCHIVED)
        .select_related("strain__trait_1", "strain__trait_2", "mother", "father", "experiment")
        .order_by("-death_date", "label", "pk")
    )
    cause = form.cleaned_data["cause"] if form.is_valid() else ""
    if cause:
        archived = archived.filter(death_cause=cause)
    ancestors = Animal.objects.filter(status=Animal.Status.ANCESTOR).select_related("strain__trait_1", "strain__trait_2").order_by("strain__species", "label")
    return render(request, "vivarium/archive.html", {
        "archived": archived, "filter_form": form, "selected_cause": cause, "ancestors": ancestors, **nav_context(),
    })


REGISTRY_SORT = {
    "cage": ("Клетка", "cage__label", "strain__species"),
    "label": ("Номер", "label"),
    "strain": ("Линия", "strain__name"),
    "sex": ("Пол", "sex"),
    "count": ("Кол-во", "count"),
    "traits": ("Признаки",),
    "birth": ("Дата рождения", "birth_date"),
    "age": ("Возраст", "birth_date"),
    "parents": ("Родители", "mother__label", "father__label", "pedigree_raw"),
    "mating": ("Ссаживание", "mating_date"),
    "experiment": ("Эксперимент", "experiment__name"),
    "group": ("Группа", "exp_group"),
    "mark": ("Ушная метка", "ear_mark"),
    "experiment_date": ("В эксперименте с", "experiment_date"),
    "comment": ("Комментарий", "comment"),
}


def animal_list(request):
    form = RegistryFilterForm(request.GET)
    animals = Animal.objects.filter(status=Animal.Status.ALIVE).select_related(
        "cage", "strain__trait_1", "strain__trait_2", "mother", "father", "experiment",
    )
    if form.is_valid():
        filters = form.cleaned_data
        animals = animals.filter(**{key: filters[key] for key in ("cage", "strain", "sex") if filters[key]})
        if filters["gfp"]:
            animals = filter_trait(animals, f"gfp:{filters['gfp']}")
        animals = filter_trait(animals, filters["trait"])
        if filters["experiment"] == "line":
            animals = animals.filter(experiment__isnull=True)
        elif filters["experiment"]:
            animals = animals.filter(experiment_id=filters["experiment"])
    else:
        animals = animals.none()

    sort = request.GET.get("sort", "cage")
    if sort in ("gfp", "-gfp"):
        sort = sort.replace("gfp", "traits")
    key = sort.removeprefix("-")
    if key not in REGISTRY_SORT:
        sort = key = "cage"
    descending = sort.startswith("-")
    order = [models.F(field) for field in REGISTRY_SORT[key][1:]]
    # Меньшая дата рождения означает больший возраст.
    reverse = descending != (key == "age")
    order = [field.desc(nulls_last=True) if reverse else field.asc(nulls_last=True) for field in order]
    animals = list(animals.order_by(*order, "label", "pk"))
    if key == "traits":
        animals.sort(key=lambda a: tuple(mark.display.casefold() for mark in a.visible_trait_marks()), reverse=descending)
    columns = [
        {
            "label": label,
            "next_sort": f"-{name}" if sort == name else name,
            "direction": ("descending" if descending else "ascending") if name == key else "",
        }
        for name, (label, *_) in REGISTRY_SORT.items()
    ]
    return render(request, "vivarium/animal_list.html", {
        "form": form, "animals": animals, "total": sum(a.count for a in animals), "columns": columns,
        "sort": sort, **nav_context(),
    })


OVERVIEW_COLUMNS = {
    "cage": ("Клетка", "cage__label"),
    "label": ("Номер", "label"),
    "experiment": ("Эксперимент", "experiment__name", "exp_group"),
    "sex": ("Пол", "sex"),
    "count": ("Кол-во", "count"),
    "strain": ("Линия и признаки", "strain__name"),
    "birth": ("Рождение и возраст", "birth_date"),
    "pedigree": ("Родословная",),
    "mating": ("Ссаживание", "mating_date"),
    "state": ("Состояние",),
    "notes": ("Комментарии и заметки",),
}


def overview_matches(animal, query):
    number = search_key(query)
    if number in search_key(animal.label) or (animal.cage and number in search_key(animal.cage.label)):
        return True
    text = query.casefold()
    fields = [animal.strain.name, animal.trait_text(), animal.experiment_display(), animal.comment]
    if animal.status == Animal.Status.ARCHIVED:
        fields.extend((animal.get_death_cause_display(), animal.death_note))
    return any(text in value.casefold() for value in fields)


@require_safe
def overview_page(request):
    species = request.GET.get("species", "")
    if species not in Species.values:
        species = ""
    archived = request.GET.get("status") == Animal.Status.ARCHIVED
    status = Animal.Status.ARCHIVED if archived else Animal.Status.ALIVE
    query = request.GET.get("q", "").strip()
    sort = request.GET.get("sort", "cage")
    key = sort.removeprefix("-")
    if len(OVERVIEW_COLUMNS.get(key, ())) < 2:
        sort = key = "cage"
    descending = sort.startswith("-")
    order = [
        models.F(field).desc(nulls_last=True) if descending else models.F(field).asc(nulls_last=True)
        for field in OVERVIEW_COLUMNS[key][1:]
    ]
    animals = Animal.objects.filter(status=status).select_related(
        "cage", "strain__trait_1", "strain__trait_2", "experiment",
        "mother__mother", "mother__father", "father__mother", "father__father",
    )
    if species:
        animals = animals.filter(strain__species=species)
    animals = list(animals.order_by("strain__species", *order, "label", "pk"))
    if query:
        animals = [animal for animal in animals if overview_matches(animal, query)]
    prefetch_related_objects(animals, "notes")
    if not archived:
        prefetch_related_objects(animals, "cage__notes")

    alerts = compute_alerts()
    cage_alerts = defaultdict(list)
    animal_alerts = defaultdict(list)
    for alert in alerts:
        if alert.cage:
            cage_alerts[alert.cage.pk].append(alert)
        if alert.animal:
            animal_alerts[alert.animal.pk].append(alert)
    cage_levels = {
        pk: level for pk, items in cage_alerts.items() if (level := alert_level(items)) in ("danger", "warn")
    }
    by_species = defaultdict(list)
    shown_cages = set()
    for animal in animals:
        cage_id = animal.cage_id
        first_in_cage = not archived and cage_id is not None and cage_id not in shown_cages
        if first_in_cage:
            shown_cages.add(cage_id)
        notices = list(animal_alerts.get(animal.pk, ()))
        if first_in_cage:
            notices.extend(a for a in cage_alerts[cage_id] if a.custom_alert and not a.animal)
        by_species[animal.species].append({
            "animal": animal,
            "first_in_cage": first_in_cage,
            "cage_level": cage_levels.get(cage_id, "") if not archived else "",
            "alerts": notices,
        })

    experiment_total = sum(a.count for a in animals if a.experiment_id)
    total = sum(a.count for a in animals)
    return render(request, "vivarium/overview.html", {
        "archived": archived, "species": species, "species_tabs": [("", "Все виды"), *Species.choices],
        "query": query, "sort": sort,
        "columns": [
            {
                "key": name,
                "label": {"cage": "Последняя клетка", "state": "Выбытие"}.get(name, label) if archived else label,
                "next_sort": (f"-{name}" if sort == name else name) if fields else "",
                "direction": ("descending" if descending else "ascending") if name == key else "",
            }
            for name, (label, *fields) in OVERVIEW_COLUMNS.items()
        ],
        "sections": [
            {"name": label, "rows": by_species[value], "total": sum(row["animal"].count for row in by_species[value])}
            for value, label in Species.choices if by_species[value]
        ],
        "total": total, "record_total": len(animals), "cage_total": len(shown_cages),
        "line_total": total - experiment_total, "experiment_total": experiment_total,
        **nav_context(alerts),
    })


@admin_required
def import_database(request):
    form = RegistryDatabaseForm(request.POST, request.FILES) if request.method == "POST" else RegistryDatabaseForm()
    if form.is_bound and form.is_valid():
        try:
            count = import_registry_database(form.cleaned_data["database"], display_name(request.user))
        except RegistryImportError as exc:
            form.add_error("database", str(exc))
        else:
            messages.success(request, f"База загружена. Живых записей: {count}.")
            return redirect("import_database")
    return render(request, "vivarium/import_database.html", {"form": form, **nav_context()}, status=400 if form.is_bound else 200)


# --- добавление и правка клеток, животных, заметок ---------------------------------


@editor_required
def cage_create(request):
    initial = {"species": request.GET.get("species")} if request.GET.get("species") in Species.values else {}
    form = CageForm(request.POST or None, initial=initial)
    if request.method == "POST" and form.is_valid():
        cage = form.save()
        record(request, "Новая клетка", f"Клетка {cage} ({cage.get_species_display().lower()}) добавлена.", cages=[cage])
        messages.success(request, f"Клетка {cage} добавлена." + (" Это клетка для размножения." if cage.is_breeding else ""))
        return redirect(cage)
    return render(request, "vivarium/cage_form.html", {"form": form, "cage": None, **nav_context()})


@editor_required
def cage_edit(request, pk):
    cage = get_object_or_404(Cage, pk=pk)
    was_breeding = cage.is_breeding if request.method == "POST" else None
    form = CageForm(request.POST or None, instance=cage)
    if request.method == "POST" and form.is_valid():
        old = form.initial["label"]
        cage = form.save()
        changes = []
        if old != cage.label:
            changes.append(f"Клетка {old} теперь называется {cage}.")
        if "breeding" in form.changed_data:
            changes.append(f"Размножение: {cage.get_breeding_display()}.")
        if cage.is_breeding != was_breeding:
            changes.append("Теперь это клетка для размножения." if cage.is_breeding else "Теперь это не клетка для размножения.")
        if changes:
            record(request, "Клетка", f"Клетка {cage}: " + " ".join(changes), cages=[cage])
        messages.success(request, " ".join(changes) or f"Клетка {cage}: ничего не изменилось.")
        return redirect(cage)
    return render(request, "vivarium/cage_form.html", {"form": form, "cage": Cage.objects.get(pk=pk), **nav_context()})


@editor_required
def animal_create(request):
    initial = {}
    permitted = HousingRiskPermission.allowed()
    raw_cage = request.GET.get("cage", "")
    cage = Cage.objects.filter(pk=raw_cage).first() if raw_cage.isdigit() else None
    if cage:
        initial["cage"] = cage.pk
        strain = Animal.objects.filter(cage=cage, status=Animal.Status.ALIVE).values_list("strain", flat=True).first()
        if strain:
            initial["strain"] = strain
    form = AnimalForm(request.POST or None, initial=initial, creating=True, permitted=permitted,
                      cage_species=cage.species if cage else "")
    verdicts = None
    housing = None
    if request.method == "POST" and form.is_valid():
        target = form.target_cage()
        with transaction.atomic():
            if target is not None and target.pk is not None:
                target = get_object_or_404(Cage.objects.select_for_update(), pk=target.pk)
            # Сначала сохраняем без клетки: проверке родства нужна запись в базе.
            animal = form.save(commit=False)
            animal.cage = None
            animal.save()
            verdicts = check_move(animal, animal.count, target, permitted=permitted) if target is not None else []
            housing = HousingConfirmation(request, animal, target_key(target), verdicts, new=True)
            if not housing.accepted:
                transaction.set_rollback(True)
                form.instance.pk = None
            else:
                if target is not None and target.pk is None:
                    target.save()
                animal.cage = target
                animal.save(update_fields=["cage"])
                if animal.sex == Animal.Sex.MALE:
                    request_mating_date_review(animal)
                where = f", клетка {target}." if target else ", без клетки."
                source = f" Источник – {animal.source}." if animal.source else ""
                record(request, "Новая запись", f"Добавлено: {animal}{where}{source}{housing.history}", animals=[animal])
                messages.success(request, f"Добавлено: {animal}{where}")
                return redirect(animal)
    return render(request, "vivarium/animal_form.html", {
        "form": form, "animal": None, "from_cage": cage, "verdicts": verdicts, "housing": housing,
        "blocked": bool(housing and housing.blocked),
        "allow_mixed_species": HousingRisk.MIXED_SPECIES in permitted, **nav_context(),
    })


@editor_required
@transaction.atomic
def animal_edit(request, pk):
    animals = Animal.objects.select_for_update(of=("self",)) if request.method == "POST" else Animal.objects.all()
    animal = get_object_or_404(animals, pk=pk)
    values = [field.value_to_string(animal) for field in animal._meta.concrete_fields]
    values += [animal.strain.trait_1_id, animal.strain.trait_2_id]
    version = Signer(salt="vivarium.animal.edit").signature(dumps(values))
    form = AnimalForm(request.POST if request.method == "POST" else None, instance=animal)
    stale = form.is_bound and not constant_time_compare(request.POST.get("version", ""), version)
    if stale:
        form.add_error(None, "Карточка изменилась. Откройте её заново и сверьте данные.")
    if request.method == "POST" and form.is_valid():
        date_changed = "mating_date" in form.changed_data
        date_confirmed = form.cleaned_data.get("confirm_mating_date")
        changes = history.describe_changes(form, skip=("confirm_mating_date",))
        if "strain" in form.changed_data:
            active = {trait.field_name for trait in form.active_traits}
            removed = [mark.display for mark in form.original_marks if mark.trait.field_name not in active]
            if removed:
                changes = "; ".join(filter(None, (changes, f"прежние признаки – {', '.join(removed)}")))
        if date_changed or date_confirmed:
            form.instance.mating_date_review_at = None
        animal = form.save()
        if date_confirmed and not date_changed:
            changes = "; ".join(filter(None, (changes, f"дата ссаживания {animal.mating_date:%d.%m.%Y} проверена")))
        if changes:
            record(request, "Правка", f"{animal.label}: {changes}.", animals=[animal])
        messages.success(request, f"Запись {animal.label} сохранена.")
        if animal.status == Animal.Status.ALIVE:
            for text in cage_composition_warnings(animal.cage):
                messages.warning(request, text)
        return redirect(animal)
    return render(request, "vivarium/animal_form.html", {"form": form, "animal": Animal.objects.get(pk=pk), "version": version, "stale": stale, **nav_context()})


def cage_composition_warnings(cage):
    """После правки пола или количества: не нарушен ли состав клетки. Правка разрешена — это исправление данных."""
    if cage is None:
        return []
    counts = Counter()
    for animal in cage.alive_animals().select_related("strain"):
        counts[animal.species, animal.sex] += animal.count
    out = []
    for species in Species.values:
        males = counts[species, Animal.Sex.MALE]
        females = counts[species, Animal.Sex.FEMALE]
        if males > 1 and females:
            out.append(f"В клетке {cage} самцов: {males}, и с ними самки. С самками может сидеть только один самец.")
        if males and females and not cage.is_breeding:
            out.append(f"В клетке {cage} самцы и самки вместе, но клетка не отмечена для размножения.")
    return out


NOTE_OWNERS = {"cage": Cage, "animal": Animal, "experiment": Experiment}


def owner_title(owner):
    if isinstance(owner, Cage):
        return f"Клетка {owner}"
    if isinstance(owner, Experiment):
        return f"Эксперимент {owner}"
    return str(owner)


def owner_kind(owner):
    return next(kind for kind, model in NOTE_OWNERS.items() if isinstance(owner, model))


@editor_required
@require_POST
def note_add(request, kind, pk):
    if kind not in NOTE_OWNERS:
        raise Http404
    owner = get_object_or_404(NOTE_OWNERS[kind], pk=pk)
    form = NoteForm(request.POST)
    if form.is_valid() and form.cleaned_data["text"].strip():
        note = form.save(commit=False)
        setattr(note, kind, owner)
        note.text = note.text.strip()
        note.author = display_name(request.user)
        note.save()
        record(request, "Заметка", f"{owner_title(owner)}: {note.text}", **{f"{kind}s": [owner]})
        messages.success(request, "Заметка добавлена.")
    else:
        messages.error(request, "Пустую заметку не сохраняем.")
    return redirect(owner)


@editor_required
@require_POST
def note_delete(request, pk):
    note = get_object_or_404(Note.objects.select_related("cage", "animal", "experiment"), pk=pk)
    owner = note.owner
    record(request, "Заметка удалена", f"{owner_title(owner)}: {note.text}", **{f"{owner_kind(owner)}s": [owner]})
    note.delete()
    messages.success(request, "Заметка удалена.")
    return redirect(owner)


@editor_required
@require_http_methods(["GET", "POST"])
@transaction.atomic
def custom_alert_form(request, kind, pk, alert_pk=None):
    owner_model = {"cage": Cage, "animal": Animal}.get(kind)
    if owner_model is None:
        raise Http404
    owners = owner_model.objects.all()
    saving = request.method == "POST"
    owner = get_object_or_404(owners.select_for_update() if saving else owners, pk=pk)
    title = owner_title(owner)
    back_url = f"{owner.get_absolute_url()}#custom-alerts"
    event_links = {f"{kind}s": [owner]}
    if alert_pk is None:
        reminder = CustomAlert(**{kind: owner})
    else:
        reminders = owner.custom_alerts.all()
        reminder = get_object_or_404(reminders.select_for_update() if saving else reminders, pk=alert_pk)
        if saving and request.POST.get("action") == "dismiss":
            record(request, "Оповещение снято", f"{title} – {reminder.text}", **event_links)
            reminder.delete()
            messages.success(request, "Оповещение снято.")
            return redirect(back_url)

    form = CustomAlertForm(request.POST if saving else None, instance=reminder)
    if saving and form.is_valid():
        if alert_pk is None or form.has_changed():
            form.save()
            action = "Оповещение добавлено" if alert_pk is None else "Оповещение изменено"
            if alert_pk is None:
                details = (
                    f"Предупреждение с {reminder.warning_on:%d.%m.%Y}, цвет – {reminder.get_warning_color_display()}. "
                    f"Срочно с {reminder.urgent_on:%d.%m.%Y}, цвет – {reminder.get_urgent_color_display()}."
                )
            else:
                details = history.describe_changes(form)
            text = f"{title} – «{reminder.text}». {details}"
            record(request, action, text, **event_links)
            messages.success(request, "Оповещение сохранено.")
        return redirect(back_url)

    return render(request, "vivarium/custom_alert_form.html", {
        "form": form,
        "editing": alert_pk is not None,
        "owner_title": title,
        "back_url": back_url,
        **nav_context(),
    }, status=400 if saving else 200)


# --- рассадка помёта и удаление ошибочных записей ------------------------------------


@editor_required
@transaction.atomic
def animal_split(request, pk):
    """Рассадить помёт или разделить группу по полу и признакам линии."""
    is_post = request.method == "POST"
    animals = Animal.objects.select_related("cage", "strain__trait_1", "strain__trait_2", "mother")
    if is_post:
        animals = animals.select_for_update(of=("self",))
    animal = get_object_or_404(animals, pk=pk, status=Animal.Status.ALIVE)
    permitted = HousingRiskPermission.allowed()
    is_litter = animal.count == 1 or animal.sex == Animal.Sex.UNKNOWN
    recording_sex = animal.sex == Animal.Sex.UNKNOWN and not animal.is_with_mother
    formset = LitterFormSet(request.POST if is_post else None, animal=animal, initial=litter_initial(animal), permitted=permitted)
    verdicts = []
    housing = None
    if is_post and formset.is_valid():
        home = animal.cage
        with transaction.atomic():
            source = Animal.objects.get(pk=animal.pk)
            parts = []
            placement = []
            created_cages = set()
            for form in formset.groups():
                d = form.cleaned_data
                target = form.target()
                cage_key = target_key(target, new=target is not None and target.pk in created_cages)
                values = {trait.field_name: d[trait.field_name] for trait in form.traits}
                if not form.traits and d.get("gfp"):
                    values["gfp"] = d["gfp"]
                placement.append([d["count"], d["sex"], values, d["label"], cage_key])
                part = split(source, d["count"])
                part.sex, part.label = d["sex"], d["label"]
                fields = ["sex", "label", *save_trait_fields(part, values, form.traits)]
                if not form.traits and "gfp" in values:
                    part.gfp = values["gfp"]
                    fields.append("gfp")
                part.save(update_fields=fields)
                if target is not None and (target.pk is None or target.pk != part.cage_id):
                    if target.pk:
                        target = get_object_or_404(Cage.objects.select_for_update(), pk=target.pk)
                    together = {p.pk for p in parts if home and p.cage_id == target.pk}
                    found = check_move(part, part.count, target, moving_together=together, permitted=permitted)
                    verdicts += [Verdict(v.level, f"{part.label} {part.get_sex_display()}: {v.text}") for v in found]
                    if target.pk is None:
                        target.save()
                        created_cages.add(target.pk)
                    part.cage = target
                    part.save(update_fields=["cage"])
                parts.append(part)
            for part in parts:
                if home and part.cage_id == home.pk:
                    found = check_move(part, part.count, home, staying=True, permitted=permitted)
                    verdicts += [Verdict(v.level, f"{part.label}: {v.text}") for v in found]
            housing = HousingConfirmation(request, animal, placement, verdicts)
            if not housing.accepted:
                transaction.set_rollback(True)
            else:
                for part in parts:
                    if part.cage_id != animal.cage_id or part.sex != animal.sex:
                        request_mating_date_review(part)
                placements = []
                for part in parts:
                    traits = part.trait_text()
                    details = f" ({traits})" if traits else ""
                    placements.append(f"{part.label} {part.get_sex_display()} ×{part.count}{details} → {part.cage or 'без клетки'}")
                summary = "; ".join(placements)
                what = "Рассадка помёта" if is_litter else "Разделение группы"
                result = "Рассажено"
                if recording_sex and all(p.cage_id == animal.cage_id for p in parts):
                    what = result = "Пол указан"
                description = f"{animal.label} ×{animal.count} ({home or 'без клетки'}): {summary}."
                description += housing.history
                record(request, what, description, animals=[*parts, source], cages=[home])
                messages.success(request, f"{result}: {summary}.")
                return redirect(home or parts[0])
    return render(request, "vivarium/litter_split.html", {
        "animal": animal, "is_litter": is_litter, "recording_sex": recording_sex, "formset": formset,
        "verdicts": verdicts, "housing": housing,
        "confirm": bool(housing and housing.required), "risk_confirmation": housing.token if housing else "",
        "allow_mixed_species": HousingRisk.MIXED_SPECIES in permitted, **nav_context(),
    })


@editor_required
def animal_delete(request, pk):
    """Удалить ошибочную запись. Нельзя, если у неё есть потомки: сломается родословная."""
    animal = get_object_or_404(Animal.objects.select_related("cage", "strain"), pk=pk)
    children = list(animal.children())
    if request.method == "POST" and not children:
        cage, text = animal.cage, str(animal)
        record(request, "Запись удалена", f"Удалена ошибочная запись {text}" + (f" (клетка {cage})." if cage else "."), cages=[cage])
        animal.delete()
        messages.success(request, f"Запись {text} удалена.")
        return redirect(cage or "cage_list")
    return render(request, "vivarium/confirm_delete.html", {
        "object": animal, "kind": "animal", "children": children, "notes_count": animal.notes.count(),
        "back": animal.get_absolute_url(), **nav_context(),
    })


@editor_required
def cage_delete(request, pk):
    """Удалить клетку. Только пустую: животные, в том числе в архиве, хранят ссылку на неё."""
    cage = get_object_or_404(Cage, pk=pk)
    occupants = list(cage.animals.all()[:20])
    if request.method == "POST" and not occupants:
        label = cage.label
        record(request, "Клетка удалена", f"Удалена клетка {label} ({cage.get_species_display().lower()}).")
        cage.delete()
        messages.success(request, f"Клетка {label} удалена.")
        return redirect("cage_list")
    return render(request, "vivarium/confirm_delete.html", {
        "object": cage, "kind": "cage", "occupants": occupants, "notes_count": cage.notes.count(),
        "back": cage.get_absolute_url(), **nav_context(),
    })


# --- роды, история, выгрузка реестра ---------------------------------------------------


def pregnancy_required(request, mother):
    if mother.cage_id:
        messages.warning(request, "Чтобы записать роды, сначала отметьте беременность на карточке самки или в разделе «Состояние клетки».")
    else:
        messages.warning(request, "Чтобы записать роды, сначала отметьте беременность на карточке самки.")
    return redirect(mother.cage or mother)


@editor_required
def animal_birth(request, pk):
    """Роды одной кнопкой: помёт с матерью и отцом в клетке матери, отсчёт до рассадки начинается сам."""
    mother = get_object_or_404(
        Animal.objects.select_related("cage", "strain__trait_1", "strain__trait_2"), pk=pk, status=Animal.Status.ALIVE, sex=Animal.Sex.FEMALE,
    )
    if not mother.pregnant:
        return pregnancy_required(request, mother)
    form = BirthForm(request.POST or None, mother=mother)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        father = d["father"].label if d["father"] else "неизвестен"
        parts = [f"живых {d['alive']}"] + ([f"погибло {d['dead']}"] if d["dead"] else [])
        text = f"Роды у {mother.label} {d['birth_date']:%d.%m.%Y}: {', '.join(parts)}. Отец – {father}."
        try:
            with transaction.atomic():
                litter, lost = register_birth(mother, d["father"], d["birth_date"], d["alive"], d["dead"], d["label"], strain=d["strain"])
                text += f" Линия помёта – {(litter or lost).strain}."
                record(request, "Роды", text, animals=[mother, litter, lost])
        except BirthUnavailable:
            return pregnancy_required(request, mother)
        hint = " Программа напомнит о рассадке в установленный срок." if litter else ""
        messages.success(request, text + hint)
        return redirect(mother.cage or litter or mother)
    return render(request, "vivarium/birth.html", {"mother": mother, "form": form, **nav_context()})


def event_list(request):
    events = Event.objects.prefetch_related("animals", "cages")[:HISTORY_PAGE]
    return render(request, "vivarium/history.html", {"events": events, "limit": HISTORY_PAGE, **nav_context()})


def registry_download(request):
    response = HttpResponse(
        registry_xlsx(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(registry_filename())}"
    return response


def search_page(request):
    """Поиск по номерам и тексту во всём реестре."""
    query = request.GET.get("q", "")
    return render(request, "vivarium/search.html", {"result": search(query), "query": query, **nav_context()})


def selected_experiment_group(experiment, name):
    if experiment and not experiment.finished and name and experiment.animals.filter(
        status=Animal.Status.ALIVE, exp_group=name,
    ).exists():
        return name
    return ""


def animal_pick(request):
    """Подбор свободных животных для эксперимента."""
    form = PickForm(request.GET or None)
    result = None
    if form.is_valid():
        result = pick_animals(**form.cleaned_data)
    raw = request.GET.get("experiment", "")
    experiment = Experiment.objects.filter(pk=raw).first() if raw.isdigit() else None
    creating_group = bool(
        experiment and not experiment.finished and can_edit(request.user) and request.GET.get("new_group") == "1"
    )
    group = "" if creating_group else selected_experiment_group(experiment, request.GET.get("group", ""))
    members = experiment.animals.filter(status=Animal.Status.ALIVE).select_related("cage", "strain__trait_1", "strain__trait_2") if creating_group else ()
    return render(request, "vivarium/pick.html", {
        "form": form, "result": result, "experiment": experiment, "group": group, **nav_context(),
        "creating_group": creating_group, "members": members,
    })


def summary_page(request):
    """Сводка по линиям: кто сейчас в виварии, пары, помёты и выбытие за период."""
    period = request.GET.get("period", DEFAULT_PERIOD)
    if period not in {v for v, _, _ in PERIODS}:
        period = DEFAULT_PERIOD
    species, start = build_summary(period)
    return render(request, "vivarium/summary.html", {
        "species": species, "start": start, "period": period, "periods": PERIODS,
        "any_period": any(s.period for s in species),
        "age_bands": [label for _, label in AGE_BANDS], "no_age": NO_AGE, **nav_context(),
    })


def help_page(request):
    return render(request, "vivarium/help.html", nav_context())


# --- справочники (администратор) -------------------------------------------------------


@admin_required
def dictionaries(request):
    """Справочник линий по видам животных."""
    sections = []
    for species, title in Species.choices:
        strains = Strain.objects.filter(species=species).select_related("trait_1", "trait_2").annotate(n=models.Count("animals")).order_by("name")
        sections.append({"title": title, "species": species, "strains": strains})
    return render(request, "vivarium/dictionaries.html", {"sections": sections, **nav_context()})


@admin_required
@require_http_methods(["GET", "POST"])
@transaction.atomic
def animal_sources(request, pk=None):
    sources = AnimalSource.objects.select_for_update() if request.method == "POST" else AnimalSource.objects.all()
    source = get_object_or_404(sources, pk=pk) if pk else None
    form = AnimalSourceForm(request.POST if request.method == "POST" else None, instance=source)
    if form.is_valid():
        changes = history.describe_changes(form) if source else ""
        saved = form.save()
        if source is None:
            record(request, "Справочник", f"Добавлен источник «{saved}».")
        elif changes:
            record(request, "Справочник", f"Источник «{saved}»: {changes}.")
        messages.success(request, f"Источник «{saved}» сохранён.")
        return redirect("animal_sources")
    return render(request, "vivarium/animal_sources.html", {
        "form": form, "source": source, "sources": sources if source is None else (), **nav_context(),
    })


@admin_required
@require_POST
@transaction.atomic
def animal_source_delete(request, pk):
    source = get_object_or_404(AnimalSource.objects.select_for_update(), pk=pk)
    source.delete()
    record(request, "Справочник", f"Источник «{source}» удалён.")
    messages.success(request, f"Источник «{source}» удалён.")
    return redirect("animal_sources")


@admin_required
@require_http_methods(["GET", "POST"])
@transaction.atomic
def trait_settings(request, pk=None):
    trait = get_object_or_404(Trait.objects.select_for_update(), pk=pk) if pk else None
    form = TraitForm(request.POST if request.method == "POST" else None, instance=trait)
    if form.is_valid():
        changes = history.describe_changes(form) if trait else ""
        saved = form.save()
        if not trait:
            scope = " Правила только для животных разного пола." if saved.opposite_sex_only else ""
            display = " Значение «−» видно в списках." if saved.show_negative else ""
            birth = f" При записи родов – {saved.get_birth_policy_display().lower()}."
            record(request, "Справочник", f"Добавлен признак «{saved}». Скрещивание – {saved.get_pairing_display().lower()}, подсадка – {saved.get_housing_display().lower()}.{scope}{display}{birth}")
        elif changes:
            record(request, "Справочник", f"Признак «{saved}»: {changes}.")
        messages.success(request, f"Признак «{saved}» сохранён.")
        return redirect("trait_settings")
    return render(request, "vivarium/trait_settings.html", {
        "form": form, "trait": trait, "traits": Trait.objects.all(),
        "trait_strains": trait.strains() if trait else (),
        **nav_context(),
    })


@admin_required
@require_POST
@transaction.atomic
def trait_delete(request, pk):
    trait = get_object_or_404(Trait.objects.select_for_update(), pk=pk)
    if trait.strains().exists():
        messages.error(request, f"Сначала уберите признак «{trait}» из настроек всех линий.")
        return redirect("trait_edit", pk)

    if trait.legacy_gfp:
        Animal.objects.exclude(gfp=Animal.Gfp.NA, gfp_note="").update(gfp=Animal.Gfp.NA, gfp_note="")
    else:
        key = trait.field_name
        animals = list(Animal.objects.select_for_update().filter(trait_values__has_key=key).order_by("pk"))
        for animal in animals:
            del animal.trait_values[key]
        Animal.objects.bulk_update(animals, ["trait_values"], batch_size=250)

    trait.delete()
    record(request, "Справочник", f"Признак «{trait}» удалён вместе с его значениями.")
    messages.success(request, f"Признак «{trait}» удалён.")
    return redirect("trait_settings")


@admin_required
@require_http_methods(["GET", "POST"])
@transaction.atomic
def housing_settings(request):
    rows = HousingRiskPermission.objects.select_for_update()
    allowed = set(rows.values_list("risk", flat=True))
    editing_prefixes = request.method == "POST" and request.POST.get("settings") == "prefixes"
    prefix_rows = BreedingCagePrefix.objects.select_for_update()
    prefixes = dict(prefix_rows.values_list("species", "prefix"))
    prefix_form = BreedingCagePrefixForm(request.POST if editing_prefixes else None, initial=prefixes)
    if prefix_form.is_valid():
        changes = []
        for species, prefix in prefix_form.cleaned_data.items():
            if species not in request.POST:
                continue
            previous = prefixes.get(species, "")
            if previous != prefix:
                prefix_rows.update_or_create(species=species, defaults={"prefix": prefix})
                before = f"«{previous}»" if previous else "выключено"
                after = f"«{prefix}»" if prefix else "выключено"
                changes.append(f"{Species(species).label} – {before} → {after}.")
        if changes:
            record(request, "Правила ссаживания", "Начало номера клетки для размножения. " + " ".join(changes))
        messages.success(request, "Начало номера клетки для размножения сохранено.")
        return redirect("housing_settings")
    form = HousingRiskForm(
        request.POST if request.method == "POST" and not editing_prefixes else None,
        initial={risk: True for risk in allowed},
    )
    if form.is_valid():
        changes = []
        for risk in HousingRisk:
            enable = form.cleaned_data[risk]
            if enable and risk not in allowed:
                rows.get_or_create(risk=risk)
                changes.append(f"{risk.label} – разрешено с подтверждением.")
            elif not enable and risk in allowed:
                rows.filter(risk=risk).delete()
                changes.append(f"{risk.label} – запрещено.")
        if changes:
            record(request, "Правила ссаживания", " ".join(changes))
        messages.success(request, "Правила ссаживания сохранены.")
        return redirect("housing_settings")
    return render(request, "vivarium/housing_settings.html", {"form": form, "prefix_form": prefix_form, **nav_context()})


@admin_required
@require_http_methods(["GET", "POST"])
@transaction.atomic
def notification_settings(request):
    section_key = request.GET.get("section", "age")
    section = NOTIFICATION_SECTIONS.get(section_key)
    if section is None:
        raise Http404
    thresholds = NotificationThresholds()
    species_rows = [
        (f"species-{species}", name, "", {"species": species},
         {key: thresholds.for_species(key, species) for key in section.keys})
        for species, name in Species.choices
    ]
    strain_rows = [
        (f"strain-{strain.pk}", str(strain), strain.get_species_display(), {"strain_id": strain.pk},
         {key: thresholds.for_strain(key, strain) for key in section.keys})
        for strain in Strain.objects.all()
    ]
    target = request.POST.get("target") if request.method == "POST" else None
    if request.method == "POST" and target not in {row[0] for row in species_rows + strain_rows}:
        raise Http404

    sections = []
    for title, rows, show_species in (("Виды", species_rows, False), ("Линии", strain_rows, True)):
        entries = []
        for prefix, name, species, scope, effective in rows:
            saved = {key: thresholds.configured(key, **scope) for key in section.keys}
            form = NotificationParametersForm(
                request.POST if prefix == target else None, prefix=prefix, initial=saved, keys=section.keys, name=name,
            )
            if form.is_bound and form.is_valid():
                save_notification_parameters(request, form, name, scope)
                messages.success(request, f"Параметры для «{name}» сохранены.")
                page = reverse("notification_settings")
                return redirect(page if section_key == "age" else f"{page}?section={section_key}")
            fields = [{"field": form[key], "effective": display_value(key, effective[key])} for key in section.keys]
            entries.append({"name": name, "species": species, "form": form, "fields": fields})
        sections.append({"title": title, "entries": entries, "show_species": show_species})
    return render(request, "vivarium/notification_settings.html", {
        "tabs": NOTIFICATION_SECTIONS, "selected": section_key, "description": section.description,
        "headings": [f"{key.label}, {PARAMETERS[key].unit}" for key in section.keys],
        "sections": sections, **nav_context(),
    })


def save_notification_parameters(request, form, name, scope):
    rows = NotificationParameter.objects.select_for_update()
    fallback = "по виду" if "strain_id" in scope else "по умолчанию"
    changes = []
    for key, value in form.cleaned_data.items():
        if form.add_prefix(key) not in form.data:
            continue
        if value is None:
            parameter = rows.filter(key=key, **scope).first()
            previous = parameter.value if parameter else None
            if parameter:
                parameter.delete()
        else:
            parameter, created = rows.get_or_create(key=key, defaults={"value": value}, **scope)
            previous = None if created else parameter.value
            if not created and previous != value:
                parameter.value = value
                parameter.save(update_fields=["value"])
        if previous != value:
            before = display_value(key, previous) if previous is not None else fallback
            after = display_value(key, value) if value is not None else fallback
            changes.append(f"{Parameter(key).label} – {before} → {after}.")
    if changes:
        record(request, "Оповещения", f"Параметры для «{name}». " + " ".join(changes))


@admin_required
@transaction.atomic
def strain_create(request):
    initial = {"species": request.GET.get("species")} if request.GET.get("species") in Species.values else {}
    form = StrainForm(request.POST or None, initial=initial)
    if request.method == "POST" and form.is_valid():
        strain = form.save()
        traits = ", ".join(map(str, strain.traits()))
        details = f" Признаки – {traits}." if traits else ""
        if strain.breeding_restricted:
            lines = ", ".join(map(str, strain.breeding_lines.all())) or "нет"
            details += f" Другие линии для скрещивания – {lines}."
        if strain.cage_capacity is not None:
            details += f" Вместимость клетки – {strain.cage_capacity}."
        record(request, "Справочник", f"Линия {strain} ({strain.get_species_display().lower()}) добавлена.{details}")
        messages.success(request, f"Линия {strain} добавлена.")
        return redirect("dictionaries")
    return render(request, "vivarium/strain_form.html", {"form": form, "strain": None, **nav_context()})


@admin_required
@transaction.atomic
def strain_edit(request, pk):
    strains = Strain.objects.select_for_update() if request.method == "POST" else Strain.objects.all()
    strain = get_object_or_404(strains, pk=pk)
    form = StrainForm(request.POST or None, instance=strain)
    if request.method == "POST" and form.is_valid():
        changes = history.describe_changes(form)
        old = form.initial["name"]
        strain = form.save()
        if changes:
            record(request, "Справочник", f"Линия {old}: {changes}.")
        messages.success(request, f"Линия {strain} сохранена.")
        return redirect("dictionaries")
    count = strain.animals.count()
    return render(request, "vivarium/strain_form.html", {"form": form, "strain": strain, "count": count, **nav_context()})


@admin_required
@require_POST
@transaction.atomic
def strain_delete(request, pk):
    strain = get_object_or_404(Strain.objects.select_for_update(), pk=pk)
    if strain.animals.exists():
        messages.error(request, f"У линии {strain} есть животные, её нельзя удалить.")
        return redirect("strain_edit", pk)
    record(request, "Справочник", f"Линия {strain} ({strain.get_species_display().lower()}) удалена.")
    strain.delete()
    messages.success(request, f"Линия {strain} удалена.")
    return redirect("dictionaries")


# --- эксперименты ----------------------------------------------------------------------


def experiment_stats(experiment):
    """Сколько животных в эксперименте сейчас, сколько выведено, в каких клетках и группах, ближайшее выведение."""
    animals = list(experiment.animals.all())
    alive = [a for a in animals if a.status == Animal.Status.ALIVE]
    return {
        "next_cull": min((a.cull_date for a in alive if a.cull_date), default=None),
        "e": experiment,
        "alive": sum(a.count for a in alive),
        "archived": sum(a.count for a in animals if a.status == Animal.Status.ARCHIVED),
        "cages": sorted({a.cage.label for a in alive if a.cage}),
        "groups": sorted({a.exp_group for a in alive if a.exp_group}),
    }


def journal_form():
    form = NoteForm()
    form.fields["text"].widget.attrs["placeholder"] = "Что сделали или заметили"
    return form


def experiment_list(request):
    experiments = Experiment.objects.prefetch_related("animals__cage")
    rows = [experiment_stats(e) for e in experiments]
    alive = Animal.objects.filter(status=Animal.Status.ALIVE)
    return render(request, "vivarium/experiment_list.html", {
        "current": [r for r in rows if not r["e"].finished],
        "finished": sorted((r for r in rows if r["e"].finished), key=lambda r: r["e"].end_date, reverse=True),
        "in_experiments": alive.filter(experiment__isnull=False).aggregate(n=models.Sum("count"))["n"] or 0,
        "on_line": alive.filter(experiment__isnull=True).aggregate(n=models.Sum("count"))["n"] or 0,
        **nav_context(),
    })


def experiment_detail(request, pk):
    experiment = get_object_or_404(Experiment, pk=pk)
    animals = experiment.animals.select_related("cage", "strain__trait_1", "strain__trait_2").order_by("exp_group", "cage__label", "label")
    groups = defaultdict(list)
    for a in animals:
        if a.status == Animal.Status.ALIVE:
            groups[a.exp_group].append(a)
    return render(request, "vivarium/experiment_detail.html", {
        "experiment": experiment,
        "transfer_plans": experiment.transfer_plans.select_related("animal", "animal__cage"),
        "groups": [
            {
                "name": name,
                "animals": members,
                "total": sum(a.count for a in members),
                "cages": sorted({a.cage.label for a in members if a.cage}),
                "cull_dates": sorted({a.cull_date for a in members if a.cull_date}),
                "unplanned": any(a.cull_date is None for a in members),
                "plan_form": GroupPlanForm(initial={
                    "group": name,
                    "snapshot": GroupPlanForm.signature(experiment, name, members),
                    "cull_date": members[0].cull_date if len({a.cull_date for a in members}) == 1 else None,
                }),
            }
            for name, members in groups.items()
        ],
        "alive": sum(a.count for members in groups.values() for a in members),
        "archived": [a for a in animals.order_by("-death_date", "label") if a.status == Animal.Status.ARCHIVED],
        "notes": experiment.notes.all(),
        "note_form": journal_form(),
        "events": history.for_experiment(experiment)[:HISTORY_ON_CARD],
        **nav_context(),
    })


@editor_required
def experiment_create(request):
    form = ExperimentForm(request.POST or None, initial={"start_date": date.today(), "leader": display_name(request.user)})
    if request.method == "POST" and form.is_valid():
        experiment = form.save()
        record(request, "Эксперимент", f"Эксперимент {experiment} добавлен.", experiments=[experiment])
        messages.success(request, f"Эксперимент {experiment} добавлен. Теперь в него можно взять животных.")
        return redirect(experiment)
    return render(request, "vivarium/experiment_form.html", {"form": form, "experiment": None, **nav_context()})


@editor_required
@transaction.atomic
def experiment_edit(request, pk):
    experiments = Experiment.objects.select_for_update() if request.method == "POST" else Experiment.objects.all()
    experiment = get_object_or_404(experiments, pk=pk)
    form = ExperimentForm(request.POST or None, instance=experiment)
    if request.method == "POST" and form.is_valid():
        changes = history.describe_changes(form)
        old = form.initial["name"]
        experiment = form.save()
        if changes:
            record(request, "Эксперимент", f"Эксперимент {old}: {changes}.", experiments=[experiment])
        messages.success(request, f"Эксперимент {experiment} сохранён.")
        return redirect(experiment)
    experiment = Experiment.objects.get(pk=pk)
    return render(request, "vivarium/experiment_form.html", {
        "form": form, "experiment": experiment, "has_animals": experiment.animals.exists(), **nav_context(),
    })


@editor_required
@require_POST
def experiment_delete(request, pk):
    """Удалить ошибочно заведённый эксперимент. Только без животных, в том числе выведенных."""
    experiment = get_object_or_404(Experiment, pk=pk)
    if experiment.animals.exists():
        messages.error(
            request,
            f"В эксперименте {experiment} есть животные, его нельзя удалить. "
            "Чтобы убрать его из текущих, укажите дату окончания.",
        )
        return redirect("experiment_edit", pk)
    record(request, "Эксперимент", f"Эксперимент {experiment} удалён.")
    experiment.delete()
    messages.success(request, f"Эксперимент {experiment} удалён.")
    return redirect("experiment_list")


@editor_required
@transaction.atomic
def experiment_add_transfer(request, pk):
    experiments = Experiment.objects.filter(end_date__isnull=True)
    if request.method == "POST":
        experiments = experiments.select_for_update()
    experiment = get_object_or_404(experiments, pk=pk)
    form = TransferPlanForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        animal = get_object_or_404(
            Animal.objects.select_for_update(), pk=data["animal"].pk, status=Animal.Status.ALIVE, experiment__isnull=True,
        )
        plans = animal.transfer_plans.filter(experiment__end_date__isnull=True)
        planned = plans.aggregate(total=models.Sum("count"))["total"] or 0
        available = max(0, animal.count - planned)
        if plans.filter(experiment=experiment, planned_date=data["planned_date"]).exists():
            form.add_error("planned_date", "Для этой записи на эту дату уже есть план в этом эксперименте.")
        elif data["count"] > available:
            form.add_error("count", f"В записи {animal.count}, уже запланировано {planned}. Можно запланировать ещё {available}.")
        else:
            plan = TransferPlan.objects.create(
                experiment=experiment, animal=animal, count=data["count"], planned_date=data["planned_date"],
            )
            text = f"{experiment}: запланирован перевод {animal.label} ({plan.count} шт.) на {plan.planned_date:%d.%m.%Y}."
            record(request, "План перевода", text, animals=[animal], experiments=[experiment])
            messages.success(request, text)
            return redirect(experiment)
    return render(request, "vivarium/experiment_transfer_form.html", {
        "experiment": experiment, "form": form, **nav_context(),
    })


@editor_required
@require_POST
@transaction.atomic
def experiment_cancel_transfer(request, plan_pk):
    plan = get_object_or_404(TransferPlan.objects.select_for_update(), pk=plan_pk)
    experiment, animal = plan.experiment, plan.animal
    text = f"{experiment}: отменён перевод {animal.label} ({plan.count} шт.) на {plan.planned_date:%d.%m.%Y}."
    plan.delete()
    record(request, "План перевода", text, animals=[animal], experiments=[experiment])
    messages.success(request, text)
    return redirect(experiment)


@editor_required
@transaction.atomic
def animal_experiment(request, pk=None, plan_pk=None):
    """В эксперимент, другая группа или метка, обратно на линию. Часть записи отделяется в новую запись."""
    is_post = request.method == "POST"
    data = request.POST if is_post else None
    animals = Animal.objects.select_for_update() if is_post else Animal.objects.select_related("cage", "strain", "experiment")
    plan = None
    back_experiment = None
    creating_group = False
    if plan_pk is not None:
        plans = TransferPlan.objects.select_for_update() if is_post else TransferPlan.objects.all()
        plan = get_object_or_404(plans, pk=plan_pk)
        experiments = Experiment.objects.select_for_update() if is_post else Experiment.objects.all()
        plan.experiment = get_object_or_404(experiments, pk=plan.experiment_id)
        animal = plan.animal = get_object_or_404(animals, pk=plan.animal_id)
        if plan.experiment.finished or not plan.available_count:
            messages.error(request, "Перевод по этому плану сейчас недоступен.")
            return redirect(plan.experiment)
        form = TransferConfirmForm(data, plan=plan)
        back_experiment = plan.experiment
    else:
        initial = {}
        raw = request.GET.get("experiment", "")
        creating_group = request.GET.get("new_group") == "1"
        experiments = Experiment.objects.filter(end_date__isnull=True)
        if creating_group and is_post:
            experiments = experiments.select_for_update()
        experiment = experiments.filter(pk=raw).first() if raw.isdigit() else None
        animal = get_object_or_404(animals, pk=pk, status=Animal.Status.ALIVE)
        if creating_group and (experiment is None or animal.experiment_id not in (None, experiment.pk)):
            messages.error(request, "Создать группу с этой записью сейчас нельзя.")
            return redirect(experiment or animal)
        if experiment:
            initial["experiment"] = experiment.pk
            if creating_group:
                initial["exp_group"] = ""
            else:
                group = selected_experiment_group(experiment, request.GET.get("group", ""))
                if group:
                    initial["exp_group"] = group
        if request.GET.get("from") == "experiment":
            back_experiment = animal.experiment
        else:
            back_experiment = experiment
        form = AnimalExperimentForm(data, animal=animal, initial=initial, creating_group=creating_group)
    if is_post and form.is_valid():
        d = form.cleaned_data
        fields = ["experiment", "exp_group", "ear_mark", "experiment_date", "cull_date"]
        if all(getattr(animal, f) == d[f] for f in fields):
            messages.info(request, f"{animal}: ничего не изменилось.")
            return redirect(animal.experiment or animal)
        before, old_experiment = animal.experiment_display() or "на линии", animal.experiment
        old_mark, old_cull = animal.ear_mark, animal.cull_date
        part = split(animal, d["count"])
        for f in fields:
            setattr(part, f, d[f])
        part.save(update_fields=fields)
        after = part.experiment_display() or "на линии"
        text = f"{part}: {before} → {after}" if before != after else f"{part}, {after}"
        if part.ear_mark != old_mark:
            text += f"; ушная метка: {part.ear_mark or 'нет'}"
        if part.cull_date != old_cull:
            text += f"; вывести по плану: {f'{part.cull_date:%d.%m.%Y}' if part.cull_date else 'без даты'}"
        if plan:
            text += f"; по плану на {plan.planned_date:%d.%m.%Y}"
            plan.count -= part.count
            if plan.count:
                plan.save(update_fields=["count"])
                text += f", осталось {plan.count}"
            else:
                plan.delete()
        record(request, "Эксперимент", text + ".", animals=[part, animal], experiments=[old_experiment])
        messages.success(request, text + ".")
        return redirect(part.experiment or old_experiment or part)
    return render(request, "vivarium/animal_experiment.html", {
        "animal": animal, "plan": plan, "form": form, "creating_group": creating_group,
        "groups": group_suggestions() if not creating_group else (), "back_experiment": back_experiment,
        "marks": ear_mark_suggestions(), **nav_context(),
    })


@editor_required
@require_POST
@transaction.atomic
def experiment_plan(request, pk):
    """Плановая дата выведения для всей группы: ставится всем её живым записям. Пустая дата снимает план."""
    experiment = get_object_or_404(Experiment, pk=pk)
    form = GroupPlanForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Дата не сохранена: " + "; ".join(e for errs in form.errors.values() for e in errs))
        return redirect(experiment)
    group, cull = form.cleaned_data["group"], form.cleaned_data["cull_date"]
    members = list(experiment.animals.select_for_update(of=("self",)).filter(
        status=Animal.Status.ALIVE, exp_group=group,
    ).select_related("cage"))
    if form.cleaned_data["snapshot"] != GroupPlanForm.signature(experiment, group, members):
        messages.error(request, "Состав группы или плановая дата изменились. Сверьте свежий список и сохраните дату ещё раз.")
        return redirect(experiment)
    for animal in members:
        if cull and animal.experiment_date and cull < animal.experiment_date:
            messages.error(request, f"Запись {animal.label} в эксперименте с {animal.experiment_date:%d.%m.%Y}. "
                                    "Выберите эту дату или более позднюю. Дата группы сохранена прежней.")
            return redirect(experiment)
    changed = [a for a in members if a.cull_date != cull]
    title = f"группа «{group}»" if group else "без группы"
    if not changed:
        messages.info(request, f"{experiment}, {title}: ничего не изменилось.")
        return redirect(experiment)
    for a in changed:
        a.cull_date = cull
        a.save(update_fields=["cull_date"])
    when = f"вывести по плану {cull:%d.%m.%Y}" if cull else "плановая дата снята"
    text = f"Эксперимент {experiment}, {title}: {when}."
    record(request, "Эксперимент", text, animals=changed, experiments=[experiment])
    messages.success(request, text)
    return redirect(experiment)


@editor_required
@transaction.atomic
def experiment_cull(request, pk):
    """Вывести из эксперимента группу целиком или выбранных животных: выбранные записи уходят в архив."""
    experiment = get_object_or_404(Experiment, pk=pk)
    group = request.GET.get("group")
    form = ExperimentCullForm(request.POST or None, experiment=experiment, group=group)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        chosen = list(d["animals"])
        for a in chosen:
            a.status = Animal.Status.ARCHIVED
            a.death_date = d["death_date"]
            a.death_cause = Animal.Cause.EXPERIMENT
            a.death_note = d["death_note"]
            a.save(update_fields=["status", "death_date", "death_cause", "death_note"])
        total = sum(a.count for a in chosen)
        who = "; ".join(str(a) + (f" ({a.exp_group})" if a.exp_group and group is None else "") for a in chosen)
        what = f"группа «{group}»" if group else "без группы" if group == "" else "выбранные животные"
        note = f" {d['death_note']}." if d["death_note"] else ""
        text = f"Эксперимент {experiment}, {what}: выведено {total}, {d['death_date']:%d.%m.%Y}: {who}.{note}"
        record(request, "Выведение", text, animals=chosen, experiments=[experiment])
        messages.success(request, f"Выведено {total}. Записи перенесены в архив.")
        return redirect(experiment)
    return render(request, "vivarium/experiment_cull.html", {
        "experiment": experiment, "group": group, "form": form, **nav_context(),
    })
