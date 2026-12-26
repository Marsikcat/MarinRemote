"""Source selection lives entirely on the presenting PC."""
from PySide6.QtCore import QProcess, Qt
from PySide6.QtWidgets import (QComboBox, QDialog, QLineEdit, QListWidget,
                               QListWidgetItem, QVBoxLayout)

from .. import appaudio
from .widgets import button, hbox, label


def caption(apps):
    if apps is None:
        return "Весь звук ПК"
    if not apps:
        return "Без звука"
    if len(apps) == 1:
        return apps[0].name[:28]
    return f"Приложения ({len(apps)})"


class SourcePicker(QDialog):
    def __init__(self, owner, apps=None, *, live=False):
        super().__init__(owner, Qt.Dialog | Qt.WindowStaysOnTopHint)
        self.setWindowTitle("Звук демонстрации")
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.resize(494, 470)
        self.choice = apps
        self.selected = {a.key: a for a in apps or ()}
        self.proc = None
        self.loading = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(10)
        layout.addWidget(label("Какие программы слышит зритель", "h2"))
        self.mode = QComboBox()
        self.mode.addItem("Только выбранные приложения", "apps")
        self.mode.addItem("Весь звук ПК", "desktop")
        if live:
            self.mode.addItem("Без звука", "mute")
        self.mode.setCurrentIndex(0 if apps or (apps is None and appaudio.supported()) else
                                  2 if live and apps == () else 1)
        layout.addWidget(self.mode)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Поиск по названию программы")
        self.refresh = button("Обновить", "small", self.reload)
        self.top = hbox(self.search, self.refresh)
        layout.addWidget(self.top)
        self.items = QListWidget()
        self.items.setMinimumHeight(155)
        self.items.setStyleSheet("""
            QListWidget { background: #23252b; border: 1px solid #41434b; border-radius: 8px; padding: 4px; }
            QListWidget::item { padding: 6px; border-radius: 4px; }
            QListWidget::item:hover { background: #363942; }
            QListWidget::item:selected { background: #404663; color: white; }
            QListWidget::indicator { width: 16px; height: 16px; border-radius: 4px; border: 1px solid #989da9; }
            QListWidget::indicator:checked { background: #5865ed; border-color: #5865ed; }
        """)
        self.items.setAlternatingRowColors(False)
        layout.addWidget(self.items, 1)
        self.status = label("", "muted", wrap=True)
        self.status.setTextFormat(Qt.PlainText)
        layout.addWidget(self.status)
        self.hint = label("", "hint", wrap=True)
        layout.addWidget(self.hint)
        self.ok = button("Применить" if live else "Выбрать", None, self.save)
        layout.addWidget(hbox(None, button("Отмена", "secondary", self.reject), self.ok))
        self.search.textChanged.connect(self.filter)
        self.items.itemChanged.connect(self.check)
        self.mode.currentIndexChanged.connect(self.update_mode)
        self.finished.connect(self.cleanup)
        self.update_mode()

    def update_mode(self):
        apps = self.mode.currentData() == "apps"
        self.top.setVisible(apps)
        self.items.setVisible(apps)
        self.status.setVisible(apps)
        if not apps:
            self.ok.setEnabled(True)
            self.hint.setText("Зритель будет слышать все программы и уведомления на основном устройстве вывода."
                              if self.mode.currentData() == "desktop" else "Зритель продолжит видеть экран без звука.")
        else:
            self.hint.setText("До четырёх приложений вместе с дочерними процессами. У браузера слышны все вкладки. "
                              "Имена программ остаются на этом ПК. Выбор действует только в этом сеансе.")
            if not self.proc:
                self.reload()
            else:
                self.validate()

    def cleanup(self, *_):
        if self.proc and self.proc.state() != QProcess.NotRunning:
            self.proc.kill()
            self.proc.waitForFinished(300)

    def reload(self):
        self.ok.setEnabled(False)
        if not appaudio.supported():
            self.status.setText("Для выбора программ нужна сборка Windows 20348 или новее и компонент MarinAudio.")
            self.refresh.setEnabled(False)
            return
        if self.loading:
            return
        self.loading = True
        self.refresh.setEnabled(False)
        self.status.setText("Ищем приложения…")
        self.items.clear()
        if self.proc is None:
            self.proc = QProcess(self)
            self.proc.finished.connect(self.loaded)
            self.proc.errorOccurred.connect(self.failed)
        self.proc.start(str(appaudio.EXE), ["--list"])

    def failed(self, *_):
        self.loading = False
        self.refresh.setEnabled(True)
        self.status.setText("Список приложений недоступен. Попробуйте обновить его.")
        self.ok.setEnabled(self.mode.currentData() != "apps")

    def loaded(self, code, *_):
        if code:
            self.failed()
            return
        try:
            self.populate(appaudio.inventory(bytes(self.proc.readAllStandardOutput())))
        except (ValueError, KeyError, TypeError):
            self.failed()

    def populate(self, apps):
        self.loading = False
        self.refresh.setEnabled(True)
        self.items.blockSignals(True)
        self.items.clear()
        for app in apps:
            caption = f"{app.name} · PID {app.pid}" + (" · воспроизводит звук" if app.playing else "")
            item = QListWidgetItem(caption)
            item.setData(Qt.UserRole, app)
            item.setCheckState(Qt.Checked if app.key in self.selected else Qt.Unchecked)
            self.items.addItem(item)
        self.items.blockSignals(False)
        self.selected = {a.key: a for a in apps if a.key in self.selected}
        self.filter()
        self.validate()

    def filter(self, *_):
        query = self.search.text().casefold().strip()
        for i in range(self.items.count()):
            item = self.items.item(i)
            item.setHidden(query not in item.text().casefold())

    def check(self, item):
        app = item.data(Qt.UserRole)
        if item.checkState() == Qt.Checked:
            self.selected[app.key] = app
        else:
            self.selected.pop(app.key, None)
        self.validate()

    def validate(self):
        if self.mode.currentData() != "apps":
            self.ok.setEnabled(True)
            return
        self.ok.setEnabled(False)
        if self.loading:
            return
        if not self.items.count():
            self.status.setText("Откройте приложение или запустите в нём звук и нажмите «Обновить».")
            return
        try:
            selected = appaudio.selection(list(self.selected.values()))
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        self.status.setText("Выбрано " + str(len(selected)) + " из 4 · " + ", ".join(a.name for a in selected))
        self.ok.setEnabled(True)

    def save(self):
        mode = self.mode.currentData()
        self.choice = (appaudio.selection(list(self.selected.values())) if mode == "apps"
                       else () if mode == "mute" else None)
        self.accept()
