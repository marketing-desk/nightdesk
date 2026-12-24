"""The only memory. Lanes remember nothing between runs; if a fact is not in this file it does not exist."""
from __future__ import annotations
import contextlib, fcntl, json, os, re, sqlite3, time
from datetime import datetime, timedelta, timezone

SCHEMA = """
CREATE TABLE IF NOT EXISTS pillars(show TEXT, key TEXT, title TEXT, about TEXT, share REAL, status TEXT DEFAULT 'active',
  locked INTEGER DEFAULT 0, credit REAL DEFAULT 0, brand TEXT DEFAULT 'no', themes TEXT DEFAULT '[]', extra TEXT DEFAULT '{}',
  below_since TEXT, since TEXT, PRIMARY KEY(show, key));
CREATE TABLE IF NOT EXISTS pillar_history(id INTEGER PRIMARY KEY, at TEXT, show TEXT, key TEXT, old_share REAL, new_share REAL,
  old_status TEXT, new_status TEXT, reason TEXT);
CREATE TABLE IF NOT EXISTS ideas(id INTEGER PRIMARY KEY, show TEXT, pillar TEXT, hook TEXT, premise TEXT, tokens TEXT,
  source_theme INTEGER, status TEXT DEFAULT 'new', claimed_by TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS posts(id INTEGER PRIMARY KEY, idea_id INTEGER REFERENCES ideas(id), show TEXT, platform TEXT, account TEXT,
  format TEXT, pillar TEXT, week TEXT, scheduled_at TEXT, local_time TEXT, brand INTEGER DEFAULT 0, lead_post INTEGER,
  status TEXT DEFAULT 'draft', draft TEXT, critic TEXT, revisions INTEGER DEFAULT 0, external_id TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS results(post_id INTEGER, observed_at TEXT, views INTEGER, likes INTEGER, comments INTEGER, shares INTEGER,
  saves INTEGER, visits INTEGER, signups INTEGER, PRIMARY KEY(post_id, observed_at));
CREATE TABLE IF NOT EXISTS approvals(post_id INTEGER PRIMARY KEY, decision TEXT, by TEXT, at TEXT, note TEXT);
CREATE TABLE IF NOT EXISTS notes(id INTEGER PRIMARY KEY, at TEXT, lane TEXT, kind TEXT, text TEXT);
CREATE TABLE IF NOT EXISTS runs(id INTEGER PRIMARY KEY, lane TEXT, started_at TEXT, finished_at TEXT, status TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS signals(id INTEGER PRIMARY KEY, at TEXT, source TEXT, data TEXT);
CREATE TABLE IF NOT EXISTS state(key TEXT PRIMARY KEY, value TEXT);
"""
STOP = set("a an and are as at be but by can do does for from get has have how i if in is it its my no not of on or our so that the their "
           "them they this to was we what when who will with you your should would".split())
SAME_IDEA = 0.5     # share of words two ideas have in common before the second counts as a repeat
SAME_HOOK = 0.75    # or this share of the shorter hook's words, once the niche's everyday words are left out
COMMON = {"wedding", "bride", "groom", "couple", "guest", "idea"}
IDEA_MEMORY_DAYS = 120


