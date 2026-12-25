"""First-run enrollment, account settings and revocable browser sessions."""

import hashlib
import hmac
import re
import secrets
import sqlite3
import threading
import time
from collections import deque
from contextlib import closing, contextmanager

from starlette.exceptions import HTTPException

SESSION_SECONDS = 12 * 3600
# A dot is outside token_urlsafe's alphabet. The full value (including the
# marker) is hashed so a browser cookie cannot be converted into a client one.
LAUNCHER_PREFIX = "launcher."
RESTORED_PREFIX = LAUNCHER_PREFIX + "restored."
ROLES = ("viewer", "operator", "admin")


@contextmanager
def transaction(path):
    with closing(sqlite3.connect(path, timeout=8)) as db:
        db.row_factory = sqlite3.Row
        with db:
            db.execute("BEGIN IMMEDIATE")
            yield db


# The sections of the dashboard's home page (data-home in index.html).
HOME = ("desktops", "apps", "machines", "storage", "projects", "agents", "active", "jobs")

# Unsuccessful sign-ins allowed in a minute: for one account from one address,
# and for the whole server.
ATTEMPTS = 10
ATTEMPTS_OVERALL = 300
# Checking a password is slow on purpose. One at a time is checked for people
# signing in, and one for people signed in, so neither waits for the other. A few
# more wait their turn; beyond that they are asked to come back, so that a flood
# does not take the threads everyone else needs.
WAITING = 8
PATIENCE = 5
# The answer (428) that makes the dashboard ask for the password and try again.
CONFIRM = "Confirm with your password."

def digest(value):
    return hashlib.sha256(value.encode()).digest()


def username(value):
    if not isinstance(value, str) or not re.fullmatch(
        r"[a-zA-Z0-9][a-zA-Z0-9_.-]{1,39}", value
    ):
        raise HTTPException(
            400,
            "Use 2–40 letters, digits, dots, underscores or hyphens for the username.",
        )
    return value.lower()


def derive(password, salt, *, new=False):
    if (
        not isinstance(password, str)
        or len(password) > 256
        or (new and len(password) < 12)
    ):
        raise HTTPException(400, "Choose a password with 12–256 characters.")
    return hashlib.scrypt(
        password.encode(),
        salt=salt,
        n=32768,
        r=8,
        p=3,
        maxmem=64 * 1024 * 1024,
        dklen=32,
    )


