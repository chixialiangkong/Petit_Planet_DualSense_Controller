"""Keep native controller calls from blocking the mapping loop and enable bounded recovery.

Provides:
1. ``BoundedIO``: generation-isolated bounded worker pool (at most 2 active lanes per
   generation) with controlled backoff recovery when all lanes stall on a hung driver call.
2. ``ResilientXInputReader``: continuous per-slot XInput poller with lock-free atomic
   snapshot reads, strict ``stale_grace`` expiry (preventing stale stick/button hold when
   a driver call hangs 35..200ms), non-blocking ``warming`` state (eliminating ~300ms
   startup sync fallback), race-free generation publishing, and bounded recovery.
"""
from __future__ import annotations

from dataclasses import dataclass
import threading
import time

GLOBAL_MAX_STUCK_THREADS = 12
_GLOBAL_STUCK_LOCK = threading.Lock()
_GLOBAL_STUCK_THREADS: list[threading.Thread] = []


def register_stuck_thread(thread: threading.Thread | None) -> int:
    """Track a live abandoned/unresponsive driver thread process-wide across rebuilds."""
    with _GLOBAL_STUCK_LOCK:
        _GLOBAL_STUCK_THREADS[:] = [t for t in _GLOBAL_STUCK_THREADS if t.is_alive()]
        if thread is not None and thread.is_alive() and thread not in _GLOBAL_STUCK_THREADS:
            _GLOBAL_STUCK_THREADS.append(thread)
        return len(_GLOBAL_STUCK_THREADS)


def global_stuck_thread_count() -> int:
    """Return the current process-wide count of still-alive stuck driver threads."""
    with _GLOBAL_STUCK_LOCK:
        _GLOBAL_STUCK_THREADS[:] = [t for t in _GLOBAL_STUCK_THREADS if t.is_alive()]
        return len(_GLOBAL_STUCK_THREADS)


def global_stuck_exhausted(limit: int | None = None) -> bool:
    """Return True when live stuck driver threads across all managers reached the cap."""
    cap = GLOBAL_MAX_STUCK_THREADS if limit is None else int(limit)
    return global_stuck_thread_count() >= max(1, cap)


# A slot belongs to the process, even when its manager is being rebuilt.
# Reserve before starting a native stop. Only overdue tasks count as stuck.
@dataclass
class _StopTask:
    owner: object
    generation: int
    thread: threading.Thread | None = None
    ok: bool = False


_stop_tasks: dict[int, _StopTask] = {}


def stop_in_progress(slot: int) -> bool:
    with _GLOBAL_STUCK_LOCK:
        return slot in _stop_tasks


def bounded_slot_stop(slot: int, owner, generation: int, stop, timeout: float) -> bool:
    """Join an existing stop, but never accept a previous owner's result."""
    with _GLOBAL_STUCK_LOCK:
        task = _stop_tasks.get(slot)
        if task is None:
            _GLOBAL_STUCK_THREADS[:] = [t for t in _GLOBAL_STUCK_THREADS if t.is_alive()]
            reserved = sum(t.thread not in _GLOBAL_STUCK_THREADS for t in _stop_tasks.values())
            if len(_GLOBAL_STUCK_THREADS) + reserved >= GLOBAL_MAX_STUCK_THREADS:
                return False
            task = _StopTask(owner, generation)

            def run():
                try:
                    task.ok = bool(stop())
                except Exception:
                    task.ok = False
                finally:
                    with _GLOBAL_STUCK_LOCK:
                        _stop_tasks.pop(slot, None)

            task.thread = threading.Thread(target=run, name=f"petitpad-rumble-stop-{slot}", daemon=True)
            _stop_tasks[slot] = task
            try:
                task.thread.start()
            except RuntimeError:
                _stop_tasks.pop(slot, None)
                return False
        elif task.owner is not owner or task.thread is threading.current_thread():
            return False
        thread = task.thread
    thread.join(timeout=max(0.0, timeout))
    if thread.is_alive():
        register_stuck_thread(thread)
        return False
    return task.ok and generation in (task.generation, task.generation + 1)


