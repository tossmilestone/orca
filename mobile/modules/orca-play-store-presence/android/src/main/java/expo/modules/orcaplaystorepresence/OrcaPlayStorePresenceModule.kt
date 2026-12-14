package expo.modules.orcaplaystorepresence

import expo.modules.kotlin.modules.Module
import expo.modules.kotlin.modules.ModuleDefinition

// Fork patch: Google Play Store installation/presence checks are disabled so
// the app works independently of Google Play and updates from fork releases.
class OrcaPlayStorePresenceModule : Module() {
  override fun definition() = ModuleDefinition {
    Name("OrcaPlayStorePresence")

    Function("isPlayStoreInstalled") { false }

    Function("isInstalledByPlayStore") { false }
  }
}
