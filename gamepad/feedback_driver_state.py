"""Driver status classification, reader inspection, and session state helpers."""
from __future__ import annotations

from .feedback_device import describe_device_capabilities

MOTOR_TESTS = {"motorLeft": "left", "motorRight": "right"}
GRIP_DEVICES = ("xinput", "switch_pro", "switch2_pro", "ds4")


def reader_ready(reader) -> bool:
    if reader is None:
        return False
    ready = getattr(reader, "feedback_ready", None)
    if ready is not None:
        return bool(ready)
    return bool(getattr(reader, "usb_feedback_ready", False))


def reader_hd(reader) -> bool:
    return bool(getattr(reader, "supports_hd_audio", True))


def reader_triggers(reader) -> bool:
    return bool(getattr(reader, "supports_triggers", True))


def reader_kind(reader) -> str:
    return str(getattr(reader, "feedback_kind", "") or "dualsense")


def reader_name(reader) -> str:
    name = getattr(reader, "feedback_name", None)
    if name:
        return str(name)
    raw = getattr(reader, "name", None)
    if raw:
        return str(raw)
    return {
        "dualsense": "USB DualSense",
        "dualsense_bt": "蓝牙 DualSense",
        "ds4": "DualShock 4 无线控制器",
        "switch_pro": "Switch Pro 控制器",
        "switch2_pro": "Switch 2 Pro 控制器",
        "xinput": "XInput 手柄",
    }.get(reader_kind(reader), "手柄")


def classify_status(svc, *, reader, cfg, game_running, pid, fg, decision, motor_error, active):
    """Return (status_code, status_label) distinguishing all 12 required states cleanly."""
    if svc.inhibit:
        return "emergency_stopped", "用户已紧急停止"
    if reader is None:
        if svc._connected_device is not None and getattr(svc._connected_device, "connected", False):
            return "input_only_controller", "仅输入模式（不支持震动）"
        return "no_controller", "等待支持震动的手柄"
    if motor_error:
        return "output_error", "震动输出失败"
    if not cfg["enabled"]:
        return "auto_disabled", "自动反馈已关闭"
    if not game_running:
        return "waiting_game", "等待游戏启动"
    if not fg:
        return "waiting_foreground", "等待游戏进入前台"
    if decision is not None:
        if decision.using_fallback:
            return "using_fallback", "正在使用备用震动"
        if decision.active_driver == "controller":
            return "using_fallback", "手柄动作驱动运行中"
        if decision.active_driver == "unavailable":
            if decision.loopback_unsupported:
                return "loopback_unsupported", "系统不支持进程采音"
            return "capture_failed", "音频采集失败"
        if svc.capturing:
            if decision.audio_silent:
                return "audio_silent", "游戏音频暂时静音"
            return "capturing_audio", "正在采集游戏音频"
        if decision.loopback_unsupported:
            return "loopback_unsupported", "系统不支持进程采音"
        if not pid:
            return "capture_failed", "游戏进程 PID 未验证"
        if svc.capture_status.startswith("进程采集失败"):
            return "capture_failed", "音频采集失败"
    if active:
        return "channel_ready", "震动通道已就绪"
    return "device_connected", "手柄已连接"


def resolve_active_reader(svc, now):
    """Validate latest reader freshness and return (reader, pid, fg)."""
    stamp, raw_reader, pid, fg = svc.latest
    usb_ready = reader_ready(raw_reader)
    input_age = max(0., now - stamp) if (usb_ready and stamp > 0) else 0.
    timed_out = bool(usb_ready and stamp > 0 and input_age > svc.STALE_ABORT_S)
    if usb_ready and not timed_out:
        reader = raw_reader
        lag_ms = round(input_age * 1000, 1)
        if lag_ms > svc.max_input_lag_ms:
            svc.max_input_lag_ms = lag_ms
        if input_age > svc.STALE_WARN_S:
            if not svc._stalled:
                svc._stalled = True
                svc.stalls += 1
                svc._interrupt("mapping_stall", f"映射线程延迟 {round(input_age * 1000)} ms（保持连接）")
        else:
            svc._stalled = False
    else:
        reader = None
        svc._stalled = False
        if timed_out and svc.reader is not None:
            svc._interrupt("mapping_timeout", f"映射线程超时 {round(input_age * 1000)} ms")
        elif svc.reader is not None:
            svc._interrupt("reader_lost", "手柄反馈通道已断开或未就绪")
    return reader, pid, fg


