"""One local serial connection with bounded UTF-8 RX/TX history.

Opening is explicit. No board reset, firmware upload, auto-send, or persistence
is performed here. The service serializes connection changes with uploads.
"""
from collections import deque
import codecs
from datetime import datetime, timezone
import threading
import serial

BAUD_RATES = (300, 600, 750, 1200, 2400, 4800, 9600, 19200, 31250, 38400, 57600,
              74880, 115200, 230400, 250000, 460800, 500000, 921600, 1000000, 2000000)
MAX_LOG_CHARS = 256 * 1024


class SerialMonitor:
    def __init__(self, factory=None):
        self.factory = factory or serial.Serial
        self.lock = threading.RLock()
        self.connection = None
        self.thread = None
        self.stop = None
        self.port = None
        self.baud = 115200
        self.error = None
        self.entries = deque()
        self.characters = 0
        self.sequence = 0
        self.rx_bytes = 0
        self.tx_bytes = 0

    def _append(self, direction, text):
        if not text: return
        with self.lock:
            self.sequence += 1
            self.entries.append({"id": self.sequence, "direction": direction, "text": text,
                                 "time": datetime.now(timezone.utc).isoformat()})
            self.characters += len(text)
            while self.characters > MAX_LOG_CHARS or len(self.entries) > 1024:
                self.characters -= len(self.entries.popleft()["text"])

    def connect(self, port, baud):
        if not isinstance(port, str) or not port:
            raise ValueError("연결할 시리얼 포트를 선택하세요.")
        if type(baud) is not int or baud not in BAUD_RATES:
            raise ValueError("지원하는 통신 속도를 선택하세요.")
        self.disconnect()
        connection = self.factory(port=None, baudrate=baud, timeout=.1, write_timeout=1)
        try:
            connection.dtr = False
            connection.rts = False
            connection.port = port
            connection.open()
        except Exception as exc:
            connection.close()
            raise ValueError("포트를 열지 못했습니다. 다른 시리얼 프로그램의 연결을 닫고 다시 연결하세요. " + str(exc)) from exc
        with self.lock:
            self.connection = connection
            self.port, self.baud, self.error = port, baud, None
            self.stop = threading.Event()
            self.thread = threading.Thread(target=self._read, args=(connection, self.stop), daemon=True)
            self.thread.start()
        self._append("status", f"{port} · {baud} baud 연결\n")
        return self.snapshot()

    def _read(self, connection, stop):
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        try:
            while not stop.is_set():
                raw = connection.read(min(max(connection.in_waiting, 1), 4096))
                if raw:
                    with self.lock: self.rx_bytes += len(raw)
                    self._append("rx", decoder.decode(raw))
        except Exception as exc:
            if not stop.is_set():
                with self.lock:
                    if self.connection is connection:
                        self.connection = None
                        self.error = "시리얼 연결이 끊어졌습니다. 포트와 케이블을 확인하고 다시 연결하세요."
                self._append("status", self.error + "\n")
        finally:
            self._append("rx", decoder.decode(b"", final=True))
            # The reader is the single owner of close(). Closing the Windows
            # overlapped handle concurrently from disconnect() races pyserial.
            with self.lock: connection.close()

    def disconnect(self, message="연결 해제"):
        with self.lock:
            connection, thread, stop = self.connection, self.thread, self.stop
            self.connection = self.thread = self.stop = None
            if stop: stop.set()
            if connection and thread:
                try: connection.cancel_read()
                except (AttributeError, OSError, serial.SerialException): pass
            elif connection: connection.close()
        if thread and thread is not threading.current_thread():
            thread.join(timeout=2)
            if thread.is_alive(): raise ValueError("시리얼 수신을 종료하는 중입니다. 잠시 후 다시 연결하세요.")
        if connection: self._append("status", message + "\n")
        return self.snapshot()

    def send(self, text, ending="lf"):
        endings = {"none": "", "lf": "\n", "cr": "\r", "crlf": "\r\n"}
        if not isinstance(text, str) or len(text.encode("utf-8")) > 4096 or not isinstance(ending, str) or ending not in endings or (not text and ending == "none"):
            raise ValueError("전송할 텍스트(최대 4096바이트)와 줄 끝 형식을 확인하세요.")
        raw = (text + endings[ending]).encode("utf-8")
        with self.lock:
            if self.connection is None: raise ValueError("먼저 시리얼 포트를 연결하세요.")
            try:
                written = self.connection.write(raw)
                self.tx_bytes += written
                if written != len(raw): raise serial.SerialTimeoutException("일부 데이터만 전송되었습니다.")
            except Exception as exc:
                # A failed write may already have sent bytes. Never retry it.
                raise ValueError("전송을 완료하지 못했습니다. 중복 전송을 막기 위해 자동 재전송하지 않습니다. " + str(exc)) from exc
        self._append("tx", raw.decode("utf-8"))
        return {"sent_bytes": written}

    def change_baud(self, port, baud):
        if type(baud) is not int or baud not in BAUD_RATES:
            raise ValueError("지원하는 통신 속도를 선택하세요.")
        with self.lock:
            if self.connection is None or self.port != port:
                raise ValueError("통신 속도를 바꿀 포트의 연결을 확인하세요.")
            if baud == self.baud:
                return self.snapshot()
            try:
                self.connection.baudrate = baud
            except (ValueError, OSError) as exc:
                # Some pyserial drivers update the property before applying it.
                try:
                    self.connection.baudrate = self.baud
                except (ValueError, OSError):
                    pass
                else:
                    raise ValueError(f"{port}에서 {baud} baud를 적용하지 못했습니다. 기존 속도는 {self.baud} baud입니다.") from exc
            else:
                self.baud = baud
                self._append("status", f"{port} · {baud} baud로 변경\n")
                return self.snapshot()
        # The driver could not restore its previous rate. Release outside the
        # reader lock instead of reporting a connection at an unknown speed.
        self.disconnect("통신 속도 복구 실패로 연결 해제")
        raise ValueError("보드에서 통신 속도를 적용하지 못했습니다. 속도를 선택한 뒤 다시 연결하세요.")

    def clear(self):
        with self.lock:
            self.entries.clear(); self.characters = 0
        return self.snapshot()

    def snapshot(self, after=0):
        with self.lock:
            entries = [item for item in self.entries if item["id"] > after]
            return {"connected": self.connection is not None, "port": self.port, "baud": self.baud,
                    "baud_rates": BAUD_RATES,
                    "error": self.error, "cursor": self.sequence, "entries": entries,
                    "truncated": bool(self.entries and after and after < self.entries[0]["id"] - 1),
                    "rx_bytes": self.rx_bytes, "tx_bytes": self.tx_bytes}
