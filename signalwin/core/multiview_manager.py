"""MultiviewManager — 4-slot camera tile manager with deduplication & ref-counting.

Port of MultiviewManager.swift.
"""

from __future__ import annotations

from typing import Callable

from .camera_hub import CameraHub
from .settings_store import SettingsStore, shared_settings


class MultiviewManager:
    SLOT_COUNT = 4

    def __init__(
        self,
        hub: CameraHub,
        resolve_main_camera: Callable[[], str | None],
        settings: SettingsStore | None = None,
    ) -> None:
        self.hub = hub
        self._resolve_main = resolve_main_camera
        self.settings = settings or shared_settings()
        saved = self.settings.get("multiview.cameras")
        if isinstance(saved, list) and len(saved) == 3:
            self.extras: list[str | None] = [s if s else None for s in saved]
        else:
            self.extras = [None, None, None]
        self.show_cameras: bool = self.settings.get_bool("multiview.show", True)
        self._viewers: int = 0
        self._acquired: set[str] = set()
        self.on_change: list[Callable[[], None]] = []

    def set_show_cameras(self, show: bool) -> None:
        self.show_cameras = bool(show)
        self.settings.set("multiview.show", self.show_cameras)
        self.reconcile()
        self._notify()

    def slots(self) -> list[str | None]:
        main = self._resolve_main()
        out: list[str | None] = [main]
        used = {main} if main else set()
        for ex in self.extras:
            if ex and ex not in used:
                out.append(ex)
                used.add(ex)
            else:
                out.append(None)
        return out

    def set_extra(self, slot_index: int, cam_id: str | None) -> None:
        if slot_index < 1 or slot_index >= self.SLOT_COUNT:
            return
        idx = slot_index - 1
        if cam_id is not None:
            # Remove duplicates in other extra slots
            for i in range(3):
                if i != idx and self.extras[i] == cam_id:
                    self.extras[i] = None
            if cam_id == self._resolve_main():
                return
        self.extras[idx] = cam_id
        self.settings.set("multiview.cameras", [x or "" for x in self.extras])
        self.reconcile()
        self._notify()

    def retain(self) -> None:
        self._viewers += 1
        self.reconcile()

    def release(self) -> None:
        self._viewers = max(0, self._viewers - 1)
        self.reconcile()

    def reconcile(self) -> None:
        want: set[str] = set()
        if self._viewers > 0 and self.show_cameras:
            for cid in self.slots():
                if cid and self.hub.device_by_id(cid) is not None:
                    want.add(cid)
        for cid in list(self._acquired - want):
            self.hub.release(cid)
            self._acquired.discard(cid)
        for cid in list(want - self._acquired):
            if self.hub.acquire(cid):
                self._acquired.add(cid)

    def shutdown(self) -> None:
        for cid in list(self._acquired):
            self.hub.release(cid)
        self._acquired.clear()

    def _notify(self) -> None:
        for cb in list(self.on_change):
            try:
                cb()
            except Exception:
                pass