class _Lane:
    """Only one caller at a time. A late reply from an old generation is discarded."""

    def __init__(self, name: str, *, generation: int = 1):
        self.name = name
        self.generation = generation
        self.lock = threading.Lock()
        self.wake = threading.Event()
        self.done = threading.Event()
        self.done.set()
        self.retired = False
        self.abandoned = False
        self.started = 0.0
        self.fn = self.result = self.error = None
        self.thread = threading.Thread(target=self._run, name=name, daemon=True)
        self.thread.start()

    def _run(self):
        while True:
            self.wake.wait(5.0)
            with self.lock:
                if self.abandoned or not self.wake.is_set():
                    self.retired = True
                    return
                self.wake.clear()
                fn = self.fn
            if fn is None:
                continue
            try:
                res = fn()
                err = None
            except BaseException as exc:
                res = None
                err = exc
            with self.lock:
                self.fn = None
                if self.abandoned:
                    # Late return from a superseded generation: discard and exit thread.
                    self.result = None
                    self.error = None
                    self.retired = True
                    self.done.set()
                    return
                self.result = res
                self.error = err
                self.done.set()

    def submit(self, fn, now: float) -> bool:
        with self.lock:
            if self.retired or self.abandoned or not self.done.is_set():
                return False
            self.done.clear()
            self.started = now
            self.result = self.error = None
            self.fn = fn
            self.wake.set()
            return True

    def abandon(self) -> None:
        with self.lock:
            self.abandoned = True
            self.retired = True
            self.wake.set()


