import aiosqlite

from config import DATABASE_PATH

DB_PATH = str(DATABASE_PATH)

CREATE_POSTS = """
CREATE TABLE IF NOT EXISTS posts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    message_id INTEGER NOT NULL,
    text TEXT,
    created_at TEXT,
    analyzed INTEGER DEFAULT 0,
    processing_status TEXT NOT NULL DEFAULT 'pending'
        CHECK(processing_status IN ('pending', 'processing', 'analyzed', 'error', 'outdated')),
    processing_started_at TEXT,
    processing_finished_at TEXT,
    last_error_id INTEGER,
    UNIQUE(source, message_id)
);
"""

CREATE_ERRORS = """
CREATE TABLE IF NOT EXISTS errors (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    component TEXT NOT NULL,
    post_id INTEGER,
    source TEXT,
    error_type TEXT NOT NULL,
    http_status INTEGER,
    safe_response_body TEXT,
    message TEXT,
    payload_size INTEGER,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    resolved_at TEXT,
    resolution TEXT
);
"""

CREATE_ANALYSES = """
CREATE TABLE IF NOT EXISTS analyses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    post_id INTEGER NOT NULL,
    verdict TEXT NOT NULL,
    score REAL NOT NULL,
    angle TEXT,
    urgency TEXT,
    reason TEXT,
    is_duplicate INTEGER DEFAULT 0,
    duplicate_hint TEXT,
    is_foreign INTEGER DEFAULT 0,
    wow_factor REAL DEFAULT 0,
    editor_notes TEXT,
    decision_path TEXT,
    needs_web_check INTEGER DEFAULT 0,
    why_not_top TEXT,
    summary TEXT,
    key_point TEXT,
    confidence INTEGER,
    news_strength INTEGER,
    absurdity INTEGER,
    field_significance INTEGER,
    prompt_version TEXT,
    model_name TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
"""

CREATE_SCRIPTS = """
CREATE TABLE IF NOT EXISTS scripts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    post_id INTEGER NOT NULL,
    hook_1 TEXT,
    hook_2 TEXT,
    hook_3 TEXT,
    draft_script TEXT,
    risk TEXT,
    why_it_fits TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
"""

CREATE_NOTIFICATIONS = """
CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    post_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    sent_at TEXT DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(post_id, kind)
);
"""

CREATE_FEEDBACK = """
CREATE TABLE IF NOT EXISTS feedback (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    post_id INTEGER NOT NULL,
    action TEXT NOT NULL,
    reason TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
"""

CREATE_TOPIC_CLUSTERS = """
CREATE TABLE IF NOT EXISTS topic_clusters (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cluster_key TEXT NOT NULL UNIQUE,
    title TEXT,
    status TEXT DEFAULT 'new',
    first_seen_at TEXT DEFAULT CURRENT_TIMESTAMP,
    last_seen_at TEXT DEFAULT CURRENT_TIMESTAMP,
    best_post_id INTEGER,
    best_score REAL DEFAULT 0
);
"""

CREATE_POST_CLUSTER_LINKS = """
CREATE TABLE IF NOT EXISTS post_cluster_links (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    post_id INTEGER NOT NULL,
    cluster_id INTEGER NOT NULL,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(post_id, cluster_id)
);
"""

CREATE_COMPONENT_STATE = """
CREATE TABLE IF NOT EXISTS component_state (
    component TEXT PRIMARY KEY,
    last_seen_at TEXT,
    last_success_at TEXT,
    current_action TEXT,
    last_error_id INTEGER,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);
"""

CREATE_RUNTIME_SETTINGS = """
CREATE TABLE IF NOT EXISTS runtime_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);
"""

CREATE_SOURCE_LABELS = """
CREATE TABLE IF NOT EXISTS source_labels (
    source TEXT PRIMARY KEY,
    label TEXT NOT NULL,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);
"""


async def open_db():
    __import__("pathlib").Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    db = await aiosqlite.connect(DB_PATH, timeout=30)
    await db.execute("PRAGMA journal_mode=WAL;")
    await db.execute("PRAGMA busy_timeout = 30000;")
    await db.execute("PRAGMA synchronous = NORMAL;")
    return db


async def touch_component(component: str, action: str, *, success: bool = False):
    db = await open_db()
    try:
        await db.execute(
            """
            INSERT INTO component_state (
                component, last_seen_at, last_success_at, current_action, updated_at
            ) VALUES (?, CURRENT_TIMESTAMP, CASE WHEN ? THEN CURRENT_TIMESTAMP END, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(component) DO UPDATE SET
                last_seen_at = CURRENT_TIMESTAMP,
                last_success_at = CASE
                    WHEN excluded.last_success_at IS NOT NULL THEN CURRENT_TIMESTAMP
                    ELSE component_state.last_success_at
                END,
                current_action = excluded.current_action,
                updated_at = CURRENT_TIMESTAMP
            """,
            (component, 1 if success else 0, action),
        )
        await db.commit()
    finally:
        await db.close()