def resolve_live_and_decision(svc, *, now, reader, pid, fg, game_running, cfg,
                              action_evidence=False):
    """Apply foreground micro-flicker debounce and evaluate SmartDriverController."""
    effective_fg = fg
    if fg:
        svc._fg_lost_at = None
    elif svc._was_live and reader is not None and game_running and cfg["enabled"] and not svc.inhibit:
        if svc._fg_lost_at is None:
            svc._fg_lost_at = now
        if (now - svc._fg_lost_at) < svc.FG_BLIP_GRACE_S:
            effective_fg = True

    base_live = bool(
        reader and cfg["enabled"] and game_running and not svc.inhibit
        and effective_fg
    )
    decision = svc.driver.evaluate(
        now=now,
        requested_mode=cfg["mode"],
        allow_fallback=bool(cfg.get("allowFallback", True)),
        auto_recover=bool(cfg.get("autoRecover", True)),
        dll_available=svc.audio is not None,
        pid=pid,
        capturing=svc.capturing,
        action_evidence=action_evidence,
    ) if base_live else None
    svc._driver_decision = decision

    if base_live and decision is not None and not decision.want_fallback and not pid:
        live = False
    else:
        live = base_live
    svc._was_live = live
    return effective_fg, live, decision


def sync_session_state(svc, *, reader, pid, fg, game_running, live, cfg):
    """Keep session state aligned with (reader, pid, live, epoch).

    Audio driver fault/backoff state is intentionally decoupled from driver fallback
    transitions and only resets when config/epoch or game PID changes.
    """
    key = (reader, pid, live, svc.epoch)
    if key != svc.key:
        old_key = svc.key
        preserve_frames = bool(live and (old_key is None or old_key[0] in (None, reader) or svc._frame_reader is reader))
        reset_driver = False
        if old_key is not None:
            _old_reader, old_pid, old_live, old_epoch = old_key
            reset_driver = (svc.epoch != old_epoch) or (pid != old_pid)
            if svc.epoch != old_epoch:
                svc._interrupt("config_reset", "配置更新或手动复位")
            elif old_live and not live and reader is not None:
                if not game_running and old_pid:
                    svc._interrupt("pid_lost", "游戏进程已退出")
                elif not fg:
                    svc._interrupt("focus_pause", "游戏失去前台暂停")
                elif not cfg["enabled"]:
                    svc._interrupt("disabled", "自动触觉已关闭")
                elif svc.inhibit:
                    svc._interrupt("emergency_stop", "已紧急停止")
        svc._reset(clear_frames=not preserve_frames, reset_driver=reset_driver)
        if svc.reader is not reader:
            svc.endpoint = {}
            svc.endpoint_status = ""
            svc.next_probe = 0
            svc.tests.clear()
        svc.reader, svc.key = reader, key
        if reader and svc.connected is not reader and not svc.inhibit:
            svc.writer.set(reader)
        svc.connected = reader
    return key