class BoundedIO:
    """Keep one worker and at most one spare per generation, with bounded session recovery."""

    RECOVERY_BACKOFF_INITIAL = 0.50
    RECOVERY_BACKOFF_MAX = 8.0
    MAX_ABANDONED_STUCK = 12

    def __init__(self, name: str):
        self.name = name
        self._lock = threading.Lock()
        self._workers: list[_Lane] = []
        self._abandoned: list[_Lane] = []
        self.generation = 1
        self.total_recoveries = 0
        self.recovery_exhausted = False
        self.last_fault_reason = ""
        self._last_recovery_at = 0.0
        self._stall_armed_at = 0.0
        self._recovery_backoff = self.RECOVERY_BACKOFF_INITIAL

    def _prune_abandoned_locked(self) -> None:
        self._abandoned[:] = [w for w in self._abandoned if w.thread.is_alive() and not w.done.is_set()]
        if len(self._abandoned) < self.MAX_ABANDONED_STUCK and not global_stuck_exhausted():
            self.recovery_exhausted = False

    def all_lanes_blocked(self) -> bool:
        with self._lock:
            active = [w for w in self._workers if not w.retired]
            return len(active) >= 2 and all(not w.done.is_set() for w in active)

    def max_block_seconds(self, now: float | None = None) -> float:
        ts = time.perf_counter() if now is None else float(now)
        with self._lock:
            blocked = [max(0.0, ts - w.started) for w in (*self._workers, *self._abandoned)
                       if w.started > 0.0 and not w.done.is_set()]
            return max(blocked) if blocked else 0.0

    def active_worker_count(self) -> int:
        with self._lock:
            self._prune_abandoned_locked()
            live_active = sum(1 for w in self._workers if w.thread.is_alive() and not w.retired)
            return live_active + len(self._abandoned)

    def try_recover(self, now: float | None = None, *, force: bool = False, reason: str = "lanes_exhausted") -> bool:
        """Retire stuck worker lanes under a new generation with backoff & lifetime ceiling."""
        ts = time.perf_counter() if now is None else float(now)
        with self._lock:
            self._prune_abandoned_locked()
            stuck = [w for w in self._workers if not w.done.is_set()]
            if not stuck and not force:
                self._stall_armed_at = 0.0
                return False
            if not force:
                # 首次检测到阻塞先给驱动一个初始退避宽限窗，避免短暂卡顿过早废弃工作线程；
                # 持续阻塞超过退避间隔后再按代次隔离重建。
                if self._stall_armed_at <= 0.0:
                    self._stall_armed_at = ts
                    return False
                ref_ts = max(self._stall_armed_at, self._last_recovery_at)
                if (ts - ref_ts) < self._recovery_backoff:
                    return False
            if len(self._abandoned) + len(stuck) > self.MAX_ABANDONED_STUCK or global_stuck_exhausted():
                self.recovery_exhausted = True
                self.last_fault_reason = "global_stuck_thread_ceiling_reached" if global_stuck_exhausted() else "stuck_worker_ceiling_reached"
                return False
            for w in self._workers:
                w.abandon()
                if not w.done.is_set() and w.thread.is_alive():
                    self._abandoned.append(w)
                    register_stuck_thread(w.thread)
            self._workers.clear()
            self.generation += 1
            self.total_recoveries += 1
            self.recovery_exhausted = False
            self.last_fault_reason = reason
            self._last_recovery_at = ts
            self._stall_armed_at = ts
            self._recovery_backoff = min(self.RECOVERY_BACKOFF_MAX, self._recovery_backoff * 2.0)
            return True

    def call(self, func, timeout, *, allow_spare=False):
        if not self._lock.acquire(timeout=timeout):
            raise TimeoutError(self.name)
        try:
            now = time.perf_counter()
            self._prune_abandoned_locked()
            gen = self.generation
            for worker in self._workers:
                if worker.submit(func, now):
                    break
            else:
                self._workers[:] = [w for w in self._workers if not w.retired]
                if global_stuck_exhausted():
                    self.recovery_exhausted = True
                    self.last_fault_reason = "global_stuck_thread_ceiling_reached"
                    raise TimeoutError(self.name)
                if self._workers and (len(self._workers) >= 2 or (
                        not allow_spare and now - self._workers[0].started < .5)):
                    raise TimeoutError(self.name)
                worker = _Lane(f"{self.name}-g{gen}", generation=gen)
                self._workers.append(worker)
                if not worker.submit(func, now):
                    raise TimeoutError(self.name)
            if not worker.done.wait(timeout):
                raise TimeoutError(self.name)
            if worker.generation != self.generation or worker.abandoned:
                raise TimeoutError(self.name)
            if worker.error is not None:
                raise worker.error
            self._recovery_backoff = self.RECOVERY_BACKOFF_INITIAL
            self._stall_armed_at = 0.0
            self.recovery_exhausted = False
            self.last_fault_reason = ""
            return worker.result
        finally:
            self._lock.release()

    def read_fresh(self, read):
        """Confirm a timeout with a fresh sample before expiring a held control."""
        try:
            return self.call(read, .20, allow_spare=True)
        except TimeoutError:
            return self.call(read, .08, allow_spare=True)

    def close(self, *, join_timeout: float = 0.15) -> None:
        """Retire all idle workers cleanly so replacing a manager never leaks threads."""
        with self._lock:
            workers = list(self._workers)
            self._workers.clear()
            for w in workers:
                w.abandon()
        for w in workers:
            if w.thread.is_alive() and w.thread is not threading.current_thread():
                w.thread.join(timeout=join_timeout)
            if w.thread.is_alive():
                register_stuck_thread(w.thread)
            w.fn = w.result = w.error = None

    def diag_snapshot(self) -> dict:
        with self._lock:
            self._prune_abandoned_locked()
            return {
                "name": self.name,
                "generation": self.generation,
                "active_workers": len([w for w in self._workers if not w.retired]),
                "abandoned_stuck": len(self._abandoned),
                "total_recoveries": self.total_recoveries,
                "recovery_exhausted": self.recovery_exhausted,
                "last_fault_reason": self.last_fault_reason,
            }


