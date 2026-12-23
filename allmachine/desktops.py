"""Persist the dashboard desktop catalog. Docker access is confined to the manager."""

import json
import re
import secrets
import socket
import threading
import time
from contextlib import suppress

from starlette.exceptions import HTTPException

from .accounts import transaction
from .applications import Catalog
from .common import label
from .desktop_spec import (
    BUS,
    CONTROL,
    LIMIT,
    check_limits,
    prefix,
    read_small,
    valid_id,
)


def manager(request, payload=None):
    """One request to the manager. The file at payload, if any, follows it."""
    try:
        with socket.socket(socket.AF_UNIX) as sock:
            sock.settimeout(4 if request["op"] in ("list", "abilities", "app-list") else 940)
            sock.connect(str(CONTROL))
            sock.sendall(json.dumps(request).encode() + b"\n")
            if payload:
                # A manager that refused has answered already: read why.
                with suppress(BrokenPipeError, ConnectionResetError), open(payload, "rb") as file:
                    sock.sendfile(file)
            reply = json.loads(sock.makefile("rb").readline(262144))
            if "result" in reply:
                return reply["result"]
            raise HTTPException(409, reply.get("error", "Desktop operation failed."))
    except (OSError, ValueError) as exc:
        raise HTTPException(
            503, "Desktop manager unavailable. Check the manager service."
        ) from exc


# Settings that reach a running desktop without recreating it. The control
# level is checked by the dashboard on every request; CPU and memory limits
# change on the container as it runs.
LIVE = {"control", "cores", "memory"}
RESPONDERS = 8


def responders(value):
    """Chat responders of one desktop: who answers to which name, with what."""
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > RESPONDERS:
        raise ValueError(f"Use at most {RESPONDERS} chat responders.")
    result, names = [], set()
    for item in value:
        if not isinstance(item, dict):
            raise ValueError("Invalid chat responder.")
        name, run = item.get("name"), item.get("run")
        groups, allow = item.get("groups", []), item.get("allow", [])
        limit, notes = item.get("max_per_hour", 20), item.get("notes", True)
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,40}", name):
            raise ValueError("Name a responder with letters, digits, _ . and -, up to 40 characters.")
        if name.casefold() in names:
            raise ValueError(f"The responder name {name} is used twice.")
        names.add(name.casefold())
        if not isinstance(run, str) or not 1 <= len(run.strip()) <= 300 or not run.isprintable():
            raise ValueError("Give the command a responder starts, in one line of up to 300 characters.")
        if not isinstance(groups, list) or len(groups) > 16 or not all(label(g) for g in groups):
            raise ValueError("Name up to 16 chat groups.")
        if (
            not isinstance(allow, list)
            or len(allow) > 16
            or not all(
                isinstance(a, str)
                and (a == "agents" or re.fullmatch(r"(desktop|machine):[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", a))
                for a in allow
            )
        ):
            raise ValueError("Besides people, allow desktop:ID, machine:ID or agents.")
        if type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError("Choose 1 to 200 runs an hour.")
        if type(notes) is not bool:
            raise ValueError("Choose whether a responder posts notes.")
        result.append(
            dict(
                name=name, run=run.strip(), groups=groups, allow=allow,
                max_per_hour=limit, enabled=item.get("enabled") is True, notes=notes,
            )
        )
    return result


def check_names(answering, others):
    """Refuse a name that answers in the same group on another desktop: both
    would run for one mention, possibly in the same folder."""
    for mine in answering:
        for other in others:
            for theirs in other.get("responders", []):
                if (
                    not (mine["enabled"] and theirs["enabled"])
                    or mine["name"].casefold() != theirs["name"].casefold()
                ):
                    continue
                common = [g for g in theirs["groups"] if g in mine["groups"]]
                if mine["groups"] and theirs["groups"] and not common:
                    continue
                # No groups are all groups.
                where = ", ".join(common or mine["groups"] or theirs["groups"]) or "every group"
                raise ValueError(
                    f"The name {theirs['name']} already answers in {where} on the desktop "
                    f"{other['name']}. Choose another name or other groups."
                )


