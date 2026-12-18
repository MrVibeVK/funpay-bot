"""Мелкие общие утилиты."""

from __future__ import annotations

from .texts import FUNPAY_CHAT_URL


def chat_link(chat_id: str | int) -> str:
    return FUNPAY_CHAT_URL.format(chat_id=chat_id)


def split_text(text: str, limit: int = 3900) -> list[str]:
    """Разбить длинный текст на части не длиннее limit символов."""
    text = text or ""
    if len(text) <= limit:
        return [text]
    parts: list[str] = []
    remaining = text
    while remaining:
        cut = remaining.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = limit
        part = remaining[:cut].rstrip()
        if part:
            parts.append(part)
        remaining = remaining[cut:].lstrip("\n")
    return parts or [""]


def split_for_funpay(text: str, max_len: int = 1900, max_lines: int = 18) -> list[str]:
    """Разбить текст под ограничения чата FunPay (2000 символов, 20 строк).

    Длинные строки режутся по словам; очень длинные «слова» (ссылки) не рвём —
    если такое слово не влезает, пусть FunPay вернёт понятную ошибку.
    """
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return []
    lines = text.split("\n")
    chunks: list[str] = []
    current: list[str] = []
    current_len = 0

    def flush() -> None:
        nonlocal current, current_len
        if current:
            chunks.append("\n".join(current))
            current = []
            current_len = 0

    for raw_line in lines:
        line = raw_line
        while len(line) > max_len:
            flush()
            # Ищем последний пробел в пределах лимита.
            cut = line.rfind(" ", 0, max_len)
            if cut < max_len // 2:
                cut = max_len
            chunks.append(line[:cut].rstrip())
            line = line[cut:].lstrip()
        extra_len = len(line) + (1 if current else 0)
        provisional_lines = len(current) + 1
        if current and (current_len + extra_len > max_len or provisional_lines > max_lines):
            flush()
        if line or not current:
            current.append(line)
            current_len += len(line) + (1 if len(current) > 1 else 0)
        else:
            current.append("")
            current_len += 1
    flush()
    return chunks


class _Missing(dict):
    def __missing__(self, key: str) -> str:  # noqa: D105
        return "{" + key + "}"


def render(template: str, **values: object) -> str:
    """Подставить значения в шаблон, не падая на неизвестных/лишних скобках."""
    if not template:
        return ""
    try:
        return template.format_map(_Missing(**{k: str(v) for k, v in values.items()}))
    except (KeyError, IndexError, ValueError):
        return template
