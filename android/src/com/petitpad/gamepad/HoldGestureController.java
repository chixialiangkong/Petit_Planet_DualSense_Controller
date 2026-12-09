package com.petitpad.gamepad;

import java.util.ArrayList;
import java.util.Collections;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * Android 无障碍触控手势的按下 / 保持 / 释放 / 取消状态机。
 *
 * - hold 动作按压时只启动一次持续触摸 (willContinue=true)，后续帧或其它按键按下不会重复启动；
 * - 持续按住期间通过 continueStroke 续期，松开时派发最终 willContinue=false 笔划完成抬手；
 * - 失焦、暂停、录制、切设备或服务中断时 cancelAll() 立即失效所有会话，阻止后续续期；
 * - tap 动作独立派发，不重置或重复触发已按住的 hold 动作。
 */
public final class HoldGestureController {

    public static final long HOLD_SEGMENT_MS = 200L;
    public static final long RELEASE_SEGMENT_MS = 20L;
    public static final long TAP_DURATION_MS = 55L;

    public interface ActionCoords {
        float getTouchX();
        float getTouchY();
        boolean isHold();
    }

    public interface ActionLookup {
        ActionCoords find(String actionId);
    }

    public interface Dispatcher {
        Object startHold(String actionId, float nx, float ny, long durationMs,
                         Runnable onCompleted, Runnable onCancelled);

        Object continueHold(String actionId, Object prevStroke, float nx, float ny,
                            long durationMs, boolean willContinue,
                            Runnable onCompleted, Runnable onCancelled);

        boolean dispatchTap(String actionId, float nx, float ny, long durationMs);
    }

    public enum State {
        IDLE,
        HOLDING,
        RELEASING
    }

    private static final class HoldSession {
        final String actionId;
        final float nx;
        final float ny;
        Object currentStroke;
        State state = State.HOLDING;
        boolean segmentInFlight = false;
        boolean releaseDispatched = false;
        boolean cancelled = false;

        HoldSession(String actionId, float nx, float ny) {
            this.actionId = actionId;
            this.nx = nx;
            this.ny = ny;
        }
    }

    private final Dispatcher dispatcher;
    private final Map<String, HoldSession> sessions = new HashMap<>();

    public HoldGestureController(Dispatcher dispatcher) {
        this.dispatcher = dispatcher;
    }

    public synchronized void syncHeldActions(Set<String> heldActionIds, ActionLookup lookup) {
        Set<String> target = heldActionIds == null ? Collections.emptySet() : heldActionIds;

        // 1) 释放已不再处于按住集合中的动作
        List<String> toRelease = new ArrayList<>();
        for (Map.Entry<String, HoldSession> entry : sessions.entrySet()) {
            if (!target.contains(entry.getKey())) {
                toRelease.add(entry.getKey());
            }
        }
        for (String actionId : toRelease) {
            releaseHoldLocked(actionId);
        }

        // 2) 启动新进入按住集合的动作；已在 HOLDING 中的绝不重复启动
        for (String actionId : target) {
            HoldSession existing = sessions.get(actionId);
            if (existing != null && !existing.cancelled) {
                if (existing.state == State.RELEASING && !existing.releaseDispatched) {
                    existing.state = State.HOLDING;
                }
                continue;
            }
            ActionCoords coords = lookup == null ? null : lookup.find(actionId);
            if (coords == null) {
                continue;
            }
            startHoldLocked(actionId, coords.getTouchX(), coords.getTouchY());
        }
    }

    public synchronized boolean triggerTap(String actionId, ActionLookup lookup) {
        if (actionId == null || actionId.isEmpty() || lookup == null) {
            return false;
        }
        ActionCoords coords = lookup.find(actionId);
        if (coords == null) {
            return false;
        }
        return dispatcher.dispatchTap(actionId, coords.getTouchX(), coords.getTouchY(), TAP_DURATION_MS);
    }

