"""Source registry — the seam that makes source choice a config change (§4).

DVI-002..DVI-006 each `@register` an adapter factory; the CLI and factor configs then
refer to sources by slug. Swapping the free EDGAR source for a paid accelerant means
naming a different slug, not touching the engine.
"""

from __future__ import annotations

from collections.abc import Callable

from disruption_index.ingest.base import Adapter

AdapterFactory = Callable[..., Adapter]

_REGISTRY: dict[str, AdapterFactory] = {}


def register(slug: str) -> Callable[[AdapterFactory], AdapterFactory]:
    def decorate(factory: AdapterFactory) -> AdapterFactory:
        if slug in _REGISTRY:
            raise KeyError(f"adapter slug already registered: {slug}")
        _REGISTRY[slug] = factory
        return factory

    return decorate


def create(slug: str, **kwargs: object) -> Adapter:
    try:
        factory = _REGISTRY[slug]
    except KeyError:
        raise KeyError(
            f"unknown source {slug!r}; known: {', '.join(available()) or '(none)'}"
        ) from None
    return factory(**kwargs)


def available() -> list[str]:
    return sorted(_REGISTRY)
