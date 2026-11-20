"""Поиск учеников для приглашения в группу.

Точные, префиксные, подстроковые и «все слова запроса» совпадения выполняются
фильтрами на уровне БД; нечёткое совпадение (опечатки) остаётся Python-проходом
и запускается только если точных результатов меньше лимита.
"""

import unicodedata
from difflib import SequenceMatcher

from django.db.models import Q
from django.db.models.functions import Lower

from ..models import GroupInvitation, User

FUZZY_MIN_QUERY_LENGTH = 4
FUZZY_MIN_RATIO = 0.78


def normalize_student_search(value):
    """Нормализует поисковую строку с поддержкой Unicode и русской «ё»."""
    value = unicodedata.normalize("NFKC", value or "").casefold().replace("ё", "е")
    return " ".join(value.split())


def _query_variants(normalized):
    """В базе «ё» может храниться и как е, и как ё — ищем оба варианта."""
    variants = {normalized}
    if "е" in normalized:
        variants.add(normalized.replace("е", "ё"))
    return variants


def _multi_field_filter(lookup, variants):
    condition = Q()
    for variant in variants:
        condition |= Q(**{f"username__{lookup}": variant}) | Q(**{f"full_name__{lookup}": variant})
    return condition


def search_students_for_group(group, query, limit=30):
    """Возвращает ранжированных учеников, ещё не состоящих в указанной группе."""
    normalized_query = normalize_student_search(query)
    if not normalized_query:
        return []

    query_parts = normalized_query.split()
    variants = _query_variants(normalized_query)
    numeric_id = int(normalized_query) if normalized_query.isdecimal() else None

    candidates = (
        User.objects.filter(
            is_teacher=False,
            is_teacher_coordinator=False,
            is_superuser=False,
            is_active=True,
        )
        .exclude(pk__in=group.students.values("pk"))
        .exclude(
            pk__in=GroupInvitation.objects.filter(
                group=group,
                status=GroupInvitation.STATUS_PENDING,
            ).values("student")
        )
    )

    ranked = []  # [(rank, user_dict)] в порядке выдачи
    seen = set()

    def take(rank, qs):
        qs = qs.order_by(Lower("full_name"), Lower("username"), "pk")
        for user in qs.values("pk", "username", "full_name")[: limit - len(ranked)]:
            if user["pk"] in seen:
                continue
            seen.add(user["pk"])
            ranked.append((rank, user))

    if numeric_id is not None:
        take(0, candidates.filter(pk=numeric_id))
    if len(ranked) < limit:
        take(1, candidates.filter(_multi_field_filter("iexact", variants)))
    if len(ranked) < limit:
        take(2, candidates.filter(_multi_field_filter("istartswith", variants)))
    if len(ranked) < limit:
        take(3, candidates.filter(_multi_field_filter("icontains", variants)))
    if len(ranked) < limit and query_parts:
        # Все слова запроса должны встретиться в имени или логине, порядок не важен.
        parts_condition = Q()
        for part in query_parts:
            parts_condition &= _multi_field_filter("icontains", _query_variants(part))
        take(4, candidates.filter(parts_condition))

    if len(ranked) < limit and numeric_id is None and len(normalized_query) >= FUZZY_MIN_QUERY_LENGTH:
        # Небольшие опечатки: допускаем их только для достаточно длинных запросов.
        fuzzy = []
        for pk, username, full_name in (
            candidates.exclude(pk__in=seen).values_list("pk", "username", "full_name").iterator()
        ):
            norm_username = normalize_student_search(username)
            norm_full_name = normalize_student_search(full_name)
            combined = f"{norm_full_name} {norm_username}".strip()
            best_ratio = max(
                [
                    SequenceMatcher(None, normalized_query, field).ratio()
                    for field in (norm_username, norm_full_name)
                    if field
                ]
                + [SequenceMatcher(None, normalized_query, token).ratio() for token in combined.split() if token]
                + [0.0]
            )
            if best_ratio >= FUZZY_MIN_RATIO:
                fuzzy.append((norm_full_name, norm_username, pk, username, full_name))
        fuzzy.sort()
        for _, _, pk, username, full_name in fuzzy:
            if len(ranked) >= limit:
                break
            seen.add(pk)
            ranked.append((5, {"pk": pk, "username": username, "full_name": full_name}))

    ordered_pks = [user["pk"] for _, user in ranked]
    users_by_pk = User.objects.in_bulk(ordered_pks)
    return [users_by_pk[pk] for pk in ordered_pks if pk in users_by_pk]