@dataclass(frozen=True)
class XInputSnapshot:
    """Immutable atomic snapshot published by ResilientXInputReader."""

    generation: int
    seq: int
    timestamp: float
    rc: int
    state: object | None
    duration_ms: float
    packet_number: int = 0
    changed: bool = False


class ResilientXInputReader:
    """Continuous per-slot XInput poller with strict stale_grace expiry and race-free generation recovery.

    Guarantees:
    - Zero per-frame Event.wait / thread-switch on the 120Hz mapping loop.
    - Enforces ``stale_grace`` (default 35ms): if the underlying call stalls for 50ms..150ms,
      ``read_nonblocking()`` returns ``(None, "stale")`` instead of continuing to emit stale
      stick deflection, movement, or button holds.
    - While ``XInputGetState`` keeps succeeding (``rc == 0``), an unchanged ``dwPacketNumber``
      (stationary stick or held direction) refreshes ``timestamp`` every poll cycle so normal
      holds/idle are NEVER misclassified as stale or disconnected.
    - Non-blocking ``warming`` state avoids ~300ms synchronous fallback during startup/reconnect.
    - Snapshot publication is serialized under ``_lock`` against ``recover()`` / ``stop()``,
      eliminating the race where a late old-generation reply could overwrite a new generation.
    """

    RECOVERY_BACKOFF_INITIAL = 0.50
    RECOVERY_BACKOFF_MAX = 8.0

    def __init__(
        self,
        slot: int,
        fetch_fn,
        *,
        poll_interval: float = 0.004,
        stall_timeout: float = 0.20,
        stale_grace: float = 0.035,
        max_stuck_threads: int = 8,
    ) -> None:
        self.slot = int(slot)
        self._fetch_fn = fetch_fn
        self.poll_interval = max(0.001, float(poll_interval))
        self.stall_timeout = max(0.05, float(stall_timeout))
        self.stale_grace = max(0.010, min(self.stall_timeout - 0.010, float(stale_grace)))
        self.max_stuck_threads = max(2, int(max_stuck_threads))

        self._lock = threading.Lock()
        self._generation = 0
        self._running = False
        self._stop_event: threading.Event | None = None
        self._thread: threading.Thread | None = None
        self._abandoned_threads: list[threading.Thread] = []

        self._snapshot: XInputSnapshot | None = None
        self._inflight_since: float = 0.0
        self._last_heartbeat: float = 0.0
        self._last_success_at: float = 0.0
        self._last_change_at: float = 0.0
        self._last_packet_number: int | None = None
        self._seq: int = 0

        self.total_recoveries: int = 0
        self.discarded_late_replies: int = 0
        self.stale_drops: int = 0
        self.recovery_exhausted: bool = False
        self.last_fault_reason: str = ""
        self._last_recovery_at: float = 0.0
        self._recovery_backoff: float = self.RECOVERY_BACKOFF_INITIAL

    @property
    def generation(self) -> int:
        return self._generation

    @property
    def active(self) -> bool:
        return self._running

    @property
    def last_success_at(self) -> float:
        return self._last_success_at

    @property
    def last_change_at(self) -> float:
        return self._last_change_at

    def _prune_abandoned_locked(self) -> None:
        self._abandoned_threads[:] = [t for t in self._abandoned_threads if t.is_alive()]
        if len(self._abandoned_threads) < self.max_stuck_threads and not global_stuck_exhausted():
            self.recovery_exhausted = False

    def start(self) -> None:
        with self._lock:
            self._prune_abandoned_locked()
            if self._running and self._thread is not None and self._thread.is_alive():
                return
            if global_stuck_exhausted():
                self.recovery_exhausted = True
                self.last_fault_reason = "global_stuck_thread_ceiling_reached"
                return
            self._running = True
            self._spawn_locked()

    def _spawn_locked(self) -> None:
        self._generation += 1
        gen = self._generation
        stop_ev = threading.Event()
        self._stop_event = stop_ev
        self._snapshot = None
        self._inflight_since = 0.0
        self._last_heartbeat = time.perf_counter()
        self._last_packet_number = None
        t = threading.Thread(
            target=self._poll_loop,
            args=(gen, stop_ev),
            name=f"petitpad-xinput-{self.slot}-g{gen}",
            daemon=True,
        )
        self._thread = t
        t.start()

    def stop(self) -> None:
        with self._lock:
            self._running = False
            self._generation += 1
            stop_ev = self._stop_event
            thread = self._thread
            self._stop_event = None
            self._thread = None
            self._snapshot = None
            self._inflight_since = 0.0
        if stop_ev is not None:
            stop_ev.set()
        if thread is not None and thread is not threading.current_thread() and thread.is_alive():
            thread.join(timeout=0.15)
        if thread is not None and thread.is_alive():
            register_stuck_thread(thread)

    def _poll_loop(self, gen: int, stop_ev: threading.Event) -> None:
        next_tick = time.perf_counter()
        consecutive_failures = 0
        while not stop_ev.is_set():
            started = time.perf_counter()
            with self._lock:
                if stop_ev.is_set() or not self._running or self._generation != gen:
                    return
                self._inflight_since = started
            try:
                rc, state = self._fetch_fn(self.slot)
            except Exception:
                rc, state = 1167, None
            finished = time.perf_counter()
            with self._lock:
                if stop_ev.is_set() or not self._running or self._generation != gen:
                    # Late return from superseded or stopped generation: discard atomically!
                    self.discarded_late_replies += 1
                    return
                self._inflight_since = 0.0
                self._last_heartbeat = finished
                self._seq += 1
                pkt = int(getattr(state, "dwPacketNumber", 0) or 0) if (rc == 0 and state is not None) else 0
                changed = False
                if rc == 0:
                    consecutive_failures = 0
                    self._last_success_at = finished
                    if self._last_packet_number is not None and pkt != self._last_packet_number:
                        changed = True
                        self._last_change_at = finished
                    elif self._last_packet_number is None:
                        self._last_change_at = finished
                    self._last_packet_number = pkt
                    self._recovery_backoff = self.RECOVERY_BACKOFF_INITIAL
                    self.last_fault_reason = ""
                else:
                    consecutive_failures += 1
                    self._last_packet_number = None
                self._snapshot = XInputSnapshot(
                    generation=gen,
                    seq=self._seq,
                    timestamp=finished,
                    rc=int(rc),
                    state=state if rc == 0 else None,
                    duration_ms=(finished - started) * 1000.0,
                    packet_number=pkt,
                    changed=changed,
                )
            # 前 2 次瞬时读取失败快速复核（~4ms），避免 2.4G 单次丢包直接退避到 25ms
            # 导致 120Hz 主循环重复消费同一失败快照造成镜头顿挫；连续失败 >=3 次后再退避。
            interval = self.poll_interval if (rc == 0 or consecutive_failures <= 2) else max(0.025, self.poll_interval * 4.0)
            next_tick += interval
            if finished - next_tick > interval * 2.0:
                next_tick = finished
            rem = next_tick - finished
            if rem > 0.0005:
                stop_ev.wait(rem)

    def read_nonblocking(self, now: float | None = None) -> tuple[XInputSnapshot | None, str]:
        """Return ``(snapshot, status)`` atomically without blocking on any driver I/O.

        Statuses:
        - ``"idle"``: streaming reader not started
        - ``"warming"``: thread just spawned, awaiting first reply (< stall_timeout)
        - ``"ok"``: fresh valid sample (rc == 0 and sample_age <= stale_grace and inflight_age <= stale_grace)
        - ``"stale"``: sample or in-flight call exceeded ``stale_grace`` (35ms) but < ``stall_timeout`` (200ms)
        - ``"disconnected"``: explicit rc != 0 (e.g., ERROR_DEVICE_NOT_CONNECTED)
        - ``"stalled"``: native XInputGetState call hung beyond ``stall_timeout``
        """
        ts = time.perf_counter() if now is None else float(now)
        with self._lock:
            if not self._running:
                return None, "idle"
            inflight = self._inflight_since
            snap = self._snapshot
            cur_gen = self._generation
            last_hb = self._last_heartbeat
        inflight_age = max(0.0, ts - inflight) if inflight > 0.0 else 0.0
        if inflight_age >= self.stall_timeout:
            return None, "stalled"
        if snap is None or snap.generation != cur_gen:
            if last_hb > 0.0 and (ts - last_hb) >= self.stall_timeout:
                return None, "stalled"
            return None, "warming"
        sample_age = max(0.0, ts - snap.timestamp)
        if sample_age >= self.stall_timeout:
            return None, "stalled"
        if snap.rc != 0:
            return snap, "disconnected"
        if sample_age > self.stale_grace or inflight_age > self.stale_grace:
            self.stale_drops += 1
            return None, "stale"
        return snap, "ok"

    def recover(self, now: float | None = None, *, force: bool = False, reason: str = "xinput_stall") -> bool:
        """Isolate a stuck poller generation and spawn a clean replacement under backoff."""
        ts = time.perf_counter() if now is None else float(now)
        with self._lock:
            if not self._running:
                return False
            self._prune_abandoned_locked()
            if not force:
                # Never trigger a recovery storm while a freshly spawned generation is still warming.
                if self._snapshot is None and (ts - self._last_heartbeat) < self.stall_timeout:
                    return False
                if (ts - self._last_recovery_at) < self._recovery_backoff:
                    return False
            if len(self._abandoned_threads) >= self.max_stuck_threads or global_stuck_exhausted():
                self.recovery_exhausted = True
                self.last_fault_reason = (
                    "global_stuck_thread_ceiling_reached"
                    if global_stuck_exhausted()
                    else "stuck_poller_ceiling_reached"
                )
                return False
            old_stop = self._stop_event
            old_thread = self._thread
            if old_stop is not None:
                old_stop.set()
            if old_thread is not None and old_thread.is_alive():
                self._abandoned_threads.append(old_thread)
                register_stuck_thread(old_thread)
            self._spawn_locked()
            self.total_recoveries += 1
            self.recovery_exhausted = False
            self.last_fault_reason = reason
            self._last_recovery_at = ts
            self._recovery_backoff = min(self.RECOVERY_BACKOFF_MAX, self._recovery_backoff * 2.0)
            return True

    def max_block_seconds(self, now: float | None = None) -> float:
        ts = time.perf_counter() if now is None else float(now)
        inflight = self._inflight_since
        return max(0.0, ts - inflight) if inflight > 0.0 else 0.0

    def sample_age_ms(self, now: float | None = None) -> float | None:
        snap = self._snapshot
        if snap is None or snap.generation != self._generation:
            return None
        ts = time.perf_counter() if now is None else float(now)
        return round(max(0.0, ts - snap.timestamp) * 1000.0, 2)

    def diag_snapshot(self) -> dict:
        with self._lock:
            self._prune_abandoned_locked()
            snap = self._snapshot
            live_main = 1 if (self._thread is not None and self._thread.is_alive()) else 0
            return {
                "slot": self.slot,
                "running": self._running,
                "generation": self._generation,
                "active_workers": live_main,
                "abandoned_stuck": len(self._abandoned_threads),
                "global_stuck_threads": global_stuck_thread_count(),
                "total_recoveries": self.total_recoveries,
                "recovery_exhausted": self.recovery_exhausted,
                "discarded_late_replies": self.discarded_late_replies,
                "stale_drops": self.stale_drops,
                "last_rc": snap.rc if snap is not None else None,
                "last_duration_ms": round(snap.duration_ms, 3) if snap is not None else None,
                "sample_age_ms": self.sample_age_ms(),
                "block_seconds": round(self.max_block_seconds(), 3),
                "last_fault_reason": self.last_fault_reason,
            }