class Accounts:
    def __init__(self, path, setup_token=None, demo=False, dev_account=None):
        self.path = path
        self.lock = threading.Lock()
        # Recent sign-in attempts, per account and address, plus all of them.
        self.failures = deque()
        self.attempts = {}
        self.turns = {lane: threading.Lock() for lane in ("sign-in", "signed-in")}
        self.places = {
            lane: threading.BoundedSemaphore(1 + WAITING) for lane in self.turns
        }
        self.token = None
        # Who takes a raising step without a password: set by the server.
        self.trusted = lambda name: False
        with transaction(path) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS users(name TEXT PRIMARY KEY,role TEXT,salt BLOB,pwhash BLOB)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS sessions(token BLOB PRIMARY KEY,name TEXT,expires INT)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS preferences(name TEXT PRIMARY KEY, value TEXT)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS home_order(name TEXT PRIMARY KEY, sections TEXT)"
            )
            db.execute("""CREATE TABLE IF NOT EXISTS launcher_logins(
                id TEXT PRIMARY KEY, secret BLOB UNIQUE, name TEXT, origin TEXT,
                kind TEXT, device TEXT, machine TEXT, last_used INT, expires INT)""")
            db.execute("""CREATE TABLE IF NOT EXISTS launcher_sessions(
                token BLOB PRIMARY KEY, login TEXT)""")
            db.execute("""CREATE TRIGGER IF NOT EXISTS forget_launcher AFTER DELETE ON launcher_logins
                BEGIN
                    DELETE FROM sessions WHERE token IN (SELECT token FROM launcher_sessions WHERE login=OLD.id);
                    DELETE FROM launcher_sessions WHERE login=OLD.id;
                END""")
            db.execute("""CREATE TRIGGER IF NOT EXISTS unlink_session AFTER DELETE ON sessions
                BEGIN DELETE FROM launcher_sessions WHERE token=OLD.token; END""")
            db.execute("DELETE FROM launcher_logins WHERE expires<=?", (time.time(),))
            if dev_account and not demo:
                print(
                    "Warning: DEV_ACCOUNT is set. This is for development builds and"
                    " testing only: anyone who can read the compose file can sign in"
                    " as an administrator. Never use it on a real installation.",
                    flush=True,
                )
            if (
                dev_account
                and not demo
                and not db.execute("SELECT 1 FROM users LIMIT 1").fetchone()
            ):
                # A preset administrator instead of first-run setup, so a test
                # installation can be brought up without anyone at a browser.
                # Only when there are no accounts: it never replaces one.
                name, _, password = str(dev_account).partition(":")
                try:
                    self._save(db, username(name), "admin", password)
                except HTTPException as exc:
                    raise ValueError(
                        "DEV_ACCOUNT must be name:password with a password of at least 12 characters."
                    ) from exc
                print("Development account created: " + name.lower(), flush=True)
            elif not demo and not db.execute("SELECT 1 FROM users LIMIT 1").fetchone():
                self.token = setup_token or secrets.token_urlsafe(32)
                if setup_token is None:
                    print(
                        "Allmachine setup token (single use): " + self.token, flush=True
                    )

    def user(self, cookie, *, launcher=False):
        if not cookie or (cookie.startswith(RESTORED_PREFIX) and not launcher):
            return None
        return self.session_user(digest(cookie))

    def session_user(self, token_hash):
        with closing(sqlite3.connect(self.path, timeout=5)) as db:
            row = db.execute(
                """SELECT u.name,u.role FROM users u JOIN sessions s ON s.name=u.name
                WHERE s.token=? AND s.expires>?""",
                (token_hash, time.time()),
            ).fetchone()
        return dict(name=row[0], role=row[1]) if row else None

    def home(self, name):
        """The order of the home page's sections this person chose. Empty for the usual one."""
        with closing(sqlite3.connect(self.path, timeout=5)) as db:
            row = db.execute("SELECT sections FROM home_order WHERE name=?", (name,)).fetchone()
        return [part for part in row[0].split(",") if part in HOME] if row else []

    def arrange(self, name, order):
        if (
            not isinstance(order, list)
            or not all(isinstance(part, str) and part in HOME for part in order)
            or len(set(order)) != len(order)
        ):
            raise HTTPException(400, "Name each section of the home page once.")
        with transaction(self.path) as db:
            if order:
                db.execute("INSERT OR REPLACE INTO home_order VALUES (?,?)", (name, ",".join(order)))
            else:
                db.execute("DELETE FROM home_order WHERE name=?", (name,))
        return order

    def users(self):
        with transaction(self.path) as db:
            return [
                dict(row)
                for row in db.execute("SELECT name,role FROM users ORDER BY name")
                # Service accounts of cloud desktops are managed on the desktop's card.
                if ":" not in row["name"]
            ]

    def service_session(self, name, lifetime):
        """A session for a cloud desktop's service account, created on first use.

        The name contains a colon, which no sign-in form accepts, and the
        stored password is random and never shown: the account can only be
        used through a session issued here.
        """
        if ":" not in name:
            raise ValueError("Not a service account.")
        sid = secrets.token_urlsafe(32)
        with transaction(self.path) as db:
            if not db.execute("SELECT 1 FROM users WHERE name=?", (name,)).fetchone():
                db.execute(
                    "INSERT INTO users VALUES (?,?,?,?)",
                    (name, "admin", secrets.token_bytes(16), secrets.token_bytes(32)),
                )
            db.execute("DELETE FROM sessions WHERE expires<=?", (time.time(),))
            db.execute(
                "INSERT INTO sessions VALUES (?,?,?)",
                (digest(sid), name, time.time() + lifetime),
            )
        return sid

    def drop_service(self, name):
        """Remove a service account and end all of its sessions."""
        if ":" not in name:
            raise ValueError("Not a service account.")
        with transaction(self.path) as db:
            db.execute("DELETE FROM sessions WHERE name=?", (name,))
            db.execute("DELETE FROM launcher_logins WHERE name=?", (name,))
            db.execute("DELETE FROM users WHERE name=?", (name,))
            db.execute("DELETE FROM home_order WHERE name=?", (name,))

    def drop_services(self, prefix):
        if ":" not in prefix:
            raise ValueError("Not a service prefix.")
        with transaction(self.path) as db:
            names = [
                row[0]
                for row in db.execute("SELECT name FROM users")
                if row[0].startswith(prefix)
            ]
        for name in names:
            self.drop_service(name)

    def logout(self, token):
        with transaction(self.path) as db:
            db.execute(
                "DELETE FROM launcher_logins WHERE id IN (SELECT login FROM launcher_sessions WHERE token=?)",
                (digest(token),),
            )
            db.execute("DELETE FROM sessions WHERE token=?", (digest(token),))

    def remember(self, token, origin, body, sites, machines):
        from . import registry
        from .common import label

        if not token.startswith(LAUNCHER_PREFIX) or token.startswith(RESTORED_PREFIX):
            raise HTTPException(403, "Sign in to the client first.")
        kind, device = body.get("kind"), body.get("device")
        if kind not in ("cli", "desktop") or not label(device):
            raise HTTPException(400, "Invalid client identity.")
        machine = body.get("machine")
        with transaction(self.path) as db:
            if machine is not None:
                key = body.get("key")
                if (
                    not label(machine)
                    or not isinstance(key, str)
                    or not registry.authorized(machines.get(machine), "Bearer " + key)
                ):
                    raise HTTPException(403, "Invalid machine registration.")
            now = int(time.time())
            row = db.execute(
                "SELECT u.name,u.role FROM users u JOIN sessions s USING(name) WHERE token=? AND expires>?",
                (digest(token), now),
            ).fetchone()
            if (
                not row
                or not sites.general["renew_launchers"]
                or not sites.permits("client_access", row)
            ):
                raise HTTPException(403, "Persistent sign-in is unavailable.")
            if db.execute(
                "SELECT 1 FROM launcher_sessions WHERE token=?", (digest(token),)
            ).fetchone():
                raise HTTPException(409, "Sign-in already saved.")
            secret = secrets.token_urlsafe(48)
            key_id = secrets.token_hex(16)
            expires = now + sites.general["launcher_days"] * 86400
            db.execute(
                "INSERT INTO launcher_logins VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    key_id,
                    digest(secret),
                    row["name"],
                    origin,
                    kind,
                    device,
                    machine,
                    now,
                    expires,
                ),
            )
            db.execute(
                "INSERT INTO launcher_sessions VALUES (?,?)", (digest(token), key_id)
            )
            return dict(id=key_id, secret=secret)

    def resume(self, secret, origin, sites, lifetime):
        if not isinstance(secret, str) or len(secret) != 64:
            raise HTTPException(401, "Sign in again.")
        with transaction(self.path) as db:
            now = int(time.time())
            row = db.execute(
                """SELECT l.id,l.name,u.role FROM launcher_logins l JOIN users u USING(name)
              WHERE l.secret=? AND l.origin=? AND l.expires>?""",
                (digest(secret), origin, now),
            ).fetchone()
            if (
                not row
                or not sites.general["renew_launchers"]
                or not sites.permits("client_access", row)
            ):
                raise HTTPException(401, "This saved sign-in is no longer valid.")
            sid = RESTORED_PREFIX + secrets.token_urlsafe(32)
            db.execute("DELETE FROM sessions WHERE expires<=?", (now,))
            db.execute(
                "INSERT INTO sessions VALUES (?,?,?)",
                (digest(sid), row["name"], now + lifetime),
            )
            db.execute(
                "INSERT INTO launcher_sessions VALUES (?,?)", (digest(sid), row["id"])
            )
            db.execute(
                "UPDATE launcher_logins SET last_used=?,expires=? WHERE id=?",
                (now, now + sites.general["launcher_days"] * 86400, row["id"]),
            )
        return sid

    def saved(self, user):
        with transaction(self.path) as db:
            db.execute("DELETE FROM launcher_logins WHERE expires<=?", (time.time(),))
            return [
                dict(row)
                for row in db.execute(
                    """SELECT id,name,origin,kind,device,machine,last_used,expires
                FROM launcher_logins WHERE name=? OR ? ORDER BY last_used DESC""",
                    (user["name"], user["role"] == "admin"),
                )
            ]

    def revoke(self, user, key_id):
        if not isinstance(key_id, str):
            raise HTTPException(400, "Select a saved sign-in.")
        with transaction(self.path) as db:
            if not db.execute(
                "DELETE FROM launcher_logins WHERE id=? AND (name=? OR ?)",
                (key_id, user["name"], user["role"] == "admin"),
            ).rowcount:
                raise HTTPException(404, "Saved sign-in no longer available.")

    def forget_secret(self, secret, origin):
        if isinstance(secret, str) and len(secret) == 64:
            with transaction(self.path) as db:
                db.execute(
                    "DELETE FROM launcher_logins WHERE secret=? AND origin=?",
                    (digest(secret), origin),
                )

    def renew_launcher(self, token, lifetime, days=30):
        if not token.startswith(LAUNCHER_PREFIX):
            raise HTTPException(403, "Only a Linux client session can renew.")
        with transaction(self.path) as db:
            now = time.time()
            # Preserve the ID used by live folder tunnels. Never re-create a
            # session removed by logout, role changes or a password reset.
            changed = db.execute(
                "UPDATE sessions SET expires=? WHERE token=? AND expires>?",
                (now + lifetime, digest(token), now),
            )
            if not changed.rowcount:
                raise HTTPException(401, "Session expired. Sign in again.")
            db.execute(
                """UPDATE launcher_logins SET last_used=?,expires=? WHERE expires>? AND
                 id IN (SELECT login FROM launcher_sessions WHERE token=?)""",
                (int(now), int(now) + days * 86400, now, digest(token)),
            )

    def change(
        self,
        action,
        body,
        actor=None,
        initialize=None,
        lifetime=SESSION_SECONDS,
        *,
        launcher=False,
        source="",
    ):
        known = None
        if action in ("login", "password"):
            # Before anything is locked: this is the slow part, and open to anyone.
            who = body.get("name") if action == "login" else (actor or {}).get("name")
            known = self._verify(
                "sign-in" if action == "login" else "signed-in",
                who,
                body.get("password" if action == "login" else "current", ""),
                source,
                "Incorrect username or password.",
            )
        with self.lock:
            tried = self._begin(body.get("name"), source) if action == "setup" else None
            with transaction(self.path) as db:
                if action == "manage" and (not actor or actor["role"] != "admin"):
                    raise HTTPException(403, "Administrator access required.")
                name = username(
                    actor["name"] if action == "password" else body.get("name")
                )
                row = db.execute("SELECT * FROM users WHERE name=?", (name,)).fetchone()
                if action == "setup":
                    if (
                        not self.token
                        or not isinstance(body.get("token"), str)
                        or not hmac.compare_digest(
                            self.token.encode(), body["token"].strip().encode()
                        )
                    ):
                        raise HTTPException(403, "Invalid or already used setup token.")
                    if db.execute("SELECT 1 FROM users LIMIT 1").fetchone():
                        raise HTTPException(409)
                    self._save(db, name, "admin", body.get("password"))
                    if initialize:
                        initialize(db)
                elif action in ("login", "password"):
                    # Still the password that was checked a moment ago.
                    if not row or (row["salt"], row["pwhash"]) != known:
                        raise HTTPException(403, "Incorrect username or password.")
                    if action == "password":
                        self._save(db, name, row["role"], body.get("password"))
                elif action == "manage":
                    if name == actor["name"]:
                        raise HTTPException(
                            409, "Use your account settings to change your password."
                        )
                    op = body.get("op")
                    if (
                        (op == "create" and body.get("role") == "admin")
                        or (op == "role" and body.get("role") == "admin")
                        or (op == "reset" and row and row["role"] == "admin")
                    ):
                        # Making an administrator, or taking over one, is
                        # confirmed with the acting administrator's password.
                        self._check(db, actor, body.get("authorize"), source)
                    if op == "create" and row:
                        raise HTTPException(409, "Username already in use.")
                    if op != "create" and not row:
                        raise HTTPException(404, "User not found.")
                    if op == "delete":
                        db.execute("DELETE FROM users WHERE name=?", (name,))
                        db.execute("DELETE FROM home_order WHERE name=?", (name,))
                    elif op in ("create", "reset"):
                        self._save(
                            db,
                            name,
                            row["role"] if row else body.get("role"),
                            body.get("password"),
                        )
                    elif op == "role" and body.get("role") in ROLES:
                        db.execute(
                            "UPDATE users SET role=? WHERE name=?", (body["role"], name)
                        )
                    else:
                        raise HTTPException(400, "Invalid account operation.")
                    db.execute("DELETE FROM launcher_logins WHERE name=?", (name,))
                    db.execute("DELETE FROM sessions WHERE name=?", (name,))
                    return None
                else:
                    raise HTTPException(404)
                sid = secrets.token_urlsafe(32)
                if action == "login" and launcher:
                    sid = LAUNCHER_PREFIX + sid
                db.execute("DELETE FROM sessions WHERE expires<=?", (time.time(),))
                db.execute(
                    "INSERT INTO sessions VALUES (?,?,?)",
                    (digest(sid), name, time.time() + lifetime),
                )
            self._passed(tried)
            if action == "setup":
                self.token = None
            return sid

    def _verify(self, lane, who, password, source, refusal):
        """Check a password with nothing locked meanwhile. Returns what it matched."""
        busy = HTTPException(429, "Too many people are signing in. Try again in a moment.")
        if not self.places[lane].acquire(blocking=False):
            raise busy
        try:
            if not self.turns[lane].acquire(timeout=PATIENCE):
                raise busy
            try:
                return self._compare(lane == "sign-in", who, password, source, refusal)
            finally:
                self.turns[lane].release()
        finally:
            self.places[lane].release()

    def _compare(self, anyone, who, password, source, refusal):
        with self.lock:
            tried = self._begin(who, source, anyone)
        name = username(who)
        with closing(sqlite3.connect(self.path, timeout=8)) as db:
            row = db.execute("SELECT salt,pwhash FROM users WHERE name=?", (name,)).fetchone()
        candidate = derive(password, row[0] if row else bytes(16))
        if not row or not hmac.compare_digest(row[1], candidate):
            raise HTTPException(403, refusal)
        with self.lock:
            self._passed(tried, anyone)
        return row

    def _begin(self, who, source, anyone=True):
        """Count one password attempt; refuse when there were too many.

        Counted per account and per address the attempt came from, so
        guessing at one account, or from one address, does not lock everyone
        else out. The overall ceiling only bounds the work a flood can cause, and
        people who are signed in (not anyone) are neither counted nor held by it.
        """
        now = time.monotonic()
        while self.failures and now - self.failures[0] > 60:
            self.failures.popleft()
        key = (str(who or "")[:64].casefold(), str(source)[:64])
        self.attempts = {
            k: v for k, v in self.attempts.items() if v and now - v[-1] <= 60
        }
        tried = self.attempts.setdefault(key, deque())
        while tried and now - tried[0] > 60:
            tried.popleft()
        if len(tried) >= ATTEMPTS or anyone and len(self.failures) >= ATTEMPTS_OVERALL:
            raise HTTPException(429, "Too many unsuccessful attempts. Wait a minute.")
        tried.append(now)
        if anyone:
            self.failures.append(now)
        return tried

    def _passed(self, tried, anyone=True):
        if tried is None:
            return
        if tried:
            tried.pop()
        if anyone and self.failures:
            self.failures.pop()

    def _check(self, db, actor, password, source):
        """The acting person's own password, for a step that raises privileges."""
        if actor and self.trusted(actor["name"]):
            return
        self._asked(actor, password)
        tried = self._begin(actor["name"], source, False)
        row = db.execute(
            "SELECT salt,pwhash FROM users WHERE name=?", (actor["name"],)
        ).fetchone()
        candidate = derive(password, row["salt"] if row else bytes(16))
        if not row or not hmac.compare_digest(row["pwhash"], candidate):
            raise HTTPException(403, "Incorrect password.")
        self._passed(tried, False)

    def confirm(self, actor, password, source=""):
        """Check the acting administrator's password before a raising step."""
        if actor and self.trusted(actor["name"]):
            return
        self._asked(actor, password)
        self._verify("signed-in", actor["name"], password, source, "Incorrect password.")

    @staticmethod
    def _asked(actor, password):
        if not actor or ":" in actor["name"]:
            # A cloud desktop's service account has no password to give.
            raise HTTPException(
                403, "An administrator has to do this on the dashboard."
            )
        if not isinstance(password, str) or not password:
            raise HTTPException(428, CONFIRM)

    @staticmethod
    def _save(db, name, role, password):
        if role not in ROLES:
            raise HTTPException(400, "Choose a valid role.")
        salt = secrets.token_bytes(16)
        pw = derive(password, salt, new=True)
        db.execute(
            "INSERT OR REPLACE INTO users VALUES (?,?,?,?)", (name, role, salt, pw)
        )
        db.execute("DELETE FROM sessions WHERE name=?", (name,))
        db.execute("DELETE FROM launcher_logins WHERE name=?", (name,))
