"""Small helpers for refreshing translated Qt text in place."""

from __future__ import annotations

from collections.abc import Callable


class TranslationBindings:
    """Keep source-aware text updaters for a long-lived widget or item.

    Callers register a setter and a callable that resolves the current text.
    Rebinding does not snapshot translated output, so changing the active
    translator only requires calling :meth:`refresh` once.
    """

    def __init__(self) -> None:
        self._updaters: list[Callable[[], object]] = []

    def bind(
        self,
        setter: Callable[[str], object],
        render: Callable[[], str],
    ) -> None:
        """Set *setter* now and repeat it whenever translations change."""

        def update() -> None:
            setter(render())

        self._updaters.append(update)
        update()

    def refresh(self) -> None:
        for update in tuple(self._updaters):
            update()

    def clear(self) -> None:
        """Release bound Qt objects before their owner is destroyed."""
        self._updaters.clear()
