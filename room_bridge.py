"""Talk to agents in a room of the agent-rooms server on this machine (the same way highflowlab's
room_bridge.py does): the page's message goes into the room as the user, @-ing a member, and the
member's answers come back from the room's history.

Which room: the one this tool is attached to in the rooms server (its tool entry has this repo or this
page's port), unless SAMPLEPICK_ROOM / settings "room" names one. Optional settings, all with defaults:
    rooms_url (SAMPLEPICK_ROOMS_URL)   http://127.0.0.1:8775
    rooms_user (SAMPLEPICK_ROOMS_USER) the rooms install's ROOMS_USER_ID, else "user"
"""
import json
import os
import urllib.error
import urllib.parse
import urllib.request

import config
import room_link

PORT = 0  # the page's port, set by server.main (to find this tool's entry when the repo matches several)


def conf() -> dict:
    s = config.settings()
    user = (os.environ.get("SAMPLEPICK_ROOMS_USER") or s.get("rooms_user")
            or room_link.rooms_env().get("ROOMS_USER_ID") or "user")
    return {"url": (os.environ.get("SAMPLEPICK_ROOMS_URL") or s.get("rooms_url") or "http://127.0.0.1:8775").rstrip("/"),
            "room": os.environ.get("SAMPLEPICK_ROOM") or s.get("room") or "", "user": user}


def _call(method: str, path: str, **params):
    c = conf()
    params["as"] = c["user"]
    url = c["url"] + path
    data = None
    if method == "GET":
        url += "?" + urllib.parse.urlencode(params)
    else:
        data = json.dumps(params, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        payload = json.loads(e.read().decode("utf-8") or "{}")
    if not payload.get("ok"):
        raise RuntimeError(payload.get("error") or "the rooms server answered with an error")
    return payload["result"]


def room_id() -> str:
    """The room this tool is attached to ('' when none / no rooms server)."""
    c = conf()
    if c["room"]:
        return c["room"]
    try:
        tools = _call("GET", "/api/tools")
    except (urllib.error.URLError, OSError, RuntimeError, ValueError):
        return ""
    here = os.path.realpath(config.HERE)
    mine = [t for t in tools if t.get("rooms") and t.get("repo") and os.path.realpath(os.path.expanduser(t["repo"])) == here]
    if PORT and len(mine) > 1:
        mine = [t for t in mine if f":{PORT}/" in (t.get("url") or "") + "/"] or mine
    return mine[0]["rooms"][0] if mine else ""


def room() -> dict:
    """{id, name, members: [{name, kind, online, off, session, account, model, background}]}, or {} when there
    is no room. account: the rooms server's name for the login; model '' = that account's default; background:
    resumed by the rooms server (its model can be changed with `room model`), not a window someone opened."""
    rid = room_id()
    if not rid:
        return {}
    try:
        r = _call("GET", f"/api/rooms/{rid}")
    except (urllib.error.URLError, OSError, RuntimeError, ValueError):
        return {}
    return {"id": rid, "name": r.get("name", ""),
            "members": [{"name": m["name"], "kind": m.get("kind", ""), "online": bool(m.get("online")),
                         "off": bool(m.get("off")), "session": m.get("session", ""),
                         "account": m.get("account") or "", "model": m.get("model") or "",
                         "background": bool(m.get("background"))}
                        for m in r.get("members", [])]}


def send(name: str, text: str, via: str = "") -> int:
    """Post as the user, @-ing `name`; returns the post's seq. via: what the room shows it was sent through
    ("<user> (via …)"), so a message relayed by this tool is not taken for one the user typed in the room."""
    rid = room_id()
    if not rid:
        raise RuntimeError("this tool is not attached to a room")
    out = _call("POST", f"/api/rooms/{rid}/post", text=f"@{name} {text}", **({"via": via} if via else {}))
    return int(out.get("seq") or 0)


def replies(name: str, since: int) -> list:
    """Posts by `name` after seq `since`: [{seq, at, text}]."""
    rid = room_id()
    if not rid:
        return []
    events = _call("GET", f"/api/rooms/{rid}/history", since=since, limit=200)
    return [{"seq": e["seq"], "at": e["at"], "text": e["text"]}
            for e in events if e.get("type") == "post" and e.get("from_name") == name and e["seq"] > since]
