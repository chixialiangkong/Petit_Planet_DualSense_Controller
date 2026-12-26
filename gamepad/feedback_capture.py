"""Process-loopback audio capture, event detection, and sample recording lifecycle."""
from __future__ import annotations

from .feedback_audio import PCM, is_loopback_unsupported_error
from .feedback_config import GAIT_EFFECT, action_gain
from .feedback_fallback import SOURCE_AUDIO_CONFIRMED, SOURCE_AUDIO_TEMPLATE

_AUDIO_CONFIRMED_EVENTS = frozenset({
    "TreeChop", "MiningHit", "FishingBite", "FishingPull", "JumpTakeoff", "Landing",
})
RECORDING_TIMEOUT_S = 6.0


def validate_record_command(svc, cfg) -> None:
    """Validate that game audio capture is actually available before arming recording."""
    if not cfg["enabled"] or not svc.latest[2]:
        raise ValueError("需先启用反馈并启动星布谷地")
    if cfg["mode"] == "controller":
        raise ValueError("当前为手柄动作驱动模式（未开启进程采音），请先切换为音频或智能模式后再录制")
    if svc.audio is None:
        raise ValueError("原生音频组件 PetitAudio.dll 未加载，无法录制游戏声音样本")
    if svc.driver.runtime_loopback_unsupported or not svc.driver.loopback_supported:
        raise ValueError("当前 Windows 版本不支持进程回环采音，无法录制游戏声音样本")


def update_recording_lifecycle(svc, *, now, live, pid, decision) -> None:
    """Arm scheduled recordings only when audio capture is active, and enforce timeouts."""
    if svc.record_at and now >= svc.record_at:
        svc.record_at = 0
        if live and pid and svc.audio is not None and decision is not None and decision.want_audio:
            svc.recording = (bytearray(), [], 0)
            svc._recording_started_at = now
        elif not live or not pid:
            svc._error("录制取消，游戏未处于可采集状态")
        else:
            svc._error("录制取消，当前驱动未开启游戏音频采集")

    if (
        svc.recording is not None
        and svc._recording_started_at > 0
        and (now - svc._recording_started_at) > RECORDING_TIMEOUT_S
    ):
        svc.recording = None
        svc._recording_started_at = 0.0
        svc._error("录制超时，未采集到足够的游戏音频")


def stop_inactive_capture(svc, *, live, pid, game_running, cfg, decision) -> None:
    """Stop active capture/recording cleanly and update human-readable capture status."""
    if svc.recording is not None:
        svc.recording = None
        svc._recording_started_at = 0.0
        svc._error("录制已中止，游戏音频采集已停止")
    if svc.capturing and svc.audio:
        svc.audio.stop_capture()
        svc.capturing = False
        svc.audio_clock = None
    if not live:
        svc.capture_status = (
            "已紧急停止" if svc.inhibit
            else "自动反馈已关闭" if not cfg["enabled"]
            else "等待游戏进入前台" if game_running
            else "等待游戏启动"
        )
    elif decision is not None and decision.using_fallback:
        svc.capture_status = decision.fallback_reason or "正在使用手柄动作备用震动"
    elif decision is not None and decision.active_driver == "controller":
        svc.capture_status = "手柄动作驱动（未开启进程采音）"
    elif decision is not None and decision.loopback_unsupported:
        svc.capture_status = "当前 Windows 版本不支持进程回环采音"
    elif not pid:
        svc.capture_status = "游戏进程 PID 未验证"


