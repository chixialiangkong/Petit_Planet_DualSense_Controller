# PetitPad Android Release R8 / ProGuard Rules

# 1. Independent shell entry point launched via /system/bin/app_process
-keep class io.petitpad.poc.local.LocalInputMain {
    public static void main(java.lang.String[]);
}

# 2. AIDL interfaces & Shizuku UserService entry points (instantiated reflectively by Shizuku / app_process)
-keep class io.petitpad.poc.privilege.IInputSession { *; }
-keep class io.petitpad.poc.privilege.IInputSession$* { *; }
-keep class io.petitpad.poc.backend.IDualSenseSample { *; }
-keep class io.petitpad.poc.backend.IDualSenseSample$* { *; }
-keep class io.petitpad.poc.privilege.ShizukuUserService {
    public <init>(android.content.Context);
    public <init>();
    *;
}
-keep class io.petitpad.poc.backend.DualSenseSampleService {
    public <init>(android.content.Context);
    public <init>();
    *;
}

# 3. Reflection bridge for hidden Android framework services
-keep class io.petitpad.poc.privilege.InputManagerBridge { *; }

# 4. Shizuku API & Provider
-keep class rikka.shizuku.** { *; }
-keep class moe.shizuku.** { *; }

# 5. Built-in ADB, SPAKE2 JNI, Conscrypt JNI, and BouncyCastle
-keep class io.github.muntashirakon.adb.** { *; }
-keep class io.github.muntashirakon.crypto.spake2.** { *; }
-keep class org.conscrypt.** { *; }
-keep class org.bouncycastle.** { *; }
-dontwarn org.bouncycastle.**
-dontwarn org.conscrypt.**
-dontwarn io.github.muntashirakon.**
-dontwarn javax.naming.**
-dontwarn java.lang.management.**
-dontwarn sun.misc.**

# 6. Profile & runtime config enum names serialized in JSON
-keep enum io.petitpad.poc.profile.Mode { *; }
-keep enum io.petitpad.poc.profile.KeyStyle { *; }
-keep enum io.petitpad.poc.profile.PadButton { *; }
-keep enum io.petitpad.poc.controller.GamepadButton { *; }
-keep enum io.petitpad.poc.input.model.StandardButton { *; }
-keep enum io.petitpad.poc.input.model.InputDeviceClass { *; }
-keep enum io.petitpad.poc.input.profile.DeviceProfileSource { *; }
-keep enum io.petitpad.poc.input.profile.AutoMatchConfidence { *; }
-keep class io.petitpad.poc.input.profile.DeviceProfile { *; }
-keep class io.petitpad.poc.input.profile.DeviceProfileCodec { *; }
-keep enum io.petitpad.poc.activation.ActivationBackendMode { *; }
-keep enum io.petitpad.poc.mapping.PcTriggerMode { *; }
-keep enum io.petitpad.poc.touch.EnginePreference { *; }
-keep enum io.petitpad.poc.touch.ActiveEngineKind { *; }
-keep enum io.petitpad.poc.profile.UiAnchor { *; }
-keep enum io.petitpad.poc.profile.ScaleStrategy { *; }
-keep enum io.petitpad.poc.profile.ScreenLayoutProfile { *; }
-keep class io.petitpad.poc.mapping.GameRuntimeConfig { *; }
-keep class io.petitpad.poc.mapping.PcPetitPlanetCatalog { *; }
-keep class io.petitpad.poc.mapping.PcChordResolver { *; }
