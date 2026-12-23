<template>
  <div v-if="greetings.length" class="flex flex-wrap items-center justify-center gap-x-3 gap-y-1" data-testid="occasion-greeting">
    <component
      :is="g.url ? 'a' : 'span'"
      v-for="g in greetings"
      :key="g.id"
      v-bind="g.url ? { href: g.url, target: '_blank', rel: 'noopener noreferrer' } : {}"
      class="whitespace-nowrap rounded hover:underline focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-500"
      :data-occasion="g.id"
    >
      <span aria-hidden="true">{{ g.symbol }}</span>
      {{ g.text }}
    </component>
  </div>
</template>

<script setup>
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { currentOccasions, wikipediaUrl } from '@/utils/occasions'

const { t } = useI18n()

// Evaluated once per mount, i.e. per page load or login. Each greeting links to
// an explanation: a Wikipedia article in the user's language, or for the birthday
// the project's page. Links open in a new tab so the admin session stays put.
// A holiday link from the translation catalogue that is no Wikipedia article is
// dropped, and the greeting shows as plain text.
const occasions = currentOccasions()

const greetings = computed(() => occasions.map((o) => ({
  id: o.id,
  symbol: o.symbol,
  text: o.count === undefined ? t(o.key) : t(o.key, o.count),
  url: o.href ?? wikipediaUrl(t(o.linkKey)),
})))
</script>
