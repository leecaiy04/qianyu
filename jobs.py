from threading import Event

from PyQt5 import QtCore as Core


class Job(Core.QRunnable):
    def __init__(self, channel, work):
        super().__init__()
        self.channel = channel
        self.work = work
        self.stop = Event()

    def run(self):
        result = error = None
        try:
            if not self.stop.is_set():
                result = self.work(self.stop.is_set)
        except Exception as failure:
            error = str(failure) or type(failure).__name__
        self.channel.done.emit(result, error)


class Channel(Core.QObject):
    done = Core.pyqtSignal(object, object)

    def __init__(self, parent):
        super().__init__(parent)
        self.current = self.pending = self.callback = None
        self.done.connect(self.finish, Core.Qt.QueuedConnection)

    def cancel(self):
        self.pending = None
        if self.current:
            self.current.stop.set()

    def submit(self, work, callback):
        if self.current:
            self.cancel()
            self.pending = (work, callback)
            return
        self.callback = callback
        self.current = Job(self, work)
        Core.QThreadPool.globalInstance().start(self.current)

    def finish(self, result, error):
        cancelled = self.current.stop.is_set()
        callback, pending = self.callback, self.pending
        self.current = self.callback = self.pending = None
        if pending:
            self.submit(*pending)
        elif not cancelled:
            callback(result, error)
