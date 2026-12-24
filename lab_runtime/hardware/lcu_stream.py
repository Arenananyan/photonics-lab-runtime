"""LCU byte-stream driver. Simulator by default. No state here proves the beam is off."""
import threading
import time

MIN_PWM, PERIOD, HEARTBEAT_TIMEOUT = 25, 0.05, 1.0


class SimPort:
    """Fake Arduino running the watchdog firmware."""
    def __init__(self, cap=25, heartbeat=b"W"):
        self.cap, self.heartbeat = cap, heartbeat
        self.value, self.last, self.unplugged = 0, time.monotonic(), False

    def write(self, data):
        if self.unplugged:
            raise OSError("unplugged")
        for v in data:
            self.value = 0 if v < MIN_PWM else min(v, self.cap)
        self.last = time.monotonic()

    def read_available(self):
        if self.unplugged:
            raise OSError("unplugged")
        return self.heartbeat

    def output(self):
        return 0 if time.monotonic() - self.last > 0.5 else self.value

    def close(self):
        pass


class SerialPort:
    """Real hardware (pip install pyserial). Opening may reset the board, so wait."""
    def __init__(self, name):
        import serial
        self.s = serial.Serial(name, 9600, timeout=0, write_timeout=0.2)
        time.sleep(2)
        self.s.reset_input_buffer()

    def write(self, data):
        self.s.write(data)

    def read_available(self):
        return self.s.read(self.s.in_waiting)

    def close(self):
        self.s.close()


class Lcu:
    def __init__(self, port, cap=25, max_on_s=30, confirm=lambda value: False):
        if not MIN_PWM <= cap <= 255:
            raise ValueError("cap must be 25..255")
        self.port, self.cap, self.max_on_s, self.confirm = port, cap, max_on_s, confirm
        self.value, self.setting, self.deadline = 0, MIN_PWM, 0.0
        self.fault, self.seen = None, None
        self.lock, self.stop = threading.RLock(), threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        start = time.monotonic()
        while not self.stop.is_set():
            try:
                with self.lock:
                    now = time.monotonic()
                    data = self.port.read_available()
                    if b"1" in data:
                        raise OSError("original firmware: no watchdog")
                    if b"W" in data:
                        self.seen = now
                    if now - (self.seen or start) > HEARTBEAT_TIMEOUT:
                        raise OSError("watchdog heartbeat lost")
                    if self.value and now >= self.deadline:
                        self.value = 0
                    self.port.write(bytes([self.value]))
            except Exception as exc:  # stop sending; the firmware watchdog cuts PWM
                self.fault, self.value = str(exc), 0
                return
            self.stop.wait(PERIOD)

    def set_power(self, value):
        with self.lock:
            if type(value) is not int or not MIN_PWM <= value <= self.cap:
                raise ValueError(f"value must be {MIN_PWM}..{self.cap}")
            if self.value and value > self.value:
                raise ValueError("turn off before raising power")
            self.setting = value
            if self.value:
                self.value = value

    def laser_on(self):
        wanted = self.setting
        if not self.confirm(wanted):  # must be answered by a person, not the model
            raise PermissionError("operator did not confirm")
        with self.lock:
            if self.fault or self.stop.is_set() or self.seen is None or wanted != self.setting:
                raise RuntimeError(self.fault or "not ready; check status and retry")
            self.value, self.deadline = wanted, time.monotonic() + self.max_on_s

    def laser_off(self):
        with self.lock:
            self.value = 0

    def status(self):
        with self.lock:
            return {"requested": self.value, "fault": self.fault, "emission": "unknown"}

    def close(self):
        self.stop.set()
        self.thread.join(1)
        try:
            for _ in range(3):
                self.port.write(b"\x00")
                time.sleep(PERIOD)
        except Exception:
            pass
        self.port.close()
