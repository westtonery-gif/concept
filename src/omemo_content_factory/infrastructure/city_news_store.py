"""SQLite checkpoint for the synthetic pilot only. Existing Run behavior is untouched."""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from omemo_content_factory.application.city_news import (
    NewsScript,
    PlanError,
    RevokedSourceError,
    decode_news,
)

_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,62}-[0-9a-f]{24}")


@dataclass
class PilotRun:
    script: NewsScript
    state: dict[str, object]
    superseded_by: str | None


class PilotStore:
    """One local writer at a time; media checkpoints live beyond a failed transaction."""

    def __init__(self, path: Path) -> None:
        self.root = path.resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.db = self.root / "pilot.sqlite3"
        with closing(self.connect()) as conn, conn:
            conn.execute(
                """CREATE TABLE IF NOT EXISTS city_news_pilot(
                    id TEXT PRIMARY KEY, city TEXT NOT NULL, story TEXT NOT NULL,
                    payload TEXT NOT NULL, state TEXT NOT NULL, superseded_by TEXT
                )"""
            )

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db, timeout=1)
        conn.row_factory = sqlite3.Row
        return conn

    def plan(self, script: NewsScript) -> bool:
        with closing(self.connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            result = conn.execute(
                "INSERT OR IGNORE INTO city_news_pilot VALUES (?, ?, ?, ?, '{}', NULL)",
                (script.run_id, script.city.id, script.story_key, script.canonical()),
            )
            if result.rowcount:
                conn.execute(
                    """UPDATE city_news_pilot SET superseded_by = ?
                    WHERE city = ? AND story = ? AND id != ? AND superseded_by IS NULL""",
                    (script.run_id, script.city.id, script.story_key, script.run_id),
                )
            return bool(result.rowcount)

    def history(self, run_id: str) -> PilotRun:
        with closing(self.connect()) as conn:
            return self._get(conn, run_id)

    @contextmanager
    def edit(self, run_id: str) -> Iterator[PilotRun]:
        with closing(self.connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            record = self._get(conn, run_id)
            if record.superseded_by:
                raise PlanError(f"Есть новая редакция: {record.superseded_by}.")
            if record.state.get("invalidated"):
                raise PlanError("Этот выпуск просрочен или отозван. Нужна новая редакция.")
            yield record
            conn.execute(
                "UPDATE city_news_pilot SET state = ? WHERE id = ?",
                (json.dumps(record.state, ensure_ascii=False), run_id),
            )

    def invalidate(self, run_id: str, reason: str) -> None:
        with self.edit(run_id) as record:
            record.state["invalidated"] = reason

    def revoke(self, notice: RevokedSourceError) -> tuple[str, ...]:
        # The operator imported this fixture explicitly; a matching ID alone is not proof.
        # Only the exact source snapshot in the active city/story can invalidate that issue.
        with closing(self.connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                """SELECT id FROM city_news_pilot
                WHERE city = ? AND story = ? AND superseded_by IS NULL""",
                (notice.script.city.id, notice.script.story_key),
            ).fetchone()
            if row is None:
                return ()
            record = self._get(conn, row["id"])
            matched = {source.id for source in notice.sources if source in record.script.sources}
            if not matched:
                return ()
            record.state["invalidated"] = "revoked"
            record.state["revoked_sources"] = sorted(matched)
            conn.execute(
                "UPDATE city_news_pilot SET state = ? WHERE id = ?",
                (json.dumps(record.state, ensure_ascii=False), row["id"]),
            )
            return tuple(sorted(matched))

    @staticmethod
    def _get(conn: sqlite3.Connection, run_id: str) -> PilotRun:
        if not _ID.fullmatch(run_id):
            raise PlanError("Неверный ID прогона.")
        row = conn.execute("SELECT * FROM city_news_pilot WHERE id = ?", (run_id,)).fetchone()
        if row is None:
            raise PlanError("Прогон не найден.")
        script = decode_news(json.loads(row["payload"]))
        if script.run_id != run_id:
            raise PlanError("Снимок входных данных не совпадает с ID прогона.")
        state = cast(dict[str, object], json.loads(row["state"]))
        return PilotRun(script, state, cast(str | None, row["superseded_by"]))
