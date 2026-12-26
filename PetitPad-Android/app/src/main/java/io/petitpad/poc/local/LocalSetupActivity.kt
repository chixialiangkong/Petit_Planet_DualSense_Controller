package io.petitpad.poc.local

import android.content.Intent
import android.os.Bundle
import androidx.activity.ComponentActivity
import io.petitpad.poc.activation.ActivationWizardActivity

/**
 * Compatibility entry point preserved for existing callers and test scripts;
 * forwards directly to the unified 5-step ActivationWizardActivity.
 */
class LocalSetupActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        startActivity(Intent(this, ActivationWizardActivity::class.java).apply {
            putExtras(intent?.extras ?: Bundle())
        })
        finish()
    }
}