def process_audio_capture(svc, pid, now, cfg) -> None:
    """Read game-process loopback audio blocks, update detector, and dispatch haptics."""
    audio = svc.audio
    if not audio:
        svc.capture_status = "原生音频不可用"
        return
    if not svc.capturing and now < svc.retry_cap:
        return
    try:
        if not svc.capturing:
            audio.capture(pid)
            svc.capturing = True
        pcm = audio.read()
        stats = getattr(audio, "stats", None)
        if stats is not None and stats[0] >= 960:
            blocks = [PCM.from_buffer_copy(pcm)]
            for _ in range(3):
                if stats[0] < 480:
                    break
                blocks.append(PCM.from_buffer_copy(audio.read()))
            svc.capture_catchups += len(blocks) - 1
        else:
            blocks = (pcm,)
    except OSError as exc:
        unsupported = is_loopback_unsupported_error(exc)
        svc.capture_status = (
            "当前 Windows 版本不支持进程回环采音" if unsupported else "进程采集失败 " + str(exc)
        )
        svc._error(svc.capture_status)
        svc._interrupt("loopback_unsupported" if unsupported else "capture_error", str(exc))
        svc.retry_cap = svc.driver.note_capture_error(now, str(exc), unsupported=unsupported)
        svc.capturing = False
        svc.audio_clock = None
        svc.recording = None
        svc._recording_started_at = 0.0
        audio.stop_capture()
        if svc.mixer.signal:
            svc.mixer.signal.clear()
        gait_before_error, actions_before_error = svc.detector.gait, svc.detector.previous
        # Capture faults must not reset the input-side sprint toggle.
        # An input-established session can continue on a calibrated visual cue.
        from copy import copy
        fishing = copy(svc.detector.fishing)
        svc.detector.reset()
        fishing.first = None
        svc.detector.fishing = fishing
        svc.detector.gait = gait_before_error
        svc.detector.previous = actions_before_error
        return

    signal = svc.mixer.signal
    gait = svc.detector.gait
    svc.capture_status = "正在采集游戏音频"
    effects = cfg["effects"]
    detector, mixer = svc.detector, svc.mixer
    total = len(blocks)
    remaining_s = min(.12, max(0., stats[0] / 48000.)) if (stats is not None and stats[0] > 0) else 0.
    raw_first = now - remaining_s - (total - 1) * .01
    bt_start = raw_first if svc.audio_clock is None else max(svc.audio_clock + .01, raw_first)
    max_rms = 0.0
    detect_mode = "audio" if cfg["mode"] == "smart" else cfg["mode"]

    for idx, block_pcm in enumerate(blocks):
        bt = bt_start + idx * .01
        signal.process(block_pcm, cfg["dsp"], gait)
        metrics = signal.metrics
        max_rms = max(max_rms, float(metrics[0]))
        svc.impulses += int(metrics[70])
        if svc.recording is not None:
            frames, spectrum, peak = svc.recording
            frames.extend(block_pcm)
            if metrics[2] > peak:
                spectrum, peak = metrics[3:67], metrics[2]
            svc.recording = (frames, spectrum, peak)
            if len(frames) >= 384000:
                svc.clip = svc.recording
                svc.recording = None
                svc._recording_started_at = 0.0

        # Recognition must continue for muted actions. Otherwise the raw
        # audio can leak through and a muted takeoff loses its landing.
        stage = {"wait_takeoff": "JumpTakeoff", "airborne": "Landing"}.get(detector.vault.phase)
        stage_effect = effects.get(stage) if stage else None
        if stage_effect is not None and not action_gain(cfg, stage_effect):
            mixer.quiet_until = max(mixer.quiet_until, now + .08)

        prev_fish_phase = detector.fishing.phase
        event = detector.detect(bt, metrics, svc.dataset.templates, detect_mode, True)
        if (prev_fish_phase == "cast" and detector.fishing.phase == "wait"
                and detector.fishing.cast_recognized
                and detector.fishing.cast_source == "audio"):
            # 超时/重新同步造成的 cast→wait 不是抛竿成功，绝不能触发震动。
            cast = effects.get("FishingCast")
            if cast and action_gain(cfg, cast):
                svc._play_arbitrated(cfg, cast, now, SOURCE_AUDIO_CONFIRMED, source_label="audio")
            elif cast:
                mixer.quiet_until = max(mixer.quiet_until, now + .16)
        if event == "Footstep":  # legacy acoustic template, never a runtime effect
            event = GAIT_EFFECT.get(gait)
        # quiet_until masks raw audio leakage only. Confirmed voices have
        # their own gates regardless of whether the previous cue was muted.
        # Only a fresh multi-band onset can start a configured step voice.
        # Never feed the native accent tail back into a later movement session.
        if (not event and gait and metrics[70] and cfg["dsp"]["stepGate"] > 0
                and getattr(signal, "split", False) and detect_mode != "event"
                and not detector.fishing.confirmed and detector.vault.phase == "idle"
                and "use_tool" not in detector.previous):
            step = effects[GAIT_EFFECT[gait]]
            if action_gain(cfg, step):
                svc._play_arbitrated(cfg, step, now, SOURCE_AUDIO_CONFIRMED,
                                     source_label="audio", gait=gait)
            else:
                mixer.quiet_until = max(mixer.quiet_until, now + .12)

        for key, tool in (("TreeChop", detector.chop), ("MiningHit", detector.mining)):
            if bt < tool.quiet_until:
                tool_effect = effects.get(key)
                if tool_effect is not None and action_gain(cfg, tool_effect):
                    mixer.duck = max(mixer.duck, tool.quiet_until)
                else:
                    mixer.quiet_until = max(mixer.quiet_until, tool.quiet_until)

        if event:
            effect = effects.get(event)
            if effect is None:
                svc._error("缺少触觉素材 " + str(event))
            elif not action_gain(cfg, effect):
                mixer.quiet_until = max(mixer.quiet_until, now + min(.55, max(.16, effect["ms"] / 1000)))
            else:
                src = SOURCE_AUDIO_CONFIRMED if event in _AUDIO_CONFIRMED_EVENTS else SOURCE_AUDIO_TEMPLATE
                svc._play_arbitrated(cfg, effect, now, src, source_label="audio", gait=gait)
            if svc.on_game_event is not None:
                try:
                    svc.on_game_event(event, svc.detector.log[-1]["confidence"])
                except Exception:
                    pass

    svc.audio_clock = bt_start + (total - 1) * .01
    svc.driver.note_capture_ok(now, max_rms, float(cfg["dsp"]["gate"]))
    if svc.driver.is_audio_silent(now, True):
        svc.capture_status = "游戏音频暂时静音"
