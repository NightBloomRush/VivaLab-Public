from dataclasses import dataclass
from decimal import Decimal

from .kinship import HIGH_INBREEDING_THRESHOLD
from .models import NotificationParameter


Parameter = NotificationParameter.Key


@dataclass(frozen=True)
class ParameterSpec:
    default: int
    unit: str = "дн."
    minimum: int = 0


PARAMETERS = {
    Parameter.AGE: ParameterSpec(18, "мес.", 1),
    Parameter.WEANING_DAY: ParameterSpec(28, minimum=1),
    Parameter.WEANING_NOTICE: ParameterSpec(4),
    Parameter.WEANING_AFTER: ParameterSpec(92),
    Parameter.SEPARATION_DAY: ParameterSpec(20, minimum=1),
    Parameter.SEPARATION_NOTICE: ParameterSpec(3),
    Parameter.NO_LITTER_DAY: ParameterSpec(60, minimum=1),
    Parameter.CULL_NOTICE: ParameterSpec(3),
    Parameter.INBREEDING: ParameterSpec(round(HIGH_INBREEDING_THRESHOLD * 10000), "%", 1),
}


@dataclass(frozen=True)
class NotificationSection:
    title: str
    description: str
    keys: tuple[Parameter, ...]


NOTIFICATION_SECTIONS = {
    "age": NotificationSection(
        "Возраст", "Оповещение появляется, когда животное достигает указанного возраста.", (Parameter.AGE,),
    ),
    "weaning": NotificationSection(
        "Рассадка помёта", "Срок считают от рождения. Эти же сроки используют для напоминания об указании пола.",
        (Parameter.WEANING_DAY, Parameter.WEANING_NOTICE, Parameter.WEANING_AFTER),
    ),
    "mating": NotificationSection(
        "После ссаживания", "Сроки считают от даты ссаживания. После записи помёта оба оповещения исчезают.",
        (Parameter.SEPARATION_DAY, Parameter.SEPARATION_NOTICE, Parameter.NO_LITTER_DAY),
    ),
    "cull": NotificationSection(
        "Плановое выведение", "Оповещение становится срочным в день, указанный в плане эксперимента.",
        (Parameter.CULL_NOTICE,),
    ),
    "inbreeding": NotificationSection(
        "Высокий инбридинг", "Оповещение появляется при достижении указанного процента у животного.",
        (Parameter.INBREEDING,),
    ),
}


def display_value(key, value):
    if key == Parameter.INBREEDING:
        percent = f"{Decimal(value) / 100:.2f}".rstrip("0").rstrip(".").replace(".", ",")
        return f"{percent} %"
    return f"{value} {PARAMETERS[key].unit}"


class NotificationThresholds:
    def __init__(self):
        self.values = {
            (key, species, strain_id): value
            for key, species, strain_id, value in NotificationParameter.objects.values_list("key", "species", "strain_id", "value")
        }

    def configured(self, key, *, species=None, strain_id=None):
        return self.values.get((key, species, strain_id))

    def for_species(self, key, species):
        return self.values.get((key, species, None), PARAMETERS[key].default)

    def for_strain(self, key, strain):
        return self.values.get((key, None, strain.pk), self.for_species(key, strain.species))
