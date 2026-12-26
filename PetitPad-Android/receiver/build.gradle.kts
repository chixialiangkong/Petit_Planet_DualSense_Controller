plugins { id("com.android.application") }
android {
    namespace = "io.petitpad.receiver"
    compileSdk = 37
    defaultConfig {
        applicationId = "io.petitpad.receiver"
        if (providers.gradleProperty("sampleTarget").isPresent) applicationIdSuffix = ".sample"
        minSdk = 34
        targetSdk = 35
        versionCode = 1
        versionName = "1.1"
        testInstrumentationRunner = "io.petitpad.receiver.TwoFingerTest"
    }
}
