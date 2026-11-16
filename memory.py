import re
from collections import Counter
import aiosqlite
from db import open_db

STOPWORDS = {
    "и",
    "в",
    "на",
    "с",
    "что",
    "это",
    "как",
    "по",
    "к",
    "у",
    "из",
    "за",
    "the",
    "a",
    "an",
    "to",
    "of",
    "for",
    "is",
    "are",
    "он",
    "она",
    "они",
    "мы",
    "вы",
    "я",
    "ты",
    "или",
    "но",
    "а",
    "же",
    "ли",
    "от",
    "до",
    "под",
    "над",
    "после",
    "перед",
    "при",
    "про",
    "если",
    "уже",
    "еще",
    "ещё",
    "его",
    "ее",
    "её",
    "их",
    "мой",
    "твой",
    "наш",
    "ваш",
    "этот",
    "эта",
    "эти",
    "тот",
    "та",
    "те",
    "просто",
    "сегодня",
    "вчера",
    "завтра",
    "сейчас",
    "новый",
    "новая",
    "новые",
    "нового",
    "новом",
    "сообщили",
    "заявил",
    "заявила",
    "говорит",
    "говорят",
    "выложил",
    "выложила",
    "показал",
    "показала",
    "сделал",
    "сделала",
    "будет",
    "стало",
    "стали",
    "это",
    "теперь",
    "снова",
    "опять",
    "очень",
    "самый",
    "который",
    "которая",
    "которые",
    "свой",
    "своя",
    "свои",
    "можно",
    "нужно",
    "лишь",
    "только",
    "около",
}

EVENT_STEMS = {
    "отмен",
    "провер",
    "срок",
    "отказ",
    "ошиб",
    "выпуск",
    "огранич",
    "настрой",
    "добав",
    "измен",
    "обнов",
    "запуск",
    "перенос",
    "доступ",
}

WEAK_TOKENS = {
    "данные",
    "запись",
    "контент",
    "пример",
    "сообщение",
    "материал",
    "проект",
    "сервис",
}


