package io.petitpad.poc.privilege;
import android.os.Bundle;

interface IInputSession {
    Bundle inspect() = 0;
    int releaseAll() = 1;
    void open(IBinder owner, int targetUid, String targetPackage, in float[] touchArea) = 2;
    boolean key(int code, boolean down, boolean repeating) = 3;
    boolean foreground() = 4;
    boolean vector(float x, float y, boolean active) = 5;
    boolean startGamepad(int width, int height) = 6;
    String gamepadError() = 7;
    void prepareGamepad(in int[] bindings) = 8;
    boolean gamepadReady() = 9;
    void configureGamepad(String configJson) = 10;
    boolean startConfiguredGamepad(float left, float top, float width, float height, int rotation) = 11;
    float[] menuCursorState() = 12;
    boolean updateGamepadRect(float left, float top, float width, float height, int rotation) = 13;
    boolean updateGamepadConfig(String configJson) = 14;
    String runtimeTelemetry() = 15;
    boolean setGamepadPaused(boolean paused) = 16;
    void destroy() = 16777114;
}
