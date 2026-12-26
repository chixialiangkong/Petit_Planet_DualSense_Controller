package io.petitpad.poc.backend;

import android.os.Bundle;

interface IDualSenseSample {
    void start(boolean trackGameWindow) = 0;
    Bundle snapshot() = 1;
    void stop() = 2;
    void leftStick(int x, int y, boolean pressed) = 3;
    void destroy() = 16777114;
}
