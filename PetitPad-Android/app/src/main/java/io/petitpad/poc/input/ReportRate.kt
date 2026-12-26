package io.petitpad.poc.input

/** Counts received reports, including multiple reports in one millisecond. Not a USB polling rate. */
internal class ReportRate {
    private var start = -1L
    private var intervals = 0
    @Volatile private var last = -1L
    @Volatile private var hz = 0

    // Single producer. A gap resets the observation window rather than diluting a new burst.
    fun record(nowMs: Long, count: Int = 1) {
        if (count <= 0) return
        if (start < 0 || nowMs < last || nowMs - last > 250L) {
            start = nowMs
            intervals = 0
            hz = 0
        } else {
            intervals += count
            val elapsed = nowMs - start
            if (elapsed >= 500L) {
                hz = ((intervals * 1000L + elapsed / 2) / elapsed).toInt()
                intervals = 0
                start = nowMs
            }
        }
        last = nowMs
    }

    fun current(nowMs: Long): Int = if (nowMs - last in 0L..250L) hz else 0
}
