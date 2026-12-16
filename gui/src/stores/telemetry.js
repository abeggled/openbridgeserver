import { defineStore } from 'pinia'
import { ref } from 'vue'
import { telemetryApi } from '@/api/client'

// Opt-in usage statistics (issue #1235). The backend owns consent and sending;
// this store only mirrors its status. Administrators only.
export const useTelemetryStore = defineStore('telemetry', () => {
  const status    = ref(null)
  const loadError = ref(false)

  async function load() {
    try {
      status.value = (await telemetryApi.status()).data
      loadError.value = false
    } catch {
      loadError.value = true
    }
    return status.value
  }

  async function saveConsent(basic, features) {
    status.value = (await telemetryApi.saveConsent(basic, features)).data
  }

  async function resetId() {
    status.value = (await telemetryApi.resetId()).data
  }

  async function markPromptSeen() {
    status.value = (await telemetryApi.promptSeen()).data
  }

  return { status, loadError, load, saveConsent, resetId, markPromptSeen }
})
