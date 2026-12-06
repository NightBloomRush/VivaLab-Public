from contextvars import ContextVar

from .models import BreedingCagePrefix, Species


_request_prefixes = ContextVar("breeding_cage_prefixes", default=None)


def cache_for_read_request(get_response):
    def middleware(request):
        if request.method not in ("GET", "HEAD"):
            return get_response(request)
        token = _request_prefixes.set({})
        try:
            return get_response(request)
        finally:
            _request_prefixes.reset(token)
    return middleware


def breeding_prefix(species):
    prefixes = _request_prefixes.get()
    if prefixes is None:
        return BreedingCagePrefix.objects.filter(species=species).values_list("prefix", flat=True).first() or ""
    if not prefixes:
        prefixes.update(dict.fromkeys(Species.values, ""))
        prefixes.update(BreedingCagePrefix.objects.values_list("species", "prefix"))
    return prefixes.get(species, "")
