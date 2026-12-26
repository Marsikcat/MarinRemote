"""An explicitly enabled, one-way sync job bound to a single file-manager window."""
import asyncio
import os
from pathlib import Path
import stat


def snapshot(folder):
    base = Path(folder)
    result = {}
    if not base.is_dir() or base.is_junction() or base.is_symlink():
        raise ValueError("Выберите обычную папку.")

    def walk(path):
        with os.scandir(path) as entries:
            for e in entries:
                try:
                    info = e.stat(follow_symlinks=False)
                except OSError:
                    continue
                if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                    continue
                if e.is_dir(follow_symlinks=False):
                    walk(e.path)
                elif e.is_file(follow_symlinks=False) and not e.name.endswith((".mrpart", ".mrpart.json")):
                    result[Path(e.path).relative_to(base)] = info.st_size, info.st_mtime_ns
    walk(base)
    return result


class Sync:
    def __init__(self, client, local, remote, *, overwrite=False):
        self.client, self.local, self.remote = client, Path(local), remote
        self.overwrite = overwrite
        self.conflicts = set()
        self.status = "Подготовка…"
        self.stopped = False
        self.active = None
        self.future = client.net.submit(self.run())

    def stop(self):
        self.stopped = True
        self.future.cancel()
        if self.active:
            self.client.cancel(self.active.x)

    def allowed(self):
        s = self.client.session
        return not self.stopped and s.state == "connected" and "files" in s.rights

    async def run(self):
        previous, sent, made = {}, {}, set()
        revisions = {}
        try:
            if not self.overwrite and "sync.guard" not in self.client.session.caps:
                raise ValueError("Для защиты от замены обновите удалённый MarinRemote.")
            while self.allowed():
                current = await asyncio.to_thread(snapshot, self.local)
                for rel, stamp in current.items():
                    if rel in self.conflicts or previous.get(rel) != stamp or sent.get(rel) == stamp:
                        continue
                    parent = self.remote
                    for part in rel.parent.parts:
                        parent += "/" + part
                        if parent not in made:
                            if not self.allowed():
                                return
                            answer = await asyncio.wait_for(self.client._ask({"t": "fs.mkdir", "path": parent}), 30)
                            if not answer.get("ok"):
                                answer = await asyncio.wait_for(self.client._ask({"t": "fs.list", "path": parent}), 30)
                                if not answer.get("ok"):
                                    raise ValueError("Не удалось открыть папку назначения.")
                            made.add(parent)
                    if not self.allowed():
                        return
                    self.status = "Отправка · " + rel.name
                    path = self.local / rel
                    if not path.resolve().is_relative_to(self.local.resolve()):
                        continue
                    expected = None if self.overwrite else revisions.get(rel, "absent")
                    transfer = self.client.upload(str(path), parent, overwrite=self.overwrite, expected=expected)
                    self.active = transfer
                    while transfer.state not in ("done", "cancelled", "error", "interrupted"):
                        await asyncio.sleep(.2)
                        if not self.allowed():
                            return
                    if transfer.state == "error" and transfer.error_code == "conflict":
                        self.conflicts.add(rel)
                        sent.pop(rel, None)
                        self.active = None
                        continue
                    if transfer.state != "done":
                        raise ValueError("Передача прервана. Проверьте очередь файлов.")
                    self.active = None
                    if not self.overwrite:
                        if not isinstance(transfer.revision, str) or len(transfer.revision) != 64:
                            raise ValueError("Удалённый ПК не подтвердил версию файла. Задание остановлено.")
                        revisions[rel] = transfer.revision
                    sent[rel] = stamp
                sent = {path: value for path, value in sent.items() if path in current}
                revisions = {path: value for path, value in revisions.items() if path in current}
                self.conflicts.intersection_update(current)
                previous = current
                self.status = f"Синхронизация · {len(sent)} из {len(current)}"
                if self.conflicts:
                    self.status += f" · Пропущено из-за конфликтов: {len(self.conflicts)}"
                await asyncio.sleep(4)
        except (ValueError, OSError, TimeoutError) as exc:
            self.status = str(exc) or "Нет ответа от удалённой папки"
        finally:
            if self.active and self.active.state in ('queued', 'starting', 'running', 'interrupted'):
                self.client.cancel(self.active.x)
            self.stopped = True
