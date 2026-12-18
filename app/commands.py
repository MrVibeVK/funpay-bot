"""Parsing of buyer commands typed into a FunPay chat."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

CommandName = Literal["human", "tz", "done"]

# `/тз`, `/ТЗ текст`, `!человек`, `тз` (отдельным сообщением) итд.
_SLASH_COMMAND = re.compile(
    r"^[/!]\s*(?P<cmd>человек|чел|тз|tz|готово|готов|done)\b(?P<rest>.*)$",
    re.IGNORECASE | re.DOTALL,
)
_BARE_COMMAND = re.compile(
    r"^(?P<cmd>человек|чел|тз|tz|готово|готов|done)\s*[.!]?$",
    re.IGNORECASE,
)

_ALIASES: dict[str, CommandName] = {
    "человек": "human",
    "чел": "human",
    "тз": "tz",
    "tz": "tz",
    "готово": "done",
    "готов": "done",
    "done": "done",
}


@dataclass(frozen=True, slots=True)
class ParsedCommand:
    name: CommandName
    payload: str = ""


def _clean_payload(rest: str) -> str:
    # After `/тз:` или `/человек,` разрешаем знак препинания перед текстом.
    return rest.lstrip(" \t\r\n:,.!—–-").strip()


def parse_command(text: str | None) -> ParsedCommand | None:
    """Return a buyer command if *text* is one, otherwise ``None``.

    Supported forms (case-insensitive):
      * ``/человек`` | ``!человек`` | ``человек`` — позвать продавца;
      * ``/ТЗ`` | ``/тз <текст>`` | ``тз`` — начать/продолжить отправку ТЗ;
      * ``/готово`` | ``готово`` — завершить отправку ТЗ.

    A bare word triggers a command only when it is the whole message, so
    ``человек, сколько стоит?`` остаётся обычным сообщением.
    """
    if not text:
        return None

    stripped = text.strip()
    match = _SLASH_COMMAND.match(stripped)
    if match:
        return ParsedCommand(_ALIASES[match.group("cmd").lower()], _clean_payload(match.group("rest")))

    match = _BARE_COMMAND.match(stripped)
    if match:
        return ParsedCommand(_ALIASES[match.group("cmd").lower()], "")

    return None
