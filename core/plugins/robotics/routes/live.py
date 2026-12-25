"""The Robotics page's live line: every robot's state, position, lidar view and path down; the person's
hands (drive, stop, free, go, places, compass) up.

Down (each carries "robot", the device id):
  {"t":"fleet","robots":[...]}     at the start and whenever a robot comes or goes
  {"t":"state", ...}               a robot as fleet.public() gives it, when something about it changes
  {"t":"pose","placed","pose":[x,y,th],"fit","batt","nav2","pts":[x,y,...]|null}     each lidar turn
  {"t":"path","pts":[[x,y],...]}   the navigator's planned way
  {"t":"note","text"}              a sentence for the person (a refusal, a reason)
Up ({"a": ..., "robot": id}):
  v {x,y,w}  kill  free  stop  go {place,face} or {x,y,th}  mark {name}  add {name,x,y,th}
  rename {was,name}  delete {name}  face {name,th}  south  learn {on,auto}  unlearn  find  erase {x0,y0,x1,y1}  here {x,y,th}
  turn {deg} (+ is left)  gesture {name}
"""
import asyncio, importlib

fleet = importlib.import_module("plugins.robotics.fleet")


async def live(websocket, settings):
    loop, q, subs = asyncio.get_running_loop(), asyncio.Queue(maxsize=400), {}

    def push(m):
        def put():
            if not q.full():                     # a page that cannot keep up misses frames, never holds a robot's line
                q.put_nowait(m)
        loop.call_soon_threadsafe(put)

    def match():
        """Listen to every robot there is now; returns True when the list changed."""
        now = {r.id: r for r in fleet.robots()}
        changed = set(now) != set(subs)
        for rid in [i for i in subs if i not in now]:
            subs.pop(rid)()
        for rid, r in now.items():
            if rid not in subs:
                subs[rid] = fleet.listen(r, push)
        return changed

    async def down():
        while True:
            await websocket.send_json(await q.get())

    async def roster():
        while True:
            if await asyncio.to_thread(match):
                push({"t": "fleet", "robots": [fleet.public(r) for r in fleet.robots()]})
            await asyncio.sleep(3)

    def act(m):
        a = m.get("a")
        try:
            r = fleet.find(m.get("robot"))
            if a == "v":
                fleet.drive(r, m.get("x") or 0, m.get("y") or 0, m.get("w") or 0)
            elif a == "kill":
                fleet.kill(r)
            elif a == "free":
                fleet.free(r)
            elif a == "stop":
                fleet.stop(r)
            elif a == "go":
                fleet.go(r, place=m.get("place") or "", face=m.get("face") or "", x=m.get("x"), y=m.get("y"), th=m.get("th"))
            elif a == "mark":
                fleet.mark(r, op="mark", name=m.get("name") or "")
            elif a == "add":
                fleet.mark(r, op="add", name=m.get("name") or "", x=float(m["x"]), y=float(m["y"]), th=m.get("th"))
            elif a == "rename":
                fleet.mark(r, op="rename", was=m.get("was") or "", name=m.get("name") or "")
            elif a == "delete":
                fleet.mark(r, op="delete", name=m.get("name") or "")
            elif a == "face":
                fleet.mark(r, op="face", name=m.get("name") or "", th=m.get("th"))
            elif a == "south":
                fleet.mark(r, op="south")
            elif a == "learn":
                fleet.learn(r, m.get("on"), m.get("auto"))
            elif a == "unlearn":
                fleet.unlearn(r)
            elif a == "find":
                fleet.find_again(r)
            elif a == "here":
                fleet.here(r, m["x"], m["y"], m["th"])
            elif a == "turn":
                fleet.ask_move(r, turn=float(m["deg"]))
            elif a == "gesture":
                fleet.ask_move(r, name=str(m.get("name") or ""))
            elif a == "erase":
                fleet.erase(r, m["x0"], m["y0"], m["x1"], m["y1"])
        except fleet.Problem as e:
            push({"t": "note", "robot": m.get("robot"), "text": str(e)})
        except (KeyError, TypeError, ValueError):
            pass

    match()
    await websocket.send_json({"t": "fleet", "robots": [fleet.public(r) for r in fleet.robots()]})
    tasks = [asyncio.create_task(down()), asyncio.create_task(roster())]
    try:
        while True:
            m = await websocket.receive_json()
            if isinstance(m, dict):
                act(m)
    finally:
        for t in tasks:
            t.cancel()
        for off in subs.values():
            off()
