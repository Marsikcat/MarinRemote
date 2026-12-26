"""Per-device preferences. A status is a recent LAN announcement or a live authenticated session."""
import re
import socket

from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QFormLayout, QLineEdit,
                               QMessageBox, QVBoxLayout)

from ..connection import FILE_RATES
from ..host.capture import QUALITY
from ..protocol import RIGHT_NAMES, RIGHTS
from .widgets import button, hbox, label


def magic_packet(mac):
    cleaned = re.sub(r"[:-]", "", mac.strip())
    if not re.fullmatch("[0-9A-Fa-f]{12}", cleaned):
        raise ValueError("Введите MAC-адрес из шести пар цифр.")
    address = bytes.fromhex(cleaned)
    if address[0] & 1 or not any(address):
        raise ValueError("Нужен MAC-адрес сетевой карты ПК.")
    return b"\xff"*6 + address*16


def wake(mac):
    data = magic_packet(mac)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.sendto(data, ("255.255.255.255", 9))


def edit_profile(owner, contact):
    old = contact.get("profile", {})
    dlg = QDialog(owner)
    dlg.setWindowTitle("Профиль подключения")
    v = QVBoxLayout(dlg)
    v.addWidget(label("Параметры этого ПК", "h2"))
    form = QFormLayout()
    v.addLayout(form)

    def options(title, choices, value):
        combo = QComboBox()
        for code, text in choices.items():
            combo.addItem(text, code)
        combo.setCurrentIndex(max(0, combo.findData(value)))
        form.addRow(title, combo)
        return combo

    quality = options("Качество", {k: v["label"] for k, v in QUALITY.items()}, old.get("quality"))
    codec = options("Кодек", {"auto": "Авто", "h264": "H.264", "hevc": "H.265", "av1": "AV1"}, old.get("codec"))
    rate = options("Скорость файлов", {n: f"до {n} Мбит/с" if n else "Авто" for n in FILE_RATES},
                   old.get("file_rate", 0))
    hw = QCheckBox("Аппаратное декодирование")
    hw.setChecked(old.get("hardware", True))
    v.addWidget(hw)
    mac = QLineEdit(old.get("mac", ""))
    mac.setPlaceholderText("00:11:22:33:44:55")
    form.addRow("MAC для Wake-on-LAN", mac)
    v.addWidget(label("Для пробуждения ПК нужен Wake-on-LAN в локальной сети.", "hint", True))
    custom = QCheckBox("Запрашивать свои права для этого контакта")
    custom.setChecked(bool(old.get("rights")))
    v.addWidget(custom)
    checks = {}
    for key in RIGHTS:
        box = checks[key] = QCheckBox(RIGHT_NAMES[key])
        box.setEnabled(custom.isChecked())
        box.setChecked(key in (old.get("rights") or owner.s["want_rights"]))
        custom.toggled.connect(box.setEnabled)
        v.addWidget(box)

    def save():
        value = mac.text().strip()
        rights = [k for k, b in checks.items() if b.isChecked()] if custom.isChecked() else []
        try:
            if value:
                magic_packet(value)
            if custom.isChecked() and (not rights or ("view" not in rights and
                                                       ("control" in rights or "audio" in rights))):
                raise ValueError("Проверьте права. Управление и звук требуют просмотра экрана.")
        except ValueError as exc:
            QMessageBox.warning(dlg, "Профиль", str(exc))
            return
        contact["profile"] = dict(quality=quality.currentData(), codec=codec.currentData(), hardware=hw.isChecked(),
                                  mac=value, rights=rights, file_rate=rate.currentData())
        dlg.accept()
    v.addWidget(hbox(None, button("Отмена", "secondary", dlg.reject), button("Сохранить", None, save)))
    return dlg.exec() == QDialog.Accepted
