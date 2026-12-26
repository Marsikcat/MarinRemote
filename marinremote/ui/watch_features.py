"""Controls shared by the organizer, room members and private chats."""
import hashlib
from pathlib import Path
import time
from urllib.parse import urlsplit

from PySide6.QtCore import QTimer, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QCheckBox, QComboBox, QFileDialog, QMenu, QLabel, QMessageBox

from .. import audio
from ..party import REACTIONS, invite_link
from .widgets import button, hbox

LOCAL = "https://local.marinremote.invalid/video/"


def video_id(path):
    """Match two user-selected local copies without disclosing either path."""
    path = Path(path)
    if path.suffix.lower() not in (".mp4", ".webm", ".m4v", ".mov", ".ogv"):
        raise ValueError("Выберите видео MP4, M4V, WebM, MOV или OGV.")
    size = path.stat().st_size
    h = hashlib.sha256(str(size).encode())
    with path.open("rb") as f:
        h.update(f.read(131072))
        f.seek(max(0, size-131072))
        h.update(f.read(131072))
    return LOCAL + h.hexdigest()


class WatchFeatures:
    def init_features(self, settings, target):
        self.settings = settings
        self.party = target.get("room")
        self.organizer = bool(self.party and self.service)
        self.peer_caps = target.get("caps", [])
        self.members = []
        self.details = []
        self.locked = self.host_only = self.voice_muted = False
        self.queue_urls = []
        self.local_media = {}
        self.current_url = self.resume_at = None
        self.mic = None
        self.speakers = {}
        self.last_saved = time.monotonic()
        self.voice_packet.connect(self._receive_voice)
        self.voice_failed.connect(self._voice_error)

    def feature_bar(self, chat):
        self.tools = button("Действия ▾", "small")
        menu = QMenu(self.tools)
        if self.organizer:
            menu.addAction("Копировать приглашение", self._invite_link)
        if not self.party or self.organizer:
            menu.addAction("Открыть местный видеофайл…", self._local_movie)
        menu.addAction("Очередь просмотра…", self._show_playlist)
        self.tools.setMenu(menu)
        self.mic_btn = button("Микрофон", "small", self._mic, tip="Передавать голос всем участникам")
        self.mic_btn.setCheckable(True)
        self.hear = button("Голоса", "small", self._hear, tip="Слышать голосовой чат")
        self.hear.setCheckable(True)
        chat.addWidget(hbox(self.tools, self.mic_btn, self.hear, spacing=4))
        self.react = button("Реакция", "small")
        menu = QMenu(self.react)
        for emoji in REACTIONS:
            menu.addAction(emoji, lambda _=False, e=emoji: self._reaction(e, True))
        self.react.setMenu(menu)
        self.remember = QCheckBox("Запоминать позицию")
        self.remember.setToolTip("Сохранять на этом ПК позицию по хэшу ссылки")
        chat.addWidget(hbox(self.remember, None, self.react))
        self.playlist = QComboBox()
        self.playlist.setMinimumWidth(60)
        self.playlist.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.next_btn = button("Включить", "small", self._play_next)
        self.next_btn.setVisible(not self.party or self.organizer)
        self.queue_more = button("⋯", "small", tip="Изменить очередь")
        options = QMenu(self.queue_more)
        options.addAction("Выше", lambda: self._edit_queue(-1))
        options.addAction("Ниже", lambda: self._edit_queue(1))
        options.addSeparator()
        options.addAction("Убрать из очереди", lambda: self._edit_queue(0))
        self.queue_more.setMenu(options)
        self.queue_more.setVisible(bool(self.service))
        self.queue_panel = hbox(self.playlist, self.next_btn, self.queue_more)
        self.queue_panel.hide()
        chat.addWidget(self.queue_panel)
        self.reaction = QLabel(self, Qt.ToolTip | Qt.FramelessWindowHint)
        self.reaction.setAttribute(Qt.WA_ShowWithoutActivating)
        self.reaction.setStyleSheet("font-size: 32pt; padding: 10px; background: #252733; border-radius: 12px;")
        self.reaction_timer = QTimer(self, singleShot=True, interval=1800, timeout=self.reaction.hide)
        if self.party:
            self.roster = QLabel("Комната · ждём участников")
            self.roster.setTextFormat(Qt.PlainText)
            self.roster.setWordWrap(True)
            chat.addWidget(self.roster)
        if self.organizer:
            self.people_btn = button("Участники ▾", "small", tip="Управление комнатой")
            self.people = QMenu(self.people_btn)
            self.people.aboutToShow.connect(self._people)
            self.people_btn.setMenu(self.people)
            chat.addWidget(hbox(self.people_btn, button("Пригласить", "small", self._invite_link,
                                                      tip="Копировать приглашение в комнату"), None))

    def _people(self):
        menu = self.people
        menu.clear()
        for title, field in (("Закрыть вход для новых гостей", "locked"),
                             ("Только я управляю плеером", "host_only")):
            item = menu.addAction(title)
            item.setCheckable(True)
            item.setChecked(getattr(self, field))
            item.triggered.connect(lambda on, k=field: self.service.moderate(self.party, k, enabled=on))
        menu.addSeparator()
        if not self.details:
            menu.addAction("Гостей пока нет").setEnabled(False)
        for guest in self.details:
            text = guest["name"].replace("&", "&&") + " · " + guest["fp"]
            sub = menu.addMenu(text)
            voice = sub.addAction("Отключить голос для всех")
            voice.setCheckable(True)
            voice.setChecked(guest["muted"])
            voice.triggered.connect(lambda on, sid=guest["sid"]: self.service.moderate(self.party, "muted", sid, on))
            sub.addAction("Исключить из комнаты…", lambda _=False, g=guest: self._remove_guest(g))

    def _remove_guest(self, guest):
        text = f"Устройство {guest['fp']} будет отключено и не сможет снова войти в эту комнату."
        if QMessageBox.question(self, "Исключить участника?", text, QMessageBox.Yes | QMessageBox.No,
                                QMessageBox.No) == QMessageBox.Yes:
            self.service.moderate(self.party, "remove", guest["sid"])

    def _policy(self, data):
        self.locked, self.host_only = data["locked"], data["host_only"]
        self.room.can_control = not self.host_only
        if self.host_only:
            self.room.leader = False
        for b in (self.play, self.back, self.ahead):
            b.setEnabled(not self.host_only and self.room.last is not None)
        self.voice_muted = data["muted"]
        if self.voice_muted:
            self._mic(False)
            self.mic_btn.setChecked(False)
            self.status.setText("Организатор отключил передачу вашего голоса")
        self.mic_btn.setEnabled(self.live and not self.voice_muted and "watch.voice" in self.session.caps)
        self.mic_btn.setToolTip("Организатор отключил ваш голос" if self.voice_muted else "Передавать голос всем")
        self._room_summary()

    def _room_summary(self):
        suffix = " · вход закрыт" if self.locked else ""
        if self.host_only:
            suffix += " · управляет организатор"
        self.roster.setText(f"В комнате {1+len(self.members)} из 7" + suffix)
        self.roster.setToolTip(" · ".join(self.members))

    def _invite_link(self):
        QGuiApplication.clipboard().setText(invite_link(self.node, self.party))
        self.status.setText("Ссылка на комнату скопирована")

    def _availability(self):
        caps = self.session.caps if self.session else self.peer_caps
        advanced = self.live and (self.organizer or "watch.group" in caps)
        self.react.setEnabled(advanced)
        self.tools.setEnabled(advanced)
        for b in (self.hear, self.mic_btn):
            b.setEnabled(self.live and (self.organizer or "watch.voice" in caps))
        if not self.live:
            self._stop_voice()

    def _stop_voice(self):
        self._mic(False)
        self._hear(False)
        self.hear.setChecked(False)
        self.mic_btn.setChecked(False)

    def _voice_error(self, reason):
        self._stop_voice()
        self.status.setText("Голосовой чат отключён. Проверьте микрофон и наушники.")

    def _mic(self, on):
        if self.mic:
            self.mic.stop()
            self.mic = None
        if not on or not self.live or self.voice_muted:
            self.mic_btn.setText("Микрофон")
            return
        self.mic_btn.setText("● В эфире")
        self.hear.setChecked(True)

        def emit(packet):
            if self.mic is not mic or not self.live or self.closing:
                return
            if self.service:
                self.service.voice(self.sid, packet)
            else:
                self.node.net.call(self.voice_client.send, packet)
        mic = audio.Capture(emit, self.voice_failed.emit, voice=True)
        self.mic = mic
        mic.start()

    def _hear(self, on):
        if not on:
            for output in self.speakers.values():
                output.stop()
            self.speakers.clear()

    def _receive_voice(self, data):
        if not self.live or self.closing or not self.hear.isChecked():
            return
        n = data[0]
        if n not in self.speakers:
            self.speakers[n] = audio.Playback(self.voice_failed.emit).start()
        self.speakers[n].feed(data[1:])

    def _reaction(self, emoji, send=False):
        if send:
            self._post(dict(t="watch", op="react", emoji=emoji))
        self.reaction.setText(emoji)
        self.reaction.adjustSize()
        self.reaction.move(self.stage.mapToGlobal(self.stage.rect().center()))
        self.reaction.show()
        self.reaction_timer.start()

    def _show_playlist(self):
        self.queue_panel.setVisible(not self.queue_panel.isVisible())

    def _queue_url(self, url, remote=False):
        if not remote and not self.service:
            self._post(dict(t="watch", op="enqueue", url=url))
            return
        if url not in self.queue_urls and len(self.queue_urls) < 16:
            self.queue_urls.append(url)
        self._refresh_queue()

    def _edit_queue(self, offset):
        index = self.playlist.currentIndex()
        if not self.service or index < 0 or not 0 <= index + offset < len(self.queue_urls):
            return
        current = self.queue_urls.pop(index)
        if offset:
            self.queue_urls.insert(index + offset, current)
        self._refresh_queue()

    def _refresh_queue(self):
        current = self.playlist.currentData()
        self.playlist.clear()
        for i, url in enumerate(self.queue_urls, 1):
            self.playlist.addItem(f"{i}. {urlsplit(url).hostname} · {urlsplit(url).path[-35:]}", url)
            self.playlist.setItemData(i-1, url, Qt.ToolTipRole)
        if current in self.queue_urls:
            self.playlist.setCurrentIndex(self.queue_urls.index(current))
        self.queue_panel.setVisible(bool(self.queue_urls))
        if self.service:
            self._post(dict(t="watch", op="playlist", items=list(self.queue_urls)))

    def _play_next(self):
        if self.playlist.currentData():
            self._offer(self.playlist.currentData())

    def _local_movie(self, expected=None):
        path, _ = QFileDialog.getOpenFileName(self, "Выберите свою копию видео", "",
                                               "Видео (*.mp4 *.m4v *.mov *.webm *.ogv)")
        if not path:
            return False
        try:
            url = video_id(path)
        except (ValueError, OSError) as exc:
            self.status.setText(str(exc))
            return False
        if isinstance(expected, str) and url != expected:
            self.status.setText("Это другое видео. Выберите совпадающую копию.")
            return False
        self.local_media[url] = path
        if not isinstance(expected, str):
            self._offer(url)
        return True

    def _accept_invite(self):
        pending = self.room.pending
        if not pending or pending[2]:
            return
        url = pending[1]
        if url.startswith(LOCAL) and not self._local_movie(url):
            return
        if self.room.pending == pending:
            self.room.answer(True)

    def _position_key(self):
        return hashlib.sha256(self.current_url.encode()).hexdigest()

    def _remember_position(self, force=False):
        media = self.room.last
        if not self.current_url or not self.remember.isChecked() or not media or not self.room.duration:
            return
        if force or time.monotonic() - self.last_saved >= 10:
            self.last_saved = time.monotonic()
            value = media.at if 3 < media.at < self.room.duration-3 else None
            self.settings.put("positions", self._position_key(), value)

    def _start_position(self, url):
        self.current_url, self.resume_at = url, None
        if self.room.leader and self.remember.isChecked():
            self.resume_at = self.settings["positions"].get(self._position_key())
        if self.service and url in self.queue_urls:
            self.queue_urls.remove(url)
            self._refresh_queue()

    def _feature_message(self, data):
        op = data.get("op")
        if "voice" in data:
            self._receive_voice(data["voice"])
        elif op == "react":
            self._reaction(data["emoji"])
        elif op == "enqueue" and self.service:
            self._queue_url(data["url"], True)
        elif op == "playlist" and not self.service:
            self.queue_urls = data["items"]
            self._refresh_queue()
        elif op == "policy" and self.party and not self.organizer:
            self._policy(data)
        elif op == "roster" and self.party:
            if self.mic and len(data["names"]) > len(self.members):
                self._mic(False)
                self.mic_btn.setChecked(False)
                self.status.setText("В комнату вошёл участник. Микрофон выключен.")
            self.members = data["names"]
            if self.organizer:
                self.details = data.get("details", [])
                self.locked = data.get("locked", False)
                self.host_only = data.get("host_only", False)
            self._room_summary()
        else:
            return False
        return True
