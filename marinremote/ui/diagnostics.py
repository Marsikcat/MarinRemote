"""Local rolling minute of QUIC path measurements. No telemetry leaves the session."""
from PySide6.QtCore import Qt, QTimer, QPointF
from PySide6.QtGui import QPainter, QPen, QColor, QPolygonF
from PySide6.QtWidgets import QDialog, QVBoxLayout, QWidget

from .widgets import label


class Plot(QWidget):
    def __init__(self):
        super().__init__()
        self.setMinimumSize(410, 195)
        self.samples = []

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), QColor("#191b20"))
        for i, (name, caption, color, scale) in enumerate((
                ("rtt", "RTT · мс", "#8ba6ff", 1), ("jitter", "Разброс · мс", "#63ceb5", 1),
                ("loss", "Потери · %", "#ffae6e", 1), ("down", "Вход · Мбит/с", "#cc9afa", 8e-6))):
            h = self.height() / 4
            bottom = h * (i+1) - 6
            values = [getattr(s, name)*scale for s in self.samples]
            peak = max([1, *values])
            p.setPen(QColor(color))
            p.drawText(10, int(bottom-h/2), caption)
            if not values:
                continue
            p.drawText(10, int(bottom-1), f"{values[-1]:.2f}")
            x = (self.width()-145)/59
            p.setPen(QPen(QColor("#393c42"), 1))
            p.drawLine(130, int(bottom), self.width()-15, int(bottom))
            p.setPen(QPen(QColor(color), 2))
            p.drawPolyline(QPolygonF([QPointF(130+x*j, bottom-(h-12)*v/peak)
                                      for j, v in enumerate(values, 60-len(values))]))
        p.end()


class Diagnostics(QDialog):
    def __init__(self, owner):
        super().__init__(owner)
        self.setWindowTitle("Качество соединения · MarinRemote")
        self.resize(550, 405)
        self.owner = owner
        layout = QVBoxLayout(self)
        self.head = label("", "h2")
        self.plot = Plot()
        self.status = label("", "muted", wrap=True)
        for w in (self.head, self.plot, self.status):
            layout.addWidget(w)
        self.timer = QTimer(self, interval=1000, timeout=self.refresh)
        self.finished.connect(lambda: owner.stats_btn.setChecked(False))
        self.setAttribute(Qt.WA_ShowWithoutActivating)

    def showEvent(self, event):
        super().showEvent(event)
        self.timer.start()
        self.refresh()

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def refresh(self):
        session = self.owner.session
        samples = list(session.flow.history)
        self.plot.samples = samples
        self.plot.update()
        if not samples:
            self.head.setText("Ожидаем данные…")
            self.status.clear()
            return
        s = samples[-1]
        route = "Ретранслятор" if s.relay else "Прямое соединение"
        self.head.setText(f"{route} · последние 60 с")
        hint = "Потери данных. Проверьте Wi-Fi." if s.loss > 2 else (
            "Задержка нестабильна. Попробуйте снизить качество." if s.jitter > 20 else
            "Декодирование дольше 16 мс. Попробуйте 30 к/с." if self.owner.decoder.decode_ms > 16 else
            "Соединение стабильно." if s.rtt < 100 else "Высокая задержка сети.")
        limit = f" · отправка файлов до {s.paced*8e-6:.1f} Мбит/с" if s.paced else ""
        self.status.setText(f"Смен маршрута {s.changes} · переподключений {session.reconnects}\n"
                            f"Исходящий поток {s.up*8e-6:.2f} Мбит/с{limit}\n"
                            f"Потери по исходящим байтам QUIC. {hint}")
