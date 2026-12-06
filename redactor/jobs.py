from threading import Condition


class Stopped(Exception):
    pass


class RunControl:
    """Pause or cancel at checkpoints without interrupting an output write."""
    def __init__(self):
        self.condition = Condition()
        self.paused = False
        self.cancelled = False

    def toggle(self):
        with self.condition:
            self.paused = not self.paused
            self.condition.notify_all()

    def cancel(self):
        with self.condition:
            self.cancelled = True
            self.condition.notify_all()

    def checkpoint(self):
        with self.condition:
            self.condition.wait_for(lambda: not self.paused or self.cancelled)
            if self.cancelled:
                raise Stopped()