def build_disconnected_status(svc, *, cfg, game_running, pid, fg):
    """Clear active device tracking and construct status dict when no reader is ready."""
    svc._active_device_key = ""
    svc._active_device_preset = cfg.get("devicePreset", "auto")
    svc._device_preset_source = "manual" if svc._active_device_preset != "auto" else "auto"
    if svc._connected_device and getattr(svc._connected_device, "connected", False):
        from .betop_kunpeng50 import resolve_device_preset
        svc._active_device_preset, svc._device_preset_source = resolve_device_preset(cfg, device=svc._connected_device)
    caps = describe_device_capabilities(svc._connected_device, None)
    code, label = svc._classify_status(
        reader=None, cfg=cfg, game_running=game_running, pid=pid, fg=fg,
        decision=None, motor_error="", active=False,
    )
    return dict(
        usb=False,
        inputDiagnostics=svc.input_diagnostics, pid=pid, gameRunning=game_running, pidReason=svc._pid_reason,
        foreground=fg, capture=label, output="已停止",
        statusCode=code, statusLabel=label,
        activeDriver="unavailable", usingFallback=False, fallbackReason=caps.hint,
        audioSilent=False,
        deviceKind=caps.device_kind, deviceName=caps.name if svc._connected_device else "",
        deviceKey="", deviceSession=getattr(svc._connected_device, "session_key", ""),
        activeDevicePreset=svc._active_device_preset,
        devicePresetSource=svc._device_preset_source,
        capabilities=caps.as_dict(),
        supportsHd=False, supportsTriggers=False,
        targetMotors=[0.0, 0.0],
        writtenMotors=[None, None],
        writtenMotorsKnown=False,
        writtenTelemetryAvailable=False,
        driverMode=str(cfg.get("mode", "smart")),
        outputProtocol="",
        outputPath="none",
        outputPathLabel="未连接输出通道",
        vibrationSource="stopped" if svc.inhibit else "none",
        vibrationSourceLabel="已紧急停止" if svc.inhibit else "无（静默）",
        triggerAction="",
        vibrationActions=[],
        continuousVibrationSeconds=round(float(getattr(svc, "_continuous_seconds", 0.0)), 3),
        protectionHits=int(getattr(svc, "_seen_bg_limits", 0)) + int(getattr(svc, "_seen_voice_limits", 0)),
        stopFailures=svc.writer.stop_failures,
        stopRetrying=svc.writer.retrying_stops,
        pendingStops=svc.writer.pending_stop_count(),
        lastStopOk=(svc.writer.last_stop or {}).get("ok"),
        lastStopAt=(svc.writer.last_stop or {}).get("at", 0.0),
        lastStopError=(svc.writer.last_stop or {}).get("error", ""),
    )


def _output_path_label(svc, ctx) -> tuple[str, str]:
    """Distinguish the four real output paths so diagnostics never mix them up."""
    kind = ctx.device_kind
    if svc.hd and kind == "dualsense":
        return "dualsense_usb_hd_audio", "DualSense USB 高清音频触觉（4 声道）"
    if kind == "dualsense":
        return "dualsense_usb_hid", "DualSense USB HID 传统双马达震动"
    if kind == "dualsense_bt":
        return "dualsense_bt_hid", "DualSense 蓝牙 HID 震动（0x31）"
    if kind == "xinput":
        return "xinput", "XInput 双马达（含虚拟 XInput）"
    if kind == "ds4":
        return "ds4_hid", "DualShock 4 HID 双马达震动"
    if kind == "switch_pro":
        return "switch_hid", "Switch Pro HD Rumble"
    if kind == "switch2_pro":
        return "switch2_usb", "Switch 2 Pro USB HD Rumble 2"
    return kind or "unknown", ctx.caps.output_protocol or "未知输出通道"


