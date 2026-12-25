"""The errand: one trip of one robot, and the word that comes back.

Started by the "go" device action (drive.py), in the chat Sapphire asked from. It waits for the robot's
navigator, sends it, watches the trip, and reports once: it has arrived, or why it has not and where it
stands now. Stopping the agent calls the trip off. Nothing leaves the house: the robot is on the LAN.
"""
import importlib, time

from core.agents.base import Agent as BaseAgent

LONGEST = 20 * 60                                # a trip that has not ended by then is called off


class Agent(BaseAgent):
    def run(self, mission):
        fleet = importlib.import_module("plugins.robotics.fleet")
        o = self.options
        try:
            r = fleet.find(o.get("robot") or "")
            self.event("note", f"waiting for {r.label}'s navigator")
            why = fleet.wait_ready(r, cancelled=lambda: bool(self.cancelled))
            if self.cancelled:
                return
            if why:
                return self.report(f"{r.label} did not set off: {why}. " + fleet.where(r))
            name, after = fleet.go(r, place=o.get("place") or "", face=o.get("face") or "")
        except fleet.Problem as e:
            return self.report(str(e))
        mine, until, noted = r.goal_n, time.time() + LONGEST, 0.0
        freeing = "A person frees it: the wake word and 'enable robot', or Free in the Robotics app."
        while True:
            if self.cancelled:
                if r.goal_n == mine:
                    fleet.stop(r)
                return
            if r.goal_n != mine:
                return self.report(f"{r.label}'s trip to {name} gave way to a newer order.")
            nav = fleet.wait_nav(r, after, 1.0)
            if not nav:
                if not r.on or not r.s["up"]:
                    return self.report(f"{r.label}'s navigator went away during its trip to {name}. " + fleet.where(r))
                if time.time() > until:
                    fleet.stop(r)
                    return self.report(f"{r.label} had not reached {name} after {LONGEST // 60} minutes and was told to stand still. " + fleet.where(r))
                continue
            after, state = nav["n"], nav["state"]
            if state == "going":
                if time.time() - noted > 5 and isinstance(nav.get("left"), (int, float)):
                    noted = time.time()
                    self.event("note", f"{nav['left']:.1f} m to go")
                continue
            time.sleep(0.6)                      # let its last position and the hub's word (stopped, and why) land
            s = r.s
            if state == "arrived":
                way = fleet.heading_word(r, s["pose"][2]) if s["pose"] else ""
                batt = f" Battery {s['batt'] / 1000:.1f} V (about {fleet.public(r)['pct']}%)." if s["batt"] else ""
                return self.report(f"{r.label} has arrived at {name}" + (f", facing {way}." if way else ".") + batt)
            if s["killed"]:
                return self.report(f"{r.label} was stopped on its way to {name}: {s['why'] or 'no reason given'}. {fleet.where(r)} {freeing}")
            if state == "cancelled":
                return self.report(f"{r.label}'s trip to {name} was called off. " + fleet.where(r))
            return self.report(f"{r.label} did not get to {name}: {nav.get('why') or 'the navigator gave no reason'}. " + fleet.where(r))
