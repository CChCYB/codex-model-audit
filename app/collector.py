"""Join native response events to incremental, per-session Codex usage metadata."""

import datetime
import json
import re
import sqlite3
import time

from audit import BASE, HOME, model_value, sig

UUID = r"[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}"
FILENAME = re.compile(r"^rollout-.+-(" + UUID + r")\.jsonl$", re.I)
ROUTES = {"model_reroute", "model_rerouted", "model/rerouted"}
MISMATCH = re.compile(r"server reported model ([\w.:-]+) while requested model was ([\w.:-]+)\s*$")
TURN = re.compile(r'\bturn(?:_id|\.id)="?(' + UUID + r")\b", re.I)


def utc():
    return (
        datetime.datetime.now(datetime.timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def diff(expected, actual):
    return bool(
        model_value(expected) and model_value(actual) and expected.casefold() != actual.casefold()
    )


def valid(x):
    return isinstance(x, str) and bool(re.fullmatch(UUID, x, re.I))


class Tail:
    def __init__(self, thread, offset=0):
        self.thread = thread
        self.offset = offset
        self.pending = []
        self.turn = None
        self.skip = False

    def ingest(self, r, collector):
        kind, p = r.get("type"), r.get("payload") or {}
        typ = p.get("type")
        if kind == "event_msg":
            if typ in ("task_started", "task_complete", "turn_aborted"):
                self.turn = p.get("turn_id") if typ == "task_started" else None
                self.pending = []
            if typ in ROUTES:
                collector.signal(
                    self.thread,
                    p.get("turn_id") or self.turn,
                    p.get("from_model") or p.get("fromModel"),
                    p.get("to_model") or p.get("toModel"),
                )
        if (
            kind == "response_item"
            and typ == "message"
            and p.get("role") == "assistant"
            and p.get("phase") in ("commentary", "final_answer")
        ):
            mid = p.get("id")
            self.pending.append((p["phase"], sig(mid) if isinstance(mid, str) and mid else None))
        if kind != "token_usage_record":
            return
        msgs, self.pending = self.pending, []
        rid = p.get("response_id")
        turn = p.get("turn_id")
        if (
            not valid(turn)
            or not isinstance(rid, str)
            or not rid.startswith("resp_")
            or p.get("thread_id") != self.thread
        ):
            return
        if self.turn and self.turn != turn:
            msgs = []
        self.turn = turn
        phase = (
            ("final_answer" if any(m[0] == "final_answer" for m in msgs) else "commentary")
            if msgs
            else "sampling"
        )
        collector.attach(
            self.thread,
            turn,
            sig(rid),
            model_value(p.get("model")),
            phase,
            {m[1] for m in msgs if m[1]},
        )

    def read(self, path, size, collector):
        if size < self.offset:
            self.offset = 0
            self.pending = []
            self.turn = None
            self.skip = False
        if size == self.offset:
            return
        with path.open("rb") as f:
            f.seek(self.offset)
            while f.tell() < size:
                line = f.readline()
                if not line.endswith(b"\n"):
                    break
                self.offset = f.tell()
                if self.skip:
                    self.skip = False
                    continue
                if (
                    b'"event_msg"' not in line[:140]
                    and b'"token_usage_record"' not in line[:140]
                    and not (b'"response_item"' in line[:140] and b'"message"' in line[:230])
                ):
                    continue
                try:
                    r = json.loads(line)
                    # A previously archived thread may reappear as a new file with years of history.
                    when = r.get("timestamp")
                    if (
                        when
                        and datetime.datetime.fromisoformat(when.replace("Z", "+00:00")).timestamp()
                        < collector.started
                    ):
                        continue
                    self.ingest(r, collector)
                except (ValueError, TypeError, AttributeError, KeyError, OverflowError):
                    self.pending = []
                    continue


class AllSessions:
    def __init__(self, evidence, notify, home=HOME, base=BASE, journal=None):
        self.home, self.base, self.evidence, self.notify = home, base, evidence, notify
        self.journal = journal
        self.retry_turns = {}
        self.started = time.time()
        self.paths = {}
        self.pending = {}
        self.ids = set()
        self.next_log = self.next_scan = 0
        self.high = None
        self.problem = 0
        self.changed = True
        self.last_count = -1
        self.db = sqlite3.connect(base / "checks.sqlite", timeout=2)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS responses(
          response_sha256 TEXT PRIMARY KEY, thread TEXT NOT NULL, turn TEXT NOT NULL, time TEXT NOT NULL,
          phase TEXT NOT NULL, requested_model TEXT, server_model TEXT, status TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS idx_responses_thread ON responses(thread,turn);
        CREATE TABLE IF NOT EXISTS alerts(
          thread TEXT NOT NULL,turn TEXT NOT NULL, time TEXT NOT NULL,source TEXT,target TEXT,
          PRIMARY KEY(thread,turn));
        """)
        self.refresh(initial=True)
        self.log()
        self.db.commit()

    def signal(self, thread, turn, src, dst):
        if not valid(thread) or not valid(turn):
            return
        src, dst = model_value(src), model_value(dst)
        add = self.db.execute(
            "INSERT OR IGNORE INTO alerts VALUES (?,?,?,?,?)", (thread, turn, utc(), src, dst)
        )
        if add.rowcount:
            self.changed = True
            self.notify(thread, turn, src, dst)

    def log(self):
        path = self.home / "logs_2.sqlite"
        if not path.is_file():
            return
        try:
            con = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.15)
            try:
                end = con.execute("SELECT coalesce(max(id),0) FROM logs").fetchone()[0]
                if self.high is not None:
                    for thread, body in con.execute(
                        """SELECT thread_id,feedback_log_body FROM logs
                         WHERE id>? AND id<=? AND target='codex_core::session' AND level='WARN'
                         AND instr(feedback_log_body,'server reported model ')>0
                         AND instr(feedback_log_body,' while requested model was ')>0""",
                        (self.high, end),
                    ):
                        found = MISMATCH.search(body)
                        turns = set(TURN.findall(body))
                        if found and len(turns) == 1 and diff(*found.groups()):
                            self.signal(thread, next(iter(turns)), found[2], found[1])
                previous, self.high = self.high, end
                if previous is not None and self.journal is not None:
                    self.observe_retries(con, previous, end)
            finally:
                con.close()
        except (OSError, sqlite3.Error):
            pass

    def observe_retries(self, con, previous, end):
        for target, text, ts, thread in con.execute(
            """SELECT target,feedback_log_body,ts,thread_id FROM logs WHERE id>? AND id<=?
               AND ((level='WARN' AND target='codex_core::responses_retry'
                     AND instr(feedback_log_body,'retrying response stream')>0)
                OR (level='ERROR' AND target='codex_models_manager::manager'
                     AND instr(feedback_log_body,'failed to refresh available models: request timed out')>0))
               ORDER BY id""",
            (previous, end),
        ):
            if target == "codex_core::responses_retry":
                n = re.search(r"\bretries=(\d{1,3})\b", text)
                delay = re.search(r"\bdelay=(\d{1,7})ms\b", text)
                self.journal.record(
                    "retry",
                    "responses",
                    stage="client",
                    retry=int(n[1]) if n else None,
                    delay_ms=int(delay[1]) if delay else None,
                )
                turns = set(TURN.findall(text))
                if valid(thread) and len(turns) == 1 and type(ts) is int:
                    key = (thread, next(iter(turns)))
                    self.retry_turns[key] = ts
                    if len(self.retry_turns) > 64:
                        self.retry_turns.pop(next(iter(self.retry_turns)))
            else:
                self.journal.record("models_timeout", "models", stage="client")

    def check_retries(self):
        # A later verified response in this same turn need not be the identical request.
        for key, ts in list(self.retry_turns.items()):
            if time.time() - ts > 600:
                del self.retry_turns[key]
                continue
            later = self.db.execute(
                """SELECT 1 FROM responses WHERE thread=? AND turn=? AND status='verified'
                   AND CAST(strftime('%s',time) AS INTEGER)>? LIMIT 1""",
                (*key, ts),
            ).fetchone()
            if later:
                del self.retry_turns[key]
                self.journal.record("after_retry", "responses")

    def refresh(self, initial=False):
        active = set()
        for p in (self.home / "sessions").glob("*/*/*/rollout-*.jsonl"):
            match = FILENAME.match(p.name)
            if not match or p.is_symlink():
                continue
            try:
                thread = match[1].lower()
                if p not in self.paths:
                    offset = p.stat().st_size if initial else 0
                    first = Tail(thread, offset)
                    if offset:
                        with p.open("rb") as f:
                            f.seek(offset - 1)
                            first.skip = f.read(1) != b"\n"
                    self.paths[p] = first
                active.add(p)
            except OSError:
                continue
        self.paths = {p: v for p, v in self.paths.items() if p in active}
        ids = {t.thread for t in self.paths.values()}
        if ids != self.ids:
            self.changed = True
        self.ids = ids
        self.next_scan = time.monotonic() + 1.5

    def attach(self, thread, turn, key, expected, phase, mids):
        existing = self.db.execute(
            "SELECT thread,turn FROM responses WHERE response_sha256=?", (key,)
        ).fetchone()
        if existing:
            if tuple(existing) != (thread, turn):
                self.db.execute(
                    "UPDATE responses SET status='ambiguous',server_model=NULL WHERE response_sha256=?",
                    (key,),
                )
                self.pending.pop(key, None)
                if self.journal:
                    self.journal.record("ambiguous", "responses")
                self.changed = True
            return
        self.db.execute(
            "INSERT INTO responses VALUES(?,?,?,?,?,?,NULL,'waiting')",
            (key, thread, turn, utc(), phase, expected),
        )
        self.pending[key] = (thread, turn, expected, mids, time.monotonic())
        self.changed = True

    def resolve(self):
        for k, (thread, turn, req, mids, then) in list(self.pending.items()):
            found = self.evidence.data.get(k)
            actual = None
            if found is None:
                if time.monotonic() - then < 90:
                    continue
                status = "no_server_response"
            else:
                models, realids = found
                if mids and realids and not mids.issubset(realids):
                    status = "message_mismatch"
                elif not models:
                    status = "model_missing"
                elif len(models) != 1 or None in models:
                    status = "invalid_or_conflicting"
                else:
                    actual = next(iter(models))
                    status = "verified"
            self.db.execute(
                "UPDATE responses SET server_model=?,status=? WHERE response_sha256=?",
                (actual, status, k),
            )
            del self.pending[k]
            if status == "verified" and diff(req, actual):
                self.signal(thread, turn, req, actual)
            elif status != "verified" and self.journal:
                self.journal.record(
                    status, "responses", elapsed_ms=int((time.monotonic() - then) * 1000)
                )
            self.changed = True

    def poll(self, force=False):
        now = time.monotonic()
        if force or now >= self.next_scan:
            self.refresh()
        problem = 0
        for path, tail in self.paths.items():
            try:
                tail.read(path, path.stat().st_size, self)
            except FileNotFoundError:
                self.next_scan = 0
            except OSError:
                problem += 1
        if problem and not self.problem and self.journal:
            self.journal.record("unreadable")
        self.problem = problem
        if now >= self.next_log:
            self.log()
            if self.retry_turns:
                try:
                    self.check_retries()
                except sqlite3.Error:
                    pass
            self.next_log = now + 2
        self.resolve()
        self.db.commit()
        if self.changed or force:
            self.summary = self.snapshot()
            self.changed = False
        return self.summary

    def snapshot(self):
        rows = [
            dict(r)
            for r in self.db.execute("""SELECT r.*,a.turn IS NOT NULL AS route_notice
              FROM responses r LEFT JOIN alerts a ON a.thread=r.thread AND a.turn=r.turn
              ORDER BY r.rowid DESC LIMIT 256""")
        ]
        sessions = [
            dict(r)
            for r in self.db.execute("""SELECT thread,count(*) responses,
              sum(status='verified') verified,max(time) last_time FROM responses
              GROUP BY thread ORDER BY last_time DESC""")
        ]
        seen = {s["thread"] for s in sessions}
        for s in sessions:
            s["active"] = s["thread"] in self.ids
        sessions.extend(
            dict(thread=k, responses=0, verified=0, last_time=None, active=True)
            for k in sorted(self.ids - seen)
        )
        alerts = [
            dict(r) for r in self.db.execute("SELECT * FROM alerts ORDER BY rowid DESC LIMIT 20")
        ]
        return dict(
            scope="all_local_sessions",
            tracked=len(self.ids),
            threads=sessions,
            responses=sum(i["responses"] for i in sessions),
            verified=sum(i["verified"] for i in sessions),
            verified_threads=sum(i["verified"] > 0 for i in sessions),
            alert_count=self.db.execute("SELECT count(*) FROM alerts").fetchone()[0],
            alerts=alerts,
            latest=rows[0] if rows else None,
            replies=[r for r in reversed(rows) if r["phase"] != "sampling"],
            recent=rows,
        )

    def close(self):
        self.db.commit()
        self.db.close()
