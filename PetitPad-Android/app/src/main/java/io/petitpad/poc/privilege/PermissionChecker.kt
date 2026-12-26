package io.petitpad.poc.privilege

internal object PermissionChecker {
    fun failure(uid: Int, permission: Boolean, input: Boolean, error: String? = null): String? = when {
        uid != 2000 -> "UserService UID $uid，请改用 Shizuku ADB 模式"
        error != null -> "ROM 权限或输入接口查询失败 · $error"
        !permission -> "UserService 缺少 INJECT_EVENTS，请检查 ROM 的 USB 调试安全设置"
        !input -> "无法访问系统 IInputManager"
        else -> null
    }
}
