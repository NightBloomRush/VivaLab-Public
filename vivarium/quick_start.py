from django.shortcuts import redirect
from django.urls import reverse


STEPS = (
    (
        "cage_list", "#cage-search", "Найдите клетку",
        "Введите номер клетки в поле поиска. Список обновится сразу.",
    ),
    (
        "cage_list", "[data-move-link]", "Переместите животное",
        "Перетащите животное за значок с точками или нажмите на него, чтобы выбрать клетку. Прочитайте предупреждение перед подтверждением переноса.",
    ),
    (
        "alert_list", "[data-tour-alert]", "Посмотрите оповещения",
        "Срочные оповещения идут первыми. При высоком инбридинге откройте карточку и раскройте «Родство родителей». После отсадки «Пол не указан» напоминает записать пол детёнышей. На карточке клетки или животного можно поставить своё оповещение и выбрать его цвета.",
    ),
    (
        "disksync:status", "#edit-lock", "Разберитесь с правкой",
        "При подключённом Диске общую базу редактирует один сотрудник. После работы нажмите «Закончить правку».",
    ),
    (
        "animal_list", "[data-tour-animal]", "Откройте карточку животного",
        "Нажмите номер, чтобы открыть карточку животного. Через «Подобрать пару» можно проверить пару и увидеть ветви к общим предкам.",
    ),
    (
        "overview", "#overview-species", "Посмотрите виварий в одной таблице",
        "Выберите вкладку с нужным видом. Заголовок столбца меняет порядок записей. При прокрутке номера клеток и животных остаются на виду.",
    ),
)


def step_url(number):
    return f"{reverse(STEPS[number - 1][0])}?tour={number}"


def start(request):
    try:
        number = int(request.GET.get("step", 1))
    except ValueError:
        number = 1
    return redirect(step_url(min(max(number, 1), len(STEPS))))


def tour_context(request):
    raw = request.GET.get("tour")
    if raw is None or request.resolver_match is None:
        return {}
    try:
        number = int(raw)
    except ValueError:
        return {}
    if not 1 <= number <= len(STEPS):
        return {}
    view_name, target, title, description = STEPS[number - 1]
    if request.resolver_match.view_name != view_name:
        return {}
    query = request.GET.copy()
    query.pop("tour")
    close = reverse(view_name)
    if query:
        close += "?" + query.urlencode()
    return {"quick_tour": {
        "number": number, "total": len(STEPS), "target": target, "title": title, "description": description,
        "close": close,
        "previous": step_url(number - 1) if number > 1 else "",
        "next": step_url(number + 1) if number < len(STEPS) else "",
    }}