async def is_worker_paused() -> bool:
    db = await open_db()
    try:
        cursor = await db.execute(
            "SELECT value FROM runtime_settings WHERE key = 'worker_paused'"
        )
        row = await cursor.fetchone()
        return bool(row and row[0] == "1")
    finally:
        await db.close()


async def set_worker_paused(paused: bool):
    db = await open_db()
    try:
        await db.execute(
            """
            INSERT INTO runtime_settings (key, value, updated_at)
            VALUES ('worker_paused', ?, CURRENT_TIMESTAMP)
            ON CONFLICT(key) DO UPDATE SET
                value = excluded.value,
                updated_at = CURRENT_TIMESTAMP
            """,
            ("1" if paused else "0",),
        )
        await db.commit()
    finally:
        await db.close()


async def remember_source_label(source: str, label: str):
    if not source or not label:
        return
    db = await open_db()
    try:
        await db.execute(
            """
            INSERT INTO source_labels (source, label, updated_at)
            VALUES (?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(source) DO UPDATE SET
                label = excluded.label,
                updated_at = CURRENT_TIMESTAMP
            """,
            (source, label),
        )
        await db.commit()
    finally:
        await db.close()


async def ensure_posts_supports_outdated(db):
    cursor = await db.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'posts'"
    )
    row = await cursor.fetchone()
    if not row or "outdated" in (row[0] or "").lower():
        return

    await db.execute("ALTER TABLE posts RENAME TO posts_without_outdated")
    await db.execute(CREATE_POSTS)
    await db.execute("""
        INSERT INTO posts (
            id, source, message_id, text, created_at, analyzed,
            processing_status, processing_started_at, processing_finished_at,
            last_error_id
        )
        SELECT
            id, source, message_id, text, created_at, analyzed,
            processing_status, processing_started_at, processing_finished_at,
            last_error_id
        FROM posts_without_outdated
        """)
    await db.execute("DROP TABLE posts_without_outdated")


async def init_db():
    db = await open_db()
    try:
        await db.execute(CREATE_POSTS)
        cursor = await db.execute("PRAGMA table_info(posts)")
        post_columns = {row[1] for row in await cursor.fetchall()}
        migrations = {
            "processing_status": "TEXT NOT NULL DEFAULT 'pending'",
            "processing_started_at": "TEXT",
            "processing_finished_at": "TEXT",
            "last_error_id": "INTEGER",
        }
        for column, definition in migrations.items():
            if column not in post_columns:
                await db.execute(f"ALTER TABLE posts ADD COLUMN {column} {definition}")
        await ensure_posts_supports_outdated(db)

        await db.execute(CREATE_ERRORS)
        await db.execute(CREATE_ANALYSES)
        cursor = await db.execute("PRAGMA table_info(analyses)")
        analysis_columns = {row[1] for row in await cursor.fetchall()}
        analysis_migrations = {
            "summary": "TEXT",
            "key_point": "TEXT",
            "confidence": "INTEGER",
            "news_strength": "INTEGER",
            "absurdity": "INTEGER",
            "field_significance": "INTEGER",
            "prompt_version": "TEXT",
            "model_name": "TEXT",
        }
        for column, definition in analysis_migrations.items():
            if column not in analysis_columns:
                await db.execute(
                    f"ALTER TABLE analyses ADD COLUMN {column} {definition}"
                )
        await db.execute(CREATE_SCRIPTS)
        await db.execute(CREATE_NOTIFICATIONS)
        await db.execute(CREATE_FEEDBACK)
        await db.execute(CREATE_TOPIC_CLUSTERS)
        await db.execute(CREATE_POST_CLUSTER_LINKS)
        await db.execute(CREATE_COMPONENT_STATE)
        await db.execute(CREATE_RUNTIME_SETTINGS)
        await db.execute(CREATE_SOURCE_LABELS)
        await db.execute(
            "INSERT OR IGNORE INTO runtime_settings (key, value) VALUES ('worker_paused', '1')"
        )
        await db.execute("""
            UPDATE posts
            SET processing_status = CASE WHEN analyzed = 1 THEN 'analyzed' ELSE 'pending' END,
                processing_finished_at = CASE
                    WHEN analyzed = 1 THEN COALESCE(processing_finished_at, created_at)
                    ELSE processing_finished_at
                END
            WHERE processing_status IS NULL
               OR processing_status NOT IN ('pending', 'processing', 'analyzed', 'error', 'outdated')
               OR (analyzed = 1 AND processing_status != 'analyzed')
            """)
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_posts_processing_queue "
            "ON posts(processing_status, analyzed, id)"
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_errors_resolved_at ON errors(resolved_at)"
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_errors_created_at ON errors(created_at)"
        )
        await db.commit()
    finally:
        await db.close()
