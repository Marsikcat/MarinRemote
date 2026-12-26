"""
The local clipboard for the clipboard sync (the host's ClipboardService and the session window):
text and images, changes only, nothing echoed back, and nothing a password manager asked clipboard
watchers to leave alone.
"""

from PySide6.QtCore import QObject, Signal, QBuffer, QIODevice, QMimeData
from PySide6.QtGui import QGuiApplication, QImage

from ..images import PIXELS, valid

# how programs (password managers among them) ask clipboard watchers to leave a copy alone:
# the mere presence of a format, or a DWORD 0 in one
PRIVATE = ("ExcludeClipboardContentFromMonitorProcessing", "Clipboard Viewer Ignore")
PRIVATE_IF_ZERO = ("CanIncludeInClipboardHistory", "CanUploadToCloudClipboard")


def private(md):
    for f in md.formats():
        if any(name in f for name in PRIVATE):
            return True
        if any(name in f for name in PRIVATE_IF_ZERO):
            data = bytes(md.data(f))
            if len(data) >= 4 and int.from_bytes(data[:4], "little") == 0:
                return True
    return False


class QtClipboard(QObject):
    """set_text(text) from any thread; on_change(text) is called (on the Qt thread) when the user
    copies text here."""

    _set = Signal(str)
    _image = Signal(bytes)

    def __init__(self):
        super().__init__()
        self.on_change = self.on_image = None
        self.image_enabled = lambda: True
        self._image.connect(self._apply_image)
        self._from_remote = None      # what we put there ourselves: not news
        self._last = None
        self._set.connect(self._apply)
        QGuiApplication.clipboard().dataChanged.connect(self._changed)

    def set_image(self, data):
        self._image.emit(data)

    def _apply_image(self, data):
        if not valid(data):
            return
        img = QImage.fromData(data, "PNG")
        if not img.isNull():
            md = QMimeData()
            md.setImageData(img)
            md.setData("application/x-marinremote-image", b"1")
            QGuiApplication.clipboard().setMimeData(md)

    def set_text(self, text):
        self._set.emit(text)

    def _apply(self, text):
        cb = QGuiApplication.clipboard()
        if cb.text() == text:
            return
        self._from_remote = text
        self._last = text
        md = QMimeData()
        md.setText(text)
        md.setData("application/x-marinremote-copy", b"1")
        cb.setMimeData(md)

    def _changed(self):
        md = QGuiApplication.clipboard().mimeData()
        if md is None or private(md):
            return
        if md.hasFormat("application/x-marinremote-copy"):
            self._from_remote = None
            self._last = md.text()
            return
        if md.hasImage():
            self._last = None
            if self.on_image and self.image_enabled() and not md.hasFormat("application/x-marinremote-image"):
                img = QGuiApplication.clipboard().image()
                if not img.isNull() and img.width()*img.height() <= PIXELS:
                    buf = QBuffer()
                    buf.open(QIODevice.WriteOnly)
                    if img.save(buf, "PNG") and valid(bytes(buf.data())):
                        self.on_image(bytes(buf.data()))
            return
        if not md.hasText():
            return
        text = md.text()
        if text == self._from_remote:
            self._from_remote = None
            return
        if text == self._last:
            return
        self._last = text
        if self.on_change is not None and text:
            self.on_change(text)