def normalize_text(text: str) -> str:
    text = (text or "").lower().replace("ё", "е")
    text = re.sub(r"https?://\S+", " ", text)
    text = re.sub(r"t\.me/\S+", " ", text)
    text = re.sub(r"@\w+", " ", text)

    # Склейка частых смешанных штук типа "9 mice" -> "9mice"
    text = re.sub(r"\b(\d+)\s+([a-zа-я]+)\b", r"\1\2", text)

    text = re.sub(r"[^a-zA-Zа-яА-Я0-9\s]", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def normalize_token(token: str) -> str:
    token = token.strip().lower().replace("ё", "е")
    return token


def raw_tokens(text: str) -> list[str]:
    text = normalize_text(text)
    return [normalize_token(w) for w in text.split() if w.strip()]


def extract_tokens(text: str) -> list[str]:
    words = raw_tokens(text)

    filtered = [w for w in words if len(w) > 2 and w not in STOPWORDS]

    uniq = []
    seen = set()
    for word in filtered:
        if word not in seen:
            uniq.append(word)
            seen.add(word)

    return uniq


def is_event_token(token: str) -> bool:
    for stem in EVENT_STEMS:
        if stem in token:
            return True
    return False


def extract_event_tokens(text: str) -> list[str]:
    tokens = extract_tokens(text)
    result = []

    for token in tokens:
        if is_event_token(token):
            result.append(token)

    return result[:8]


def extract_entities(text: str) -> list[str]:
    tokens = raw_tokens(text)
    freq = Counter(tokens)

    strong = []
    for token, count in freq.items():
        if token in STOPWORDS:
            continue
        if len(token) < 3:
            continue
        if is_event_token(token):
            continue

        # Сильные признаки сущности
        has_digit = any(ch.isdigit() for ch in token)
        has_latin = bool(re.search(r"[a-z]", token))
        long_cyr = bool(re.fullmatch(r"[а-я0-9]+", token)) and len(token) >= 6

        if has_digit or has_latin or long_cyr:
            strong.append((token, count))

    # Чем реже "общесценическое" слово, тем лучше
    ranked = sorted(
        strong,
        key=lambda x: (
            1 if x[0] in WEAK_TOKENS else 0,
            0 if any(ch.isdigit() for ch in x[0]) else 1,
            0 if re.search(r"[a-z]", x[0]) else 1,
            -x[1],
            -len(x[0]),
            x[0],
        ),
    )

    result = []
    seen = set()
    for token, _ in ranked:
        if token not in seen:
            result.append(token)
            seen.add(token)

    return result[:8]


def build_cluster_key(text: str) -> str:
    entities = extract_entities(text)
    events = extract_event_tokens(text)
    tokens = extract_tokens(text)

    core = []

    for x in entities:
        if x not in core:
            core.append(x)

    for x in events:
        if x not in core:
            core.append(x)

    for x in tokens:
        if x not in core and x not in WEAK_TOKENS:
            core.append(x)

    if not core:
        return "unknown_topic"

    return "_".join(sorted(core[:8]))


def token_overlap_score(tokens_a: set[str], tokens_b: set[str]) -> float:
    if not tokens_a or not tokens_b:
        return 0.0

    inter = len(tokens_a & tokens_b)
    union = len(tokens_a | tokens_b)
    if union == 0:
        return 0.0

    jaccard = inter / union
    coverage = inter / min(len(tokens_a), len(tokens_b))
    return max(jaccard, coverage)


def should_merge(
    new_tokens: set[str],
    new_entities: set[str],
    new_events: set[str],
    cluster_tokens: set[str],
    cluster_entities: set[str],
    cluster_events: set[str],
) -> tuple[bool, float]:
    token_score = token_overlap_score(new_tokens, cluster_tokens)
    entity_score = token_overlap_score(new_entities, cluster_entities)
    event_score = token_overlap_score(new_events, cluster_events)

    token_inter = new_tokens & cluster_tokens
    entity_inter = new_entities & cluster_entities
    event_inter = new_events & cluster_events

    # Сильное совпадение по сущностям + хотя бы что-то по событию/токенам
    if len(entity_inter) >= 2 and (len(event_inter) >= 1 or len(token_inter) >= 3):
        return True, max(token_score, entity_score, event_score, 0.9)

    # Сущность одна, но контекст события тоже совпадает
    if len(entity_inter) >= 1 and len(event_inter) >= 2:
        return True, max(token_score, entity_score, event_score, 0.82)

    # Много совпавших токенов и нормальный overlap
    if len(token_inter) >= 5 and token_score >= 0.42:
        return True, max(token_score, entity_score, event_score, 0.76)

    if len(token_inter) >= 4 and token_score >= 0.55:
        return True, max(token_score, entity_score, event_score, 0.72)

    # Почти одинаковые сущности
    if entity_score >= 0.8 and len(entity_inter) >= 2:
        return True, max(token_score, entity_score, event_score, 0.88)

    return False, max(token_score, entity_score, event_score)


async def find_similar_cluster_id(db: aiosqlite.Connection, post_text: str):
    new_tokens = set(extract_tokens(post_text))
    new_entities = set(extract_entities(post_text))
    new_events = set(extract_event_tokens(post_text))

    if not new_tokens:
        return None

    cursor = await db.execute("""
        SELECT id, cluster_key, title
        FROM topic_clusters
        WHERE COALESCE(status, 'new') != 'done'
          AND last_seen_at >= datetime('now', '-72 hours')
        ORDER BY last_seen_at DESC
        LIMIT 400
        """)
    rows = await cursor.fetchall()

    best_cluster_id = None
    best_score = 0.0

    for cluster_id, cluster_key, title in rows:
        cluster_tokens = set(extract_tokens((cluster_key or "") + " " + (title or "")))
        cluster_entities = set(
            extract_entities((cluster_key or "") + " " + (title or ""))
        )
        cluster_events = set(
            extract_event_tokens((cluster_key or "") + " " + (title or ""))
        )

        ok, score = should_merge(
            new_tokens,
            new_entities,
            new_events,
            cluster_tokens,
            cluster_entities,
            cluster_events,
        )

        if ok and score > best_score:
            best_score = score
            best_cluster_id = cluster_id

    return best_cluster_id


async def attach_post_to_cluster_in_db(
    db: aiosqlite.Connection, post_id: int, post_text: str, score: float
):
    cluster_key = build_cluster_key(post_text)
    title = (post_text or "").strip()[:160]

    cursor = await db.execute(
        "SELECT id, best_score, best_post_id FROM topic_clusters WHERE cluster_key = ?",
        (cluster_key,),
    )
    row = await cursor.fetchone()

    if row:
        cluster_id, best_score, best_post_id = row
    else:
        cluster_id = await find_similar_cluster_id(db, post_text)
        if cluster_id is not None:
            cursor = await db.execute(
                "SELECT best_score, best_post_id FROM topic_clusters WHERE id = ?",
                (cluster_id,),
            )
            row2 = await cursor.fetchone()
            best_score, best_post_id = row2 if row2 else (0, None)
        else:
            best_score, best_post_id = 0, None

    if row or cluster_id is not None:
        if score > float(best_score or 0):
            await db.execute(
                """
                UPDATE topic_clusters
                SET last_seen_at = CURRENT_TIMESTAMP,
                    best_post_id = ?,
                    best_score = ?,
                    title = ?,
                    cluster_key = ?
                WHERE id = ?
                """,
                (post_id, score, title, cluster_key, cluster_id),
            )
        else:
            await db.execute(
                """
                UPDATE topic_clusters
                SET last_seen_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (cluster_id,),
            )
    else:
        await db.execute(
            """
            INSERT INTO topic_clusters (cluster_key, title, best_post_id, best_score)
            VALUES (?, ?, ?, ?)
            """,
            (cluster_key, title, post_id, score),
        )
        cursor = await db.execute(
            "SELECT id FROM topic_clusters WHERE cluster_key = ?",
            (cluster_key,),
        )
        cluster_id = (await cursor.fetchone())[0]

    await db.execute(
        """
        INSERT OR IGNORE INTO post_cluster_links (post_id, cluster_id)
        VALUES (?, ?)
        """,
        (post_id, cluster_id),
    )


async def attach_post_to_cluster(post_id: int, post_text: str, score: float):
    db = await open_db()
    try:
        await attach_post_to_cluster_in_db(db, post_id, post_text, score)
        await db.commit()
    finally:
        await db.close()


async def get_cluster_id_for_post(post_id: int):
    db = await open_db()
    try:
        cursor = await db.execute(
            """
            SELECT cluster_id
            FROM post_cluster_links
            WHERE post_id = ?
            LIMIT 1
            """,
            (post_id,),
        )
        row = await cursor.fetchone()
        return row[0] if row else None
    finally:
        await db.close()


async def mark_cluster_status_by_post(post_id: int, status: str):
    db = await open_db()
    try:
        cursor = await db.execute(
            """
            SELECT cluster_id
            FROM post_cluster_links
            WHERE post_id = ?
            LIMIT 1
            """,
            (post_id,),
        )
        row = await cursor.fetchone()

        if not row:
            return

        cluster_id = row[0]
        await db.execute(
            "UPDATE topic_clusters SET status = ?, last_seen_at = CURRENT_TIMESTAMP WHERE id = ?",
            (status, cluster_id),
        )
        await db.commit()
    finally:
        await db.close()


async def get_today_cluster_summary(limit: int = 20):
    db = await open_db()
    try:
        cursor = await db.execute(
            """
            SELECT
                tc.id,
                tc.cluster_key,
                tc.title,
                tc.status,
                tc.best_post_id,
                tc.best_score
            FROM topic_clusters tc
            ORDER BY tc.best_score DESC, tc.last_seen_at DESC
            LIMIT ?
            """,
            (limit,),
        )
        return await cursor.fetchall()
    finally:
        await db.close()


async def get_cluster_posts(post_id: int, limit: int = 10):
    db = await open_db()
    try:
        cursor = await db.execute(
            """
            SELECT cluster_id
            FROM post_cluster_links
            WHERE post_id = ?
            LIMIT 1
            """,
            (post_id,),
        )
        row = await cursor.fetchone()
        if not row:
            return []

        cluster_id = row[0]

        cursor = await db.execute(
            """
            SELECT
                p.id,
                p.text,
                a.score,
                a.urgency,
                a.angle,
                a.reason
            FROM post_cluster_links pcl
            JOIN posts p ON pcl.post_id = p.id
            LEFT JOIN analyses a ON p.id = a.post_id
            WHERE pcl.cluster_id = ?
            ORDER BY COALESCE(a.score, 0) DESC, p.id DESC
            LIMIT ?
            """,
            (cluster_id, limit),
        )
        return await cursor.fetchall()
    finally:
        await db.close()
