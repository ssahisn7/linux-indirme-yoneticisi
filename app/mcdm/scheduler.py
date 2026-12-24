"""Scheduler: start / pause downloads at set times every day, the one-shot "when done" action
(quit, sleep, shut down) and keeping the computer awake while downloads run."""
import datetime

from PySide6.QtCore import QObject, QTimer, Signal

from .system import keep_awake, power_action

AFTER_DONE = ("none", "quit", "sleep", "shutdown")
# English source texts; translated with i18n._ where shown.
AFTER_DONE_LABELS = [("none", "Do nothing"), ("quit", "Quit the app"), ("sleep", "Sleep"),
                     ("shutdown", "Shut down the computer")]

# A start / stop time still fires if the PC was asleep or the app busy at that minute, but not hours later.
GRACE_MINUTES = 15


def parse_time(text):
    try:
        h, m = (int(x) for x in str(text).strip().split(":"))
        if 0 <= h < 24 and 0 <= m < 60:
            return h, m
    except ValueError:
        pass
    return None


def due(now, hhmm, last_fired):
    """True when today's hh:mm has passed within GRACE_MINUTES and it has not fired today yet."""
    t = parse_time(hhmm)
    if not t:
        return False
    at = now.replace(hour=t[0], minute=t[1], second=0, microsecond=0)
    return at <= now < at + datetime.timedelta(minutes=GRACE_MINUTES) and last_fired != now.date()


class Scheduler(QObject):
    when_done = Signal(str)        # action; the UI shows a cancellable countdown and then calls run_action()

    def __init__(self, store, settings):
        super().__init__()
        self.store = store
        self.settings = settings
        self._fired = {"start": None, "stop": None}
        self._busy = False
        self._awake = False
        self._timer = QTimer(self)
        self._timer.setInterval(5000)
        self._timer.timeout.connect(self._tick)
        self._timer.start()
        store.changed.connect(self._check_done)

    def has_work(self):
        seasons = getattr(self.store, "season_queue", None)
        job = seasons.current() if seasons else None
        queue = getattr(self.store, "animecix_queue", None)   # episodes still waiting for their link
        animelist = getattr(self.store, "animelist", None)    # series the running Anime listesi goes on with
        return (any(i.is_active or i.state == "queued" for i in self.store.items) or
                bool(queue and queue.has_work()) or bool(animelist and animelist.has_work()) or
                bool(job and job["state"] not in ("paused", "failed", "completed")))

    # ---------- timed start / stop ----------

    def _tick(self, now=None):
        now = now or datetime.datetime.now()
        s = self.settings
        if s.scheduleStartEnabled and due(now, s.scheduleStartTime, self._fired["start"]):
            self._fired["start"] = now.date()
            self.store.resume_all()
            self.store.pump_queue()
        if s.scheduleStopEnabled and due(now, s.scheduleStopTime, self._fired["stop"]):
            self._fired["stop"] = now.date()
            self.store.pause_all()
        self._keep_awake(self.has_work())

    def _keep_awake(self, on):
        if on == self._awake:
            return
        self._awake = on
        try:
            keep_awake(on)
        except Exception:
            pass

    # ---------- when done ----------

    def _check_done(self):
        busy = self.has_work()
        was, self._busy = self._busy, busy
        if was and not busy and self.settings.afterDone in AFTER_DONE[1:] \
                and self.store.last_finish_reason in ("completed", "failed"):
            action = self.settings.afterDone
            self.settings.afterDone = "none"   # one-shot: never surprises the next day
            self.when_done.emit(action)

    @staticmethod
    def run_action(action):
        power_action(action)
