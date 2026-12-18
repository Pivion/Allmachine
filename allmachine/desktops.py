"""Persist the dashboard desktop catalog. Docker access is confined to the manager."""

import json
import secrets
import socket
import threading
import time

from starlette.exceptions import HTTPException

from .accounts import transaction
from .common import label
from .desktop_spec import BUS, CONTROL, LIMIT, check_limits, prefix, valid_id


def manager(request):
    try:
        with socket.socket(socket.AF_UNIX) as sock:
            sock.settimeout(100 if request["op"] != "list" else 4)
            sock.connect(str(CONTROL))
            sock.sendall(json.dumps(request).encode() + b"\n")
            reply = json.loads(sock.makefile("rb").readline(32768))
            if "result" in reply:
                return reply["result"]
            raise HTTPException(409, reply.get("error", "Desktop operation failed."))
    except (OSError, ValueError) as exc:
        raise HTTPException(
            503, "Desktop manager unavailable. Check the manager service."
        ) from exc


class Desktops:
    def __init__(self, path, graphics, call=manager, bundled=False):
        self.path = path
        self.call = call
        self.nodes = graphics.nodes
        self.lock = threading.Lock()
        self.status = {}
        self.online = False
        self.pending = None
        self.error = ""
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
                            hermes=bundled,
                            **graphics.active,
                        ),
                    )
                )
            )
        for item in self.items.values():
            item["options"].setdefault("hermes", bundled)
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
            user and item and (user["role"] == "admin" or item["access"] == "shared")
        )

    def refresh(self):
        try:
            self.status = self.call({"op": "list"})
            self.online = True
        except HTTPException:
            self.online = False
            raise

    def watch(self):
        # Manager startup can lag the dashboard. Never restart a running
        # desktop when the dashboard is recreated or upgraded.
        while True:
            try:
                with self.lock:
                    self.refresh()
                    if "main" not in self.status and not self.items["main"].get(
                        "stopped"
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
                    options=item["options"],
                    access=item["access"],
                    outdated=state.get("outdated", False),
                )
            result.append(row)
        return result

    def describe(self, user):
        return dict(
            items=self.visible(user, admin=True),
            nodes=self.nodes,
            online=self.online,
            error=self.error,
            limit=LIMIT,
        )

    def graphics(self):
        options = self.items["main"]["options"]
        try:
            probe = json.loads((BUS / "main" / "graphics-status.json").read_text())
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

    def change(self, body):
        if not self.lock.acquire(timeout=2):
            raise HTTPException(409, "The desktop manager is busy. Try again shortly.")
        try:
            self.refresh()
            op = body.get("op")
            key = body.get("id")
            if op == "create":
                if len(self.items) >= LIMIT:
                    raise ValueError("Desktop limit reached.")
                key = "d" + secrets.token_hex(8)
            elif not valid_id(key) or key not in self.items:
                raise ValueError("Choose an existing desktop.")
            item = self.items.get(key)
            if op in ("create", "edit"):
                name = body.get("name")
                access = body.get("access")
                opts = body.get("options")
                if (
                    not label(name)
                    or len(name) > 48
                    or any(
                        v["name"].casefold() == name.casefold()
                        for k, v in self.items.items()
                        if k != key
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
                changed = item and item["options"] != opts
                item = dict(name=name, access=access, options=opts)
                action = "start" if op == "create" else "apply" if changed else None
                if not action and self.items[key].get("stopped"):
                    item["stopped"] = True
            elif op in ("start", "stop", "restart", "apply"):
                action = op
            else:
                raise ValueError("Invalid desktop action.")
            if action in ("stop", "restart", "apply") and (
                item["options"]["workspace"] or self.items[key]["options"]["workspace"]
            ):
                with transaction(self.path) as db:
                    if db.execute(
                        "SELECT 1 FROM jobs WHERE status IN ('queued','running') LIMIT 1"
                    ).fetchone():
                        raise HTTPException(409, "Wait for active jobs to finish.")
            self.pending = key
            if action:
                self.call(dict(op=action, id=key, options=item["options"]))
                item = dict(item, stopped=action == "stop")
            self.save({**self.items, key: item})
            self.refresh()
            return dict(id=key)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        finally:
            self.pending = None
            self.lock.release()
