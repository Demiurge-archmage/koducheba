"""Бизнес-логика приложения, вызываемая из представлений."""

from .runner import RunnerError, execute_in_runner

__all__ = ["RunnerError", "execute_in_runner"]
