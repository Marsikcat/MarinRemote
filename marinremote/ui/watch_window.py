"""Chat entry, link invitations and the inline player for both ends of a watch session."""
import time
from urllib.parse import urlsplit

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (QHBoxLayout, QLineEdit, QScrollArea, QSizePolicy,
                               QStackedWidget, QVBoxLayout, QWidget)

from ..audio import VoiceClient
from .watch_features import WatchFeatures, LOCAL
from ..codes import fingerprint
from ..protocol import WATCH, clean_text
from ..viewer.session import ViewerSession
from ..watch import Inbox, MAX_TEXT, Room, links
from . import icons
from .bridge import ViewerBridge
from .player import Player
from .session_window import STATE_TEXT, end_text
from .theme import T, style_window
from .widgets import button, card, label


def plain(text, role=None, wrap=False):
    lb = label(text, role, wrap)
    lb.setTextFormat(Qt.PlainText)
    return lb


def timestamp(seconds):
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    return (f"{h}:" if h else "") + f"{m:02}:{s:02}"


class ChatBridge(ViewerBridge):
    def __init__(self):
        super().__init__()
        self.inbox = Inbox()

    def message(self, session, msg):
        data = self.inbox.take(msg)
        if data and session.rights == [WATCH]:
            self.received.emit(session, data)


