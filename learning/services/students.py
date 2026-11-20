"""Поиск учеников для приглашения в группу."""

import unicodedata
from difflib import SequenceMatcher

from ..models import GroupInvitation, User


def normalize_student_search(value):
    """Нормализует поисковую строку с поддержкой Unicode и русской «ё»."""
    value = unicodedata.normalize("NFKC", value or "").casefold().replace("ё", "е")
    return " ".join(value.split())


def student_search_rank(query, query_parts, username, full_name, combined, user_id, numeric_id):
    """Возвращает приоритет совпадения; меньшее число означает более точный результат."""
    if numeric_id is not None and user_id == numeric_id:
        return 0
    if query == username or query == full_name:
        return 1
    if username.startswith(query) or full_name.startswith(query):
        return 2
    if query in username or query in full_name:
        return 3

    # Все слова запроса должны встретиться в имени/логине, порядок не важен.
    if query_parts and all(part in combined for part in query_parts):
        return 4

    # Допускаем небольшие опечатки только для достаточно длинных запросов.
    if numeric_id is None and len(query) >= 4:
        searchable_fields = [username, full_name]
        tokens = combined.split()
        best_ratio = max(
            [SequenceMatcher(None, query, field).ratio() for field in searchable_fields if field]
            + [SequenceMatcher(None, query, token).ratio() for token in tokens if token]
            + [0.0]
        )
        if best_ratio >= 0.78:
            return 5
    return None


def search_students_for_group(group, query, limit=30):
    """Возвращает ранжированных учеников, ещё не состоящих в указанной группе."""
    normalized_query = normalize_student_search(query)
    if not normalized_query:
        return []

    query_parts = normalized_query.split()
    existing_student_ids = set(group.students.values_list("pk", flat=True))
    existing_student_ids.update(GroupInvitation.objects.filter(group=group, status=GroupInvitation.STATUS_PENDING).values_list("student_id", flat=True))
    candidates = User.objects.filter(is_teacher=False, is_teacher_coordinator=False, is_superuser=False, is_active=True).only(
        "id", "username", "full_name"
    )
    numeric_id = int(normalized_query) if normalized_query.isdecimal() else None
    ranked_results = []

    # casefold() обрабатывает кириллицу корректно независимо от СУБД.
    for candidate in candidates.iterator():
        if candidate.pk in existing_student_ids:
            continue
        username = normalize_student_search(candidate.username)
        full_name = normalize_student_search(candidate.full_name)
        combined = f"{full_name} {username}".strip()
        rank = student_search_rank(
            normalized_query, query_parts, username, full_name,
            combined, candidate.pk, numeric_id,
        )
        if rank is not None:
            ranked_results.append((rank, full_name, username, candidate))

    ranked_results.sort(key=lambda item: (item[0], item[1], item[2], item[3].pk))
    return [item[3] for item in ranked_results[:limit]]
