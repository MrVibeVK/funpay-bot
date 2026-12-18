from app.commands import ParsedCommand, parse_command


def test_human_command_variants() -> None:
    assert parse_command("/человек") == ParsedCommand("human")
    assert parse_command("!человек") == ParsedCommand("human")
    assert parse_command("ЧЕЛОВЕК") == ParsedCommand("human")
    assert parse_command("/человек, пожалуйста") == ParsedCommand("human", "пожалуйста")


def test_human_word_inside_sentence_is_not_command() -> None:
    assert parse_command("человек, сколько стоит ресурспак?") is None
    assert parse_command("Привет, человек") is None


def test_tz_command_variants() -> None:
    assert parse_command("/ТЗ") == ParsedCommand("tz", "")
    assert parse_command("/тз: нужен пак 16x") == ParsedCommand("tz", "нужен пак 16x")
    assert parse_command("!tz\nверсия 1.21.4, стиль PvP") == ParsedCommand(
        "tz", "версия 1.21.4, стиль PvP"
    )
    assert parse_command("тз") == ParsedCommand("tz", "")


def test_done_command_variants() -> None:
    assert parse_command("/готово") == ParsedCommand("done")
    assert parse_command("готово!") == ParsedCommand("done")
    assert parse_command("/done") == ParsedCommand("done")


def test_regular_messages() -> None:
    assert parse_command("Привет!") is None
    assert parse_command("") is None
    assert parse_command(None) is None
    assert parse_command("/start") is None
    assert parse_command("/тз_не_команда") is None
