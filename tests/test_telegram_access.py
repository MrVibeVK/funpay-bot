from types import SimpleNamespace

from app.telegram_bot import _ensure_owner_bound, _is_owner_candidate


def test_owner_binding_by_username(config, db) -> None:
    user = SimpleNamespace(id=42, username="owner")
    assert _is_owner_candidate(config, db, user) is True
    assert _ensure_owner_bound(config, db, user) is True
    assert db.get_owner_chat_id() == 42

    # Другой аккаунт с тем же username уже не пройдёт.
    other = SimpleNamespace(id=43, username="owner")
    assert _is_owner_candidate(config, db, other) is False


def test_stranger_is_rejected(config, db) -> None:
    stranger = SimpleNamespace(id=99, username="not_owner")
    assert _ensure_owner_bound(config, db, stranger) is False
    assert db.get_owner_chat_id() is None