def iso(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def when(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def connect(path) -> sqlite3.Connection:
    os.makedirs(os.path.dirname(str(path)), exist_ok=True)
    con = sqlite3.connect(str(path), timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript(SCHEMA)
    for table, column in (("posts", "url"), ("posts", "facts"), ("results", "raw")):        # added after the first databases were made
        if column not in {r["name"] for r in con.execute(f"PRAGMA table_info({table})")}:
            con.execute(f"ALTER TABLE {table} ADD COLUMN {column} TEXT")
    return con


@contextlib.contextmanager
def run_lock(desk, wait=600):
    """One lane at a time. The kernel frees the lock if the process dies."""
    desk.data.mkdir(parents=True, exist_ok=True)
    fd = os.open(desk.data / f"{desk.name}.lock", os.O_CREAT | os.O_RDWR, 0o644)
    try:
        end = time.time() + wait
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.time() >= end:
                    raise RuntimeError("another lane is still running") from None
                time.sleep(2)
        yield
    finally:
        with contextlib.suppress(OSError):
            fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def seed(con, desk, now) -> int:
    """Adds pillars that the database does not have yet. Shares already in the database are never overwritten."""
    added = 0
    for show, s in desk.shows.items():
        for key, p in s["pillars"].items():
            extra = {k: p[k] for k in ("board", "link_path") if k in p}
            cur = con.execute("INSERT OR IGNORE INTO pillars(show,key,title,about,share,status,locked,brand,themes,extra,since) "
                              "VALUES(?,?,?,?,?,?,?,?,?,?,?)", (show, key, p["title"], p.get("about", ""), p["share"], "active",
                                                               int(bool(p.get("locked"))), p["brand"], json.dumps(p["themes"]),
                                                               json.dumps(extra), iso(now)))
            added += cur.rowcount
    con.commit()
    return added


def pillars(con, show, statuses=("active", "trial")) -> list:
    q = ",".join("?" * len(statuses))
    return [dict(r, themes=json.loads(r["themes"]), extra=json.loads(r["extra"])) for r in
            con.execute(f"SELECT * FROM pillars WHERE show=? AND status IN ({q}) ORDER BY share DESC, key", (show, *statuses))]


def words(*texts) -> set:
    out = set()
    for w in re.findall(r"[a-z0-9']+", " ".join(t or "" for t in texts).lower()):
        w = w.strip("'")
        if len(w) > 4 and w.endswith("s") and not w.endswith("ss"):
            w = w[:-1]
        if len(w) > 2 and w not in STOP:
            out.add(w)
    return out


def repeat_of(con, hook, premise, now):
    """The earlier idea this one repeats, on any show, or None."""
    mine, my_hook = words(hook, premise), words(hook) - COMMON
    if not mine:
        return None
    since = iso(now - timedelta(days=IDEA_MEMORY_DAYS))
    for r in con.execute("SELECT id, show, hook, tokens FROM ideas WHERE status<>'rejected' AND created_at>=?", (since,)):
        theirs = set(json.loads(r["tokens"]))
        if theirs and len(mine & theirs) / len(mine | theirs) >= SAME_IDEA:
            return dict(r)
        their_hook = words(r["hook"]) - COMMON
        if min(len(my_hook), len(their_hook)) >= 3 and len(my_hook & their_hook) / min(len(my_hook), len(their_hook)) >= SAME_HOOK:
            return dict(r)
    return None


def add_idea(con, show, pillar, hook, premise, source_theme, now):
    """Stores a new idea already claimed by its show. Returns (id, None), or (None, the earlier idea it repeats)."""
    with con:
        con.execute("BEGIN IMMEDIATE")
        earlier = repeat_of(con, hook, premise, now)
        if earlier:
            return None, earlier
        cur = con.execute("INSERT INTO ideas(show,pillar,hook,premise,tokens,source_theme,status,claimed_by,created_at) "
                          "VALUES(?,?,?,?,?,?,'claimed',?,?)", (show, pillar, hook, premise, json.dumps(sorted(words(hook, premise))),
                                                               source_theme, show, iso(now)))
        return cur.lastrowid, None


def claim(con, idea_id, show) -> bool:
    """For ideas left unclaimed in the pool. Only one show can win."""
    with con:
        return con.execute("UPDATE ideas SET claimed_by=?, status='claimed' WHERE id=? AND claimed_by IS NULL", (show, idea_id)).rowcount == 1


def note(con, lane, kind, text, now):
    con.execute("INSERT INTO notes(at,lane,kind,text) VALUES(?,?,?,?)", (iso(now), lane, kind, text))
    con.commit()


def get_state(con, key, default=None):
    r = con.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
    return json.loads(r["value"]) if r else default


def set_state(con, key, value):
    con.execute("INSERT INTO state VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, json.dumps(value)))
