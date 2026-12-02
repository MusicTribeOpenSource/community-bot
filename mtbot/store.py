# SPDX-License-Identifier: Apache-2.0
"""State that must survive restarts: strikes, GitHub links, FAQ, questions for the team, answer votes, counters."""
import sqlite3
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS strikes (uid INTEGER, ts REAL, rule INTEGER);
CREATE TABLE IF NOT EXISTS links (uid INTEGER PRIMARY KEY, login TEXT, code TEXT, verified REAL);
CREATE TABLE IF NOT EXISTS faq (id INTEGER PRIMARY KEY, question TEXT, answer TEXT, ts REAL);
CREATE TABLE IF NOT EXISTS questions (id INTEGER PRIMARY KEY, uid INTEGER, channel_id INTEGER, msg_id INTEGER,
    question TEXT, ts REAL, team_msg_id INTEGER UNIQUE, answered REAL);
CREATE TABLE IF NOT EXISTS answers (msg_id INTEGER PRIMARY KEY, uid INTEGER, ts REAL, up INTEGER DEFAULT 0,
    down INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS counters (period TEXT, name TEXT, value INTEGER, PRIMARY KEY (period, name));
CREATE TABLE IF NOT EXISTS active (period TEXT, uid INTEGER, PRIMARY KEY (period, uid));
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"""


class Store:
    def __init__(self, path: str):
        self.db = sqlite3.connect(path, isolation_level=None)  # autocommit: every write lands at once
        self.db.executescript(SCHEMA)

    # strikes
    def add_strike(self, uid: int, rule: int, window_s: int) -> int:
        """Record a strike and return how many this member has within the window, this one included."""
        now = time.time()
        self.db.execute("DELETE FROM strikes WHERE ts < ?", (now - window_s,))
        self.db.execute("INSERT INTO strikes VALUES (?, ?, ?)", (uid, now, rule))
        return self.db.execute("SELECT COUNT(*) FROM strikes WHERE uid = ?", (uid,)).fetchone()[0]

    # GitHub links
    def start_link(self, uid: int, login: str, code: str):
        self.db.execute("INSERT OR REPLACE INTO links VALUES (?, ?, ?, NULL)", (uid, login, code))

    def link(self, uid: int) -> tuple[str, str, float | None] | None:
        return self.db.execute("SELECT login, code, verified FROM links WHERE uid = ?", (uid,)).fetchone()

    def verify_link(self, uid: int):
        self.db.execute("UPDATE links SET verified = ? WHERE uid = ?", (time.time(), uid))

    def verified_links(self) -> list[tuple[int, str]]:
        return self.db.execute("SELECT uid, login FROM links WHERE verified IS NOT NULL").fetchall()

    def login_taken(self, login: str, uid: int) -> bool:
        return self.db.execute("SELECT 1 FROM links WHERE lower(login) = lower(?) AND verified IS NOT NULL "
                               "AND uid != ?", (login, uid)).fetchone() is not None

    # FAQ
    def add_faq(self, question: str, answer: str) -> int:
        return self.db.execute("INSERT INTO faq (question, answer, ts) VALUES (?, ?, ?)",
                               (question, answer, time.time())).lastrowid

    def faq(self) -> list[tuple[str, str]]:
        return self.db.execute("SELECT question, answer FROM faq ORDER BY id").fetchall()

    # questions for the team
    def questions_today(self) -> int:
        return self.db.execute("SELECT COUNT(*) FROM questions WHERE ts > ?", (time.time() - 86400,)).fetchone()[0]

    def open_question_like(self, question: str) -> bool:
        return self.db.execute("SELECT 1 FROM questions WHERE answered IS NULL AND lower(question) = lower(?)",
                               (question,)).fetchone() is not None

    def add_question(self, uid: int, channel_id: int, msg_id: int, question: str, team_msg_id: int):
        self.db.execute("INSERT INTO questions (uid, channel_id, msg_id, question, ts, team_msg_id) "
                        "VALUES (?, ?, ?, ?, ?, ?)", (uid, channel_id, msg_id, question, time.time(), team_msg_id))

    def question_for(self, team_msg_id: int) -> tuple[int, int, int, int, str] | None:
        return self.db.execute("SELECT id, uid, channel_id, msg_id, question FROM questions "
                               "WHERE team_msg_id = ? AND answered IS NULL", (team_msg_id,)).fetchone()

    def answer_question(self, qid: int):
        self.db.execute("UPDATE questions SET answered = ? WHERE id = ?", (time.time(), qid))

    # answer votes
    def add_answer(self, msg_id: int, uid: int):
        self.db.execute("INSERT OR IGNORE INTO answers (msg_id, uid, ts) VALUES (?, ?, ?)", (msg_id, uid, time.time()))

    def vote(self, msg_id: int, up: int, down: int) -> bool:
        """Add (or with negatives, remove) votes on a bot answer. False if the message isn't one of its answers."""
        cur = self.db.execute("UPDATE answers SET up = max(0, up + ?), down = max(0, down + ?) WHERE msg_id = ?",
                              (up, down, msg_id))
        return cur.rowcount > 0

    def votes_since(self, since: float) -> tuple[int, int, int]:
        """(answers, up, down) for answers posted since a time."""
        row = self.db.execute("SELECT COUNT(*), COALESCE(SUM(up), 0), COALESCE(SUM(down), 0) FROM answers "
                              "WHERE ts > ?", (since,)).fetchone()
        return tuple(row)

    # counters and activity
    def bump(self, period: str, name: str, by: int = 1):
        self.db.execute("INSERT INTO counters VALUES (?, ?, ?) ON CONFLICT (period, name) "
                        "DO UPDATE SET value = value + excluded.value", (period, name, by))

    def counters(self, period: str) -> dict[str, int]:
        return dict(self.db.execute("SELECT name, value FROM counters WHERE period = ?", (period,)).fetchall())

    def mark_active(self, period: str, uid: int):
        self.db.execute("INSERT OR IGNORE INTO active VALUES (?, ?)", (period, uid))

    def active_count(self, period: str) -> int:
        return self.db.execute("SELECT COUNT(*) FROM active WHERE period = ?", (period,)).fetchone()[0]

    # one-off markers
    def get(self, key: str) -> str | None:
        row = self.db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row[0] if row else None

    def put(self, key: str, value: str):
        self.db.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (key, value))

    def once(self, key: str) -> bool:
        """True the first time a key is seen, False after: for things that must happen once (a weekly post)."""
        cur = self.db.execute("INSERT OR IGNORE INTO meta VALUES (?, '1')", (key,))
        return cur.rowcount > 0