def _vibration_source(svc, *, active: bool, calibrating: bool, capture_live: bool, ctx) -> tuple[str, str, str]:
    """Return (source_key, source_label, current_action)."""
    if svc.inhibit:
        return "stopped", "已紧急停止", ""
    active_actions = [v.effect["id"] for v in svc.mixer.voices]
    current = active_actions[0] if active_actions else ""
    if calibrating:
        return "manual", "手动校准", "calibrate"
    if getattr(svc, "_pxn_envelope", None) is not None:
        return "manual", "手动测试", "pxn_test"
    if getattr(svc, "_betop_bite", None) is not None:
        if svc.last_action_source == "manual":
            return "manual", "北通动作预览", "FishingBite"
        return "audio", "音频识别", "FishingBite"
    if active_actions:
        source = svc.last_action_source or "audio"
        labels = {
            "audio": "音频识别",
            "template": "样本匹配",
            "vision": "钓鱼图标确认",
            "controller": "手柄动作",
            "manual": "手动测试",
        }
        return source, labels.get(source, "合成波形"), current
    if not active:
        return "none", "无（静默）", ""
    return "idle", "已就绪无输出", ""


def build_connected_status(
    svc,
    *,
    reader,
    cfg,
    game_running,
    pid,
    effective_fg,
    decision,
    ctx,
    out,
    active,
    verified,
    capture_live,
    calibrating,
    now=None,
):
    """Assemble full connected telemetry and status snapshot."""
    signal = svc.mixer.signal
    clip = svc.clip
    motor_error = str(getattr(reader, "motor_error", "") or "")
    status_code, status_label = svc._classify_status(
        reader=reader, cfg=cfg, game_running=game_running, pid=pid, fg=effective_fg,
        decision=decision, motor_error=motor_error, active=active,
    )
    if svc.hd:
        output_label = "音频触觉"
    elif active:
        output_label = (
            "北通鲲鹏 50 · 双马达" if ctx.betop_active
            else "莱仕达 PXN-P50S · XInput 双马达" if ctx.pxn_active
            else "HD Rumble 2" if ctx.device_kind == "switch2_pro"
            else "HD Rumble" if ctx.device_kind == "switch_pro"
            else "双马达震动" if ctx.device_kind in ("xinput", "ds4")
            else "蓝牙震动与扳机" if ctx.device_kind == "dualsense_bt"
            else "传统震动"
        )
    else:
        output_label = "就绪"

    target_motors = (
        [round(out.direct_motors[0], 4), round(out.direct_motors[1], 4)]
        if out.direct_motors is not None
        else [
            round(float(getattr(reader, "target_left", out.left)), 4),
            round(float(getattr(reader, "target_right", out.right)), 4),
        ]
    )
    written_known = False
    writer_written = svc.writer.written_motors(reader)
    if hasattr(reader, "written_left") and hasattr(reader, "written_right"):
        if hasattr(reader, "last_xinput_code"):
            written_known = getattr(reader, "has_written_motors", reader.last_xinput_code == 0)
        else:
            written_known = True
        if written_known:
            written_motors = [
                round(float(reader.written_left), 4),
                round(float(reader.written_right), 4),
            ]
    if not written_known:
        if writer_written[0] is not None and not hasattr(reader, "has_written_motors"):
            written_motors = [round(writer_written[0], 4), round(writer_written[1], 4)]
            written_known = True
        else:
            written_motors = [None, None]
    source_key, source_label, current_action = _vibration_source(
        svc, active=active, calibrating=calibrating, capture_live=capture_live, ctx=ctx,
    )
    path_key, path_label = _output_path_label(svc, ctx)
    vid_val = int(getattr(reader, "vid", 0) or getattr(svc._connected_device, "vid", 0) or 0)
    pid_val = int(getattr(reader, "pid", 0) or getattr(svc._connected_device, "pid", 0) or 0)
    xinput_slot = getattr(reader, "index", None) if ctx.device_kind == "xinput" else None
    activity_val = int(getattr(reader, "activity", getattr(svc._connected_device, "activity", 0)) or 0)

    return dict(
        usb=True,
        pid=pid,
        gameRunning=game_running,
        pidReason=svc._pid_reason,
        foreground=effective_fg,
        endpoint=svc.endpoint,
        deviceKind=ctx.device_kind,
        deviceName=ctx.device_name,
        deviceKey=ctx.dev_key, deviceSession=ctx.session,
        activeDevicePreset=ctx.active_preset,
        devicePresetSource=ctx.preset_source,
        betopActive=ctx.betop_active,
        pxnActive=ctx.pxn_active,
        calibrating=calibrating,
        vid=f"0x{vid_val:04X}" if vid_val else "",
        pidHex=f"0x{pid_val:04X}" if pid_val else "",
        xinputSlot=xinput_slot,
        targetMotors=target_motors,
        writtenMotors=written_motors,
        writtenMotorsKnown=written_known,
        writtenTelemetryAvailable=written_known,
        driverMode=str(cfg.get("mode", "smart")),
        outputProtocol=ctx.caps.output_protocol or svc.endpoint_status or "",
        outputPath=path_key,
        outputPathLabel=path_label,
        vibrationSource=source_key,
        vibrationSourceLabel=source_label,
        triggerAction=current_action,
        vibrationActions=[v.effect["id"] for v in svc.mixer.voices],
        continuousVibrationSeconds=round(float(getattr(svc, "_continuous_seconds", 0.0)), 3),
        protectionHits=int(getattr(svc, "_seen_bg_limits", 0)) + int(getattr(svc, "_seen_voice_limits", 0)),
        stopFailures=svc.writer.stop_failures,
        stopRetrying=svc.writer.retrying_stops,
        pendingStops=svc.writer.pending_stop_count(),
        lastStopOk=(svc.writer.last_stop or {}).get("ok"),
        lastStopAt=(svc.writer.last_stop or {}).get("at", 0.0),
        lastStopError=(svc.writer.last_stop or {}).get("error", ""),
        xinputSetCode=getattr(reader, "last_xinput_code", None),
        writeErrors=int(getattr(reader, "write_error_count", 0) or 0),
        suspectedVirtual=bool(ctx.device_kind == "xinput" and activity_val == 0),
        capabilities=ctx.caps.as_dict(),
        motorError=motor_error,
        xinputBoost=ctx.boost,
        xinputLegacyKey=getattr(ctx, "legacy_dev_key", "") if ctx.device_kind == "xinput" else "",
        supportsHd=ctx.supports_hd,
        supportsTriggers=ctx.supports_triggers,
        format=svc.endpoint_status,
        verified=verified,
        capturing=svc.capturing,
        capture=svc.capture_status,
        output=output_label,
        statusCode=status_code,
        statusLabel=status_label,
        activeDriver=decision.active_driver if decision is not None else (
            "paused" if not cfg["enabled"] or svc.inhibit else cfg["mode"]
        ),
        usingFallback=bool(decision and decision.using_fallback),
        fallbackReason=decision.fallback_reason if decision is not None else "",
        audioSilent=bool(decision and decision.audio_silent),
        voices=[v.effect["id"] for v in svc.mixer.voices],
        fishing=svc.detector.fishing.phase,
        fishingEvidence=svc.detector.fishing.evidence,
        fishingCastSource=svc.detector.fishing.cast_source,
        vault=svc.detector.vault.phase,
        gait=svc.detector.gait,
        inputDiagnostics=svc.input_diagnostics,
        dspWarning=("旧版音频组件缺少分离接口，音频脚步已停用"
                    if signal and not getattr(signal, "split", False) else ""),
        impulses=svc.impulses,
        period=round(signal.metrics[69]) if signal and svc.capturing else 0,
        stats=list(svc.audio.stats) if svc.audio and svc.capturing else [],
        full=svc.full,
        processingMs=svc.delay,
        recording=bool(svc.record_at) or svc.recording is not None,
        clip=bool(clip),
        rms=signal.metrics[0] if signal and capture_live else None,
        spectrum=signal.metrics[3:67] if signal and svc.capturing else [],
        left=signal.block[::8] if signal and active else [],
        right=signal.block[1::8] if signal and active else [],
        clipWave=list(memoryview(clip[0]).cast("h")[::1200]) if clip else [],
        clipSpectrum=clip[1] if clip else [],
    )