    public synchronized void cancelAll() {
        for (HoldSession session : sessions.values()) {
            session.cancelled = true;
            session.state = State.IDLE;
        }
        sessions.clear();
    }

    public synchronized Set<String> getActiveHoldIds() {
        Set<String> ids = new HashSet<>();
        for (Map.Entry<String, HoldSession> entry : sessions.entrySet()) {
            if (!entry.getValue().cancelled && entry.getValue().state == State.HOLDING) {
                ids.add(entry.getKey());
            }
        }
        return ids;
    }

    public synchronized State getState(String actionId) {
        HoldSession session = sessions.get(actionId);
        if (session == null || session.cancelled) {
            return State.IDLE;
        }
        return session.state;
    }

    private void startHoldLocked(String actionId, float nx, float ny) {
        final HoldSession session = new HoldSession(actionId, nx, ny);
        session.state = State.HOLDING;
        session.segmentInFlight = true;
        sessions.put(actionId, session);

        Object stroke = dispatcher.startHold(
                actionId,
                nx,
                ny,
                HOLD_SEGMENT_MS,
                () -> onSegmentCompleted(session),
                () -> onSegmentCancelled(session)
        );
        if (stroke == null) {
            session.cancelled = true;
            session.state = State.IDLE;
            sessions.remove(actionId, session);
        } else {
            session.currentStroke = stroke;
        }
    }

    private void releaseHoldLocked(String actionId) {
        HoldSession session = sessions.get(actionId);
        if (session == null || session.cancelled) {
            sessions.remove(actionId);
            return;
        }
        if (session.state == State.RELEASING) {
            return;
        }
        session.state = State.RELEASING;
        if (!session.segmentInFlight && !session.releaseDispatched) {
            dispatchReleaseSegmentLocked(session);
        }
    }

    private void dispatchReleaseSegmentLocked(final HoldSession session) {
        if (session.cancelled || session.currentStroke == null) {
            session.state = State.IDLE;
            sessions.remove(session.actionId, session);
            return;
        }
        session.releaseDispatched = true;
        session.segmentInFlight = true;
        Object nextStroke = dispatcher.continueHold(
                session.actionId,
                session.currentStroke,
                session.nx,
                session.ny,
                RELEASE_SEGMENT_MS,
                false,
                () -> onReleaseCompleted(session),
                () -> onSegmentCancelled(session)
        );
        if (nextStroke == null) {
            session.cancelled = true;
            session.state = State.IDLE;
            sessions.remove(session.actionId, session);
        } else {
            session.currentStroke = nextStroke;
        }
    }

    private synchronized void onSegmentCompleted(final HoldSession session) {
        session.segmentInFlight = false;
        if (session.cancelled || sessions.get(session.actionId) != session) {
            return;
        }
        if (session.state == State.RELEASING) {
            if (!session.releaseDispatched) {
                dispatchReleaseSegmentLocked(session);
            } else {
                session.state = State.IDLE;
                sessions.remove(session.actionId, session);
            }
            return;
        }
        // 仍处于 HOLDING，续期下一段触摸
        session.segmentInFlight = true;
        Object nextStroke = dispatcher.continueHold(
                session.actionId,
                session.currentStroke,
                session.nx,
                session.ny,
                HOLD_SEGMENT_MS,
                true,
                () -> onSegmentCompleted(session),
                () -> onSegmentCancelled(session)
        );
        if (nextStroke == null) {
            session.cancelled = true;
            session.state = State.IDLE;
            sessions.remove(session.actionId, session);
        } else {
            session.currentStroke = nextStroke;
        }
    }

    private synchronized void onReleaseCompleted(final HoldSession session) {
        session.segmentInFlight = false;
        session.state = State.IDLE;
        sessions.remove(session.actionId, session);
    }

    private synchronized void onSegmentCancelled(final HoldSession session) {
        session.segmentInFlight = false;
        session.cancelled = true;
        session.state = State.IDLE;
        sessions.remove(session.actionId, session);
    }
}
