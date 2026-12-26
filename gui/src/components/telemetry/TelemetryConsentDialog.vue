<template>
  <!-- softBackdrop: a click next to the dialog must not count as an answer, the question comes only once. -->
  <Modal :model-value="open" :title="$t('telemetry.title')" max-width="xl" soft-backdrop @update:model-value="later">
    <TelemetryConsentForm data-testid="telemetry-consent-dialog" @done="open = false">
      <template #actions>
        <button type="button" class="btn-secondary mr-auto" data-testid="telemetry-later" @click="later">{{ $t('telemetry.consent.later') }}</button>
      </template>
    </TelemetryConsentForm>
  </Modal>
</template>

<script setup>
import { ref, watch } from 'vue'
import Modal from '@/components/ui/Modal.vue'
import TelemetryConsentForm from '@/components/telemetry/TelemetryConsentForm.vue'
import { useAuthStore } from '@/stores/auth'
import { useTelemetryStore } from '@/stores/telemetry'

// Asks the administrators of an existing installation once (#1238). The backend
// decides whether the question is due: never asked, not answered, no hard-off.
const auth  = useAuthStore()
const store = useTelemetryStore()
const open  = ref(false)

watch(() => auth.isAdmin, async (isAdmin) => {
  open.value = isAdmin && (await store.load())?.consent_prompt_due === true
}, { immediate: true })

async function later() {
  open.value = false
  try {
    await store.markPromptSeen()
  } catch {
    // Not stored: the question comes back with the next login, nothing is sent until then.
  }
}
</script>