class WatchWindow(QWidget, WatchFeatures):
    voice_packet = Signal(bytes)
    voice_failed = Signal(str)
    finished = Signal(str)

    def __init__(self, settings, node, target, *, service=None, sid=None):
        super().__init__(None, Qt.Window)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setObjectName("Root")
        self.setWindowIcon(icons.app_icon())
        self.resize(1120, 710)
        self.setMinimumSize(780, 485)
        self.node = node
        self.key = target["id"]
        self.name = target.get("name") or fingerprint(self.key)
        self.sid, self.service, self.session = sid, service, None
        self.live = False
        self.closing = False
        self.was_maximized = False
        self.room = Room(self._post, self._room_event, host=service is not None)
        self.init_features(settings, target)
        self._layout(settings.folder)
        if service:
            self._connected(True, "В чате")
        else:
            self.bridge = ChatBridge()
            self.bridge.state.connect(self._state)
            self.bridge.received.connect(self._incoming)
            self.session = ViewerSession(node, target, [WATCH], settings["name"], self.bridge)
            self.voice_client = VoiceClient(self.session, self.voice_packet.emit)
            self._connected(False, "Подключаемся…")
            self.session.start()

    def _layout(self, folder):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.bar, header = card("TopBar", (16, 10, 12, 10), 4)
        line = QHBoxLayout()
        line.setSpacing(14)
        self.title = plain("", "h2")
        line.addWidget(self.title)
        self.status = plain("", "muted", True)
        line.addWidget(self.status, 1)
        self.leave = button("Выйти", "danger", self.close)
        line.addWidget(self.leave)
        header.addLayout(line)
        outer.addWidget(self.bar)

        self.invite, il = card("Info", (16, 10, 14, 10), 4)
        top = QHBoxLayout()
        self.offer_text = plain("", None, True)
        top.addWidget(self.offer_text, 1)
        self.accept = button("Смотреть", "success", self._accept_invite)
        self.cancel = button("Отклонить", "secondary", lambda: self.room.answer(False))
        top.addWidget(self.accept)
        top.addWidget(self.cancel)
        il.addLayout(top)
        self.offer_url = QLineEdit()
        self.offer_url.setReadOnly(True)
        il.addWidget(self.offer_url)
        self.invite.hide()
        outer.addWidget(self.invite)

        body = QHBoxLayout()
        body.setSpacing(0)
        outer.addLayout(body, 1)
        self.stage = QStackedWidget()
        self.stage.setStyleSheet("QStackedWidget {background: #16171b;}")
        empty = QWidget()
        center = QVBoxLayout(empty)
        center.setContentsMargins(30, 20, 30, 20)
        center.setSpacing(14)
        center.addStretch(1)
        if self.organizer:
            guide = "Скопируйте приглашение и отправьте друзьям. Когда они войдут, выберите видео в чате или очереди."
        elif self.party:
            guide = "Добавляйте ссылки в очередь. Когда организатор предложит видео, нажмите «Смотреть»."
        else:
            guide = "Вставьте ссылку в чат и нажмите «Смотреть вместе». Плеер откроется после подтверждения."
        for text, css in (
                ("▶", "font-size: 34pt; color: #8992ff"),
                ("Смотреть вместе", "font-size: 20pt; font-weight: 700; color: #ffffff"),
                (guide, "font-size: 12pt; color: #dadce5"),
                ("Подойдут сайты с обычным видеоплеером и прямые ссылки на видео и аудио. "
                 "Для платного контента каждому нужен свой доступ.", "color: #a4a8ba")):
            lb = plain(text, wrap=True)
            lb.setStyleSheet(css)
            lb.setAlignment(Qt.AlignCenter)
            center.addWidget(lb)
        center.addStretch(1)
        self.stage.addWidget(empty)
        self.player = Player(folder)
        self.player.event.connect(self._player_event)
        self.stage.addWidget(self.player)
        screen = QVBoxLayout()
        screen.setSpacing(0)
        screen.addWidget(self.stage, 1)
        self.controls, area = card("TopBar", (10, 8, 10, 8), 6)
        self.media_status = plain("", "hint", True)
        self.clock = plain("", "hint")
        info = QHBoxLayout()
        info.addWidget(self.media_status, 1)
        info.addWidget(self.clock)
        area.addLayout(info)
        actions = QHBoxLayout()
        actions.setSpacing(5)
        self.play = button("Пуск", "small", lambda: self.room.control())
        self.back = button("−10 с", "small", lambda: self.room.control(-10))
        self.ahead = button("+10 с", "small", lambda: self.room.control(10))
        self.sync = button("Сверить", "small", self.room.sync,
                           tip="Взять текущую позицию у собеседника")
        for w in (self.play, self.back, self.ahead):
            actions.addWidget(w)
        actions.addStretch(1)
        for w in (self.sync,
                  button("⛶", "small", self.toggle_full, tip="Во весь экран (F11)"),
                  button("Закрыть", "small", self.room.stop, tip="Закрыть плеер у обоих и оставить чат")):
            actions.addWidget(w)
        area.addLayout(actions)
        self.controls.hide()
        screen.addWidget(self.controls)
        body.addLayout(screen, 1)
        self.chat, chat = card("Sidebar", (12, 14, 12, 12), 10)
        self.chat.setFixedWidth(326)
        chat.addWidget(label("ЧАТ", "caption"))
        chat.addWidget(label("Переписка хранится только до закрытия окна.", "hint", wrap=True))
        self.feature_bar(chat)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        inner = QWidget()
        self.messages = QVBoxLayout(inner)
        self.messages.setContentsMargins(0, 0, 4, 0)
        self.messages.setSpacing(8)
        self.messages.addStretch(1)
        self.scroll.setWidget(inner)
        bar = self.scroll.verticalScrollBar()
        bar.rangeChanged.connect(lambda low, high: bar.setValue(high))
        chat.addWidget(self.scroll, 1)
        self.edit = QLineEdit()
        self.edit.setPlaceholderText("Текст или ссылка https://…")
        self.edit.setMaxLength(MAX_TEXT)
        self.edit.returnPressed.connect(self._chat)
        self.submit = button("Отправить", None, self._chat)
        guest = self.party and not self.organizer
        self.watch_now = button("＋ В очередь" if guest else "▶ Смотреть вместе", "success", self._share,
                                tip="Отправить ссылку в чат и очередь" if guest else "Отправить ссылку и приглашение")
        self.watch_now.hide()
        self.edit.textChanged.connect(self._update_share)
        chat.addWidget(self.edit)
        chat.addWidget(self.watch_now)
        chat.addWidget(self.submit)
        body.addWidget(self.chat)
        QShortcut(QKeySequence("F11"), self, activated=self.toggle_full)
        QShortcut(QKeySequence("Escape"), self, activated=lambda: self.full(False))

    def showEvent(self, e):
        super().showEvent(e)
        style_window(self)

    def toggle_full(self):
        self.full(not self.isFullScreen())

    def full(self, on):
        if on == self.isFullScreen() or (on and not self.room.active):
            return
        if on:
            self.was_maximized = self.isMaximized()
            self.showFullScreen()
        elif self.was_maximized:
            self.showMaximized()
        else:
            self.showNormal()
        self.chat.setVisible(not on)
        self.bar.setVisible(not on)
        self.controls.setVisible(not on and bool(self.room.active))
        self.invite.setVisible(not on and bool(self.room.pending))

    def _connected(self, live, status):
        self.live = live
        self._availability()
        self.status.setText(status)
        self.title.setText(f"{self.name[:32]} · {fingerprint(self.key)}")
        self.setWindowTitle("Моя комната – MarinRemote" if self.organizer else f"Чат с {self.name} – MarinRemote")
        for widget in (self.submit, self.edit, self.scroll, self.watch_now):
            widget.setEnabled(live)
        if not live:
            self._remember_position(True)
            self.room.pending = None
            self.room.reset()
            self.invite.hide()
            self._stop_player()

    def _state(self, session):
        if self.closing:
            return
        state = session.state
        if state == "connected":
            self.name = clean_text(session.host.get("name"), 64) or self.name
            self._connected(session.rights == [WATCH], "В чате" if session.rights == [WATCH] else "Чат недоступен")
        else:
            self._connected(False, end_text(session.detail) if state == "closed" else STATE_TEXT.get(state, "…"))
        if state == "closed":
            self.leave.setText("Закрыть")

    def _post(self, msg):
        if not self.live or self.closing:
            return
        if self.service:
            self.service.send(self.sid, msg)
        elif self.session.state == "connected" and self.session.rights == [WATCH]:
            self.session.post(msg)

    def _incoming(self, session, data):
        if session is self.session:
            self.receive(data, session.path().get("rtt"))

    def receive(self, data, rtt=0):
        if self.live and not self.closing:
            if not self._feature_message(data) and data.get("op") not in ("roster", "policy", "playlist", "enqueue"):
                self.room.receive(data, rtt)

    def _chat(self):
        if self.live and self.edit.text().strip():
            self.room.chat(self.edit.text())
            self.edit.clear()
            self.edit.setFocus()

    def _update_share(self):
        self.watch_now.setVisible(not self.room.pending and len(list(links(self.edit.text()))) == 1)

    def _share(self):
        urls = list(links(self.edit.text()))
        if self.live and not self.room.pending and len(urls) == 1:
            self._chat()
            self._offer(urls[0])

    def _bubble(self, body, mine):
        box, lay = card("Row", (10, 9, 10, 9), 5)
        box.setStyleSheet("#Row { background: " + (T.c["accent_soft"] if mine else T.c["input"]) +
                          "; border-radius: 9px; }")
        author = "Вы" if mine else "Комната" if self.party else self.name[:22]
        lay.addWidget(plain(f"{author} · {time.strftime('%H:%M')}", "hint"))
        msg = plain(body, wrap=True)
        msg.setTextInteractionFlags(Qt.TextSelectableByMouse)
        msg.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        lay.addWidget(msg)
        urls = list(links(body))[:3]
        for i, url in enumerate(urls, 1):
            caption = "▶  Смотреть вместе" if len(urls) == 1 else f"▶  Смотреть вместе · ссылка {i}"
            play = button(caption, None, lambda _=False, u=url: self._offer(u))
            play.setToolTip(urlsplit(url).hostname)
            caps = self.session.caps if self.session else self.peer_caps
            if self.organizer or "watch.group" in caps:
                line = QHBoxLayout()
                if not self.party or self.organizer:
                    line.addWidget(play, 1)
                else:
                    play.deleteLater()
                line.addWidget(button("＋ В очередь" if self.party and not self.organizer else "＋", "small",
                                      lambda _=False, u=url: self._queue_url(u), tip="В общую очередь"))
                lay.addLayout(line)
            else:
                lay.addWidget(play)
        if self.messages.count() > 150:
            self.messages.takeAt(0).widget().deleteLater()
        self.messages.insertWidget(self.messages.count() - 1, box)
        if not mine and not self.chat.isVisible():
            self.status.setText("Новое сообщение в чате")

    def _offer(self, url):
        if self.live:
            if self.party and not self.organizer:
                self._queue_url(url)
                self.status.setText("Добавлено в очередь организатора")
                return
            if self.organizer and not self.members:
                self.status.setText("Пригласите участников в комнату")
                return
            if url.startswith(LOCAL) and url not in self.local_media:
                self.status.setText("Выберите местный файл в меню действий")
                return
            if self.room.pending:
                self.status.setText("Сначала ответьте на текущее приглашение")
            else:
                if self.organizer and self.room.active:
                    self.room.stop()
                self.room.offer(url)

    def _room_event(self, action, data):
        if action in ("invite", "pending", "dismiss", "open"):
            self._update_share()
        if action in ("chat", "mine"):
            self._bubble(data, action == "mine")
        elif action in ("invite", "pending"):
            mine = action == "pending"
            self.full(False)
            host = urlsplit(data).hostname
            self.offer_text.setText(f"Ждём ответа на приглашение · {host}" if mine else
                                    f"{self.name} предлагает посмотреть вместе · {host}")
            if data.startswith(LOCAL):
                self.offer_text.setText("Локальное видео · у каждого своя копия файла")
            self.offer_url.setText(data)
            self.offer_url.setCursorPosition(0)
            self.accept.setVisible(not mine)
            self.cancel.setText("Отменить" if mine else "Отклонить")
            self.invite.show()
        elif action == "dismiss":
            self.invite.hide()
            self.status.setText("Приглашение отменено")
        elif action == "open":
            self.invite.hide()
            self.status.setText("Локальное видео" if data.startswith(LOCAL) else urlsplit(data).hostname)
            self.stage.setCurrentWidget(self.player)
            self.controls.show()
            self._waiting("Загружаем страницу…")
            try:
                self._start_position(data)
                if data.startswith(LOCAL):
                    path = self.local_media.get(data)
                    if not path:
                        raise OSError("Выберите свою копию фильма")
                    self.player.open_file(path)
                else:
                    self.player.open(data)
            except OSError as exc:
                self._error(str(exc))
        elif action == "before_stop":
            self._remember_position(True)
        elif action == "stop":
            self._stop_player()
            self.status.setText("В чате")
        elif action == "apply":
            self.player.command("apply", **vars(data))
        elif action == "blocked":
            self.media_status.setText("Нажмите воспроизведение на самом сайте, затем «Сверить».")
        elif action == "buffering":
            self.media_status.setText("Видео загружается. Для остальных включена пауза.")
        elif action == "hold":
            self.media_status.setText("На паузе. Ждём, пока собеседник запустит видео на сайте.")

    def _waiting(self, text):
        self.media_status.setText(text)
        self.clock.clear()
        for w in (self.back, self.play, self.ahead, self.sync):
            w.setEnabled(False)

    def _stop_player(self):
        self.full(False)
        self.player.stop()
        self.stage.setCurrentIndex(0)
        self.controls.hide()

    def _error(self, text):
        self.room.stop()
        self.status.setText(text)

    def _player_event(self, proc, data):
        if proc is not self.player.process or self.closing or not self.room.active:
            return
        kind = data.get("kind")
        if kind == "error":
            self._error("Установите Microsoft Edge WebView2 Runtime." if data.get("reason") == "runtime"
                        else "Плеер не запустился. Проверьте Microsoft Edge WebView2 Runtime.")
        elif kind == "domain":
            self.status.setText(data["domain"])
        elif kind in ("toggle", "escape", "fullscreen"):
            self.full(not self.isFullScreen() if kind == "toggle" else data.get("on", False))
        elif kind in ("loading", "loaded", "failed", "missing"):
            if kind in ("loading", "missing"):
                self.room.loading()
            self._waiting("Ожидаем плеер. Если нужно, войдите на сайт и запустите видео."
                          if kind != "failed" else "Если видео не появится, проверьте ссылку и доступ к сайту.")
        elif kind == "sample":
            self.room.sample(data.get("media"))
            if self.resume_at and self.room.last and self.room.duration and self.room.leader:
                self.room.control(self.resume_at - self.room.last.at)
                self.resume_at = None
            self._remember_position()
            m = self.room.last
            if m:
                if not self.play.isEnabled() or (m.playing and not self.room.expected):
                    self.media_status.setText("Общая пауза и перемотка · громкость у каждого своя")
                if not self.room.can_control:
                    self.media_status.setText("Воспроизведением управляет организатор")
                self.play.setEnabled(self.room.can_control)
                self.play.setText("Пауза" if (self.room.expected or m).playing else "Пуск")
                self.sync.setEnabled(True)
                duration = self.room.duration
                self.back.setEnabled(bool(duration) and self.room.can_control)
                self.ahead.setEnabled(bool(duration) and self.room.can_control)
                self.clock.setText(timestamp(m.at) + (f" / {timestamp(duration)}" if duration else " · эфир"))

    def closeEvent(self, event):
        self.closing = True
        self._remember_position(True)
        self._stop_voice()
        self.reaction.hide()
        self.player.stop()
        if self.session:
            self.session.stop()
        elif self.organizer:
            self.service.close(self.party)
        elif self.live:
            self.service.core.disconnect(self.sid)
        self.finished.emit(self.sid or self.key)
        super().closeEvent(event)