class Desktops:
    def __init__(self, path, graphics, call=manager):
        self.path = path
        self.call = call
        self.nodes = graphics.nodes
        self.catalog = Catalog(path)
        self.progress = None
        self.last_error = ""
        self.lock = threading.Lock()
        self.status = {}
        self.online = False
        self.pending = None
        self.error = ""
        self.removed = lambda key: None  # told when a desktop is deleted
        with transaction(path) as db:
            row = db.execute(
                "SELECT value FROM preferences WHERE name='desktops'"
            ).fetchone()
            self.items = (
                json.loads(row[0])
                if row
                else dict(
                    main=dict(
                        name="Agent desktop",
                        access="shared",
                        options=dict(
                            cores=0,
                            memory=0,
                            workspace=True,
                            apps=self.catalog.defaults(main=True),
                            **graphics.active,
                        ),
                    )
                )
            )
        for item in self.items.values():
            if "apps" not in item["options"]:
                item["options"].setdefault("hermes", False)
            item["options"] = self.catalog.options(item["options"])
        self.save(self.items)

    def save(self, items):
        with transaction(self.path) as db:
            db.execute(
                "INSERT OR REPLACE INTO preferences VALUES('desktops',?)",
                (json.dumps(items),),
            )
        self.items = items

    def allowed(self, key, user):
        item = self.items.get(key)
        return bool(
            user
            and item
            and not item.get("deleted")
            and (user["role"] == "admin" or item["access"] == "shared")
        )

    def default_url(self, user):
        # The original desktop can be removed. Older client links then use
        # the first remaining desktop accessible to the signed-in user.
        return next(
            ("/" + prefix(key) + "/" for key in self.items if self.allowed(key, user)),
            None,
        )

    def shortcuts(self, user):
        """Name and address of each desktop this user may open, for the client."""
        return [
            dict(name=item["name"], url="/" + prefix(key) + "/")
            for key, item in self.items.items()
            if self.allowed(key, user)
        ]

    def active_count(self):
        return sum(not item.get("deleted") for item in self.items.values())

    def refresh(self):
        try:
            self.status = self.call({"op": "list"})
            self.online = True
        except HTTPException:
            self.online = False
            raise

    def collect_packages(self):
        """Mirror what a desktop's Software app installed or removed.

        The desktop writes its catalog apps and added packages to its own
        bridge folder. They are only read for a desktop whose administrator
        allowed in-desktop installs, the apps must be catalog entries and the
        packages validated names. Nothing is recreated: the desktop already
        matches, and the lists are what the next recreation installs.
        """
        items = self.items
        for key, item in self.items.items():
            if item.get("deleted") or not item["options"].get("software"):
                continue
            try:
                found = json.loads(read_small(BUS / key / "packages.json", 32768))
                options = self.catalog.options(
                    dict(
                        item["options"],
                        apps=found["apps"],
                        packages=found["packages"],
                    )
                )
            except (OSError, ValueError, KeyError, TypeError):
                continue
            if options != item["options"]:
                items = {**items, key: dict(item, options=options)}
        if items is not self.items:
            self.save(items)

    def watch(self):
        # Manager startup can lag the dashboard. Never restart a running
        # desktop when the dashboard is recreated or upgraded.
        while True:
            try:
                with self.lock:
                    self.refresh()
                    self.collect_packages()
                    default = self.items.get("main")
                    if (
                        default
                        and not default.get("deleted")
                        and not default.get("stopped")
                        and "main" not in self.status
                    ):
                        self.call(
                            dict(
                                op="start",
                                id="main",
                                options=self.items["main"]["options"],
                            )
                        )
                        self.refresh()
                    self.error = ""
            except HTTPException as exc:
                if self.error != exc.detail:
                    print("Desktop manager:", exc.detail, flush=True)
                self.error = exc.detail
            time.sleep(4 if not self.error else 10)

    def start(self):
        threading.Thread(target=self.watch, daemon=True).start()

    def visible(self, user, *, admin=False):
        result = []
        for key, item in self.items.items():
            if not self.allowed(key, user):
                continue
            state = self.status.get(key, {})
            phase = state.get("state", "missing") if self.online else "unknown"
            if phase == "running":
                phase = state["health"]
            if self.pending == key:
                phase = "updating"
            row = dict(
                id=key,
                name=item["name"],
                url="/" + prefix(key) + "/",
                status=phase,
                workspace=item["options"]["workspace"],
            )
            if admin:
                row.update(
                    options=dict(
                        item["options"],
                        apps=sorted(set(item["options"]["apps"]) | self.catalog.pinned),
                    ),
                    access=item["access"],
                    responders=item.get("responders", []),
                    outdated=state.get("outdated", False),
                    apps_checked=item.get("apps_checked"),
                )
            result.append(row)
        return result

    def describe(self, user):
        progress = self.progress
        if progress:
            try:
                note = read_small(BUS / progress["id"] / "install.txt", 960)[:240]
                if note != "Ready":
                    progress = dict(progress, step=note)
            except OSError:
                pass
        return dict(
            catalog=self.catalog.describe(),
            progress=progress,
            items=self.visible(user, admin=True),
            homes=[
                dict(id=k, name=v["name"])
                for k, v in self.items.items()
                if v.get("deleted")
            ],
            nodes=self.nodes,
            live_limits=self.live_limits() if self.online else False,
            online=self.online,
            error=self.last_error or self.error,
            limit=LIMIT,
        )

    def live_limits(self):
        """Whether this host's manager changes CPU and memory limits in place."""
        try:
            return self.call({"op": "abilities"}).get("limits") is True
        except (HTTPException, OSError, ValueError, AttributeError):
            return False

    def responders_of(self, key):
        """What the responder service inside one desktop is to run now."""
        item = self.items.get(key) if valid_id(key) else None
        if not item or item.get("deleted"):
            return []
        return [r for r in item.get("responders", []) if r["enabled"]]

    def graphics(self):
        if "main" not in self.items or self.items["main"].get("deleted"):
            return None
        options = self.items["main"]["options"]
        try:
            probe = json.loads(read_small(BUS / "main" / "graphics-status.json", 65536))
        except (OSError, ValueError):
            probe = None
        return dict(
            nodes=self.nodes,
            active={k: options[k] for k in ("node", "render", "encode")},
            probe=probe,
        )

    def update_graphics(self, body):
        if body.get("restart") is not True:
            raise HTTPException(400, "Confirm the desktop restart.")
        values = body.get("values")
        if not isinstance(values, dict) or set(values) != {"node", "render", "encode"}:
            raise HTTPException(400, "Invalid GPU options.")
        if not self.graphics():
            raise HTTPException(409, "Choose graphics settings on an active desktop.")
        main = self.items["main"]
        if values == self.graphics()["active"]:
            return False
        self.change(
            dict(
                op="edit",
                id="main",
                name=main["name"],
                access=main["access"],
                options={**main["options"], **values},
            )
        )
        return True

    def check_jobs(self):
        with transaction(self.path) as db:
            if db.execute(
                "SELECT 1 FROM jobs WHERE status IN ('queued','running') LIMIT 1"
            ).fetchone():
                raise HTTPException(409, "Wait for active jobs to finish.")

    def purge(self, key, item, body):
        if body.get("permanent") is not True or body.get("confirm") != item["name"]:
            raise ValueError("Type the desktop name to permanently delete its home.")
        self.call(dict(op="purge", id=key))
        self.save({k: v for k, v in self.items.items() if k != key})
        return dict(id=key)

    def remove(self, key, item, body):
        if type(body.get("permanent", False)) is not bool:
            raise ValueError("Choose whether to keep this home.")
        if body.get("confirm") != item["name"]:
            raise ValueError("Confirm the current desktop name.")
        if item["options"]["workspace"]:
            self.check_jobs()
        self.pending = key
        self.call(dict(op="delete", id=key))
        # A saved home keeps its files and apps, not its power: whoever
        # restores it starts from no control and grants it again on purpose.
        kept = dict(item, options=dict(item["options"], control="off"))
        self.save({**self.items, key: dict(kept, deleted=True, stopped=True)})
        self.removed(key)
        if body.get("permanent"):
            self.purge(key, item, body)
        self.refresh()
        return dict(id=key)

    def provision(self, key, item, action):
        self.call(dict(op=action, id=key, options=item["options"]))
        if action == "update-apps":
            item = dict(item, apps_checked=int(time.time()))
        else:
            item = {k: v for k, v in item.items() if k != "apps_checked"}
        self.save({**self.items, key: dict(item, deleted=False, stopped=False)})
        self.refresh()

    def provisioning_thread(self, key, item, action):
        try:
            self.provision(key, item, action)
        except HTTPException as exc:
            self.last_error = f"{item['name']} · {exc.detail}"
        except Exception as exc:
            print("Desktop preparation failed", type(exc).__name__, flush=True)
            self.last_error = "Desktop preparation failed. Check the manager logs."
        finally:
            self.progress = None
            self.pending = None
            self.lock.release()

    def change(self, body, limit=None):
        """Apply one desktop action.

        limit, for a request made by a cloud desktop, takes the request and
        the current desktops and returns the request it is allowed to make.
        It runs here, under the lock, so it always judges the state the
        change is applied to and not one read a moment earlier.
        """
        if not self.lock.acquire(timeout=2):
            raise HTTPException(409, "The desktop manager is busy. Try again shortly.")
        deferred = False
        try:
            if limit:
                body = limit(dict(body), self.items)
            self.refresh()
            op = body.get("op")
            self.last_error = ""
            if op == "add-app":
                return self.catalog.add(body.get("name"), body.get("package"))
            key = body.get("id")
            if op == "create":
                if self.active_count() >= LIMIT:
                    raise ValueError("Desktop limit reached.")
                key = "d" + secrets.token_hex(8)
            elif not valid_id(key) or key not in self.items:
                raise ValueError("Choose an existing desktop.")
            item = self.items.get(key)
            if item and item.get("deleted"):
                if op == "purge":
                    return self.purge(key, item, body)
                if op != "restore":
                    raise ValueError("Choose a saved home to restore.")
                if self.active_count() >= LIMIT:
                    raise ValueError("Desktop limit reached.")
                if any(
                    v["name"].casefold() == item["name"].casefold()
                    and not v.get("deleted")
                    for v in self.items.values()
                ):
                    raise ValueError(
                        "Rename the active desktop with this name before restoring."
                    )
                action = "restore"
            elif op == "delete":
                return self.remove(key, item, body)
            elif op in ("create", "edit", "recreate"):
                name = body.get("name")
                access = body.get("access")
                opts = self.catalog.options(body.get("options"))
                # The dashboard can drop packages added inside the desktop,
                # never add any: those come only from the desktop itself.
                kept = item["options"]["packages"] if item else []
                opts["packages"] = [p for p in kept if p in opts["packages"]]
                if (
                    not label(name)
                    or len(name) > 48
                    or any(
                        v["name"].casefold() == name.casefold()
                        for k, v in self.items.items()
                        if k != key and not v.get("deleted")
                    )
                ):
                    raise ValueError(
                        "Use a unique desktop name of up to 48 characters."
                    )
                if access not in ("admin", "shared"):
                    raise ValueError("Choose who can open the desktop.")
                check_limits(opts)
                if opts["node"] and opts["node"] not in self.nodes:
                    raise ValueError("GPU unavailable.")
                if key == "main" and (not opts["workspace"] or access != "shared"):
                    raise ValueError(
                        "The default desktop follows the shared desktop access policy."
                    )
                changed = (
                    {k for k in opts if item["options"].get(k) != opts[k]} if item else set()
                )
                limits = changed & {"cores", "memory"}
                # A limit cannot be taken away from a running container, and
                # an older manager cannot change one in place at all.
                live = changed <= LIVE and all(opts[k] for k in limits) and (
                    not limits or self.live_limits()
                )
                answering = (
                    responders(body["responders"])
                    if "responders" in body
                    else (item or {}).get("responders", [])
                )
                # Not for other settings, which a clash that is there already must not
                # block. One that was stored before there were notes posts them.
                stored = [{"notes": True, **r} for r in (item or {}).get("responders", [])]
                if "responders" in body and answering != stored:
                    check_names(
                        answering,
                        [v for k, v in self.items.items() if k != key and not v.get("deleted")],
                    )
                item = dict(name=name, access=access, options=opts)
                if answering:
                    item["responders"] = answering
                action = (
                    "start"
                    if op == "create"
                    else "apply"
                    if op == "recreate" or (changed and not live)
                    else "limits"
                    if limits and key in self.status
                    else None
                )
                if action in (None, "limits") and self.items[key].get("apps_checked"):
                    item["apps_checked"] = self.items[key]["apps_checked"]
                if action in (None, "limits") and self.items[key].get("stopped"):
                    item["stopped"] = True
            elif op in ("start", "stop", "restart", "apply", "update-apps"):
                action = op
            else:
                raise ValueError("Invalid desktop action.")
            if action in ("stop", "restart", "apply", "update-apps") and (
                item["options"]["workspace"] or self.items[key]["options"]["workspace"]
            ):
                self.check_jobs()
            self.pending = key
            if action in ("apply", "restore", "update-apps") or (
                action in ("start", "restart") and key not in self.status
            ):
                # Record the random ID before the manager can create a home.
                # A failed first install remains editable and removable.
                if op == "create":
                    self.save({**self.items, key: dict(item, stopped=True)})
                # Package installations can outlast an HTTP proxy timeout. The
                # worker keeps the same catalog lock until commit or rollback.
                if self.call is manager:
                    self.progress = dict(
                        id=key, name=item["name"], step="Preparing desktop"
                    )
                    thread = threading.Thread(
                        target=self.provisioning_thread,
                        args=(key, item, action),
                        daemon=True,
                    )
                    thread.start()
                    deferred = True
                    return dict(id=key, pending=True)
                self.provision(key, item, action)
                return dict(id=key)
            if action == "limits":
                self.call(dict(op=action, id=key, options=item["options"]))
            elif action:
                self.call(dict(op=action, id=key, options=item["options"]))
                item = dict(item, stopped=action == "stop")
            self.save({**self.items, key: item})
            self.refresh()
            return dict(id=key)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        finally:
            if not deferred:
                self.pending = None
                self.lock.release()
